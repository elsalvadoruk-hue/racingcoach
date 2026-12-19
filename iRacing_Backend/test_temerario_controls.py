"""Offline boundary checks; no live sampler, SDK, devices, audio or services."""
import math
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import zipfile

from race_braking import BIAS_STEP, DRY_ABS as ABS_MAPS, WetAbsReminder, WET_CHECK, bias_ticks
from race_engineer import read_race
from race_wheelspin import MAPS, RaceWheelspin, SYMPTOM, trial
from session_health import ControlTrialDiagnostics
from race_radio import RaceRadio
from temerario_controls import (BB_POSITIONS, CAR, DRY_ABS, PRACTICE_SESSIONS,
                                bb_neighbor, rule_available, session_allowed, tc_positions)


class Radio(RaceRadio):
    def __init__(self, session='Race', *, known=True, rule='IMSA', wet=(1,)):
        super().__init__()
        from test_race_wheelspin import measured_clips
        measured_clips(self)
        self.run_id, self.result = 'offline-run', None
        self.metadata = dict(session_type=session, car_rule_set=rule, car_rule_set_known=known, track_length_m=4300.,
                             wet_compounds=list(wet))
        self.pending = []
        self.control_trials = ControlTrialDiagnostics()
        self.control_trials.observe(self.run_id,dict(game='iracing',car_path=CAR),session,0.)

    def control_available(self, control):
        return self.metadata.get('car_rule_set') not in (('NOTC','NOABSTC') if control=='tc' else ('NOABS','NOABSTC'))

    def allows(self, key):
        return True

    def control_window(self, sample, text, now):
        return True

    def valid(self, event, now):
        return True

    def emit(self, key, now, text, **fields):
        self.serial += 1
        event = dict(id=str(self.serial), serial=self.serial, run_id=self.run_id, expires_at=now+fields['ttl'],
                     key=key, text=text, **fields)
        self.pending.append(event)
        return event


class TemerarioProfileTests(unittest.TestCase):
    def test_tire_ranges_and_off_are_separate(self):
        self.assertEqual(tc_positions(0),range(2,8))
        self.assertEqual(tc_positions(1.),range(8,13))
        self.assertEqual(DRY_ABS,range(2,8))
        for bad in (None,True,False,'0',[],{},-1,2,.5,math.nan,math.inf):
            with self.subTest(compound=bad):
                self.assertFalse(tc_positions(bad))

    def test_every_measured_bb_neighbor_is_raw_and_bounded(self):
        self.assertEqual(len(BB_POSITIONS),18)
        for index, value in enumerate(BB_POSITIONS):
            self.assertEqual(bb_neighbor(value,-1),BB_POSITIONS[index-1] if index else None)
            self.assertEqual(bb_neighbor(value,1),BB_POSITIONS[index+1] if index<17 else None)
        self.assertEqual(bb_neighbor(58.0535888671875,1),58.285759)
        for bad in (58.285244,58.1,None,True,'58.053589',math.nan,math.inf):
            self.assertIsNone(bb_neighbor(bad,1))
        for bad in (None,True,'1',0,2,.5):
            self.assertIsNone(bb_neighbor(BB_POSITIONS[0],bad))

    def test_profile_does_not_grant_broad_gt3_or_bb_rights(self):
        from setup_capabilities import GT3, profile_for
        self.assertNotIn(CAR,GT3)
        self.assertEqual(profile_for(dict(game='iracing',car_path=CAR)),{})
        self.assertNotIn(CAR,MAPS)  # A single range would bridge the tire boundary.
        self.assertNotIn(CAR,BIAS_STEP)
        self.assertEqual(ABS_MAPS[CAR],range(2,8))
        for value in BB_POSITIONS:
            self.assertIsNone(bias_ticks(CAR,value))

    def test_rule_missing_unknown_and_each_prohibition(self):
        for metadata in ({},{'car_rule_set':'IMSA'},{'car_rule_set_known':True},
                         dict(car_rule_set_known=True,car_rule_set='future-rule')):
            for control in ('tc','abs'):
                self.assertFalse(rule_available(metadata,control))
        for rule,tc,abs_ in (('',True,True),('IMSA',True,True),('NOTC',False,True),
                             ('NOABS',True,False),('NOABSTC',False,False)):
            metadata=dict(car_rule_set_known=True,car_rule_set=rule)
            self.assertEqual(rule_available(metadata,'tc'),tc)
            self.assertEqual(rule_available(metadata,'abs'),abs_)

    def test_production_rule_reader_exact_player_and_game_only(self):
        own=dict(CarIdx=0,CarPath=CAR)
        other=dict(CarIdx=1,CarPath='bmwm4gt3')
        sdk={'WeekendInfo':{'AltAssetTag':' NoAbsTc '},
             'DriverInfo':dict(DriverCarIdx=0,Drivers=[other,own])}
        result=read_race(sdk,[],0)
        self.assertEqual(result['car_rule_set'],'NOABSTC')
        self.assertTrue(result['car_rule_set_known'])
        for path in ('lamborghinitemerario',CAR+'evo','other/'+CAR):
            own['CarPath']=path
            self.assertFalse(read_race(sdk,[],0)['car_rule_set_known'])
        for path in (CAR,'bmwm4gt3'):
            own['CarPath']=path
            for value,known in (('',True),('None',True),(None,False),(7,False)):
                sdk['WeekendInfo']['AltAssetTag']=value
                self.assertEqual(read_race(sdk,[],0)['car_rule_set_known'],known)
            sdk['WeekendInfo'].clear()
            self.assertFalse(read_race(sdk,[],0)['car_rule_set_known'])
        class Foreign(dict):
            game='lmu'
        sdk['WeekendInfo']['AltAssetTag']='IMSA'
        own['CarPath']=CAR
        sdk['LmuScoringHeld']=False
        self.assertFalse(read_race(Foreign(sdk),[],0)['car_rule_set_known'])

    def test_session_modes_are_explicit_and_exclude_unknown_and_qualifying(self):
        for session in (*PRACTICE_SESSIONS,'Race','Qualify','Lone Qualify','',None):
            metadata=dict(session_type=session)
            self.assertEqual(session_allowed(metadata),session=='Race')
            self.assertEqual(session_allowed(metadata,True),session in PRACTICE_SESSIONS)


