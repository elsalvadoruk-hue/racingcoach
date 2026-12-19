"""Application construction, display state and owned resource lifecycle."""
from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
import inspect
import os
import signal
import threading
from threading import Lock
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from asgi_watchdog import AsgiWatchdog
from ibt_reader import TelemetryFileBusy, IBT_FILE_WAIT_MESSAGE, IBTFormatError
from telemetry_repository import TelemetryFileChanged
from lmu_telemetry import LmuTelemetryFormatError,LmuTelemetryUnavailable
from overlay_control import routes as overlay_routes

DEFAULT_CORS_ORIGINS = ",".join(f"http://{host}:{port}" for host in ("localhost", "127.0.0.1") for port in (24157, 3001, 3000))


def run_server(server, sockets):
    """Keep Windows console shutdown in Python through Uvicorn's signal replay."""
    if os.name != 'nt':
        return server.run(sockets=sockets)

    # Uvicorn restores the previous handlers and re-raises console signals
    # after lifespan cleanup. The CRT default for SIGBREAK aborts the process.
    previous = signal.signal(signal.SIGBREAK, signal.default_int_handler)
    try:
        server.run(sockets=sockets)
    except KeyboardInterrupt:
        if not server.should_exit:
            raise
    finally:
        signal.signal(signal.SIGBREAK, previous)


def new_analysis_state():
    return {"last_analysis_time": 0.0, "analysis_result": None, "file_signature": None}


def analysis_state_summary(state):
    # Polls and SSE must not carry the multi-megabyte analysis result.
    return {"last_analysis_time": state["last_analysis_time"],
            "file_signature": state["file_signature"],
            "analysis_available": state["analysis_result"] is not None}


class OwnedCleanup:
    """Register before acquisition; release every resource, preserving the primary."""
    def __init__(self, owner=None):
        self.callbacks = []
        self.owner = owner

    def add(self, name, callback, *, asynchronous=False):
        self.callbacks.append((name, callback, asynchronous))

    async def __aenter__(self):
        return self

    async def __aexit__(self, kind, primary, traceback):
        errors, debt = [], []
        cancellation = None
        for name, callback, asynchronous in reversed(self.callbacks):
            async def release(callback=callback, asynchronous=asynchronous):
                if asynchronous:
                    return await callback()
                return await asyncio.to_thread(callback)
            task = asyncio.create_task(release())
            # Cancellation must not abandon an in-flight release and close its
            # dependent store underneath it. Each release owns its own bound.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError as error:
                    if task.cancelled(): break
                    cancellation = cancellation or error
                except BaseException:
                    break
            try:
                result = task.result()
                if isinstance(result, dict) and (result.get('shutdown_debt') or result.get('closed') is False):
                    debt.append({'resource': name, 'status': result})
            except BaseException as error:
                error.add_note('Owned cleanup: ' + name)
                errors.append(error)
                debt.append({'resource': name, 'error': type(error).__name__})
        if self.owner is not None:
            self.owner.runtime_shutdown_debt = debt
        primary = primary if primary is not None else cancellation
        if primary is not None:
            for error in errors:
                primary.add_note(f'Secondary cleanup failure: {error!r}; {getattr(error, "__notes__", [])}')
            if debt: primary.add_note(f'Retained shutdown debt: {debt!r}')
            if cancellation is primary: raise primary
        elif errors:
            raise BaseExceptionGroup('Owned resource cleanup failed', errors)
        return False


