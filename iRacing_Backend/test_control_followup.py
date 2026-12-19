"""After a manual adjustment, only the next independently comparable passage counts."""
from copy import deepcopy
import unittest

from control_followup import ControlFollowup
from session_health import ControlTrialDiagnostics
from test_voice_m5_m6 import sample


class FollowupTests(unittest.TestCase):
    def setUp(self):
        self.log = ControlTrialDiagnostics()
        self.log.observe('run',dict(game='iracing',car_path='mclaren720sgt3'),'Practice',0.)
        self.f = ControlFollowup()
        self.s = dict(sample(), setup_fixed=False)
        self.card=dict(id='trial',control='tc',corner='C1',lap=2,level='B',
                       initial=4,target=5,entry=.2,expires_at=15.)
        self.before=dict(window='C1',lap=1,controls=dict(tc=4,abs=3,brake_bias=52.),
                         mechanical=('setup',),condition=(40.,25.,0,1),fuel=40.,temp=25.,
                         entry=40.,unchanged=True,engaged={'tc','abs','brake_bias'},
                         power_input=(310.,40.,3,.9),
                         measured={'tc','abs','brake_bias'},
                         metrics=dict(time_s=4.,time_error_s=.05,end_speed=130.,
                                      corrections=1,lift=.2,spin_s=.6,lock_s=0.))
        self.after=deepcopy(self.before)
        self.after.update(lap=2,fuel=37.,condition=(37.,25.,0,1))
        self.after['controls']['tc']=5
        self.f.begin(self.card,self.s,self.before)

    def tick(self,t,**changes):
        self.s.update(changes,session_time=t)
        return self.f.observe(self.s,t,self.log)

    def apply(self):
        self.assertIsNone(self.tick(.05,tc_setting=5))
        self.assertFalse(self.f.current['applied'])
        self.assertEqual(self.tick(.1),('tc',(4,5,'C1')))
        self.s['lap_number']=2

    def totals(self):
        return self.log.pending()[0][-1]['paths']['tc']

    def test_manual_toggle_and_unmatched_inputs_are_not_effects(self):
        for change in (dict(tc_setting=6),dict(tc_setting=5,abs_setting=4),
                       dict(incidents=1),dict(setup_fixed=None),dict(input_after_gap=True),
                       dict(tc_setting_2=2),dict(track_wetness=2),dict(tire_set_id=4),
                       dict(front_arb_raw=2),dict(rear_arb_raw=7),dict(rear_wing=3),
                       dict(pressure_lf=165.),dict(pressure_rr=168.)):
            with self.subTest(change=change):
                self.setUp()
                self.tick(.05,**change)
                self.assertIsNone(self.f.current)
                self.assertEqual(self.totals(),dict(inconclusive=1))
        self.setUp()
        self.tick(.05,tc_setting=5)
        self.tick(.1,tc_setting=4)
        self.tick(.15,lap_number=2,distance_pct=.2)
        self.assertNotIn('applied',self.totals())

    def test_repeated_clock_with_a_held_or_changed_input_cannot_bridge_confirmation(self):
        for change in (dict(input_held=True),dict(abs_setting=4)):
            with self.subTest(change=change):
                self.setUp()
                self.tick(.05,tc_setting=5)
                self.tick(.05,**change)
                self.tick(.1,input_held=False,abs_setting=3)
                self.assertEqual(self.totals(),dict(inconclusive=1))

    def test_a_different_application_point_or_gear_is_not_a_trial_result(self):
        for power in (None,(345.,40.,3,.9),(310.,37.,3,.9),(310.,40.,2,.9),(310.,40.,3,.6)):
            with self.subTest(power=power):
                self.setUp()
                self.apply()
                self.after['power_input']=power
                self.after['metrics']['end_speed']=123.
                self.f.passage(self.after,self.s,.2,self.log)
                self.assertEqual(self.totals(),dict(applied=1,inconclusive=1))
                self.assertIsNone(self.f.notice)

    def test_abs_recheck_uses_equal_speed_distance_and_stops_even_on_a_faster_exit(self):
        from test_abs_efficiency import Feed
        for duration, expected in ((3.4,'worse'),(3.,'recheck'),(None,'inconclusive')):
            with self.subTest(duration=duration):
                self.setUp()
                feed=Feed()
                feed.passage(1)
                self.before.update(profile=feed.advisor.brake_profile(1,'C1'),
                                   brake_input=(500.,60.,3,.6))
                self.after=deepcopy(self.before)
                self.after.update(lap=2,profile=None)
                if duration:
                    feed.passage(2,duration=duration)
                    self.after['profile']=feed.advisor.brake_profile(2,'C1')
                self.after['controls']['abs']=4
                self.after['metrics'].update(time_s=3.8,end_speed=135.)
                self.f=ControlFollowup()
                self.f.begin(dict(self.card,control='abs',initial=3,target=4),self.s,self.before)
                self.tick(.05,abs_setting=4)
                self.tick(.1,lap_number=2)
                self.f.passage(self.after,self.s,.15,self.log)
                result=self.log.pending()[0][-1]['paths']['abs']
                self.assertEqual(result,{'applied':1,expected:1})
                self.assertEqual(bool(self.f.notice),expected=='worse')

    def test_ignore_other_corners_and_reject_incomplete_or_late_remeasurement(self):
        for change in (dict(lap=3),dict(unchanged=False),dict(measured=set()),dict(fuel=22.),
                       dict(condition=(37.,25.,1,5)),dict(mechanical=('different',))):
            with self.subTest(change=change):
                self.setUp()
                self.apply()
                self.f.passage(dict(self.after,window='C2'),self.s,.2,self.log)
                self.assertTrue(self.f.current)
                self.f.passage(dict(self.after,**change),self.s,.3,self.log)
                self.assertEqual(self.totals(),dict(applied=1,inconclusive=1))

    def test_bias_recheck_measures_the_axle_before_the_geometric_corner_entry(self):
        # A 100 m early brake can be complete before the corner's lock_s
        # accumulator starts. Faster exit cannot excuse moving slip to the rear.
        for axle, distance, outcome in (('rear',52.,'worse'), (None,62.,'worse'),
                                        ('front',52.,'recheck'), (None,52.,'no_repeat')):
            with self.subTest(axle=axle, distance=distance):
                self.setUp()
                self.before['braking']=dict(onset_m=500.,speed=200.,pedal=.6,gear=4,
                                            axle='front',distance=56.)
                self.after['controls'].update(tc=4, brake_bias=51.8)
                self.after['braking']=dict(self.before['braking'],axle=axle,distance=distance)
                self.after['metrics'].update(time_s=3.7,end_speed=135.)
                self.f=ControlFollowup()
                self.f.begin(dict(self.card,control='brake_bias',initial=52.,target=51.8),
                             self.s,self.before)
                self.tick(.05,brake_bias=51.8)
                self.tick(.1,lap_number=2)
                self.f.passage(self.after,self.s,.15,self.log)
                result=self.log.pending()[0][-1]['paths']['brake_bias']
                self.assertEqual(result,{'applied':1,outcome:1})
                self.assertEqual(bool(self.f.notice),outcome=='worse')

    def test_improvement_is_not_a_confirmed_setting_or_a_direction_reversal(self):
        self.apply()
        self.after['metrics'].update(time_s=3.95,spin_s=.1)
        self.f.passage(self.after,self.s,.2,self.log)
        self.assertEqual(self.totals(),dict(applied=1,no_repeat=1))
        self.assertIsNone(self.f.current)
        self.assertIsNone(self.f.notice)

    def test_slower_exit_stops_trial_and_blocks_alternation(self):
        self.apply()
        self.after['metrics'].update(spin_s=0.,end_speed=126.)
        self.f.passage(self.after,self.s,.2,self.log)
        self.assertEqual(self.totals(),dict(applied=1,worse=1))
        self.assertEqual((self.f.notice['action'],self.f.notice['target']),('stop',4))
        self.f.begin(dict(self.card,initial=5,target=4,lap=3),self.s,self.after)
        self.assertIsNone(self.f.current)
        self.tick(.3,tire_compound=1)
        self.assertIsNone(self.f.notice)

    def test_second_proposal_cannot_overwrite_an_unfinished_trial(self):
        self.f.begin(dict(self.card,control='abs',initial=3,target=4),self.s,self.after)
        self.assertEqual(self.f.current['control'],'tc')
