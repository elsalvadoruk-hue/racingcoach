"""Synthetic practice, exact crossings, stale state and delivery. No hardware."""
import unittest
from unittest.mock import Mock

from tc_exit_coach import ExitCoach, KEY, LIFT, _comparison, _loss
from temerario_controls import CAR

CAR_INFO = dict(game='iracing',car_path=CAR,car_id='220',car_version='2026.12.07.03',track_id='239')
SITE = dict(id='C2',call='2번 코너',entry_pct=.09,apex_pct=.1001,exit_pct=.1201)
META = dict(game='iracing',track_length_m=2000,session_type='Offline Testing',
            car_rule_set='IMSA',car_rule_set_known=True)


def frame(i, lap=1, **updates):
    at = i*.05 + 100*lap
    pct = .099 + i*.0005
    gas = .52 if 19 <= i <= 21 else .93
    s = dict(session_time=at, distance_pct=pct, session_num=1, lap_number=lap, run_id='run',
             on_track=True,is_replay=False,on_pit_road=False,track_surface=3,session_state=4,
             session_flags=0,incidents=0,car_left_right=1,traffic_context='SOLO',
             speed_mps=20.,steering_rad=.02,yaw_rate=.03,throttle=gas,throttle_raw=gas,
             brake=0.,brake_bias=57.,tc_setting=4,abs_setting=3,tire_compound=0,
             track_wetness=1,tire_set_id=0,fuel_l=40.,track_temp_c=25.,gear=1,clutch=1.,
             rpm=5600.,vert_accel_mps2=10.,workload_in_s=30.,setup_fixed=False,
             setup_fingerprint='same',control_geometry=1,input_fresh=True,
             control_segment=SITE if pct<SITE['exit_pct'] else None)
    return dict(s, **updates)


