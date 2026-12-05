"""Reference timing observations, with synthetic fixtures only; no live enablement."""
from copy import deepcopy
import json
import unittest

from slip_safety import SlipSafety, SafetyIdentity, SafetyObservation
from test_slip_safety import FRONT, ZONES, sample


class ReferenceSafetyTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        self.safety = SlipSafety(clock=lambda:self.now)
        self.telemetry()

    def telemetry(self, **changes):
        self.sample = sample(self.now)
        self.sample.update(changes)
        self.safety.observe_telemetry(self.sample,run_id='run-one',game='iracing',corner_zones=ZONES,
                                      observed_at=self.now,now=self.now,traffic_context='SOLO')

    def view(self, clear=12.):
        return dict(connected=True,run_id='run-one',identity=dict(game='iracing'),_observed_at=self.now,
                    snapshot=deepcopy(self.sample),_aligned_reference=object(),
                    reference_status=dict(state='READY',coverage=0.),
                    card_window=dict(at=self.sample['session_time'],lap=self.sample['lap_number'],clear_s=clear))

    def observe(self, view=None):
        return self.safety.observe_reference(self.view() if view is None else view,game='iracing',now=self.now)

    def context(self):
        return self.safety.context('run-one','iracing',now=self.now)

    def test_actual_window_contract_connects_without_condition_score_or_live_authorization(self):
        self.assertFalse(self.context()['reference_covered'])
        self.assertTrue(self.observe())
        context=self.context()
        self.assertTrue(context['reference_covered'])
        self.assertEqual(context['reference_source'],'OVERLAY_CARD_WINDOW')
        self.assertEqual(context['reference_age_s'],0.)
        self.assertEqual(context['reference_clearance_s'],12.)
        self.assertEqual(context['next_input_s'],10.)
        self.assertFalse(context['no_question'])
        self.assertNotIn('live_enabled',context)
        json.dumps(context,allow_nan=False)

    def test_elapsed_wall_and_source_time_reduce_clearance_and_increase_age(self):
        self.observe(self.view(clear=8.5))
        self.now+=.1; self.telemetry()
        context=self.context()
        self.assertAlmostEqual(context['reference_age_s'],.1)
        self.assertAlmostEqual(context['reference_clearance_s'],8.4)
        self.assertAlmostEqual(context['next_input_s'],8.4)

    def test_same_sample_republication_does_not_refresh_age_or_extend_window(self):
        view=self.view(clear=8.5);self.observe(view)
        self.now+=.1;self.telemetry()
        self.observe(view)
        self.assertAlmostEqual(self.context()['reference_age_s'],.1)
        self.assertAlmostEqual(self.context()['reference_clearance_s'],8.4)
        changed=deepcopy(view);changed['_observed_at']=self.now;changed['card_window']['clear_s']=12.
        self.observe(changed)
        self.assertAlmostEqual(self.context()['reference_age_s'],.1)
        self.assertAlmostEqual(self.context()['reference_clearance_s'],8.4)

    def test_older_reference_does_not_replace_newer_observation(self):
        older=self.view(clear=2.);self.now+=.05;self.telemetry()
        self.observe(self.view(clear=10.))
        self.assertFalse(self.observe(older))
        self.assertEqual(self.context()['reference_clearance_s'],10.)

    def test_window_shape_clock_scope_and_source_state_require_exact_evidence(self):
        mutations=[('card_window',None),('_aligned_reference',None),('connected',False),
                   ('reference_status',{'state':'LOADING','coverage':1.}),
                   ('identity',{'game':'lmu'}),('_observed_at',101.),('_observed_at',99.)]
        for key,value in mutations:
            with self.subTest(key=key,value=value):
                view=self.view();view[key]=value
                self.assertFalse(self.observe(view))
                self.assertFalse(self.context()['reference_covered'])
        for field,value in [('at',99.),('at',float('nan')),('lap',True),('lap',2),
                            ('clear_s',True),('clear_s',-1.),('clear_s',12.01),('clear_s',10**400)]:
            with self.subTest(field=field):
                view=self.view();view['card_window'][field]=value
                self.assertFalse(self.observe(view))
                self.assertFalse(self.context()['reference_covered'])

    def test_observation_is_rejected_after_source_moves_more_than_point_two_seconds(self):
        older=self.view();self.now+=.25;self.telemetry()
        self.assertFalse(self.observe(older))
        self.assertFalse(self.context()['reference_covered'])

    def test_wrong_run_cannot_supply_or_remove_current_reference(self):
        self.observe();view=self.view();view['run_id']='old-run';view['card_window']=None
        self.assertFalse(self.observe(view))
        self.assertTrue(self.context()['reference_covered'])

    def test_missing_graph_clears_prior_measurement_and_busy_window_stays_blocked(self):
        self.observe();view=self.view();view['card_window']=None
        self.assertFalse(self.observe(view))
        self.assertFalse(self.context()['reference_covered'])
        self.assertTrue(self.observe(self.view(clear=0.)))
        self.assertFalse(self.context()['reference_covered'])
        self.assertEqual(self.context()['next_input_s'],0.)

    def test_reference_age_expires_without_new_source_while_telemetry_is_current(self):
        self.observe()
        for _ in range(41):
            self.now+=.05;self.telemetry()
        context=self.context()
        self.assertTrue(context['source_fresh'])
        self.assertFalse(context['reference_covered'])
        self.assertGreater(context['reference_age_s'],2.)
        self.assertIn('REFERENCE_WINDOW_STALE',context['unknown_reasons'])

    def test_lap_rollover_reset_rewind_and_game_switch_do_not_reuse_observation(self):
        self.observe();self.now+=.05;self.telemetry(lap_number=2)
        self.assertFalse(self.context()['reference_covered'])
        self.safety.reset();self.telemetry();self.observe();self.now-=1
        self.assertFalse(self.context()['reference_covered'])
        self.safety.reset();self.telemetry();self.observe()
        self.safety.observe_telemetry(sample(self.now),run_id='run-two',game='lmu',corner_zones=ZONES,
                                      observed_at=self.now,now=self.now)
        self.assertFalse(self.safety.context('run-two','lmu')['reference_covered'])

    def test_reference_cannot_replace_missing_current_workload_or_other_safety(self):
        self.telemetry(workload_in_s=None);self.observe()
        context=self.context()
        self.assertIsNone(context['next_input_s'])
        self.assertFalse(context['no_question'])
        self.telemetry(engine_warnings=1);self.observe()
        self.assertFalse(self.context()['no_warning'])

    def test_real_clearance_function_stops_at_coverage_gap(self):
        from test_overlay_timing import reference
        from overlay_timing import reference_clearance
        curve=reference(channel=None)
        view=self.view();view.update(track_length_m=5000.,corner_zones=[])
        view['_aligned_reference']=curve
        view['card_window']=reference_clearance(curve,view)
        self.assertTrue(self.observe(view));self.assertEqual(self.context()['reference_clearance_s'],12.)
        curve.times[(curve.distance>.31)&(curve.distance<.32)]=float('nan')
        self.now+=.05;self.telemetry();view=self.view()
        view.update(track_length_m=5000.,corner_zones=[],_aligned_reference=curve)
        view['card_window']=reference_clearance(curve,view)
        self.assertTrue(self.observe(view))
        self.assertLess(self.context()['next_input_s'],8.)


if __name__=='__main__':unittest.main()