class ReferenceWorker:
    """Retain the thread and cancellation state, including failed/blocked start."""
    def __init__(self, work):
        self.cancel = threading.Event()
        self.thread = None
        self.work = work
        self.closing = False
        self._lock = Lock()
        self._attempted = False
        self._acquiring = False
        self.shutdown_debt = []

    def start(self):
        with self._lock:
            if self.closing:
                raise RuntimeError('Reference worker has retained shutdown ownership')
            if self._attempted:
                return
            # Own construction as well as start: neither may hold this lock
            # while acquiring, and an unresolved attempt cannot be replaced.
            self._attempted = self._acquiring = True
        def run():
            with self._lock:
                if self.closing or self.cancel.is_set():
                    return
            if inspect.signature(self.work).parameters:
                self.work(self.cancel)
            else:
                self.work()
        try:
            thread = threading.Thread(target=run, name='garage61-check', daemon=True)
            with self._lock:
                # Retain even a constructor returned after cancellation. A
                # late start exception likewise never discards this handle.
                self.thread = thread
                if self.closing:
                    return
            thread.start()
        finally:
            with self._lock:
                self._acquiring = False

    def close(self):
        with self._lock:
            self.closing = True
            self.cancel.set()
            if self._acquiring:
                self.shutdown_debt = ['reference_worker_acquisition']
                return {'closed': False, 'shutdown_debt': list(self.shutdown_debt)}
            thread = self.thread
            # A failed join/observation retains debt and the exact owned handle.
            self.shutdown_debt = ['reference_worker'] if thread is not None else []
        if thread is not None and getattr(thread, 'ident', None) is not None:
            thread.join(timeout=1.0)
        debt = ['reference_worker'] if thread is not None and thread.is_alive() else []
        with self._lock:
            self.shutdown_debt = debt
        return {'closed': not debt, 'shutdown_debt': debt}


def stop_owned_thread_service(service, method='stop'):
    """Stop a partially started sampler/uploader and retain its join debt."""
    errors = []
    stopping = getattr(service, 'stopping', None)
    if stopping is not None: stopping.set()
    try:
        getattr(service, method)()
    except BaseException as error:
        errors.append(error)
    finally:
        store = getattr(service, 'store', None)
        if store is not None and hasattr(store, 'flush_control_trials'):
            store.flush_control_trials = None
    thread = getattr(service, 'thread', None)
    try:
        if thread is not None and thread.ident is not None:
            thread.join(timeout=1.0)
    except BaseException as error:
        errors.append(error)
    debt = ['thread'] if thread is not None and thread.is_alive() else []
    service.shutdown_debt = debt
    if errors: raise BaseExceptionGroup('Thread service cleanup failed', errors)
    return {'closed': not debt, 'shutdown_debt': debt}


def shutdown_background(service):
    threads = tuple(thread for name in ('thread','_thread')
                    if (thread := getattr(service,name,None)) is not None)
    service.runtime_retained_threads = threads
    service.shutdown(wait=True,timeout=2.)
    debt = ['background_thread'] if any(thread.is_alive() for thread in threads) else []
    service.runtime_shutdown_debt = debt
    return {'closed': not debt,'shutdown_debt': debt}


def stop_live_resources(live):
    """Recover independent live stores if the existing aggregate stop fails."""
    try:
        live.stop()
    except BaseException as primary:
        for name in ('speech_window_cache', 'traffic_log', 'driving_learning', 'formation_archive', 'timing_log'):
            resource = getattr(live, name, None)
            if resource is not None:
                try:
                    resource.close()
                except BaseException as secondary:
                    primary.add_note(f'Live {name} cleanup: {secondary!r}')
        raise
    thread = getattr(live, 'thread', None)
    debt = ['live_reader'] if thread is not None and thread.is_alive() else []
    return {'closed': not debt, 'shutdown_debt': debt}