class TemerarioWheelspinTests(unittest.TestCase):
    def drive(self, *, compound=0, wetness=1, current=2, observed=3, observed_tire=None,
              session='Race', practice=False, known=True, rule='IMSA', wet=(1,), change=None):
        monitor=RaceWheelspin()
        radio=Radio(session,known=known,rule=rule,wet=wet)
        definition=dict(id='C1',call='1번 코너',entry_pct=.2,apex_pct=.25,exit_pct=.4)
        corners=SimpleNamespace(revision='offline-corners',last_observation=None,active=None,definitions=[definition])
        identity=dict(game='iracing',car_path=CAR)
        for tick in range(1,401):
            lap,index=divmod(tick,100)
            lap+=1
            power=25<=index<=40
            s=dict(session_time=round(tick*.1,4),lap_number=lap,distance_pct=index/100,
                   on_track=True,is_replay=False,on_pit_road=False,session_state=4,session_flags=0,
                   track_surface=3,car_left_right=1,speed_mps=40.,gear=3,throttle=.9,brake=0.,
                   steering_rad=.25 if power else 0.,LF_wheel_speed=40.,RF_wheel_speed=40.,
                   LR_wheel_speed=44. if power else 40.,RR_wheel_speed=44. if power else 40.,
                   tire_compound=compound,track_wetness=wetness,track_temp_c=23.,setup_fixed=False,
                   fuel_l=35.-lap,abs_setting=3,brake_bias=59.,tc_setting=observed if lap==1 and index<16 else current,
                   incidents=0,workload_in_s=30.)
            if lap==1 and index<16 and observed_tire is not None:
                s['tire_compound']=observed_tire
            if change:
                change(s,lap,index)
            corners.active={**definition,'lap':lap} if 20<=index<=40 else None
            if index==41:
                corners.last_observation={**definition,'lap':lap,'clean':True}
            monitor.ingest(identity,corners,s,'SOLO',radio,s['session_time'],lambda _:True,practice=practice)
            if radio.pending:
                return monitor,radio,s,radio.pending[-1]
        return monitor,radio,s,None

    def test_measured_dry_and_wet_trial_and_same_tire_requirement(self):
        for compound,wetness,current,observed in ((0,1,2,3),(0,1,6,7),(1,4,8,9),(1,7,11,12)):
            with self.subTest(compound=compound,current=current):
                monitor,radio,s,event=self.drive(compound=compound,wetness=wetness,current=current,observed=observed)
                self.assertEqual(event['text'],'1번 코너. '+trial(observed))
                self.assertTrue(monitor.valid(event['condition'][1],s,s['session_time'],radio,event['text']))
        _,_,_,event=self.drive(observed_tire=1)
        self.assertEqual(event['text'],'1번 코너. '+SYMPTOM)

    def test_off_boundary_unknown_rules_and_mixed_weather_only_report_symptom(self):
        cases=[dict(current=1,observed=2),dict(current=7,observed=8),dict(compound=1,wetness=4,current=12,observed=12),
               dict(compound=1,wetness=1,current=8,observed=9),dict(compound=0,wetness=4),
               dict(compound=1,wetness=4,current=8,observed=9,wet=()),dict(wetness=2),
               dict(known=False),dict(rule='NOTC'),dict(rule='NOABSTC'),dict(rule='unknown')]
        for case in cases:
            with self.subTest(case=case):
                _,_,_,event=self.drive(**case)
                self.assertEqual(event['text'],'1번 코너. '+SYMPTOM)
        _,_,_,event=self.drive(rule='NOABS')
        self.assertEqual(event['text'],'1번 코너. '+trial(3))

    def test_missing_wheels_single_axle_short_spin_and_last_clean_pass_hold(self):
        for reason in ('missing','single','short','last'):
            def change(s,lap,index):
                if reason=='missing':
                    s.pop('LF_wheel_speed')
                if reason=='single':
                    s['RR_wheel_speed']=40.
                if reason=='short' and index%3==0:
                    s['RR_wheel_speed']=40.
                if reason=='last' and lap>=3:
                    s['LR_wheel_speed']=s['RR_wheel_speed']=40.
            with self.subTest(reason=reason):
                _,_,_,event=self.drive(change=change)
                self.assertIsNone(event)

    def test_spin_duration_boundary_is_unchanged(self):
        active=dict(id='C1',lap=1,call='1번 코너',apex_pct=.25)
        for elapsed,expected in ((.299,False),(.300,True)):
            monitor=RaceWheelspin()
            monitor.gear,monitor.gear_since=3,-1.
            s=dict(speed_mps=40.,gear=3,session_time=0.,distance_pct=.26,track_temp_c=23.,throttle=.9,brake=0.,
                   LF_wheel_speed=40.,RF_wheel_speed=40.,LR_wheel_speed=44.,RR_wheel_speed=44.)
            monitor._sample_pass(active,s,True,(),False)
            for t in (.1,.2):
                s['session_time']=t
                monitor._sample_pass(active,s,True,(),False)
            s['session_time']=elapsed
            monitor._sample_pass(active,s,True,(),False)
            self.assertEqual(monitor.current['spin'],expected)

    def test_practice_requires_explicit_mode_and_confirmed_tire_family(self):
        for session in PRACTICE_SESSIONS:
            _,_,_,event=self.drive(session=session)
            self.assertIsNone(event)
            _,_,_,event=self.drive(session=session,practice=True)
            self.assertEqual(event['text'],'1번 코너. '+trial(3))
        for session in ('Race','Qualify','unknown',''):
            _,_,_,event=self.drive(session=session,practice=True)
            self.assertIsNone(event)
        _,_,_,event=self.drive(session='Practice',practice=True,known=False)
        self.assertEqual(event['text'],'1번 코너. '+SYMPTOM)

    def test_practice_three_spin_passes_without_loss_only_report_symptoms(self):
        def quiet_second_lap(s, lap, index):
            s['long_accel_mps2']=5.
            if lap == 2:
                s.update(LR_wheel_speed=40., RR_wheel_speed=40.)
        _, _, _, event = self.drive(session='Practice', practice=True, change=quiet_second_lap)
        self.assertIsNone(event)
        monitor, radio, s, event = self.drive(session='Practice', practice=True,
                                              change=lambda s,*_:s.update(long_accel_mps2=5.))
        token = event['condition'][1]
        self.assertIsNone(token[-1])
        self.assertTrue(monitor.valid(token, s, s['session_time'], radio, event['text']))
        self.assertFalse(monitor.valid((*token[:3], 3), s, s['session_time'], radio, event['text']))

    def test_practice_first_trial_without_any_previous_change_and_recheck(self):
        monitor, radio, s, event = self.drive(session='Practice', practice=True, current=3, observed=3)
        self.assertEqual(event['control_level'], 'B')
        self.assertEqual(event['text'], '1번 코너. '+trial(4))
        self.assertNotIn(4, monitor.observed[0])
        self.assertTrue(monitor.valid(event['condition'][1],s,s['session_time'],radio,event['text']))
        s['tc_setting_2'] = 0
        self.assertFalse(monitor.valid(event['condition'][1],s,s['session_time'],radio,event['text']))

    def test_no_trial_from_bumps_unilateral_spin_shifts_or_confounded_inputs(self):
        for changes in ({'LR_rumble':1.}, {'vert_accel_mps2':17.}, {'LR_wheel_speed':52.},
                        {'gear':0}, {'input_held':True}, {'fuel_l':None}, {'setup_fixed':None}):
            with self.subTest(changes=changes):
                _,_,_,event=self.drive(session='Practice',practice=True,
                                       change=lambda s,*_:s.update(changes))
                self.assertTrue(event is None or event['control_level']=='A')

    def test_delivery_rechecks_weather_tire_rules_and_fresh_wheels(self):
        for field,value in (('tire_compound',1),('track_wetness',4),('LF_wheel_speed',None),
                            ('session_time',99.),('tc_setting',1),('on_track',False),
                            ('is_replay',True),('on_pit_road',True),('session_flags',8)):
            monitor,radio,s,event=self.drive()
            s[field]=value
            self.assertFalse(monitor.valid(event['condition'][1],s,30.,radio,event['text']))
        for metadata in (dict(car_rule_set='NOTC'),dict(car_rule_set_known=False),dict(session_type='Practice')):
            monitor,radio,s,event=self.drive()
            radio.metadata.update(metadata)
            self.assertFalse(monitor.valid(event['condition'][1],s,30.,radio,event['text']))
        monitor,radio,s,event=self.drive(compound=1,wetness=4,current=8,observed=9)
        radio.metadata['wet_compounds']=[]
        self.assertFalse(monitor.valid(event['condition'][1],s,30.,radio,event['text']))


