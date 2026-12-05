"""Legacy corner focus arbitration and elapsed public-view expiry."""
import unittest
from unittest.mock import patch

from driving_service import DrivingLearningService
from live_telemetry import LiveTelemetry
from test_slip_four_coaching import action_fixture
from test_slip_practical_coaching import NOW


class FourFocusTests(unittest.TestCase):
    def prepared(self):
        coach,shadow,producer,rows,safety,current=action_fixture('throttle_later')
        service=DrivingLearningService()
        self.addCleanup(service.close)
        service.ingest(current[0],current[1],current[2],list(producer.corners.values()),1000.,NOW)
        service.slip_coaching=coach
        return service,shadow,safety

    def test_exact_legacy_throttle_focus_conflict_and_expiry(self):
        service,_,_=self.prepared()
        self.assertTrue(service.corner_conflicts('C1','throttle_late',NOW))
        self.assertFalse(service.corner_conflicts('C2','throttle_late',NOW))
        self.assertFalse(service.corner_conflicts('C1','brake_early',NOW))
        self.assertFalse(service.corner_conflicts('C1','throttle_late',NOW+1.1))

    def test_real_radio_rechecks_queued_legacy_focus(self):
        service,shadow,safety=self.prepared()
        live=LiveTelemetry(clock=lambda:NOW)
        live.driving_learning.close()
        live.driving_learning=service
        radio=live.radio
        radio.run_id='ordinary-run';radio.last_sample=NOW;radio.corner_revision=1
        radio.latest=dict(service.current[1],distance_pct=.1)
        event=dict(condition=('corner_ahead',(.3,.01,1,'C1','throttle_late')),
                   expires_at=NOW+10,not_before=0,run_id='ordinary-run',key='corner_focus')
        self.assertFalse(radio.valid(event,NOW))
        shadow.generation+=1
        service.slip_coaching.observe(shadow,safety)
        self.assertTrue(radio.valid(event,NOW))

    def test_public_view_uses_elapsed_time_and_never_exposes_source_rows(self):
        service,_,_=self.prepared()
        with patch('driving_service.time.time',return_value=NOW):
            values=service.view()['slip_coaching']['observed_candidates']
        self.assertEqual(values[0]['action'],'throttle_later')
        self.assertNotIn('support',values[0])
        with patch('driving_service.time.time',return_value=NOW+1.1):
            self.assertEqual(service.view()['slip_coaching']['observed_candidates'],[])


if __name__=='__main__':unittest.main()