@asynccontextmanager
async def managed_lifespan(live, overlay, warm_references, tire_overlay=None, *, coaches=(), before_start=None):
    # Pre-existing resources are owned even if the first start partially fails.
    async with OwnedCleanup(live) as cleanup:
        cleanup.add('drill.history', live.drill.history.close)
        cleanup.add('practice', lambda: live.practice.reset('APP_CLOSED'))
        cleanup.add('drill', live.drill.stop)
        cleanup.add('live', lambda: stop_live_resources(live))
        cleanup.add('overlay.observer', lambda: setattr(overlay, 'slip_reference_observer', None))
        cleanup.add('overlay', overlay.close)
        if tire_overlay is not None:
            cleanup.add('tire_overlay', tire_overlay.close)
        if getattr(live, 'local_speech_runtime', None) is not None:
            cleanup.add('speech', live.local_speech_runtime.close)
        buttons = getattr(live, 'button_input', None)
        if buttons is not None:
            cleanup.add('wheel_input', buttons.shutdown, asynchronous=True)
        seen = set()
        preparations = []
        for coach in coaches:
            preparation = getattr(coach, 'audio_preparation', None)
            if preparation is not None and id(preparation) not in seen:
                seen.add(id(preparation))
                cleanup.add('audio_preparation', lambda preparation=preparation: preparation.close(timeout=1.0))
                preparations.append(preparation)
        previous_worker = getattr(live, 'reference_worker', None)
        if previous_worker is not None:
            cleanup.add('retained.references', previous_worker.close)
        if getattr(live, 'runtime_shutdown_debt', []):
            raise RuntimeError('이전 런타임 자원의 종료가 아직 확인되지 않았습니다.')
        if before_start is not None:
            await before_start(cleanup)
        worker = getattr(live, 'reference_worker', None)
        if worker is not None and worker.close()['shutdown_debt']:
            raise RuntimeError('기준 랩 작업의 종료가 아직 확인되지 않았습니다.')
        worker = live.reference_worker = ReferenceWorker(warm_references)
        cleanup.add('references', worker.close)
        watchdog = AsgiWatchdog(lambda: {'run_id': getattr(live, 'run_id', None),
                                        'game': getattr(live, 'game', None)})
        cleanup.add('watchdog', watchdog.close, asynchronous=True)
        overlay.slip_reference_observer = live.observe_slip_reference
        for preparation in preparations:
            await asyncio.to_thread(preparation.start_readiness)
        live.start()
        overlay.start_monitor(live.overlay_state, lambda detail=False: live.overlay_state(detail=detail, graph=False),
                              getattr(live, 'overlay_updated', None))
        worker.start()
        if tire_overlay is not None:
            await asyncio.to_thread(tire_overlay.start)
        await watchdog.start()
        yield


async def telemetry_file_busy_response(_request, exc):
    return JSONResponse(status_code=409, headers={'Retry-After': '2'},
                        content={'detail': IBT_FILE_WAIT_MESSAGE, 'code': 'TELEMETRY_FILE_BUSY',
                                 'retryable': True, 'filename': exc.path.name})


async def telemetry_file_changed_response(_request,exc):
    return JSONResponse(status_code=409,headers={'Retry-After':'2'},
                        content={'detail':str(exc),'code':'TELEMETRY_FILE_CHANGED',
                                 'retryable':True,'filename':exc.path.name})


async def telemetry_format_response(_request,exc):
    return JSONResponse(status_code=422,content={'detail':str(exc),'code':'TELEMETRY_FILE_INVALID','retryable':False})


async def telemetry_unavailable_response(_request,exc):
    return JSONResponse(status_code=503,content={'detail':str(exc),'code':'TELEMETRY_READER_UNAVAILABLE','retryable':False})


def create_application(version, lifespan, overlay, tire_overlay=None):
    app = FastAPI(title="iRacing Telemetry Setup Tuner", version=version, lifespan=lifespan)
    app.include_router(overlay_routes(overlay))
    if tire_overlay is not None:
        from tire_overlay_control import routes as tire_routes
        app.include_router(tire_routes(tire_overlay))
    app.add_exception_handler(TelemetryFileBusy, telemetry_file_busy_response)
    app.add_exception_handler(TelemetryFileChanged,telemetry_file_changed_response)
    app.add_exception_handler(IBTFormatError,telemetry_format_response)
    app.add_exception_handler(LmuTelemetryFormatError,telemetry_format_response)
    app.add_exception_handler(LmuTelemetryUnavailable,telemetry_unavailable_response)
    # Preserve the existing localhost origin, ports and explicit CORS override.
    app.add_middleware(CORSMiddleware,
        allow_origins=[origin.strip() for origin in os.getenv("CORS_ORIGINS", DEFAULT_CORS_ORIGINS).split(",") if origin.strip()],
        allow_credentials=False, allow_methods=["*"], allow_headers=["*"],
        expose_headers=["X-Log-File-Name"])
    # LMU file analysis and bridge setup. Live LMU coaching shares the iRacing
    # live coach (game_sdk.AutoGameSdk); DuckDB stays a request-time dependency.
    from lmu_routes import register_routes as register_lmu_routes
    register_lmu_routes(app)
    from driver_history_routes import register_routes as register_driver_history_routes
    register_driver_history_routes(app)
    return app
