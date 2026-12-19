"""Inert lifecycle failures: no application, SDK, native child or audio startup."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
import threading
import unittest
from unittest.mock import Mock, AsyncMock, patch

import application_runtime as runtime
from asgi_watchdog import AsgiWatchdog
from local_speech_runtime import LocalSpeechRuntime
from overlay_control import OverlayController


class InertThread:
    def __init__(self, *args, **kwargs):
        self.alive = False
        self.ident = None
    def start(self):
        self.ident = 1
    def join(self, timeout=None):
        pass
    def is_alive(self):
        return self.alive


class RuntimeCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, fail=None, *, body_error=None):
        calls = []
        def call(name):
            def execute(*args, **kwargs):
                calls.append(name)
                if name == fail:
                    raise RuntimeError(name)
                return {'closed': True, 'shutdown_debt': []}
            return execute
        live = NS(start=call('live.start'), stop=call('live.stop'),
                  observe_slip_reference=lambda: None, overlay_state=lambda **kw: {},
                  drill=NS(stop=call('drill.stop'),history=NS(close=call('history.close'))),
                  practice=NS(reset=call('practice.reset')),
                  local_speech_runtime=NS(close=call('speech.close')))
        overlay = NS(start_monitor=call('overlay.start'),close=call('overlay.close'))
        tire = NS(start=call('tire.start'),close=call('tire.close'))
        class Watchdog:
            def __init__(self, *args): pass
            async def start(self): call('watchdog.start')()
            async def close(self): call('watchdog.close')()
        class Reference(InertThread):
            def start(self): call('references.start')(); super().start()
            def join(self, timeout=None): call('references.join')()
        with patch.object(runtime,'AsgiWatchdog',Watchdog), patch.object(runtime,'threading',NS(Thread=Reference,Event=threading.Event)):
            try:
                async with runtime.managed_lifespan(live,overlay,lambda:None,tire):
                    calls.append('body')
                    if body_error is not None: raise body_error
            except BaseException as error:
                return calls, overlay, error
        return calls, overlay, None

    async def test_every_partial_acquire_and_close_attempts_all_independent_cleanup(self):
        expected={'live.stop','drill.stop','history.close','practice.reset','overlay.close','speech.close','tire.close'}
        for fail in (None,'live.start','overlay.start','references.start','tire.start','watchdog.start',
                     'watchdog.close','speech.close','tire.close','overlay.close','live.stop','drill.stop',
                     'practice.reset','history.close','references.join'):
            with self.subTest(fail=fail):
                calls, overlay, error = await self.exercise(fail)
                self.assertFalse(expected-set(calls),calls)
                self.assertIsNone(overlay.slip_reference_observer)
                if fail: self.assertIsNotNone(error)
                else: self.assertIsNone(error)

    async def test_primary_and_cancellation_remain_primary_with_secondary_notes(self):
        for primary in (ValueError('body-primary'),asyncio.CancelledError('body-cancel')):
            calls, overlay, error=await self.exercise('speech.close',body_error=primary)
            self.assertIs(error,primary)
            self.assertTrue(getattr(error,'__notes__',[]))
            self.assertIn('history.close',calls)

    async def test_unstarted_watchdog_and_failed_thread_start_cancel_task(self):
        for failing in (False,True):
            watchdog=AsgiWatchdog(lambda:{})
            with patch('asgi_watchdog.threading',NS(Thread=InertThread,get_ident=threading.get_ident)):
                if failing:
                    with patch.object(InertThread,'start',side_effect=RuntimeError('start')):
                        with self.assertRaises(RuntimeError): await watchdog.start()
                await watchdog.close()
                await watchdog.close()
            if failing:
                self.assertTrue(watchdog.task.done())
                self.assertTrue(watchdog.task.cancelled())

    async def test_scanner_started_once_and_closed_before_history_even_on_partial_start(self):
        self.assertIn('coaches',__import__('inspect').signature(runtime.managed_lifespan).parameters)
        # Actual scanner is replaced; construction/status never starts work here.
        events=[]
        scanner=NS(start_readiness=Mock(side_effect=RuntimeError('scanner-start')),
                   close=Mock(side_effect=lambda **kw:events.append('scanner.close') or {'closed':False,'shutdown_debt':['scanner']}))
        coach=NS(audio_preparation=scanner)
        live=NS(start=Mock(),stop=Mock(),observe_slip_reference=Mock(),overlay_state=Mock(),
                drill=NS(stop=Mock(),history=NS(close=lambda:events.append('history.close'))),practice=NS(reset=Mock()))
        overlay=NS(start_monitor=Mock(),close=Mock())
        with patch.object(runtime,'AsgiWatchdog'),patch.object(runtime,'threading',NS(Thread=InertThread,Event=threading.Event)):
            with self.assertRaises(RuntimeError):
                async with runtime.managed_lifespan(live,overlay,lambda:None,coaches=[coach,coach]): pass
        scanner.start_readiness.assert_called_once()
        scanner.close.assert_called_once_with(timeout=1.0)
        self.assertLess(events.index('scanner.close'),events.index('history.close'))
        self.assertTrue(live.runtime_shutdown_debt)

    async def test_reference_join_debt_retains_handle_and_forbids_replacement(self):
        live=NS(start=Mock(),stop=Mock(),observe_slip_reference=Mock(),overlay_state=Mock(),
                drill=NS(stop=Mock(),history=NS(close=Mock())),practice=NS(reset=Mock()))
        overlay=NS(start_monitor=Mock(),close=Mock())
        class Blocked(InertThread):
            def start(self): self.alive=True;self.ident=1
        watchdog=NS(start=AsyncMock(),close=AsyncMock(return_value={'closed':True}))
        with patch.object(runtime,'AsgiWatchdog',return_value=watchdog),patch.object(runtime,'threading',NS(Thread=Blocked,Event=threading.Event)):
            async with runtime.managed_lifespan(live,overlay,lambda:None): pass
            worker=live.reference_worker
            self.assertTrue(worker.cancel.is_set())
            self.assertTrue(live.runtime_shutdown_debt)
            with self.assertRaises(RuntimeError):
                async with runtime.managed_lifespan(live,overlay,lambda:None): pass
            self.assertIs(live.reference_worker,worker)
            live.start.assert_called_once()

    async def test_cancellation_during_blocked_readiness_start_closes_before_later_starts(self):
        entered,release=threading.Event(),threading.Event()
        def start():
            entered.set()
            if not release.wait(1.): raise TimeoutError('inert start not released')
        preparation=NS(start_readiness=Mock(side_effect=start),
                       close=Mock(side_effect=lambda **kw:release.set() or {'closed':True,'shutdown_debt':[]}))
        live=NS(start=Mock(),stop=Mock(),observe_slip_reference=Mock(),overlay_state=Mock(),
                drill=NS(stop=Mock(),history=NS(close=Mock())),practice=NS(reset=Mock()))
        overlay=NS(start_monitor=Mock(),close=Mock())
        watchdog=NS(start=AsyncMock(),close=AsyncMock())
        async def startup():
            async with runtime.managed_lifespan(live,overlay,lambda:None,coaches=[NS(audio_preparation=preparation)]): pass
        with patch.object(runtime,'AsgiWatchdog',return_value=watchdog),patch.object(runtime,'threading',NS(Thread=InertThread,Event=threading.Event)):
            task=asyncio.create_task(startup())
            self.assertTrue(await asyncio.to_thread(entered.wait,1.))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
        preparation.close.assert_called_once_with(timeout=1.0)
        live.start.assert_not_called()
        live.drill.history.close.assert_called_once()

    async def test_backend_wrapper_partial_constructors_starts_and_cleanup_are_all_owned(self):
        import test_analysis_state as fixtures
        from contextlib import ExitStack
        api=fixtures.api
        for failure in (None,'health.init','uploader.init','health.start','uploader.start','health.stop',
                        'uploader.stop','history.shutdown','refresh.shutdown','personal.shutdown','result.shutdown',
                        'collector.cancel'):
            with self.subTest(failure=failure):
                calls=[]
                def action(name):
                    def invoke(*args,**kwargs):
                        calls.append(name)
                        if name==failure: raise RuntimeError(name)
                        return {'closed':True,'shutdown_debt':[]}
                    return invoke
                class Health:
                    def __init__(self,*args,**kwargs):
                        self.stopping=threading.Event();self.thread=None;self.store=NS(flush_control_trials=object())
                        action('health.init')()
                    def start(self): action('health.start')()
                    def stop(self): action('health.stop')()
                class Uploader(Health):
                    def __init__(self,*args,**kwargs):
                        self.stopping=threading.Event();self.thread=None;self.store=NS()
                        action('uploader.init')()
                    def start(self): action('uploader.start')()
                    def stop(self): action('uploader.stop')()
                live=NS(start=action('live.start'),stop=action('live.stop'),run_id='inert',
                    observe_slip_reference=Mock(),overlay_state=Mock(),drill=NS(stop=action('drill.stop'),history=NS(close=action('store.close'))),
                    practice=NS(reset=action('practice.reset')))
                overlay=NS(start_monitor=action('overlay.start'),close=action('overlay.close'))
                preparation=NS(start_readiness=action('scanner.start'),close=action('scanner.close'))
                watchdog=NS(start=AsyncMock(),close=AsyncMock())
                with ExitStack() as stack:
                    for name,value in {'live_telemetry':live,'overlay_controller':overlay,
                        'tire_overlay_controller':NS(start=action('tire.start'),close=action('tire.close')),
                        'voice_coach':NS(audio_preparation=preparation),'session_log_extras':lambda **kw:(),
                        '_DATABASE_GIVEN':True,'warm_background':lambda cancel=None:None,
                        'garage61_collector':NS(cancel=action('collector.cancel')),
                        '_driver_history_library':NS(shutdown=action('history.shutdown')),
                        '_driver_history_refresh':NS(shutdown=action('refresh.shutdown')),
                        '_personal_best_library':NS(shutdown=action('personal.shutdown')),
                        '_driver_result_capture':NS(shutdown=action('result.shutdown'))}.items():
                        stack.enter_context(patch.object(api,name,value))
                    stack.enter_context(patch('session_health.SessionHealthRecorder',Health))
                    stack.enter_context(patch('session_log_auto.AutoUploader',Uploader))
                    stack.enter_context(patch('lmu_car_models.prepare',return_value=0))
                    stack.enter_context(patch('lmu_telemetry.list_lmu_telemetry_files',return_value=[]))
                    stack.enter_context(patch.object(runtime,'AsgiWatchdog',return_value=watchdog))
                    stack.enter_context(patch.object(runtime,'threading',NS(Thread=InertThread,Event=threading.Event)))
                    app=NS(state=NS())
                    try:
                        async with api.app_lifespan(app): pass
                    except BaseException:
                        self.assertIsNotNone(failure)
                    else:
                        self.assertIsNone(failure)
                for expected in ('live.stop','store.close','practice.reset','overlay.close','tire.close',
                                 'scanner.close','history.shutdown','refresh.shutdown','personal.shutdown','result.shutdown','health.stop'):
                    self.assertIn(expected,calls)
                self.assertIsNone(overlay.slip_reference_observer)
                self.assertEqual(calls.count('collector.cancel'), 1)
                self.assertLess(calls.index('scanner.close'),calls.index('store.close'))


class LeafCleanupTests(unittest.TestCase):
    def test_overlay_terminate_and_pipe_failure_still_attempt_kill_other_pipe_and_reader(self):
        import subprocess
        obj=OverlayController.__new__(OverlayController)
        obj.operation_lock=threading.RLock();obj.condition=threading.Condition()
        obj.slip=NS(reset=Mock());obj.status=Mock(return_value={})
        exited=[False]
        def wait(**kwargs):
            if not exited[0]:raise subprocess.TimeoutExpired('inert',1)
        process=NS(poll=lambda:0 if exited[0] else None,wait=Mock(side_effect=wait),
            terminate=Mock(side_effect=RuntimeError('terminate')),kill=Mock(side_effect=lambda:exited.__setitem__(0,True)),
            stdin=NS(close=Mock(),closed=False),stdout=NS(close=Mock(side_effect=RuntimeError('stdout')),closed=False))
        obj.process=process
        obj.reader_thread=NS(ident=1,join=Mock(),is_alive=lambda:True)
        with self.assertRaises(BaseExceptionGroup):obj.stop()
        process.kill.assert_called_once();process.stdin.close.assert_called()
        process.stdout.close.assert_called_once();obj.reader_thread.join.assert_called_once()
        self.assertIs(obj.process,process)
        self.assertIn('reader',obj.shutdown_debt)

    def test_overlay_close_still_stops_child_after_join_or_reference_error(self):
        for failure in ('join','reference'):
            obj=OverlayController.__new__(OverlayController)
            obj.monitor_stop=threading.Event()
            obj.monitor=NS(join=Mock(side_effect=RuntimeError('join') if failure=='join' else None),is_alive=lambda:False,ident=1)
            obj.reference=NS(close=Mock(side_effect=RuntimeError('reference') if failure=='reference' else None))
            obj.stop=Mock()
            with self.assertRaises(BaseException): obj.close()
            obj.reference.close.assert_called_once()
            obj.stop.assert_called_once()

    def test_speech_kill_failure_does_not_skip_wait_pipes_or_setup(self):
        obj=LocalSpeechRuntime.__new__(LocalSpeechRuntime)
        obj.lock=threading.RLock(); obj.closed=False; obj.owner='owner';obj.busy=True
        obj.process=NS(poll=lambda:None,kill=Mock(side_effect=RuntimeError('kill')),
                       wait=Mock(side_effect=TimeoutError('wait')),stdin=NS(close=Mock()),stdout=NS(close=Mock()))
        process=obj.process
        obj.setup_process=NS(poll=lambda:None,kill=Mock(),wait=Mock(),stdin=None,stdout=None)
        with self.assertRaises(BaseException): obj.close()
        process.wait.assert_called_once()
        process.stdin.close.assert_called_once();process.stdout.close.assert_called_once()
        obj.setup_process.kill.assert_called_once()
        self.assertIs(obj.process,process)
        self.assertTrue(obj.shutdown_debt)


class ReferenceAcquisitionTests(unittest.IsolatedAsyncioTestCase):
    """Events hold acquisition, while only executor threads coordinate the test."""
    def controlled(self, *, stage='start', failure=None, partial=False, hold_join=False):
        entered, release = threading.Event(), threading.Event()
        handles, calls = [], []
        work = Mock()
        class Handle:
            def __init__(self, target):
                self.target=target;self.ident=None;self.alive=False;self.hold_join=hold_join
            def start(self):
                calls.append('start')
                if partial:
                    self.ident=1;self.alive=True
                if stage=='start':
                    entered.set()
                    if not release.wait(2.):raise TimeoutError('inert start acquisition was not released')
                if failure=='start-before':raise error
                self.ident=1;self.alive=True
                if failure=='start-after':raise error
            def join(self, timeout=None):
                calls.append('join')
                if not self.hold_join:self.alive=False
            def is_alive(self):return self.alive
        error=RuntimeError('inert '+str(failure))
        def factory(*args,**kwargs):
            calls.append('construct')
            if failure=='constructor':raise error
            handle=Handle(kwargs['target']);handles.append(handle)
            if stage=='constructor':
                entered.set()
                if not release.wait(2.):raise TimeoutError('inert constructor was not released')
            if failure=='constructor-after':raise error
            return handle
        worker=runtime.ReferenceWorker(work)
        self.enterContext(patch.object(runtime,'threading',NS(Thread=factory,Event=threading.Event)))
        return NS(worker=worker,work=work,handles=handles,calls=calls,entered=entered,release=release,error=error)

    async def blocked_observation(self, stage, *, partial=False, failure=None):
        state=self.controlled(stage=stage,partial=partial,failure=failure)
        coordinator=asyncio.create_task(asyncio.to_thread(state.worker.start))
        caught=None
        try:
            self.assertTrue(await asyncio.to_thread(state.entered.wait,1.))
            original=state.worker.thread
            during=await asyncio.wait_for(asyncio.to_thread(state.worker.close),.75)
            self.assertTrue(state.worker.cancel.is_set())
            with self.assertRaises(RuntimeError):state.worker.start()
        finally:
            state.release.set()
            try:await asyncio.wait_for(coordinator,2.)
            except RuntimeError as error:caught=error
        handle=state.handles[0]
        after_alive=handle.is_alive()
        # Explicitly reach the late acquired target: cancellation must gate work.
        handle.target()
        later=state.worker.close()
        repeated=state.worker.close()
        self.observers={'stage':stage,'partial_ident_visible':partial,'during_acquisition':during,
            'stored_handle_before_release':original is not None,'same_handle_after_release':state.worker.thread is handle,
            'alive_after_release_before_cleanup':after_alive,'later_cleanup':later,'repeated_cleanup':repeated,
            'calls':list(state.calls),'work_calls_after_cancel':state.work.call_count,'start_exception':str(caught) if caught else None}
        self.assertTrue(later['closed']);self.assertEqual(later['shutdown_debt'],[])
        self.assertTrue(repeated['closed']);self.assertIs(state.worker.thread,handle)
        state.work.assert_not_called()
        self.assertFalse(during['closed'])
        self.assertIn('reference_worker_acquisition',during['shutdown_debt'])
        if stage=='constructor':self.assertNotIn('start',state.calls)
        if failure:self.assertIs(caught,state.error)

    async def test_blocked_constructor_keeps_debt_and_skips_start_after_close(self):
        await self.blocked_observation('constructor')

    async def test_blocked_start_keeps_debt_and_the_same_handle_until_stopped(self):
        await self.blocked_observation('start')

    async def test_partial_start_visible_ident_still_owns_acquisition_debt(self):
        await self.blocked_observation('start',partial=True)

    async def test_late_start_exception_does_not_drop_a_possibly_started_handle(self):
        await self.blocked_observation('start',failure='start-after')

    async def test_constructor_error_after_close_resolves_only_after_the_attempt_finishes(self):
        state=self.controlled(stage='constructor',failure='constructor-after')
        coordinator=asyncio.create_task(asyncio.to_thread(state.worker.start))
        try:
            self.assertTrue(await asyncio.to_thread(state.entered.wait,1.))
            during=await asyncio.wait_for(asyncio.to_thread(state.worker.close),.75)
            self.assertFalse(during['closed']);self.assertTrue(during['shutdown_debt'])
        finally:
            state.release.set()
            with self.assertRaises(RuntimeError) as caught:await asyncio.wait_for(coordinator,2.)
        self.assertIs(caught.exception,state.error)
        self.assertIsNone(state.worker.thread);self.assertNotIn('start',state.calls)
        self.assertTrue(state.worker.close()['closed']);state.work.assert_not_called()
        self.observers={'during':during,'eventual_cleanup':state.worker.close(),'start_calls':0,'same_exception':True}

    async def test_duplicate_start_during_constructor_never_acquires_a_replacement(self):
        state=self.controlled(stage='constructor')
        coordinator=asyncio.create_task(asyncio.to_thread(state.worker.start))
        try:
            self.assertTrue(await asyncio.to_thread(state.entered.wait,1.))
            await asyncio.wait_for(asyncio.to_thread(state.worker.start),.75)
            self.assertEqual(state.calls.count('construct'),1)
            during=state.worker.close()
        finally:
            state.release.set();await asyncio.wait_for(coordinator,2.)
        self.assertFalse(during['closed'])
        self.assertIs(state.worker.thread,state.handles[0]);self.assertEqual(len(state.handles),1)
        self.assertTrue(state.worker.close()['closed'])
        self.observers={'constructors':len(state.handles),'during':during,'final':state.worker.close()}

    async def test_constructor_and_prestart_failure_resolve_without_inventing_a_live_resource(self):
        rows=[]
        for failure in ('constructor','start-before'):
            state=self.controlled(stage='none',failure=failure)
            with self.assertRaises(RuntimeError) as caught:state.worker.start()
            self.assertIs(caught.exception,state.error)
            retained=state.worker.thread
            self.assertTrue(state.worker.close()['closed'])
            self.assertIs(state.worker.thread,retained)
            self.assertEqual(state.worker.close()['shutdown_debt'],[])
            with self.assertRaises(RuntimeError):state.worker.start()
            state.work.assert_not_called()
            rows.append({'failure':failure,'handle_retained':retained is not None,'cleanup':state.worker.close()})
        self.observers=rows

    async def test_resolved_poststart_failure_and_repeated_cleanup_keep_live_handle_debt(self):
        state=self.controlled(stage='none',failure='start-after',hold_join=True)
        with self.assertRaises(RuntimeError) as caught:state.worker.start()
        self.assertIs(caught.exception,state.error)
        original=state.worker.thread
        first=state.worker.close();self.assertFalse(first['closed'])
        self.assertEqual(first['shutdown_debt'],['reference_worker'])
        self.assertIs(state.worker.thread,original)
        original.hold_join=False
        last=state.worker.close();self.assertTrue(last['closed'])
        self.assertIs(state.worker.thread,original)
        self.observers={'first':first,'last':last,'same_handle':True}

    async def test_current_positive_executes_once_and_duplicate_start_does_not_replace(self):
        state=self.controlled(stage='none')
        state.worker.start();original=state.worker.thread
        original.target()
        state.work.assert_called_once_with(state.worker.cancel)
        self.assertFalse(state.worker.cancel.is_set())
        state.worker.start()
        self.assertEqual(state.calls.count('construct'),1);self.assertEqual(state.calls.count('start'),1)
        result=state.worker.close()
        self.assertTrue(result['closed']);self.assertIs(state.worker.thread,original)
        self.assertTrue(state.worker.cancel.is_set())
        with self.assertRaises(RuntimeError):state.worker.start()
        self.observers={'work_calls':state.work.call_count,'constructors':1,'start_calls':1,'closed':result}

    async def test_close_before_start_is_idempotent_and_never_constructs_thread(self):
        state=self.controlled(stage='none')
        self.assertEqual(state.worker.close(),{'closed':True,'shutdown_debt':[]})
        self.assertEqual(state.worker.close(),{'closed':True,'shutdown_debt':[]})
        with self.assertRaises(RuntimeError):state.worker.start()
        self.assertEqual(state.calls,[]);self.assertIsNone(state.worker.thread)
        state.work.assert_not_called()

    async def test_owned_cleanup_propagates_acquisition_debt_preserves_primary_and_other_releases(self):
        state=self.controlled(stage='start')
        coordinator=asyncio.create_task(asyncio.to_thread(state.worker.start))
        owner=NS();releases=[];primary=ValueError('original body error')
        try:
            self.assertTrue(await asyncio.to_thread(state.entered.wait,1.))
            with self.assertRaises(ValueError) as caught:
                async with runtime.OwnedCleanup(owner) as cleanup:
                    cleanup.add('independent',lambda:releases.append('released'))
                    cleanup.add('references',state.worker.close)
                    raise primary
            self.assertIs(caught.exception,primary)
            self.assertEqual(releases,['released'])
            self.assertTrue(owner.runtime_shutdown_debt)
            self.assertIn('reference_worker_acquisition',owner.runtime_shutdown_debt[0]['status']['shutdown_debt'])
            self.assertTrue(any('Retained shutdown debt' in note for note in primary.__notes__))
        finally:
            state.release.set();await asyncio.wait_for(coordinator,2.)
        self.assertTrue(state.worker.close()['closed'])
        self.observers={'debt':owner.runtime_shutdown_debt,'other_releases':releases,'same_primary':True,'eventual_cleanup':state.worker.close()}

    async def test_reference_join_error_preserves_primary_or_group_and_other_cleanup(self):
        rows=[]
        for body_error in (ValueError('primary body'),None):
            state=self.controlled(stage='none');state.worker.start();handle=state.worker.thread
            join=handle.join;secondary=RuntimeError('inert join')
            handle.join=Mock(side_effect=secondary);owner=NS();releases=[]
            try:
                async with runtime.OwnedCleanup(owner) as cleanup:
                    cleanup.add('independent',lambda:releases.append('released'))
                    cleanup.add('references',state.worker.close)
                    if body_error is not None:raise body_error
            except BaseException as caught:
                if body_error is not None:
                    self.assertIs(caught,body_error)
                    self.assertTrue(any('inert join' in note for note in caught.__notes__))
                else:
                    self.assertIsInstance(caught,BaseExceptionGroup)
                    self.assertIn(secondary,caught.exceptions)
            else:self.fail('Cleanup error was suppressed')
            self.assertEqual(releases,['released']);self.assertIs(state.worker.thread,handle)
            self.assertEqual(state.worker.shutdown_debt,['reference_worker'])
            self.assertTrue(owner.runtime_shutdown_debt)
            handle.join=join;self.assertTrue(state.worker.close()['closed'])
            rows.append({'had_primary':body_error is not None,'debt':owner.runtime_shutdown_debt,
                         'independent_release':True,'eventual_cleanup':state.worker.close()})
        self.observers=rows

    async def test_managed_wrapper_keeps_pending_reference_owner_without_replacement(self):
        state=self.controlled(stage='constructor')
        coordinator=asyncio.create_task(asyncio.to_thread(state.worker.start))
        live=NS(reference_worker=state.worker,start=Mock(),stop=Mock(),observe_slip_reference=Mock(),overlay_state=Mock(),
                drill=NS(stop=Mock(),history=NS(close=Mock())),practice=NS(reset=Mock()))
        overlay=NS(start_monitor=Mock(),close=Mock())
        try:
            self.assertTrue(await asyncio.to_thread(state.entered.wait,1.))
            with self.assertRaises(RuntimeError):
                async with runtime.managed_lifespan(live,overlay,lambda:None):pass
            self.assertIs(live.reference_worker,state.worker)
            self.assertTrue(live.runtime_shutdown_debt)
            live.start.assert_not_called();overlay.start_monitor.assert_not_called()
            live.drill.history.close.assert_called_once()
        finally:
            state.release.set();await asyncio.wait_for(coordinator,2.)
        self.assertEqual(state.calls.count('construct'),1)
        self.assertTrue(state.worker.close()['closed'])
        self.observers={'wrapper_debt':live.runtime_shutdown_debt,'handle_replaced':False,'constructors':1,'final':state.worker.close()}


class TinyReadinessLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_pinned_B_tiny_scanner_starts_once_and_closes_before_history(self):
        import tempfile
        import time
        from pathlib import Path
        from radio_audio import RadioAudioCache
        from voice_coach import AudioPreparation
        from audio_preparation_readiness import Dependency
        with tempfile.TemporaryDirectory() as directory:
            speech=Mock();speech.synthesize.side_effect=AssertionError('No paid synthesis')
            cache=RadioAudioCache(speech,directory);cache.directory=Path(directory)
            text='획득 정리용 작은 검사 문장입니다.'
            cache.path('race',text).write_bytes(b'ID3'+b'x'*200)
            self.enterContext(patch('voice_coach.radio_phrases.catalog',return_value=[('race',text)]))
            self.enterContext(patch('voice_coach.fixed_catalog',return_value=[]))
            self.enterContext(patch('audio_preparation_readiness._strategy_sentences',return_value=[]))
            self.enterContext(patch('pit_command_audio.catalog',return_value=[]))
            self.enterContext(patch('audio_preparation_readiness.descriptor',side_effect=lambda *args:iter([(Dependency(cache.path('race',text),'size',100),)])))
            preparation=AudioPreparation(cache);self.assertEqual(preparation.items(),[('race',text)])
            real_close=preparation.close;self.addCleanup(real_close)
            events=[];close_result=[]
            def close(**kwargs):
                events.append('preparation.close');result=real_close(**kwargs);close_result.append(result);return result
            start=self.enterContext(patch.object(preparation,'start_readiness',wraps=preparation.start_readiness))
            close_mock=self.enterContext(patch.object(preparation,'close',side_effect=close))
            self.enterContext(patch.object(preparation,'start',side_effect=AssertionError('No paid preparation')))
            live=NS(start=Mock(),stop=Mock(),observe_slip_reference=Mock(),overlay_state=Mock(),
                    drill=NS(stop=Mock(),history=NS(close=lambda:events.append('history.close'))),practice=NS(reset=Mock()))
            overlay=NS(start_monitor=Mock(),close=Mock())
            watchdog=NS(start=AsyncMock(),close=AsyncMock(return_value={'closed':True,'shutdown_debt':[]}))
            with patch.object(runtime,'threading',NS(Thread=InertThread,Event=threading.Event)),patch.object(runtime,'AsgiWatchdog',return_value=watchdog):
                coach=NS(audio_preparation=preparation)
                async with runtime.managed_lifespan(live,overlay,lambda:None,coaches=[coach,coach]):
                    deadline=time.monotonic()+2.
                    while time.monotonic()<deadline and preparation.status()['state']!='COMPLETE':await asyncio.sleep(.01)
                    current=preparation.status()
                    self.assertEqual(current['state'],'COMPLETE');self.assertEqual(current['total'],1)
                    self.assertEqual(current['ready'],1);self.assertLessEqual(current['evidence_age_s'],15.)
            start.assert_called_once();close_mock.assert_called_once_with(timeout=1.0)
            self.assertLess(events.index('preparation.close'),events.index('history.close'))
            self.assertTrue(close_result[0]['closed']);self.assertFalse(preparation.readiness.thread.is_alive())
            self.assertEqual(live.runtime_shutdown_debt,[]);speech.synthesize.assert_not_called()
            self.observers={'recent_positive':current,'start_calls':start.call_count,'close':close_result[0],
                            'cleanup_order':list(events),'paid_synthesis_calls':speech.synthesize.call_count}