class TemerarioWetAbsTests(unittest.TestCase):
    def pit(self, *, seconds=30.1, level=2, compound=1, wetness=4, wet=(1,), session='Race',
            practice=False, known=True, rule='IMSA'):
        monitor=WetAbsReminder()
        radio=Radio(session,known=known,rule=rule,wet=wet)
        for tick in range(round(seconds*10)+1):
            s=dict(session_time=tick*.1,abs_setting=level,tire_compound=compound,track_wetness=wetness,
                   on_track=True,is_replay=False,on_pit_road=True,track_surface=1,session_state=4,
                   session_flags=0,tow_time_s=0.,speed_mps=0.,setup_fixed=False,brake=1.,steering_rad=0.)
            monitor.ingest(CAR,s,'SOLO',radio,s['session_time'],lambda _:True,False,practice=practice)
        return monitor,radio,s

    def test_thirty_seconds_and_only_dry_abs_maps_on_known_wets(self):
        _,radio,_=self.pit(seconds=29.9)
        self.assertFalse(radio.pending)
        for level in (2,7):
            monitor,radio,s=self.pit(seconds=30.,level=level)
            self.assertEqual(radio.pending[-1]['text'],WET_CHECK)
            self.assertTrue(monitor.event_valid(radio.pending[-1]['condition'][1],s,radio,30.))
        for level in (1,8,12,None):
            _,radio,_=self.pit(level=level)
            self.assertFalse(radio.pending)
        for options in (dict(compound=0),dict(compound=2,wet=(2,)),dict(wet=()),dict(wetness=1),
                        dict(known=False),dict(rule='NOABS'),dict(rule='NOABSTC')):
            _,radio,_=self.pit(**options)
            self.assertFalse(radio.pending)
        _,radio,_=self.pit(rule='NOTC')
        self.assertEqual(radio.pending[-1]['text'],WET_CHECK)

    def test_practice_opt_in_excludes_race_and_unknown_sessions(self):
        for session in PRACTICE_SESSIONS:
            _,radio,_=self.pit(session=session)
            self.assertFalse(radio.pending)
            _,radio,_=self.pit(session=session,practice=True)
            self.assertTrue(radio.pending)
        for session in ('Race','Qualify','unknown',''):
            _,radio,_=self.pit(session=session,practice=True)
            self.assertFalse(radio.pending)

    def test_delivery_vetoes_new_rule_tire_level_and_surface(self):
        for fields,metadata in ((dict(tire_compound=0),{}),(dict(abs_setting=1),{}),
                                (dict(track_wetness=1),{}),(dict(abs_setting=3),{}),
                                ({},dict(car_rule_set='NOABS')),({},dict(car_rule_set_known=False)),
                                ({},dict(wet_compounds=[])),({},dict(session_type='unknown'))):
            monitor,radio,s=self.pit()
            token=radio.pending[-1]['condition'][1]
            s.update(fields)
            radio.metadata.update(metadata)
            self.assertFalse(monitor.event_valid(token,s,radio,30.1))


