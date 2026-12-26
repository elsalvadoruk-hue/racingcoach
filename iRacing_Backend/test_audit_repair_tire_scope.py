"""Inert controller/child/store regressions for tire ownership and cleanup."""
from test_audit_repair_live_ownership import _stores  # Keep the temporary parent alive.
from collections import deque
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from tire_overlay_control import TireOverlayController, TireOverlays, routes
from tire_reader.snapshot import WHEELS, from_iracing
from tire_reader.installed import InstalledPressure
from tire_reader.history import TireHistoryStore
from tire_reader.managed_overlay import AdvisoryLease
from tire_reader.weather_panel import WeatherPanelReader, forecast_owner
from tire_reader.screen_reader import ScreenTireReader
from tire_reader import pressure_advice as pressure
from test_tire_advisor import snapshot


class TireScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=_stores.name);self.addCleanup(self.temp.cleanup)
        self.now=100.
        self.clock=patch('tire_overlay_control.time.monotonic',side_effect=lambda:self.now)
        self.clock.start();self.addCleanup(self.clock.stop)
        self.c=TireOverlayController(Path(self.temp.name)/'tires.json',pit_window=lambda:{'fuel_laps':2.})
        self.c.loaded=True;self.c.voice_enabled=True;self.c.advisor.clock=lambda:self.now
        self.c._floors=lambda:None
        self.targets={'pressure_low_bar':2.05,'pressure_high_bar':2.15}
        self.c._targets=lambda:NS(get=lambda car:dict(self.targets))
        self.c._expected_track=lambda *args:(30.,{'basis':'current'})
        self.installed=dict.fromkeys(WHEELS,159.)
        self.points={w:[(30.,159.,190.,3)] for w in WHEELS}
        self.current_set={'eligible_laps':[{'lap':i,**{w+'_kpa':190. for w in WHEELS}} for i in (3,4,5)],
                          'conditions':{'track_temp_c':30.,'session_types':['Race'],
                                        'installed_cold_kpa':self.installed,
                                        'installed_cold_source':dict.fromkeys(WHEELS,'garage_start')}}
        self.addCleanup(self.close)

    def close(self):
        self.c.process=None
        self.c.close()

    def snap(self, kind='garage', **kw):
        return replace(snapshot(100.,state=None),car='bmwm4gt3',in_garage=kind=='garage',
            track_temp_c=30.,installed_cold_kpa=self.installed,
            installed_cold_source=dict.fromkeys(WHEELS,'garage_start'),cold_pressure_kpa=self.installed,
            fixed_setup=False,session_type='Race',**kw)

    def observe(self, s):
        self.c.snapshot=s;self.c.current=dict(car_path=s.car)
        self.c.advisor.observe(s.to_dict(),enabled=True)

    def evidence(self):
        from contextlib import ExitStack
        stack=ExitStack()
        for name,value in [('learned_window',None),('evidence',self.points),('lowest_used',self.installed),('current_set',self.current_set)]:
            stack.enter_context(patch.object(pressure,name,return_value=value))
        stack.enter_context(patch('tire_reader.stint_wear.projection',return_value={}))
        return stack

    def assert_arithmetic(self, result):
        self.assertEqual(result['action'],'change')
        fl=result['wheels']['FL']
        self.assertEqual((fl['current_kpa'],fl['change_kpa'],fl['action']),(159.,17.9,'raise'))

    def test_real_controller_both_kinds_current_successive_snapshots_publish_and_offer(self):
        for game in ('iracing','lmu'):
            self.c.game=game;self.c.lmu_open_setup=game=='lmu'
            for kind in ('garage','next_pit'):
                self.c.advisor.advice_sent.clear()
                s=self.snap(kind,game=game);self.now=100.;self.observe(s)
                with self.evidence():self.c._compute_advice(s,kind)
                self.assert_arithmetic(self.c.advice)
                self.assertEqual(self.c.advisor.advice_event['key'],'advice_'+kind)
                self.now=101.;self.observe(replace(s,t=101.,observed_at=101.))
                self.assert_arithmetic(self.c.status()['advice'])
                self.assertIsNotNone(self.c.advisor.current(101.))
                self.c._invalidate_advice()

    def test_advancing_snapshot_during_computation_does_not_cancel_same_dependencies(self):
        for kind in ('garage','next_pit'):
            self.now=100.;s=self.snap(kind);self.observe(s)
            expected=dict(kind=kind,status='ready',action='change',wheels={w:dict(cold_kpa=176.9,current_kpa=159.,change_kpa=17.9,action='raise') for w in WHEELS})
            def advance(*a,**k):
                self.now=101.;self.observe(replace(s,t=101.,observed_at=101.));return expected
            with patch.object(pressure,'recommendation',side_effect=advance),patch('tire_reader.stint_wear.projection',return_value={}):
                self.c._compute_advice(s,kind)
            self.assert_arithmetic(self.c.advice)
            self.c._invalidate_advice()

    def test_temperature_drift_does_not_starve_pressure_jobs(self):
        from tire_overlay_control import ADVICE_INTERVAL_S
        for entries in ([], [{'minute_of_day': 480, 'air_c': 18.}, {'minute_of_day': 600, 'air_c': 20.}]):
            s = self.snap('next_pit', weather_owner='owner', session_time_of_day_s=28500.)
            self.c._invalidate_advice(reset_source=True)
            started = []

            def fake_thread(*, args, **kw):
                def finish():
                    _, _, ticket = args
                    started.append(self.now)
                    self.c._advice_workers.pop(ticket[1])
                    self.c._job_ticket, self.c.advice_busy = None, False
                return NS(start=finish)

            with patch('tire_overlay_control.threading.Thread', side_effect=fake_thread):
                for i in range(2 * ADVICE_INTERVAL_S + 1):
                    self.now = t = 100. + i
                    forecast = dict(owner='owner', entries=entries, source_time=t)
                    self.observe(replace(s, t=t, observed_at=t, weather_forecast=forecast,
                                         air_temp_c=18.52439 + i / (10000 if entries else 5)))
                    self.c._schedule_advice()
                self.assertEqual(started, [100., 100.+ADVICE_INTERVAL_S, 100.+2*ADVICE_INTERVAL_S])

    def test_forecast_use_expiry_and_new_conditions_revoke_late_results(self):
        s = self.snap(weather_owner='here', session_time_of_day_s=28800., air_temp_c=18.,
                      weather_forecast=dict(owner='here', source_time=100., entries=[
                          dict(minute_of_day=480, air_c=19.), dict(minute_of_day=540, air_c=20.)]))
        for changed in (dict(air_temp_c=19.), dict(track_temp_c=31.), dict(weather_owner='there'),
                        dict(weather_forecast=dict(s.weather_forecast, source_time=97.5)),
                        dict(session_time_of_day_s=None)):
            self.observe(s)
            ticket = self.c._begin_advice(s, 'garage')
            self.assertIsNotNone(ticket)
            self.observe(replace(s, **changed))
            self.assertNotEqual(self.c._sync_advice(), ticket[2], changed)
            self.assertIsNone(self.c._job_ticket)
            self.assertIsNone(self.c.advice)

    def test_unchanged_setup_still_expires_when_time_held(self):
        s = self.snap(air_temp_c=18.)
        self.observe(s)
        ticket = self.c._begin_advice(s, 'garage')
        self.assertIsNotNone(ticket)
        self.now += 2.5
        self.observe(replace(s, observed_at=self.now, air_temp_c=18.002))
        self.assertIsNone(self.c._sync_advice())
        self.assertIsNone(self.c._job_ticket)

    def test_each_owner_and_dependency_change_rejects_late_job(self):
        changes=[{'car':'mclaren720sgt3'},{'track':'another-layout'},{'session_key':'new'},
                 {'epoch':2},{'native_session_ref':'new-native'},
                 {'cold_pressure_kpa':dict.fromkeys(WHEELS,160.)},
                 {'installed_cold_kpa':dict.fromkeys(WHEELS,160.)},
                 {'pit_snapshot':{'stop':2}}, {'fixed_setup':True},
                 {'weather_forecast':{'owner':'new','entries':[]}}, {'t':99.}]
        for change in changes:
            self.c._invalidate_advice();s=self.snap();self.now=100.;self.observe(s)
            def switch(*a,**k):
                self.observe(replace(s,**change))
                return dict(kind='garage',status='ready',action='change',wheels={})
            with patch.object(pressure,'recommendation',side_effect=switch):self.c._compute_advice(s,'garage')
            self.assertIsNone(self.c.advice,change);self.assertIsNone(self.c.advisor.advice_event,change)
        s=self.snap();self.observe(s)
        def targets(*a,**k):
            self.targets['pressure_high_bar']=2.25
            return dict(kind='garage',status='ready',action='change',wheels={})
        with patch.object(pressure,'recommendation',side_effect=targets):self.c._compute_advice(s,'garage')
        self.assertIsNone(self.c.advice)

    def test_old_finisher_cannot_clear_new_busy_ticket_and_stop_restart_revokes(self):
        s=self.snap();self.observe(s);old=self.c._begin_advice(s,'garage')
        new=replace(s,session_key='new');self.observe(new)
        current=self.c._begin_advice(new,'garage')
        with patch.object(pressure,'recommendation',return_value=dict(kind='garage',status='ready',action='change',wheels={})):
            self.c._compute_advice(s,'garage',old)
        self.assertTrue(self.c.advice_busy);self.assertEqual(self.c._job_ticket,current)
        self.c._stop();self.assertIsNone(self.c.advice);self.assertIsNone(self.c._job_ticket)
        self.observe(new);later=self.c._begin_advice(new,'garage')
        self.assertNotEqual(current[0],later[0])

    def test_retained_event_render_and_ack_recheck_dependencies_before_and_after_audio(self):
        s=self.snap();self.observe(s)
        with self.evidence():self.c._compute_advice(s,'garage')
        event=self.c.advisor.current(100.);self.assertIsNotNone(event)
        def changed(text):
            self.observe(replace(s,session_key='changed'));return 'prepared-inert-bytes'
        self.c.audio=Mock(side_effect=changed)
        self.assertIsNone(self.c.render_voice(event['id'])['event'])
        self.assertFalse(self.c.acknowledge_voice(event['id'])['accepted'])
        self.assertFalse(self.c.advisor.advice_sent)
        self.assertIsNone(self.c.status()['advice'])

    def test_current_render_ack_and_status_through_inert_routes(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        s=self.snap();self.observe(s);self.c.audio=lambda _: 'cHJlcGFyZWQ='
        with self.evidence():self.c._compute_advice(s,'garage')
        event=self.c.advisor.current(100.);app=FastAPI();app.include_router(routes(self.c))
        with TestClient(app) as client:
            self.assert_arithmetic(client.get('/api/tire-overlay').json()['advice'])
            rendered=client.get('/api/tire-overlay/voice/'+event['id']+'/render').json()
            self.assertEqual(rendered['event']['id'],event['id'])
            self.assertTrue(client.post('/api/tire-overlay/voice/'+event['id']+'/ack').json()['accepted'])

    def test_child_values_need_exact_scope_current_source_and_local_lease(self):
        s=self.snap().to_dict();owner=[s[k] for k in ('game','car','track','session_key','epoch','native_session_ref')]
        payload=dict(version=1,owner=owner,source_t=100.,lifecycle=1,dependency='fixture',lease_s=2.5,values=dict.fromkeys(WHEELS,'1.77'))
        for change in ({'car':'other'},{'session_key':'other'},{'epoch':2},{'active':False,'in_garage':False},{'t':99.}):
            lease=AdvisoryLease();lease.accept(payload,100.)
            self.assertEqual(lease.current(s,100.)['FL'],'1.77')
            self.assertIsNone(lease.current(dict(s,**change),100.1))
        lease=AdvisoryLease();lease.accept(payload,100.)
        self.assertIsNotNone(lease.current(s,101.))
        self.assertIsNone(lease.current(dict(s,observed_at=102.5,t=102.),102.5))

    def test_frozen_source_cannot_renew_by_new_objects_or_dependency_changes(self):
        s=self.snap();self.observe(s)
        with self.evidence():self.c._compute_advice(s,'garage')
        self.now=102.;self.observe(replace(s,observed_at=102.))
        self.assertIsNotNone(self.c.status()['advice'])
        self.targets['pressure_high_bar']=2.25
        self.now=103.;self.observe(replace(s,observed_at=103.))
        with self.evidence():self.c._compute_advice(self.c.snapshot,'garage')
        self.assertIsNone(self.c.advice)
        self.now=104.;self.observe(replace(s,observed_at=104.))
        with self.evidence():self.c._compute_advice(self.c.snapshot,'garage')
        self.assertIsNone(self.c.advice)
        self.targets['pressure_high_bar']=2.15
        self.observe(replace(s,t=101.,observed_at=104.))
        with self.evidence():self.c._compute_advice(self.c.snapshot,'garage')
        self.assert_arithmetic(self.c.advice)


class TireStoreOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=_stores.name);self.addCleanup(self.temp.cleanup)

    def test_installed_sessionnum_rewind_missing_clock_and_fresh_fit_recovery(self):
        from test_tire_installed import row
        for change in ({'SessionNum':1},{'SessionTime':99.},{'SessionTime':None}):
            tracker=InstalledPressure();tracker.update(row(SessionNum=0,IsInGarage=True,IsOnTrack=False))
            before=tracker.update(row(SessionNum=0,SessionTime=101.))
            self.assertEqual(before['installed_cold_kpa']['FL'],165.)
            after=tracker.update(row(SessionNum=0,**change) if 'SessionNum' not in change else row(**change))
            self.assertEqual(set(after['installed_cold_kpa'].values()),{None})
            recover=dict(change);recover.update(SessionTime=102.,IsInGarage=True,IsOnTrack=False)
            tracker.update(row(**recover));recover.update(SessionTime=103.,IsInGarage=False,IsOnTrack=True)
            self.assertEqual(tracker.update(row(**recover))['installed_cold_kpa']['FL'],165.)

    def test_forecast_invalidation_precedes_not_due_no_image_and_reader_failure(self):
        context=dict(generation=1,track_id=1,track_config='',session_id=2,subsession_id=3,SessionNum=0,
                     SessionTime=100.,SessionTimeOfDay=36000.,AirTemp=10.,TrackTempCrew=15.)
        for mode in ('not_due','no_image','ocr_error','reader_error'):
            w=WeatherPanelReader(None,lambda:100.)
            old=dict(context,track_id=9);w.sync_owner(forecast_owner(old),90.,require_clock=True)
            w.forecast.update(forecast_owner(old),[dict(minute_of_day=m,air_c=40.) for m in (600,630,660)],36000.,40.)
            w.next_at=1000.
            r=ScreenTireReader.__new__(ScreenTireReader);r.weather=w;r.sdk=object();r.context=dict(context)
            r.weather.due=lambda:mode in ('no_image','ocr_error')
            if mode in ('no_image','ocr_error'):
                import numpy as np
                r.rect=r.weather_rect=None;r.weather_turn=0
                monitor={'left':0,'top':0,'width':4,'height':4}
                r.screens=NS(monitors=[{}] if mode=='no_image' else [{},monitor],
                             grab=Mock(return_value=np.zeros((4,4,4),dtype=np.uint8)))
                r.visibility=NS(window_visible=lambda rect:True)
            if mode=='ocr_error':w._words=Mock(side_effect=RuntimeError('inert OCR error'))
            if mode=='reader_error':r.weather.maybe_read=Mock(side_effect=RuntimeError('inert OCR failure'))
            r._read_weather()
            s=from_iracing(dict(car_path='bmwm4gt3',status='sdk_waiting',overlay_ready=False),r.context,100.)
            self.assertIsNone(s.weather_forecast)
            c=TireOverlayController(Path(self.temp.name)/'tires.json')
            with patch('tire_reader.weather_panel.learned_offset',return_value=None):
                self.assertEqual(c._expected_track(s,'garage',None)[0],15.)
            c.close()
        w=WeatherPanelReader(None,lambda:100.);owner=forecast_owner(context)
        w.sync_owner(owner,100.,require_clock=True)
        w.forecast.update(owner,[dict(minute_of_day=m,air_c=20.) for m in (0,30,60)],86399.,20.)
        w.sync_owner(owner,101.,require_clock=True)
        self.assertTrue(w.forecast.entries)  # normal time-of-day midnight is not SessionTime rewind
        w.sync_owner(owner,99.,require_clock=True);self.assertFalse(w.forecast.entries)
        for change in ({'SessionNum':1},{'generation':2}):
            w.sync_owner(owner,100.,require_clock=True)
            w.forecast.update(owner,[dict(minute_of_day=600,air_c=40.)],36000.,40.)
            w.sync_owner(forecast_owner(dict(context,**change)),101.,require_clock=True)
            self.assertFalse(w.forecast.entries)

    def test_history_row_scope_and_same_stint_attachment_exactly_once(self):
        store=TireHistoryStore(Path(self.temp.name)/'history.sqlite3');self.addCleanup(store.close)
        s=replace(snapshot(1.,state=None),car='bmwm4gt3',session_key='old',on_pit_road=False)
        store.append(s,run_id='old');store.append(replace(s,t=2.,on_pit_road=True),run_id='old')
        first=store.db.execute('SELECT id,data FROM tire_stints').fetchone()
        stop=dict(stop=1,t=3.,tire_changed={'FL':True})
        store.append(replace(s,t=3.,on_pit_road=True,pit_snapshot=stop),run_id='old')
        attached=store.db.execute('SELECT data FROM tire_stints WHERE id=?',(first[0],)).fetchone()[0]
        self.assertEqual(json.loads(attached)['pit_snapshot'],stop)
        store.append(replace(s,t=4.,on_pit_road=True,pit_snapshot=dict(stop,extra='must not replace')),run_id='old')
        self.assertEqual(attached,store.db.execute('SELECT data FROM tire_stints WHERE id=?',(first[0],)).fetchone()[0])
        for change,run in (({'car':'mclaren720sgt3','session_key':'new'},'new'),({'session_key':'newer'},'old'),({'t':.1},'old')):
            store.append(replace(s,t=5.,pit_snapshot=dict(stop,stop=2),**change) if 't' not in change
                         else replace(s,pit_snapshot=dict(stop,stop=2),**change),run_id=run)
            self.assertEqual(attached,store.db.execute('SELECT data FROM tire_stints WHERE id=?',(first[0],)).fetchone()[0])

    def test_nested_cleanup_attempts_all_leaves_and_preserves_primary(self):
        seen=[];c=TireOverlayController(Path(self.temp.name)/'tire.json')
        def fail():seen.append('stop');raise RuntimeError('stop failed')
        c._stop=fail;c.history=NS(close=lambda:seen.append('history'))
        c.advisor.performance.close=lambda:seen.append('performance')
        with self.assertRaises(BaseExceptionGroup):c.close()
        self.assertEqual(seen,['stop','history','performance'])
        self.assertTrue(c.cleanup_errors)
        hub=TireOverlays.__new__(TireOverlays)
        hub.controllers={'iracing':NS(close=fail),'lmu':NS(close=lambda:seen.append('lmu'))}
        primary=ValueError('body failure')
        try:
            try:raise primary
            finally:hub.close()
        except ValueError as caught:
            self.assertIs(caught,primary);self.assertTrue(caught.__notes__)
        self.assertIn('lmu',seen)

    def test_child_pipe_failure_still_reaps_and_closes_other_pipe(self):
        seen=[];c=TireOverlayController(Path(self.temp.name)/'tire.json')
        def bad_close():seen.append('stdin');raise RuntimeError('pipe close')
        state=[None]
        def wait(timeout):seen.append('wait');state[0]=0
        p=NS(stdin=NS(close=bad_close,write=lambda _:None,flush=lambda:None),
             stdout=NS(close=lambda:seen.append('stdout')),poll=lambda:state[0],wait=wait)
        c.process=p;c.history=NS(close=lambda:seen.append('history'))
        c.advisor.performance.close=lambda:seen.append('performance')
        with self.assertRaises(BaseExceptionGroup):c.close()
        self.assertEqual(seen,['stdin','wait','stdout','history','performance'])
        self.assertIsNone(c.process)

    def test_reader_nested_cleanup_attempts_all_and_retains_failed_sdk_handle(self):
        seen=[];r=ScreenTireReader.__new__(ScreenTireReader)
        def sdk_close():seen.append('sdk');raise RuntimeError('sdk close')
        def screen_close():seen.append('screens');raise RuntimeError('screen close')
        sdk=NS(shutdown=sdk_close)
        r.sdk=sdk;r.reader=object();r.screens=NS(close=screen_close);r.digits=NS(close=lambda:seen.append('digits'))
        with self.assertRaises(BaseExceptionGroup):r.close()
        self.assertEqual(seen,['sdk','screens','digits'])
        self.assertIs(r._pending_sdk_close[0],sdk);self.assertIsNotNone(r.screens)
        self.assertIsNone(r.digits)

    def test_bounded_join_debt_retains_each_owned_handle(self):
        joined=[];worker=NS(ident=1,is_alive=lambda:True,join=lambda timeout:joined.append(timeout))
        c=TireOverlayController(Path(self.temp.name)/'debt.json')
        c.reader_thread=worker;c._advice_workers[7]=worker
        history=NS(close=lambda:{'closed':False,'shutdown_debt':True});c.history=history
        result=c.close()
        self.assertFalse(result['closed']);self.assertEqual(len(result['shutdown_debt']),3)
        self.assertIs(c.history,history);self.assertIs(c.reader_thread,worker);self.assertIs(c._advice_workers[7],worker)
        self.assertEqual(len(joined),2);self.assertTrue(all(0<=t<=2. for t in joined))

if __name__=='__main__':unittest.main()
