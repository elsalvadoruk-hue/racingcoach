"""Transport real driving intent without hiding stale or unknown SDK state."""
import unittest
from types import SimpleNamespace
from live_telemetry import LiveTelemetry


class SpotterLinkStateTests(unittest.TestCase):
    def test_lightweight_source_health_observes_actual_freshness_without_building_radio_context(self):
        from unittest.mock import Mock
        now=[10.]
        live=LiveTelemetry(clock=lambda:now[0])
        self.addCleanup(live.driving_learning.close)
        live.state='CONNECTED';live.game='iracing';live.run_id='fixture-run'
        live.samples.append({'wall_time':9.98,'session_time':20.,'on_track':True,'is_replay':False})
        live._note_link('DRIVING',SimpleNamespace(game='iracing'))
        live.context=Mock(side_effect=AssertionError('A health read must not build a coaching context'))
        live.radio.view=Mock(side_effect=AssertionError('A health read must not rebuild radio queues'))
        result=live.spotter_link_health()
        self.assertTrue(result['connected']);self.assertEqual(result['link_state'],'DRIVING')
        self.assertAlmostEqual(result['sample_age_s'],.02)
        now[0]=10.6
        self.assertFalse(live.spotter_link_health()['connected'])
        now[0]=9.9
        self.assertFalse(live.spotter_link_health()['connected'])
        self.assertIsNone(live.spotter_link_health()['sample_age_s'])

    def test_fresh_explicit_offtrack_is_sent_before_publish_filter(self):
        now=[10.]
        live=LiveTelemetry(clock=lambda:now[0])
        self.addCleanup(live.driving_learning.close)
        live._note_link('OFF_TRACK',SimpleNamespace(game='iracing'))
        seen=[]
        result=live.spotter_status(should_publish=lambda frame:seen.append(frame.get('link_state')) or True)
        self.assertEqual(seen,['OFF_TRACK'])
        self.assertEqual(result['link_state'],'OFF_TRACK')
        now[0]+=1.1
        self.assertIsNone(live.spotter_status()['link_state'])

    def test_same_state_updates_freshness_and_clock_rewind_is_unknown(self):
        now=[10.]
        live=LiveTelemetry(clock=lambda:now[0])
        self.addCleanup(live.driving_learning.close)
        sdk=SimpleNamespace(game='iracing')
        live._note_link('REPLAY',sdk)
        now[0]+=2
        live._note_link('REPLAY',sdk)
        self.assertEqual(live.spotter_status()['link_state'],'REPLAY')
        now[0]-=1
        self.assertIsNone(live.spotter_status()['link_state'])
        live._note_link('DRIVING',sdk)
        self.assertEqual(live.spotter_status()['link_state'],'DRIVING')

    def test_unknown_link_is_never_declared_expected_pause(self):
        live=LiveTelemetry(clock=lambda:10.)
        self.addCleanup(live.driving_learning.close)
        for state in ('UNKNOWN',None,'BROKEN'):
            live._note_link(state,SimpleNamespace(game='iracing'))
            self.assertIsNone(live.spotter_status()['link_state'])


if __name__=='__main__':
    unittest.main()