class TemerarioDiagnosticsTests(unittest.TestCase):
    def test_legacy_counts_and_optional_exclusions_remain_separate(self):
        diagnostics=ControlTrialDiagnostics()
        diagnostics.observe('race',dict(game='iracing',car_path=CAR),'Race',0.)
        self.assertEqual(diagnostics.eligible,dict(tc=True,abs=True,brake_bias=False))
        diagnostics.mark('tc',('C1',3),'measured_pass')
        diagnostics.observe('practice',dict(game='iracing',car_path=CAR),'Practice',1.)
        for _ in range(10):
            diagnostics.withhold('tc',('C1',3),'channels_missing')
            diagnostics.mark('tc',('C1',3),'candidate')
        summaries={row[0]:row[-1] for row in diagnostics.pending()}
        self.assertEqual(summaries['race']['counts']['tc'],dict(measured_pass=1))
        self.assertFalse(any(summaries['practice']['eligible'].values()))
        self.assertEqual(summaries['practice']['counts']['tc'],{})
        self.assertEqual(summaries['practice']['practice_counts']['tc'],dict(candidate=1))
        self.assertEqual(summaries['practice']['withheld']['tc'],dict(channels_missing=1))

    def test_practice_counts_persist_through_temporary_store_and_session_zip(self):
        import session_log
        from voice_notes import VoiceNoteStore
        for session in PRACTICE_SESSIONS:
            with self.subTest(session=session), tempfile.TemporaryDirectory() as folder:
                diagnostics=ControlTrialDiagnostics()
                identity=dict(game='iracing',car_path=CAR)
                diagnostics.observe('practice',identity,session,100.)
                for _ in range(5):
                    for stage in ('measured_pass','evidence','candidate','queued_trial'):
                        diagnostics.mark('tc',('C1',3),stage)
                    diagnostics.mark('abs','wet-episode','wet_dry_map_observed')
                diagnostics.withhold('brake_bias',('C1',3),'map_unconfirmed')
                run,_,start,at,identity,summary=diagnostics.pending()[0]
                store=VoiceNoteStore(str(Path(folder)/'notes.sqlite3'))
                store.record_session_health(run,identity,None,control_trials=(start,at,summary))
                _,data=session_log.export(store,run,'offline-test')
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    persisted=json.loads(archive.read('session-health.json'))['control_trials']
                self.assertFalse(any(persisted['eligible'].values()))
                self.assertNotIn('candidate',persisted['counts']['tc'])
                self.assertEqual({stage:persisted['practice_counts']['tc'][stage] for stage in
                                  ('measured_pass','evidence','candidate','queued_trial')},
                                 dict(measured_pass=1,evidence=1,candidate=1,queued_trial=1))
                self.assertEqual(persisted['practice_counts']['abs']['wet_dry_map_observed'],1)
                self.assertEqual(persisted['withheld']['brake_bias'],dict(map_unconfirmed=1))

    def test_unknown_qualifying_and_foreign_sessions_cannot_count_practice_trials(self):
        diagnostics=ControlTrialDiagnostics()
        for game,session in (('iracing','Qualify'),('iracing','unknown'),('iracing',''),('lmu','Practice')):
            diagnostics.observe(game+session,dict(game=game,car_path=CAR),session,0.)
            diagnostics.mark('tc','test','candidate')
            summary=diagnostics.pending()[-1][-1]
            self.assertFalse(summary['counts']['tc'])
            self.assertNotIn('practice_counts',summary)


if __name__ == '__main__':
    unittest.main()
