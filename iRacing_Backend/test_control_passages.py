"""Control evidence uses each game's actual validity signals."""
import unittest

from live_controls import ControlAdvisor
from control_evidence import BrakeEvidence, ExitEvidence, similar_exit
from session_health import ControlTrialDiagnostics
from test_voice_m5_m6 import sample


class ExitRecoveryTests(unittest.TestCase):
    """A correction can end before we have enough time to check acceleration."""
    def measured(self, *, pedal=.9, support=None, break_at=None, stop_spin=15):
        evidence = ExitEvidence()
        for i in range(27):
            t = i/30
            speed = 21.+7.*t
            spin = i < stop_spin or i >= 12 and break_at is not None
            s = dict(session_time=t, speed_mps=speed, gear=2, distance_pct=.2+t*.01,
                     LF_wheel_speed=speed, RF_wheel_speed=speed,
                     LR_wheel_speed=speed*(1.13 if spin else 1.),
                     RR_wheel_speed=speed*(1.13 if spin else 1.), long_accel_mps2=7.,
                     LF_rumble=1 if i==break_at else 0)
            gas = pedal-.18 if support=='lift' and 6<=i<10 else pedal
            evidence.observe(s,True,gas,0.,support=='correct' and i<8,gear_since=-1.)
        return evidence

    def test_early_lift_or_countersteer_is_bound_to_its_own_continuous_spin(self):
        for kind in ('correct','lift'):
            with self.subTest(kind=kind):
                self.assertIsNotNone(self.measured(support=kind).support)
                self.assertIsNone(self.measured(support=kind,break_at=9).support)
                self.assertIsNone(self.measured(support=kind,stop_spin=7).support)
        self.assertIsNone(self.measured().support)

    def test_different_driver_demands_do_not_prove_a_repeat(self):
        a = dict(lap=2,other=(3,52.,None),entry=41.,temp=25.,fuel=35.,
                 support=self.measured(support='correct').support)
        self.assertTrue(similar_exit(a,dict(a,lap=3),4200.))
        b = dict(a,lap=3,support=self.measured(pedal=.7,support='correct').support)
        self.assertFalse(similar_exit(a,b,4200.))


class BrakeEvidenceTests(unittest.TestCase):
    def measure(self, axle, *, issue=None):
        evidence = BrakeEvidence()
        for i in range(31):
            t = i/30
            speed = 40.-3.*t
            if issue=='brief_slowdown' and i>=13:
                speed -= (i-12)*.6
            front = .8 if axle in ('front','both') else 1.
            rear = .8 if axle in ('rear','both') else 1.
            s = dict(session_time=t, speed_mps=speed, distance_pct=.3+t*.01,
                     gear=3, steering_rad=.08, throttle=0., throttle_raw=0.,
                     abs_active=False, vert_accel_mps2=9.81,
                     LF_wheel_speed=front*speed, RF_wheel_speed=front*speed,
                     LR_wheel_speed=rear*speed, RR_wheel_speed=rear*speed)
            if issue=='foot' and 8<=i<=14:
                s['throttle_raw']=.4
            if issue=='missing_pedal' and i==14:
                s['throttle_raw']=None
            if issue=='lone_rear' and 8<=i<=14:
                s['LR_wheel_speed']=.78*speed
            counter = axle=='rear' and (i==10 if issue=='brief_correction' else 7<=i<=15)
            evidence.observe(s,True,.65,counter)
        return evidence.action()

    def test_a_brief_anomaly_is_not_independent_support_for_a_change(self):
        for axle, expected in [('rear','forward'), ('front','rearward'), ('both','abs')]:
            with self.subTest(axle=axle):
                self.assertEqual(self.measure(axle),expected)
                issue='brief_correction' if axle=='rear' else 'brief_slowdown'
                self.assertIsNone(self.measure(axle,issue=issue))

    def test_conflicting_wheel_or_pedal_input_cannot_select_a_bias_direction(self):
        for issue in ('foot','missing_pedal','lone_rear'):
            with self.subTest(issue=issue):
                self.assertIsNone(self.measure('front',issue=issue))


