"""Report preparation must remain current across audio and storage awaits."""
import asyncio
import os
import unittest
from unittest.mock import patch

import test_race_engineer as fixture
from voice_coach import ReportRequest


class ReportDeliveryBoundaryTests(unittest.TestCase):
    setUp = fixture.PitWallIntegrationTests.setUp

    def report(self):
        return asyncio.run(self.coach.report(ReportRequest()))['report']

    def test_changed_public_voice_does_not_reuse_prepared_report(self):
        with patch.dict(os.environ, IRACING_TTS_STRATEGY_VOICE='voice-a'):
            first = self.report()
            os.environ['IRACING_TTS_STRATEGY_VOICE'] = 'voice-b'
            second = self.report()
        self.assertNotEqual(first['note']['id'], second['note']['id'])
        self.assertEqual(self.speech.synthesize.call_count, 2)
        self.assertFalse(self.coach.acknowledge_report(first['note']['id'])['accepted'])

    def test_public_voice_change_during_audio_withdraws_report(self):
        def synthesize(*args, **kwargs):
            os.environ['IRACING_TTS_STRATEGY_VOICE'] = 'voice-b'
            return 'old-voice'
        with patch.dict(os.environ, IRACING_TTS_STRATEGY_VOICE='voice-a'):
            self.speech.synthesize.side_effect = synthesize
            self.assertIsNone(self.report())
        self.assertEqual(self.store.list(), [])

    def test_unrelated_voice_change_preserves_prepared_report(self):
        with patch.dict(os.environ, IRACING_TTS_RACE_VOICE='voice-a'):
            first = self.report()
            os.environ['IRACING_TTS_RACE_VOICE'] = 'voice-b'
            second = self.report()
        self.assertEqual(first['note']['id'], second['note']['id'])
        self.speech.synthesize.assert_called_once()

    def during_save(self, change):
        save = self.store.save
        def delayed(*args, **kwargs):
            note = save(*args, **kwargs)
            change()
            return note
        with patch.object(self.store, 'save', side_effect=delayed):
            return self.report()

    def test_voice_change_while_saving_withdraws_audio(self):
        with patch.dict(os.environ, IRACING_TTS_STRATEGY_VOICE='voice-a'):
            result = self.during_save(lambda: os.environ.update(IRACING_TTS_STRATEGY_VOICE='voice-b'))
        self.assertIsNone(result)
        self.assertIsNone(self.coach.pending_report)

    def test_new_run_while_saving_cannot_publish_old_report(self):
        result = self.during_save(lambda: self.live.ingest({'track_id': '99', 'car_id': '2'},
            {**self.sample, 'session_time': 1}, self.race))
        self.assertIsNone(result)
        self.assertIsNone(self.coach.pending_report)

    def test_refueling_while_saving_cannot_publish_old_fuel_advice(self):
        result = self.during_save(lambda: self.live.ingest({'track_id': '1', 'car_id': '2'},
            {**self.sample, 'session_time': 101, 'fuel_l': 30}, self.race))
        self.assertIsNone(result)
        self.assertIsNone(self.coach.pending_report)

    def test_delayed_storage_past_report_freshness_is_withdrawn(self):
        result = self.during_save(lambda: self.live.ingest({'track_id': '1', 'car_id': '2'},
            {**self.sample, 'session_time': 116}, self.race))
        self.assertIsNone(result)
        self.assertIsNone(self.coach.pending_report)

    def test_pack_change_while_saving_withdraws_audio(self):
        result = self.during_save(lambda: self.coach.custom_packs.selections.update(strategy='synthetic-pack@1'))
        self.assertIsNone(result)
        self.assertIsNone(self.coach.pending_report)

    def test_text_only_report_is_not_discarded_by_voice_change(self):
        with patch.dict(os.environ, IRACING_TTS_STRATEGY_VOICE='voice-a'):
            first = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
            os.environ['IRACING_TTS_STRATEGY_VOICE'] = 'voice-b'
            second = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
        self.assertEqual(first['note']['id'], second['note']['id'])
        self.speech.synthesize.assert_not_called()

    def test_blocked_fuel_report_is_not_consumed_and_updates_after_three_quarters(self):
        def at(distance, stamp):
            self.live.ingest({'track_id': '1', 'car_id': '2'},
                {**self.sample, 'session_time': stamp, 'distance_pct': distance, 'fuel_l': 1}, self.race)
            return asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
        early = at(.74, 101)
        self.assertEqual(early['note']['context']['report_key'], 'fuel_critical')
        self.assertNotIn('fuel_critical', self.live.pit_wall.reported)
        late = at(.76, 102)
        self.assertEqual(late['note']['context']['report_key'], 'fuel_critical')
        self.assertNotEqual(early['note']['id'], late['note']['id'])
        self.assertNotEqual(early['spoken_text'], late['spoken_text'])
        self.assertFalse(self.coach.acknowledge_report(early['note']['id'])['accepted'])
        self.assertTrue(self.coach.acknowledge_report(late['note']['id'])['accepted'])


if __name__ == '__main__':
    unittest.main()
