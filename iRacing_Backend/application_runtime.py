"""Application construction, display state and owned resource lifecycle."""
from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
import os
import threading
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from asgi_watchdog import AsgiWatchdog
from ibt_reader import TelemetryFileBusy, IBT_FILE_WAIT_MESSAGE, IBTFormatError
from telemetry_repository import TelemetryFileChanged
from lmu_telemetry import LmuTelemetryFormatError,LmuTelemetryUnavailable
from overlay_control import routes as overlay_routes

DEFAULT_CORS_ORIGINS = ",".join(f"http://{host}:{port}" for host in ("localhost", "127.0.0.1") for port in (24157, 3001, 3000))


def new_analysis_state():
    return {"last_analysis_time": 0.0, "analysis_result": None, "file_signature": None}


def analysis_state_summary(state):
    # Polls and SSE must not carry the multi-megabyte analysis result.
    return {"last_analysis_time": state["last_analysis_time"],
            "file_signature": state["file_signature"],
            "analysis_available": state["analysis_result"] is not None}


@asynccontextmanager
async def managed_lifespan(live, overlay, warm_references, tire_overlay=None):
    overlay.slip_reference_observer = live.observe_slip_reference
    live.start()
    overlay.start_monitor(live.overlay_state, lambda detail=False: live.overlay_state(detail=detail, graph=False))
    # Reference checks remain in the background; first analysis never waits.
    threading.Thread(target=warm_references, name="garage61-check", daemon=True).start()
    watchdog = AsgiWatchdog(lambda: {'run_id': getattr(live, 'run_id', None),
                                    'game': getattr(live, 'game', None)})
    try:
        if tire_overlay is not None:
            await asyncio.to_thread(tire_overlay.start)
        await watchdog.start()
        yield
    finally:
        await watchdog.close()
        if getattr(live, 'local_speech_runtime', None) is not None:
            await asyncio.to_thread(live.local_speech_runtime.close)
        if tire_overlay is not None:
            await asyncio.to_thread(tire_overlay.close)
        await asyncio.to_thread(overlay.close)
        overlay.slip_reference_observer = None
        live.stop()
        live.drill.stop()
        live.practice.reset('APP_CLOSED')
        await asyncio.to_thread(live.drill.history.close)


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
