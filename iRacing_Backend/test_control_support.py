"""Synthetic cockpit tests, no external services or SDK."""
import unittest

from live_telemetry import LiveTelemetry, session_identity
from race_braking import ABS_KEY, WET_CHECK
import test_corner_controls as corner_cases
from test_voice_m5_m6 import sample


CAR = 'lamborghinitemerariogt3'


def vehicle():
    return dict(game='iracing', car_path=CAR, car_id='220', car_version='2026.12.07.03', track_id='1')


class SupportTests(unittest.TestCase):
    def test_car_version_from_driver(self):
        info = dict(DriverCarVersion='2026.12.07.03', DriverCarIdx=1,
                    Drivers=[dict(CarID=220, CarIdx=1, CarPath=CAR)])
        self.assertEqual(session_identity({}, info).get('car_version'), info['DriverCarVersion'])

    def test_practice_wet_and_dry_map(self):
        live = LiveTelemetry(clock=lambda: self.t)
        self.addCleanup(live.driving_learning.close)
        live.driving_audio_ready = lambda text: text == WET_CHECK
        from test_race_wheelspin import measured_clips
        measured_clips(live.radio)
        for i in range(122):
            self.t = t = i / 4
            s = sample(t, .1, 1)
            s.update(session_num=0, on_pit_road=True, tow_time_s=0., track_surface=1,
                     track_wetness=5, tire_compound=1, setup_fixed=False, gear=0, speed_mps=0.,
                     tc_setting=10, abs_setting=4 if i<=120 else 8)
            race = dict(game='iracing', session_type='Offline Testing', sample_time=t,
                        track_length_m=5400, wet_compounds=[1], car_rule_set='IMSA',
                        car_rule_set_known=True, player_idx=0, cars=[dict(idx=0, track_surface=1,
                        on_pit_road=True, lap_completed=0, distance_pct=.1, class_est_lap_s=120.)])
            live.ingest(vehicle(), s, race)
            self.assertFalse(live._corner_failure)
            events = [e for e in live.radio.pending if e['key']==ABS_KEY and live.radio.valid(e,t)]
            self.assertEqual(len(events), int(i==120))
            if events:
                self.assertEqual(events[0]['speech_text'], WET_CHECK)
                live.radio_delivery(events[0]['id'], 'started')
                self.assertEqual(live.control_recommendations.sent['abs'], t)

    def test_no_inferred_bias_target_or_cross_band_trial(self):
        case = corner_cases.CornerControlTests()
        case.setUp()
        case.radio.metadata.update(car_rule_set='IMSA', car_rule_set_known=True, wet_compounds=[1])
        case.s.update(tc_setting=7, setup_fixed=False, tire_compound=0)
        for lap in range(1,4):
            case.pass_corner(lap, correction=True, brake_correction=True)
        case.s['distance_pct'] = .19
        case.s['lap_number'] = 4
        case.controls.update_card(case.corners,case.s,25.,4000,'Offline Testing','SOLO',
                                  case.radio,False,vehicle=vehicle())
        self.assertIsNone(case.controls.view())

    def test_off_is_not_minimum_and_numeric_ranges_do_not_overlap(self):
        from control_support import permitted
        meta=dict(car_rule_set='IMSA',car_rule_set_known=True,wet_compounds=[1])
        s=dict(tc_setting=4,abs_setting=4,setup_fixed=False,tire_compound=0,track_wetness=1)
        for control in ('tc','abs'):
            field=control+'_setting'
            self.assertTrue(permitted(vehicle(),meta,s,control,5))
            for value,target in ((1,2),(2,1),(7,8),(4,10),(12,13)):
                self.assertFalse(permitted(vehicle(),meta,{**s,field:value},control,target))
            wet=dict(s, tire_compound=1,track_wetness=5)
            self.assertTrue(permitted(vehicle(),meta,{**wet,field:8},control,9))
            self.assertFalse(permitted(vehicle(),meta,{**wet,field:8},control,7))
            for change in (dict(setup_fixed=True),dict(setup_fixed=None),dict(track_wetness=5),
                           dict(tire_compound=None),dict(tire_compound=True)):
                self.assertFalse(permitted(vehicle(),meta,{**s,**change},control,5))
            self.assertFalse(permitted(vehicle(),{},s,control,5))
            self.assertFalse(permitted(vehicle(),dict(meta,car_rule_set='NOABSTC'),s,control,5))
            for key in ['car_id','car_version']:
                self.assertFalse(permitted({**vehicle(),key:'conflict'},meta,s,control,5))
        self.assertFalse(permitted(vehicle(),meta,s,'brake_bias',58.285759))

    def test_feedback_is_factual_without_wheels(self):
        from control_support import describe, answer
        s=sample()
        s.update(tc_setting=4,abs_setting=1,brake_bias=58.053589)
        facts=describe(vehicle(),s)
        self.assertIn('꺼',facts['abs'])
        self.assertIn('58.1',facts['brake_bias'])
        self.assertIn('바퀴',facts['tc'])
        self.assertNotIn('한 단계',facts['tc'])
        view=dict(ready=False,advice=[],control_status=facts)
        self.assertIn('바퀴',answer(view,'TC 조절 어떻게 할까?'))
        self.assertIn('꺼',answer(view,'ABS 추천해줘'))
        self.assertIn('58.1',answer(view,'브레이크 밸런스 조절'))
        self.assertFalse(describe(vehicle(),dict(s,is_replay=True)))
        self.assertFalse(describe(dict(vehicle(),game='lmu'),s))
        self.assertFalse(describe(dict(vehicle(),car_id='other'),s))


    def test_measured_adjacent_trial_and_immediate_rule_retraction(self):
        case = corner_cases.CornerControlTests()
        case.setUp()
        case.radio.metadata.update(car_rule_set='IMSA', car_rule_set_known=True, wet_compounds=[1])
        case.s.update(tire_compound=0, setup_fixed=False)
        for lap in range(1, 9):
            case.s.update(tc_setting=4 if lap % 2 else 5)
            case.pass_corner(lap, seconds=4. if lap % 2 else 3.65,
                alter=lambda s,i:s.update(speed_mps=41. if lap%2==0 and i>50 else 40.))
        case.s.update(lap_number=9, tc_setting=4, distance_pct=.19, brake=0., throttle=1.)
        def update():
            case.s['session_time'] += .3
            case.controls.update_card(case.corners, case.s, case.s['session_time'], 4000,
                                      'Offline Testing', 'SOLO', case.radio, False, vehicle=vehicle())
            return case.controls.view()
        self.assertEqual(update()['target'], 5)
        case.radio.metadata['car_rule_set'] = 'NOTC'
        self.assertIsNone(update())

    def test_fresh_context_only(self):
        live = LiveTelemetry(clock=lambda: self.t)
        self.addCleanup(live.driving_learning.close)
        self.t = 20.
        s = sample(self.t)
        s.update(session_num=0, brake_bias=58.053589)
        live.ingest(vehicle(), s, dict(session_type='Practice', game='iracing', track_length_m=5400))
        self.assertFalse(live._corner_failure)
        self.assertIn('바퀴', live.context()['controls']['control_status']['tc'])
        self.t += 10
        self.assertFalse(live.context()['connected'])

    def test_authority_change_mid_pass_retires_evidence_and_application_tracks_restoration(self):
        for mode in ('rule', 'applied', 'session', 'tire_set'):
            with self.subTest(mode=mode):
                case = corner_cases.CornerControlTests()
                case.setUp()
                case.radio.metadata.update(car_rule_set='IMSA', car_rule_set_known=True,
                                           session_type='Practice', wet_compounds=[1])
                case.s.update(tire_compound=0, setup_fixed=False)
                def authority(s, i):
                    s.update(speed_mps=41. if s['lap_number']%2==0 and i>50 else 40.)
                    toggle = s['lap_number'] == 8 and i == 24
                    case.radio.metadata.update(car_rule_set='NOTC' if toggle and mode == 'rule' else 'IMSA',
                                               session_type='Race' if toggle and mode == 'session' else 'Practice')
                    case.controls.bind_authority(vehicle(), case.radio.metadata, s,
                                                 int(toggle and mode == 'tire_set'))
                for lap in range(1, 9):
                    case.s.update(tc_setting=4 if lap % 2 else 5)
                    case.pass_corner(lap, seconds=4. if lap % 2 else 3.65, alter=authority)
                case.s.update(lap_number=9, tc_setting=4, distance_pct=.19, brake=0., throttle=1.)
                def update():
                    case.s['session_time'] += .1
                    case.controls.update_card(case.corners, case.s, case.s['session_time'], 4000,
                                              'Practice', 'SOLO', case.radio, False, vehicle=vehicle())
                    return case.controls.view()
                if mode != 'applied':
                    self.assertIsNone(update())
                    self.assertFalse(case.controls.rows.get('C7'))
                    continue
                self.assertEqual(update()['target'], 5)
                case.s.update(tc_setting=5)
                self.assertIsNone(update())
                self.assertNotIn('tc',case.controls.changed_from)
                self.assertIsNone(update())
                self.assertEqual(case.controls.changed_from.get('tc'), (4, 5, 'C7'))