class LmuPassageTests(unittest.TestCase):
    def setUp(self):
        self.log = ControlTrialDiagnostics()
        self.advisor = ControlAdvisor(self.log)
        self.log.observe('run',{'game':'lmu'},'Practice',0.)
        self.index = 0

    def tick(self, **changes):
        self.index += 1
        t = self.index/10
        row = sample(t,.05+self.index*.001)
        row.update(incidents=None, gear=3, tc_setting=7, tc_active=False,
                   lmu_lap_invalidated=False,lmu_count_lap_flag=2,lmu_last_impact_et=None,
                   lmu_parts_detached=False,lmu_overheating=False,lmu_telemetry_sample_time=t,
                   lmu_scoring_sample_time=t-.04,lmu_scoring_held=False,input_fresh=True)
        row.update(changes)
        self.advisor.ingest(row, identity={'game':'lmu'})
        return t

    def exit(self, change=None):
        self.tick()
        for i in range(10):
            fields = dict(throttle=.9 if i<8 else .65, tc_active=i<6, speed_mps=40.+.04*i)
            if i==4 and change:
                fields.update(change)
            self.tick(**fields)
        self.tick()

    def test_integrates_active_only_in_power_and_reports_no_map_direction(self):
        self.tick(tc_active=True)
        for _ in range(3):
            self.exit()
        view=self.advisor.view()
        self.assertAlmostEqual(view['power_s'], 3.)
        self.assertAlmostEqual(view['tc_s'], 1.8)
        self.assertEqual(view['tc_duty_pct'],60)
        self.assertTrue(all(p['tc_lift'] and p['tc_slow'] for p in view['passes']))
        item, = view['advice']
        self.assertEqual((item['control'],item['action'],item['call']),('tc','observe',None))
        self.assertIn('1.8초',item['text'])
        self.assertEqual(item['observation'], '가속 시간의 60% 작동')
        self.assertTrue(item['screen_only'])
        self.assertEqual(self.log.pending()[0][-1]['paths']['tc']['general_pass'],3)

    def test_partial_flag_coverage_and_single_frame_spikes_cannot_propose_a_change(self):
        for _ in range(3):
            self.exit({'tc_active':None})
        v = self.advisor.view()
        self.assertIsNone(v['tc_duty_pct'])
        self.assertFalse(v['advice'])
        self.advisor.reset()
        for _ in range(3):
            self.tick()
            for i in range(10):
                self.tick(throttle=.9, tc_active=i==5)
            self.tick()
        v = self.advisor.view()
        self.assertEqual(v['tc_duty_pct'],10)
        self.assertFalse(v['advice'])

    def test_no_fabricated_incidents_or_traffic_clearance(self):
        for changed in (dict(traffic_context='UNKNOWN'),dict(traffic_context='TRAFFIC_PRESENT'),
                        dict(car_left_right=0),dict(lmu_count_lap_flag=None),dict(lmu_lap_invalidated=None),
                        dict(input_held=True),dict(input_fresh=False),dict(input_after_gap=True),
                        dict(lmu_scoring_held=True),dict(lmu_scoring_sample_time=0.),
                        dict(lmu_parts_detached=True),dict(lmu_overheating=True),
                        dict(lmu_telemetry_sample_time=None),dict(lmu_lap_invalidated=True)):
            with self.subTest(changed=changed):
                self.advisor.reset()
                self.exit(changed)
                self.assertFalse(self.advisor.passes)
        status=self.log.pending()[0][-1]['paths']['tc']
        self.assertGreater(status['traffic'],0)
        self.assertGreater(status['gap'],0)

    def test_delayed_verdict_removes_only_the_affected_pass_or_lap(self):
        self.exit()
        self.exit()
        self.assertEqual(len(self.advisor.passes),2)
        self.tick(lmu_last_impact_et=.4)
        self.assertEqual(len(self.advisor.passes),1)
        self.tick(lmu_lap_invalidated=True)
        self.assertFalse(self.advisor.passes)

    def test_same_clock_verdict_only_withdraws_evidence(self):
        from live_telemetry import LiveTelemetry
        live = LiveTelemetry(clock=lambda:1.)
        self.addCleanup(live.driving_learning.close)
        fixture = sample(3.6,.086)
        fixture.update(lmu_telemetry_sample_time=3.6, lmu_telemetry_updated=True,session_num=1)
        identity = dict(game='lmu',car_path='car',track_id='track')
        live.ingest(identity,fixture)
        for _ in range(3):
            self.exit()
        live.controls=self.advisor
        before = self.advisor.view()
        item, = before['advice']
        live.control_recommendations.present(item,1.)
        self.assertTrue(live.control_recommendations.active)
        before_count = len(live.samples)
        same = dict(fixture,lmu_telemetry_updated=False,lmu_scoring_updated=True,lmu_last_impact_et=.4)
        live.ingest(identity,same)
        self.assertEqual(len(live.samples),before_count)
        self.assertEqual(len(self.advisor.view()['passes']),2)
        self.assertFalse(self.advisor.view()['ready'])
        self.assertIsNone(live.control_recommendations.active)
        live.ingest(identity,dict(same,lmu_lap_invalidated=True))
        self.assertFalse(self.advisor.view()['passes'])
        live.ingest(identity,fixture)
        self.assertFalse(self.advisor.view()['passes'])

    def test_no_authority_from_lmu_flags_on_an_iracing_sample(self):
        self.assertFalse(self.advisor._pass_known(dict(sample(),incidents=None,lmu_count_lap_flag=2,
                         lmu_lap_invalidated=False,lmu_telemetry_sample_time=0.)))