class ExitTests(unittest.TestCase):
    def setUp(self):
        self.coach = ExitCoach()

    def drive(self, lap=1, change=None, **updates):
        for i in range(70):
            s = frame(i,lap,**updates)
            meta, car = dict(META),dict(CAR_INFO)
            if i==12 and change:
                change(s,meta,car)
            self.now = s['session_time']
            self.coach.ingest(car,s,meta,self.now)
        self.s=s
        return self.coach.view(s,META,self.now)

    def test_clipped_exactly_and_no_spin_verdict(self):
        v = self.drive()
        self.assertAlmostEqual(v['metrics']['elapsed_s'],2)
        self.assertAlmostEqual(v['metrics']['lift_pct'],41)
        self.assertGreater(v['metrics']['proxy_pct'],8)
        self.assertIsNone(v['metrics']['measured_pct'])
        self.assertNotIn('휠스핀',v['answer_text'])
        self.assertNotIn(LIFT,v['text'])
        self.assertIsNone(self.coach.view(self.s,META,self.now+31))

    def test_direct_precedence(self):
        v=self.drive(LF_wheel_speed=20,RF_wheel_speed=20,LR_wheel_speed=21,RR_wheel_speed=21)
        self.assertAlmostEqual(v['metrics']['measured_pct'],5)
        self.assertNotIn('추정',v['text'])

    def test_invalid_middle_cannot_resume(self):
        for key,value in [('input_fresh',False),('input_after_gap',True),('input_held',True),
                          ('tire_set_id',None),('setup_fixed',True),('setup_fingerprint','new'),
                          ('session_time',0.),('distance_pct',.3),('tc_setting',5),
                          ('brake_bias',59.),('abs_setting',2),('tire_compound',1),
                          ('track_wetness',3),('traffic_context','UNKNOWN'),('is_replay',True),
                          ('incidents',1),('session_flags',8),('on_pit_road',True),
                          ('control_geometry',2),('throttle_raw',None)]:
            with self.subTest(key=key):
                self.coach.reset()
                self.assertIsNone(self.drive(change=lambda s,m,c:s.update({key:value})))
        for change in (lambda s,m,c:m.update(car_rule_set_known=False),
                       lambda s,m,c:m.update(session_type='Race'),
                       lambda s,m,c:m.update(car_rule_set='NOTC'),
                       lambda s,m,c:c.update(car_version='unknown'),
                       lambda s,m,c:c.update(car_id=None)):
            self.coach.reset()
            self.assertIsNone(self.drive(change=change))

    def test_repeated_lift_without_performance_loss_has_no_imperative(self):
        for lap in (1,2,3,4):
            v=self.drive(lap)
        radio=Mock(metadata=META,pending=[])
        radio.emit.return_value={'id':'test'}
        self.coach.speak(self.s,radio,self.now,lambda t:True)
        radio.emit.assert_not_called()
        self.assertNotIn(LIFT,v['answer_text'])
        self.assertIn('페달',v['answer_text'])

    def test_exit_question_expired_stays_local(self):
        from voice_coach import VoiceCoach
        for text in ('TC 비교해 줘','방금 탈출 어땠어?','티씨 비교 결과'):
            coach=Mock()
            coach.ai_answer.return_value=('wrong path','AI')
            context=dict(connected=True,controls={},identity=CAR_INFO,snapshot={})
            for ai in (True,False):
                answer,kind=VoiceCoach.answer(coach,text,context,allow_ai=ai)
                self.assertEqual(kind,'MEASURED')
                self.assertIn('관측',answer)
                coach.ai_answer.assert_not_called()

    def test_improving_exits_do_not_prompt_driver_changes(self):
        self.drive(4)
        site=self.coach.result['site']
        row=self.coach.result['row']
        for changes in [dict(lift_pct=40),dict(lift_pct=0,correction=True)]:
            self.coach.history.clear()
            for lap in range(1,5):
                values=dict(row,lap=lap,exit_kph=70+lap*2,elapsed_s=2.4-lap*.1,**changes)
                self.coach._finish(site,values,self.now,self.now)
            radio=Mock(metadata=META,pending=[])
            self.coach.speak(self.s,radio,self.now,lambda t:True)
            radio.emit.assert_not_called()
            self.assertNotIn('보세요',self.coach.result['answer'])

    def test_repeated_lift_can_only_queue_prepared_observation(self):
        self.drive(4)
        site=self.coach.result['site']
        row=self.coach.result['row']
        self.coach.history.clear()
        for lap in range(1,5):
            values=dict(row,lap=lap,exit_kph=76 if lap<=2 else 72,elapsed_s=1.8 if lap<=2 else 2.)
            self.coach._finish(site,values,self.now,self.now)
        self.assertTrue(self.coach.result['repeated_loss'])
        radio=Mock(metadata=META,pending=[])
        radio.emit.return_value={'id':'a'}
        timing = dict(version=1, basis='selected_audio_bytes', part_seconds=[1., 2.95], duration_s=3.95)
        for invalid in [None, dict(timing, part_seconds=[3.95]), dict(timing, basis='estimated'),
                        dict(timing, part_seconds=[1., 2.951], duration_s=3.951),
                        dict(timing, part_seconds=[True, 2.95]), dict(timing, duration_s=float('nan'))]:
            with self.subTest(timing=invalid):
                radio.brief_audio_timing.return_value=invalid
                self.coach.speak(self.s,radio,self.now,lambda t:True)
                radio.emit.assert_not_called()
        radio.brief_audio_timing.return_value=timing
        self.coach.speak(self.s,radio,self.now,lambda t:False)
        radio.emit.assert_not_called()
        self.coach.speak(self.s,radio,self.now,lambda t:True)
        args,kw=radio.emit.call_args
        self.assertEqual(args[0],KEY)
        self.assertTrue(kw['prepared_only'])
        self.assertEqual(kw['speech_parts'],['2번 코너.',LIFT])
        self.assertNotIn('TC',kw['speech_text'])
        token=kw['condition'][1]
        for k,v in [('tc_setting',5),('session_time',0.),('abs_setting',4),
                    ('tire_compound',1),('setup_fixed',True),('workload_in_s',1),
                    ('input_fresh',False),('car_left_right',2),('on_pit_road',True)]:
            with self.subTest(k=k):
                self.assertFalse(self.coach.valid(token,dict(self.s,**{k:v}),radio,self.now,args[2]))
        radio.metadata=dict(META,car_rule_set='NOABSTC')
        self.assertFalse(self.coach.valid(token,self.s,radio,self.now,args[2]))

    def test_no_three_lap_pattern_across_setting_changes(self):
        for lap,tc in enumerate((3,4,3,3),1):
            v=self.drive(lap,tc_setting=tc)
            self.assertNotIn(LIFT,v['text'])

    def test_no_power_or_impact_does_not_establish_lift(self):
        for values in [dict(throttle_raw=.2,throttle=.2),dict(vert_accel_mps2=25),dict(brake=.2)]:
            self.coach.reset()
            self.assertIsNone(self.drive(**values))

    def test_proxy_alone_never_suggests_experiment(self):
        rows=[dict(lap=i+1,tc=3,gear=2,entry_kph=92,exit_kph=150 if i<2 else 146,
                   elapsed_s=3 if i<2 else 3.2,lift_pct=30,correction=False,temp=30,
                   fuel=40,proxy_pct=11,measured_pct=None) for i in range(4)]
        self.assertTrue(_loss(rows))
        self.assertFalse(_loss(list(reversed([dict(r,lap=5-r['lap']) for r in rows]))))
        for k,v in [('lift_pct',5),('measured_pct',3),('proxy_pct',None),('fuel',30),
                    ('elapsed_s',3.01),('exit_kph',149),('tc',4)]:
            self.assertFalse(_loss(rows[:-1]+[dict(rows[-1],**{k:v})]))

    def test_history_and_comparison_survive_only_tc_change(self):
        for lap,tc in enumerate((3,4,4,3,3,4),1):
            v=self.drive(lap,tc_setting=tc,tc_steer_calibrated=True)
        self.assertEqual(v['comparison']['levels'],[3,4])
        self.assertIsNone(v['comparison']['faster'])
        self.assertIsNone(self.drive(7,brake_bias=58.)['comparison'])

    def test_opposite_sign_needs_prior_calibration(self):
        for calibrated in (False,True):
            self.coach.reset()
            for lap in range(1,4):
                v=self.drive(lap,steering_rad=-.25,yaw_rate=.4,throttle_raw=.8,
                             tc_steer_calibrated=calibrated)
            self.assertEqual('반대 조향' in v['answer_text'],calibrated)

    def test_comparison_needs_six_matched_passes_in_both_orders(self):
        def row(lap,tc):
            return dict(lap=lap,tc=tc,gear=2,entry_kph=91,exit_kph=146+tc*3,
                        elapsed_s=4-.14*tc,lift_pct=2,correction=False,temp=30,fuel=42)
        rows=[row(lap,tc) for lap,tc in enumerate((3,4,4,3,3,4),1)]
        self.assertEqual(_comparison(rows)['faster'],4)
        self.assertIsNone(_comparison(rows[:5]))
        self.assertIsNone(_comparison([row(i,3+i%2) for i in range(6)]))
        for key,value in [('lap',7),('fuel',30),('temp',36),('gear',1),('entry_kph',100),('tc',5)]:
            self.assertIsNone(_comparison(rows[:-1]+[dict(rows[-1],**{key:value})]))
        for key,value in [('correction',True),('lift_pct',12),('elapsed_s',4),('exit_kph',140)]:
            self.assertIsNone(_comparison(rows[:-1]+[dict(rows[-1],**{key:value})])['faster'])

    def test_real_live_ingest_and_question(self):
        from live_telemetry import LiveTelemetry
        from control_support import answer
        self.now=0.
        live=LiveTelemetry(clock=lambda:self.now)
        self.addCleanup(live.driving_learning.close)
        live.corners.lookup=lambda identity:[SITE]
        for i in range(70):
            s=frame(i)
            self.now=s['session_time']
            own=dict(idx=0,lap_completed=0,distance_pct=s['distance_pct'],track_surface=3,on_pit_road=False,class_est_lap_s=100.)
            live.ingest(CAR_INFO,s,dict(META,player_idx=0,cars=[own],sample_time=self.now))
        self.assertFalse(live._corner_failure)
        view=live.context()['controls']
        self.assertIn('tc_exit',view)
        self.assertIn('탈출 속도',answer(view,'TC 어떻게 해?'))
        from voice_coach import VoiceCoach
        captured=live.context()
        for question, part in [('TC 어떻게 해?', '탈출 속도'),('티씨 비교해 줘','세 쌍')]:
            text, kind = VoiceCoach.answer(Mock(),question,live.context())
            self.assertEqual(kind,'MEASURED')
            self.assertIn(part,text)
        self.assertTrue(any(a['control']=='tc' and a['screen_only'] for a in view['advice']))
        self.now+=3
        self.assertNotIn('controls',live.context())
        self.assertIn('2번 코너',VoiceCoach.answer(Mock(),'방금 탈출 어땠어?',captured,allow_ai=True)[0])

    def test_render_rechecks_actual_exit_audio_after_queue(self):
        import asyncio
        from pathlib import Path
        import tempfile
        from types import SimpleNamespace
        from live_telemetry import LiveTelemetry
        from test_speech_duration import pcm
        from voice_coach import VoiceCoach, register_voice_routes
        from voice_notes import VoiceNoteStore
        live = LiveTelemetry(clock=lambda: 100.)
        for service in (live.driving_learning, live.traffic_log, live.timing_log,
                        live.formation_archive, live.speech_window_cache):
            self.addCleanup(service.close)
        with tempfile.TemporaryDirectory() as folder:
            coach = VoiceCoach(live, VoiceNoteStore(Path(folder)/'notes.db'), speech=Mock())
            audio = {'2번 코너.': pcm(1.), LIFT: pcm(2.)}
            coach.fixed_audio.cached = lambda role, text: text in audio
            coach.fixed_audio.read_prepared = lambda role, text: audio[text]
            event = dict(key=KEY, id='test', engineer='coach', prepared_only=True,
                         speech_parts=list(audio), priority=1, text=' '.join(audio))
            live.radio.get = lambda *_: event
            app = SimpleNamespace(include_router=lambda router: setattr(app, 'routes', router.routes))
            register_voice_routes(app, coach, None, None, None, None)
            render = next(r.endpoint for r in app.routes if r.path.endswith('/radio/{identifier}/render'))
            self.assertEqual(asyncio.run(render('test'))['audio_timing']['part_seconds'], [1., 2.])
            for replacement in (pcm(3.), 'unmeasurable'):
                audio[LIFT] = replacement
                self.assertEqual(asyncio.run(render('test')), {'event': None})
            coach.speech.synthesize.assert_not_called()
