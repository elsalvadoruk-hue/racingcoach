"""LMU scoring-only updates can withdraw evidence without advancing telemetry."""
import unittest
from unittest.mock import patch

import test_lap_radio_audio as audio
from lap_radio_audio import LapRadioAudio
from live_telemetry import LiveTelemetry
from test_dual_hazard import scoring
from test_first_lap_audio import STEPS, metadata, point


class ScoringDeltaTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.]
        self.live = LiveTelemetry(clock=lambda: self.now[0])
        self.addCleanup(self.live.stop)
        self.identity = {'game': 'lmu', 'track_path': 'simulated', 'car_path': 'test'}

    def tick(self, s, row=None, dt=.1):
        self.now[0] += dt
        self.live.ingest(self.identity, s, row)
        self.s = s
        self.radio = self.live.radio
        return self.radio.view(self.now[0])['events']

    def repeat(self, **changes):
        before = (self.radio.last_sample, self.radio.metadata_at, self.radio.serial,
                  len(self.live.samples), [dict(l) for l in self.radio.laps], self.live.samples[-1]['wall_time'])
        with patch.object(self.live, '_track_fuel') as fuel, patch.object(self.radio, 'ingest') as ingest:
            events = self.tick(dict(self.s, lmu_scoring_updated=True, **changes), dt=.03)
            fuel.assert_not_called()
            ingest.assert_not_called()
        self.assertEqual(before, (self.radio.last_sample, self.radio.metadata_at, self.radio.serial,
                         len(self.live.samples), list(self.radio.laps), self.live.samples[-1]['wall_time']))
        return events

    def finish(self, best=False, delayed=False):
        for i in range(-2, 24 if delayed else 3):
            s = point(STEPS+i, lap_last_s=101. if i < 0 else 100.,
                      lap_best_s=(101. if i < 0 else 100.) if best else 99.,
                      lmu_count_lap_flag=2, lmu_lap_invalidated=False)
            row = dict(metadata(s), game=self.identity['game'], session_type='Practice',
                       position_source='OBSERVED', position_age_s=0.)
            row['cars'][0]['last_lap_s'] = s['lap_last_s']
            events = self.tick(s, row)
        event, = [e for e in events if e.get('lap_delivery_key')]
        self.assertEqual(bool(event.get('deferred_lap')), delayed)
        return event

    def revoked(self, event):
        self.assertIsNone(self.radio.get(event['id'], self.now[0]))
        self.assertNotIn(event['id'], [e['id'] for e in self.radio.view(self.now[0])['events']])
        self.assertNotIn(event['id'], [e['id'] for e in self.radio.pending])

    def test_same_et_correction_during_prepared_render(self):
        f = audio.LapRadioAudioTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.addCleanup(f.live.stop)
        self.live, self.now = f.live, f.now
        f.pack()
        f.pieces(f.wording('lap_time', 100.))
        event = self.finish()
        original = LapRadioAudio.rendition

        def correct(source, index):
            take = original(source, index)
            self.repeat(lap_last_s=105.)
            return take

        with patch.object(LapRadioAudio, 'rendition', correct):
            result = f.render(event, params={'prepared': 1})
        self.assertEqual(self.s['lap_last_s'], 105.)
        self.assertIsNone(result['event'])
        self.revoked(event)
        self.assertIsNone(self.radio.deferred_lap)

    def test_same_et_withdrawal_including_promoted_and_best(self):
        for delayed in (False, True):
            for delta in (dict(lap_last_s=105.), dict(lap_last_s=None), dict(lap_completed=0),
                          dict(lap_best_s=99.), dict(lmu_lap_invalidated=True),
                          dict(lmu_count_lap_flag=0), dict(lmu_count_lap_flag=1)):
                with self.subTest(delayed=delayed, delta=delta):
                    self.identity['track_path'] += 'x'
                    event = self.finish(best=True, delayed=delayed)
                    previous = self.s
                    self.repeat(**delta)
                    self.revoked(event)
                    self.assertIsNone(self.radio.deferred_lap)
                    self.tick(dict(previous, session_time=previous['session_time']+.1))
                    self.revoked(event)

    def test_identical_scoring_and_iracing_stay_unchanged(self):
        for game in ('lmu', 'iracing'):
            self.identity['game'] = game
            event = self.finish()
            self.repeat(lap_last_s=100. if game == 'lmu' else 105.)
            self.assertIsNotNone(self.radio.get(event['id'], self.now[0]))
            self.assertEqual(self.radio.view(self.now[0])['lap_window']['immediate_id'], event['id'])
            self.assertFalse(self.radio.view(self.radio.last_sample+.5)['connected'])

    def test_advancing_invalidation_cannot_revive_original_id(self):
        for delta in (dict(lap_last_s=105.), dict(lmu_count_lap_flag=1), dict(lmu_lap_invalidated=True)):
            self.identity['track_path'] += 'x'
            event = self.finish()
            self.repeat(lap_best_s=98.)
            self.assertIsNotNone(self.radio.get(event['id'], self.now[0]))
            original = self.s
            self.tick(dict(original, session_time=original['session_time']+.1, **delta))
            self.tick(dict(original, session_time=original['session_time']+.2))
            self.revoked(event)
            self.assertIsNone(self.radio.deferred_lap)

    def test_equal_et_caution_cannot_grant_or_restore_lap_safety(self):
        for flag in (8, 0x4000, 0x10):
            self.identity['track_path'] += 'x'
            event = self.finish()
            green = self.s
            for flags in (flag, green['session_flags']):
                self.repeat(session_flags=flags)
                self.assertFalse(self.radio.view(self.now[0])['lap_window']['immediate_safe'])
                self.assertIsNone(self.radio.get(event['id'], self.now[0]))
            self.tick(dict(green, session_time=green['session_time']+.1))
            self.assertTrue(self.radio.view(self.now[0])['lap_window']['immediate_safe'])

    def test_equal_et_caution_preserves_next_advancing_warning(self):
        self.finish()
        self.repeat(session_flags=0x4000)
        events = self.tick(dict(self.s, session_time=self.s['session_time']+.1))
        self.assertEqual(sum(e['key'] == 'caution' for e in events), 1)

    def pace_lap(self, lap, seconds):
        return self.tick(point(lap * STEPS, lap_last_s=seconds, lap_best_s=89.,
                               lmu_count_lap_flag=2, lmu_lap_invalidated=False))

    def consistent(self):
        self.identity['track_path'] += 'x'
        for lap, seconds in enumerate((None, 90.3, 90.2, 90.1)):
            self.pace_lap(lap, seconds)
        event, = [e for e in self.radio.pending if e['key'] == 'consistent']
        self.assertIn('0.2초', event['text'])
        return event

    def test_consistent_withdrawn_on_same_lap_correction(self):
        for duplicate in (True, False):
            for delta in (dict(lap_last_s=95.), dict(lap_last_s=None), dict(lmu_lap_invalidated=True),
                          dict(lmu_count_lap_flag=0), dict(lmu_count_lap_flag=1)):
                with self.subTest(duplicate=duplicate, delta=delta):
                    event = self.consistent()
                    original = self.s
                    if duplicate:
                        self.repeat(**delta)
                    else:
                        self.tick(dict(original, session_time=original['session_time']+.1, **delta))
                    self.revoked(event)
                    for i in range(1, 17):
                        self.tick(dict(original, session_time=original['session_time']+i*.4), dt=.4)
                    self.revoked(event)
                    self.pace_lap(4, 92.)
                    self.assertEqual([l['lap'] for l in self.radio.laps], [1, 2, 4])
                    self.assertEqual(list(self.radio.dry_laps), [90.3, 90.2, 92.])

    def test_score_only_count_revision_withdraws_old_spread(self):
        for count in (2, None, 4):
            with self.subTest(count=count):
                event = self.consistent()
                for i in range(16):
                    self.tick(dict(self.s, session_time=self.s['session_time'] + .4), dt=.4)
                self.assertIsNotNone(self.radio.get(event['id'], self.now[0]))
                self.repeat(lap_completed=count)
                self.revoked(event)
                if count == 2:
                    self.pace_lap(4, 92.)
                    self.assertEqual([l['lap'] for l in self.radio.laps], [1, 2, 4])

    def test_consistent_identical_best_only_and_iracing(self):
        for game in ('lmu', 'iracing'):
            self.identity['game'] = game
            event = self.consistent()
            self.repeat(lap_last_s=90.1 if game == 'lmu' else 95.)
            self.repeat(lap_best_s=88.)
            for _ in range(16):
                self.tick(dict(self.s, session_time=self.s['session_time']+.4), dt=.4)
            self.assertIsNotNone(self.radio.get(event['id'], self.now[0]))
            self.pace_lap(4, 92.)
            self.assertEqual([l['time'] for l in self.radio.laps], [90.3, 90.2, 90.1, 92.])

    def test_invalidated_lap_breaks_streak_until_three_new_laps(self):
        self.pace_lap(0, None)
        self.pace_lap(1, 90.3)
        self.pace_lap(2, 90.2)
        self.repeat(lmu_lap_invalidated=True)
        for lap, seconds in enumerate((90.1, 90.2, 90.3), 3):
            self.pace_lap(lap, seconds)
            self.assertEqual(any(e['key'] == 'consistent' for e in self.radio.pending), lap == 5)

    def test_corrected_time_excluded_from_next_pace_median(self):
        self.consistent()
        self.repeat(lap_last_s=95.)
        s = point(4 * STEPS, lap_last_s=92., lap_best_s=89., speech_window_s=30.)
        self.radio.ingest(s, self.live.run_id, self.now[0]+.1, game='lmu')
        event, = [e for e in self.radio.pending if e['key'] == 'lap_time']
        self.assertNotIn('중앙 기록', event['text'])

    def test_revoked_wet_lap_does_not_remove_dry_time_or_count_for_incidents(self):
        self.pace_lap(0, None)
        self.pace_lap(1, 90.3)
        self.tick(point(2 * STEPS, lap_last_s=90.2, lap_best_s=89., track_wetness=4))
        self.repeat(lmu_count_lap_flag=1)
        self.tick(dict(self.s, session_time=self.s['session_time']+.1, incidents=4))
        self.assertEqual(list(self.radio.dry_laps), [90.3])
        self.assertFalse(any(e['key'] == 'incident_coaching' for e in self.radio.pending))

    def race(self, i, held=False):
        s = point(i, class_position=4 if i == 0 else 3, lmu_scoring_held=held)
        return [e for e in self.tick(s, dict(game='lmu', session_type='Race',
                position_source='HELD' if held else 'OBSERVED')) if e['key'] == 'position']

    def test_held_breaks_settle_until_five_fresh_seconds(self):
        for i in range(53):
            self.assertFalse(self.race(i, held=i >= 32))
        for i in range(53, 103):
            self.assertFalse(self.race(i))
        self.assertTrue(self.race(103))

    def test_held_withdraws_queued_position(self):
        for duplicate in (True, False):
            self.identity['track_path'] += 'x'
            for i in range(53):
                events = self.race(i)
            event, = events
            if duplicate:
                self.repeat(lmu_scoring_held=True)
            else:
                self.race(53, held=True)
            self.revoked(event)
            self.assertIsNone(self.radio.position_since)
            self.assertIsNone(self.radio.current_position())

    def test_metadata_hold_cannot_be_cleared_by_duplicate_or_missing_row(self):
        for i in range(32):
            self.race(i)
        self.tick(self.s, dict(game='lmu', session_type='Race', position_source='HELD'), dt=.03)
        self.repeat(lmu_scoring_held=False)
        self.tick(point(32, class_position=3))
        self.assertIsNone(self.radio.position_since)
        self.assertIsNone(self.radio.current_position())
        self.race(33)
        self.assertEqual(self.radio.position_since, self.now[0])

    def hazard(self, surface, flags):
        for i in range(11):
            t = i / 10
            row = scoring(t, 159-35*t, flags=flags)
            row['cars'][1]['track_surface'] = surface
            events = self.tick(point(i, session_time=t, speed_mps=35., track_surface=3,
                               session_flags=flags, distance_pct=row['cars'][0]['distance_pct']),
                               row if i in (0, 10) else None)
        return next(e for e in events if e['key'].startswith('hazard_'))

    def test_held_same_et_withdraws_hazard(self):
        event = self.hazard(3, 4)
        self.repeat(lmu_scoring_held=True)
        self.revoked(event)
        self.assertFalse(self.radio.hazard.view(self.now[0]))

    def test_yellow_clear_and_full_caution_at_equal_et(self):
        for surface, flags in ((0, 4), (0, 0x400C), (3, 4), (3, 0x400C)):
            with self.subTest(surface=surface, flags=flags):
                self.identity['track_path'] += 'x'
                event = self.hazard(surface, 12)
                self.repeat(session_flags=flags)
                self.repeat(session_flags=12)
                if surface == 3 and flags == 4:
                    self.assertIsNotNone(self.radio.get(event['id'], self.now[0]))
                else:
                    self.revoked(event)
                    self.assertFalse(self.radio.hazard.view(self.now[0]))

    def test_held_same_et_withdraws_pit_box(self):
        self.live.radio.pit_box_enabled = True
        for i in range(13):
            events = self.tick(point(i, on_pit_road=i > 0, speed_mps=20., distance_pct=i*.002),
                               dict(game='lmu', player_idx=0, track_length_m=1000., pit_box_pct=.123))
        event, = [e for e in events if e['key'] == 'pit_box_100']
        self.repeat(lmu_scoring_held=True)
        self.revoked(event)
        self.assertFalse(self.radio.pit_box.view()['ready'])
