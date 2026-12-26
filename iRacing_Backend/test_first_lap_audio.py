"""First measured lap uses a separate bounded budget, never general warm-up."""
import copy
import importlib.util
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from radio_policy import TrackSpeechWindows
from speech_window_cache import SpeechWindowCache
import test_lap_radio_audio as prepared_assets
import test_speech_window_cache as cache_fixtures

ROOT = Path(__file__).resolve().parents[1]
STEPS, PACE = 3000, 108.7
IDENTITY = dict(game='iracing', track_path='first-lap-test', track_config='', car_path='test-gt3')


def point(index, **changes):
    pct = index % STEPS / STEPS
    turning = any(a <= pct < b for a, b in ((.12, .19), (.32, .40), (.54, .62), (.79, .86)))
    return dict(session_time=10 + index * PACE / STEPS, session_num=0,
                distance_pct=pct, lap_number=index // STEPS + 1, lap_completed=index // STEPS,
                lap_last_s=PACE if index >= STEPS else None, lap_best_s=PACE if index >= STEPS else None,
                lap_current_s=pct * PACE,
                incidents=0, on_track=True, is_replay=False, on_pit_road=False, session_state=4,
                session_flags=268698112, car_left_right=1, speed_mps=67.9727, throttle=1.,
                steering_rad=.25 if turning else .0016948, brake=.2 if turning else 0.,
                setup_fingerprint='a' * 64, tire_compound=0, track_wetness=1, declared_wet=False) | changes


def metadata(sample, traffic='CLEAR'):
    own = dict(idx=0, lap_completed=sample['lap_completed'], distance_pct=sample['distance_pct'],
               on_pit_road=sample['on_pit_road'], track_surface=3, last_lap_s=PACE, class_est_lap_s=PACE)
    cars = [own]
    if traffic == 'CLOSE':
        cars.append(dict(own, idx=1, distance_pct=(own['distance_pct'] + .002) % 1))
    elif traffic == 'UNKNOWN':
        cars.append(dict(idx=1, on_pit_road=False, track_surface=3))
    return dict(game='iracing', session_type='Offline Testing', player_idx=0,
                sample_time=sample['session_time'], cars=cars)


def train(laps=1, start=0, change=None):
    learner = TrackSpeechWindows()
    for index in range(start, laps * STEPS + 104):
        sample = point(index)
        if change:
            sample.update(change(index))
        learner.ingest(sample)
    return learner, sample


class FirstLapBudgetTests(unittest.TestCase):
    def test_complete_history_is_validated_once_but_driving_conditions_are_live(self):
        model, sample = train(laps=3)
        self.assertTrue(model.lap_ready(sample))
        with patch('radio_policy.math.isfinite', wraps=math.isfinite) as finite:
            self.assertTrue(model.lap_ready(sample, preparation=True))
            self.assertLess(finite.call_count, 20)  # not the 1,800 historical values
        for change in ({'car_left_right': 2}, {'session_flags': 8}, {'is_replay': True},
                       {'speed_mps': 1.}, {'session_time': 0.}, {'on_pit_road': True}):
            self.assertFalse(model.lap_ready(dict(sample, **change), preparation=True))
        self.assertFalse(model.lap_ready(dict(sample, brake=.5)))
        model.reset()
        self.assertFalse(model.lap_ready(sample, preparation=True))

    def test_no_edit_to_a_finished_lap_can_reuse_an_earlier_validation(self):
        model, sample = train()
        lap = model.laps[0]
        self.assertTrue(model.lap_ready(sample))
        saved = lap.pop(190)
        self.assertFalse(model.lap_ready(sample))
        lap[190] = saved
        self.assertTrue(model.lap_ready(sample))
        lap.update({190: (True, 1., 1.)})
        self.assertFalse(model.lap_ready(sample))
        lap[190] = list(saved)
        self.assertTrue(model.lap_ready(sample))
        lap[190][0] = math.nan
        self.assertIsNone(model.lap_budget(sample))

    def test_real_stream_one_lap_and_general_outputs_are_independent(self):
        model, sample = train()
        before = copy.deepcopy((model.laps, model.cells, model.rates, model.previous, model.view(sample)))
        self.assertEqual(len(model.laps[0]), 200)
        self.assertIsNone(model.view(sample)['workload_in_s'])
        raw = model._quiet_ahead(sample['distance_pct'])
        self.assertAlmostEqual(model.lap_budget(sample), min(8., max(0., raw * .8 - 1.)))
        for _ in range(10):
            model.lap_budget(sample)
        self.assertEqual(before, (model.laps, model.cells, model.rates, model.previous, model.view(sample)))

    def test_zero_partial_dirty_and_caution_history(self):
        self.assertIsNone(TrackSpeechWindows().lap_budget(point(0)))
        for name, start, change in (
            ('late195', 87, None), ('incomplete', 400, None),
            ('dirty', 0, lambda i: {'incidents': int(i >= 1000)}),
            ('caution', 0, lambda i: {'session_flags': 8 if i == 0 else 0})):
            with self.subTest(name=name):
                model, sample = train(start=start, change=change)
                self.assertIsNone(model.lap_budget(sample))
                if name == 'late195':
                    self.assertEqual(len(model.laps), 1)
                    self.assertEqual(len(model.laps[0]), 195)

    def test_any_observed_busy_fraction_stops_single_lap_lookahead(self):
        model = TrackSpeechWindows()
        at = 0.
        for cell in range(200):
            intervals = 100 if cell == 30 else 25
            for k in range(intervals):
                model.ingest(point(0, session_time=at, distance_pct=(cell + k / intervals) / 200,
                                   brake=.2 if cell == 30 and k == 50 else 0.))
                at += .02
        model.ingest(point(0, session_time=at, distance_pct=0., lap_number=2))
        for n in range(1, 142):
            sample = point(0, session_time=at + n * .1, distance_pct=n * .001, lap_number=2)
            model.ingest(sample)
        self.assertAlmostEqual(model.laps[0][30][1] / model.laps[0][30][0], .98)
        self.assertGreater(model._quiet_ahead(sample['distance_pct']), 20.)
        self.assertLess(model.lap_budget(sample), .1)

    def test_gap_needs_new_advancing_strict_pair(self):
        model, sample = train()
        gap = dict(sample, session_time=sample['session_time'] + 2., distance_pct=sample['distance_pct'] + .001)
        model.ingest(gap)
        self.assertTrue(model.rates)
        self.assertIsNone(model.lap_budget(gap))
        next_sample = dict(gap, session_time=gap['session_time'] + .1, distance_pct=gap['distance_pct'] + .001)
        model.ingest(next_sample)
        self.assertGreater(model.lap_budget(next_sample), 1.)
        for changes in ({'session_time': next_sample['session_time'] - .01}, {'distance_pct': next_sample['distance_pct'] - .01},
                        {'brake': .1}, {'brake': -1.}, {'throttle': None}, {'steering_rad': .12},
                        {'session_flags': None}, {'session_flags': 8}, {'session_state': 3}, {'car_left_right': None},
                        {'car_left_right': 2}, {'on_track': False}, {'on_pit_road': True}, {'is_replay': True},
                        {'speed_mps': 0.}, {'track_surface': 2}):
            with self.subTest(changes=changes):
                self.assertIsNone(model.lap_budget(dict(next_sample, **changes)))

    def test_wrap_may_wait_one_pair_and_second_lap_matches_general(self):
        model = TrackSpeechWindows()
        for index in range(2 * STEPS + 2):
            sample = point(index)
            model.ingest(sample)
            if index == STEPS:
                self.assertIsNone(model.lap_budget(sample))
            if index == STEPS + 1:
                self.assertGreater(model.lap_budget(sample), 1.)
        self.assertEqual(model.lap_budget(sample), min(8., max(0., model._quiet_ahead(sample['distance_pct'], brief=True) * .8 - 1.)))

    def test_invalid_recorded_duration_and_faster_current_approach_cannot_extend(self):
        model, sample = train()
        original = copy.deepcopy(model)
        before = model.lap_budget(sample)
        faster = dict(sample, session_time=sample['session_time'] + .02, distance_pct=sample['distance_pct'] + .001)
        model.ingest(faster)
        self.assertLess(model.lap_budget(faster), before)
        for duration in (0., -1., math.nan, math.inf):
            with self.subTest(duration=duration):
                broken = copy.deepcopy(original)
                _, quiet, brief = broken.laps[0][190]
                broken.laps[0][190] = (duration, quiet, brief)
                self.assertIsNone(broken.lap_budget(sample))

    def test_later_clear_branch_uses_real_streamed_history_without_returning_to_strict(self):
        archive = ROOT / 'logs/lap-time-followup-20261211/design-review/first-lap-followup/recorded-first-lap-selected.npz'
        if not archive.exists():
            self.skipTest('local recorded mechanical fixture is not shipped')
        import numpy as np
        data = np.load(archive, allow_pickle=False)
        names = [key for key in data.files if key != 'original_index']
        arrays = {key: data[key] for key in names}
        wrap = int(np.flatnonzero(data['lap_number'] > data['lap_number'][0])[0])
        period = float(data['session_time'][wrap] - data['session_time'][0])
        learner = TrackSpeechWindows()
        # Two explicit offline passes of the same original mechanical lap are a
        # continuity fixture, never two historical real laps or a joined run.
        for cycle in range(2):
            for index in range(wrap):
                sample = {key: arrays[key][index].item() for key in names}
                sample.update(session_time=sample['session_time'] + cycle * period,
                              lap_number=sample['lap_number'] + cycle, is_replay=False, car_left_right=1)
                if learner.previous and learner.previous['session_time'] == sample['session_time']:
                    continue
                learner.ingest(sample)
        for index in range(wrap, len(data['session_time'])):
            sample = {key: arrays[key][index].item() for key in names}
            sample.update(session_time=sample['session_time'] + period,
                          lap_number=sample['lap_number'] + 1, is_replay=False, car_left_right=1)
            if learner.previous and learner.previous['session_time'] == sample['session_time']:
                continue
            learner.ingest(sample)
            if abs(data['session_time'][index] - 348.9333333333) < 1e-6:
                self.assertEqual(len(learner.laps), 2)
                self.assertEqual(learner.view(sample)['workload_in_s'], 0.)
                before = copy.deepcopy((learner.laps, learner.cells, learner.rates, learner.view(sample)))
                self.assertGreater(learner.lap_budget(sample), 3.1869)
                self.assertEqual(before, (learner.laps, learner.cells, learner.rates, learner.view(sample)))
                break
        else:
            self.fail('real recorded current approach was not reached')

    def test_cache_one_never_saves_two_restores_without_accessor_mutation(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / 'windows.json'
            cache = SpeechWindowCache(path, clock=lambda: 100000.)
            try:
                model = cache_fixtures.drive_laps(TrackSpeechWindows(), cache=cache, laps=1)
                cache.flush()
                self.assertFalse(path.exists())
                cache_fixtures.drive_laps(model, cache=cache, laps=2)
                self.assertTrue(cache.flush())
                saved = path.read_bytes()
                current = cache_fixtures.point(201., .01, 3, session_state=4)
                snapshot = copy.deepcopy((model.laps, model.cells, model.rates, model.view(current)))
                model.lap_budget(current)
                self.assertEqual(snapshot, (model.laps, model.cells, model.rates, model.view(current)))
                self.assertEqual(saved, path.read_bytes())
            finally:
                cache.close()

    def test_general_measurements_match_imported_baseline_on_every_sample(self):
        path = ROOT / 'backups/lap-time-followup-20261211/before/iRacing_Backend/radio_policy.py'
        if not path.exists():
            self.skipTest('local before snapshot is not shipped')
        spec = importlib.util.spec_from_file_location('first_lap_baseline_policy', path)
        baseline = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(baseline)
        old, new = baseline.TrackSpeechWindows(), TrackSpeechWindows()
        for index in range(2 * STEPS + 104):
            sample = point(index)
            old.ingest(sample); new.ingest(sample)
            before = json.dumps(new.view(sample), sort_keys=True)
            new.lap_budget(sample)
            expected = old.view(sample)
            # This clear, synthetic run has no lateral-acceleration veto.
            # Its extra adjustment window must match the original workload
            # once two laps are learned. Compare every other field unchanged.
            if expected['speech_learned_laps'] >= 2:
                expected['control_workload_in_s'] = expected['workload_in_s']
            self.assertEqual(before, json.dumps(expected, sort_keys=True))
            self.assertEqual(before, json.dumps(new.view(sample), sort_keys=True))
            self.assertEqual((old.laps, old.cells, old.rates), (new.laps, new.cells, new.rates))


class FirstLapLiveTests(unittest.TestCase):
    def setUp(self):
        self.fixture = prepared_assets.LapRadioAudioTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        self.addCleanup(f.live.stop)
        f.live.speech_window_cache.close()
        f.live.speech_window_cache = SpeechWindowCache(Path(f.work.name) / 'windows.json')
        self.addCleanup(f.live.speech_window_cache.close)

    def test_live_first_real_timed_event_registered_numeric_preparation(self):
        f, records = self.fixture, {}
        f.pack(); f.pieces(f.wording(seconds=PACE))
        with TestClient(f.app) as client:
            for index in range(2 * STEPS + 4):
                sample = point(index)
                f.now[0] = 1000. + sample['session_time']
                f.live.ingest(IDENTITY, sample, metadata(sample))
                if index not in (STEPS + 1, STEPS + 2, 2 * STEPS + 1, 2 * STEPS + 2):
                    continue
                radio = f.live.radio.view(f.now[0]); radio.pop('traffic', None)
                events = [e for e in radio['events'] if e.get('immediate')]
                self.assertEqual(len(events), 1)
                event = events[0]
                self.assertIn('lap_delivery_key', event)
                self.assertLessEqual(event['expires_in_ms'], 2000)
                name = 'one_lap' if index < 2 * STEPS else 'two_laps'
                response = client.post(f'/api/live-coach/spotter/radio/{event["id"]}/render?prepared=1')
                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertEqual(result['event']['spoken_text'], f.wording(seconds=PACE))
                self.assertEqual(result['event']['speech_source'], 'prepared_numeric')
                self.assertEqual(result['event']['numeric_audio_missing'], False)
                self.assertEqual(result['event']['lap_content'], 'numeric_only')
                self.assertEqual(len(result['audio_timing']['part_seconds']), 1)
                self.assertTrue(radio['lap_window']['safe'])
                self.assertEqual(radio['lap_window']['single_lap'], name == 'one_lap')
                self.assertEqual(radio['speech_learned_laps'], 1 if name == 'one_lap' else 2)
                frame = dict(type='spotter', active=True, occupied=False, raw_state=1, state=1,
                             events=[], run_id=f.live.run_id, current_key=None, radio=radio,
                             sent_at=f.now[0])
                if name not in records:
                    records[name] = dict(frame=frame, render=result, preceding_frame=None)
                else:
                    records[name]['preceding_frame'] = records[name]['frame']
                    records[name]['frame'] = frame
        self.assertIsNone(records['one_lap']['frame']['radio']['workload_in_s'])
        self.assertGreater(records['one_lap']['frame']['radio']['lap_workload_in_s'], 1.)
        f.speech.synthesize.assert_not_called()
        self.assertEqual(f.store.list(), [])
        output = os.environ.get('FIRST_LAP_EVIDENCE')
        if output:
            (Path(output) / 'synthetic-live.json').write_text(json.dumps(dict(records=records,
                samples=2 * STEPS + 4, course='synthetic incident-shaped road; no workload/laps seeded',
                physical_playback=False, cloud_calls=0), ensure_ascii=False, indent=2), encoding='utf-8')

    def test_live_context_and_current_safety_fences(self):
        f = self.fixture
        for index in range(STEPS + 104):
            sample = point(index)
            f.now[0] = 1000. + sample['session_time']
            f.live.ingest(IDENTITY, sample, metadata(sample))
        original = copy.deepcopy(f.live.speech_windows)
        for name, changes, traffic in (
            ('flags_unknown', {'session_flags': None}, 'CLEAR'), ('caution', {'session_flags': 8}, 'CLEAR'),
            ('pit', {'on_pit_road': True}, 'CLEAR'), ('replay', {'is_replay': True}, 'CLEAR'),
            ('offtrack', {'on_track': False}, 'CLEAR'), ('steering', {'steering_rad': .25}, 'CLEAR'),
            ('braking', {'brake': .1}, 'CLEAR'), ('overlap', {'car_left_right': 2}, 'CLEAR'),
            ('state', {'session_state': 3}, 'CLEAR'), ('unknown', {}, 'UNKNOWN'), ('close', {}, 'CLOSE')):
            with self.subTest(name=name):
                s = dict(sample, **changes)
                f.live.radio.latest = dict(s, **original.view(s), lap_workload_in_s=original.lap_budget(s), speech_hold_s=1.)
                f.live.radio.metadata = metadata(s, traffic)
                view = f.live.radio.view(f.now[0])
                self.assertFalse(view['lap_window']['safe'] and view['lap_window']['traffic'] in ('CLEAR', 'REAR_ONLY'))
        base = f.live.radio.latest
        for absent, expected in ((True, True), (False, False)):
            s = dict(sample, workload_in_s=8., speech_hold_s=1.)
            if not absent:
                s['lap_workload_in_s'] = None
            f.live.radio.latest = s; f.live.radio.metadata = metadata(s)
            self.assertEqual(f.live.radio.view(f.now[0])['lap_window']['safe'], expected)
        f.live.radio.latest = base
        for changes in ({'setup_fingerprint': 'b' * 64}, {'setup_fingerprint': None},
                        {'track_wetness': 2}, {'tire_compound': 1}, {'session_num': 1}):
            with self.subTest(changes=changes):
                s = dict(sample, session_time=sample['session_time'] + .1, **changes)
                f.live.ingest(IDENTITY, s, metadata(s))
                self.assertIsNone(f.live.samples[-1]['lap_workload_in_s'])

    def test_each_negative_uses_real_configure_ingest_observe_and_radio(self):
        f, controls = self.fixture, {}
        cases = [
            ('zero', {}, None, 0), ('late195', {}, None, 87), ('incomplete', {}, None, 400),
            ('dirty', {}, lambda i: {'incidents': int(i >= 1000)}, 0),
            ('initial_caution', {}, lambda i: {'session_flags': 8 if i == 0 else 0}, 0),
            ('flags_unknown', {'session_flags': None}, None, 0), ('caution', {'session_flags': 8}, None, 0),
            ('pit', {'on_pit_road': True}, None, 0), ('replay', {'is_replay': True}, None, 0),
            ('unknown_pit', {'on_pit_road': None}, None, 0), ('unknown_replay', {'is_replay': None}, None, 0),
            ('unknown_track', {'on_track': None}, None, 0), ('unknown_overlap', {'car_left_right': None}, None, 0),
            ('offtrack', {'on_track': False}, None, 0), ('steering', {'steering_rad': .25}, None, 0),
            ('braking', {'brake': .1}, None, 0), ('overlap', {'car_left_right': 2}, None, 0),
            ('state', {'session_state': 3}, None, 0), ('unknown_traffic', {}, None, 0), ('close_traffic', {}, None, 0),
            ('setup', {'setup_fingerprint': 'b' * 64}, None, 0), ('unknown_setup', {'setup_fingerprint': None}, None, 0),
            ('wetness', {'track_wetness': 2}, None, 0), ('tyre', {'tire_compound': 1}, None, 0),
            ('new_session', {'session_num': 1}, None, 0), ('new_car', {}, None, 0)]
        for name, changes, history_change, start in cases:
            with self.subTest(name=name):
                identity = dict(IDENTITY, car_path='negative-' + name)
                f.live.speech_window_cache.close()
                f.live.speech_window_cache = SpeechWindowCache(Path(f.work.name) / (name + '.json'))
                self.addCleanup(f.live.speech_window_cache.close)
                indices = [0] if name == 'zero' else range(start, STEPS + 104)
                for index in indices:
                    sample = point(index, **(history_change(index) if history_change else {}))
                    f.now[0] = 1000. + sample['session_time']
                    f.live.ingest(identity, sample, metadata(sample))
                sample = dict(sample, session_time=sample['session_time'] + .05,
                              distance_pct=sample['distance_pct'] + .0004, **changes)
                if name == 'new_car':
                    identity = dict(identity, car_path='new-car')
                f.now[0] = 1000. + sample['session_time']
                traffic = 'UNKNOWN' if name == 'unknown_traffic' else 'CLOSE' if name == 'close_traffic' else 'CLEAR'
                f.live.ingest(identity, sample, metadata(sample, traffic))
                radio = f.live.radio.view(f.now[0]); radio.pop('traffic', None)
                self.assertFalse(radio['lap_window']['safe'] and radio['lap_window']['traffic'] in ('CLEAR', 'REAR_ONLY'))
                self.assertEqual(f.live.samples[-1]['lap_workload_in_s'], radio['lap_workload_in_s'])
                controls[name] = dict(frame=dict(type='spotter', active=True, occupied=False, raw_state=1,
                    state=1, events=[], run_id=f.live.run_id, current_key=None, radio=radio, sent_at=f.now[0]),
                    source_sample=sample, history_start=start, history_seeded=False)
        output = os.environ.get('FIRST_LAP_EVIDENCE')
        if output:
            (Path(output) / 'live-negatives.json').write_text(json.dumps(controls, ensure_ascii=False, indent=2), encoding='utf-8')


    def test_unlearned_finish_line_reaches_registered_prepared_audio(self):
        f = self.fixture
        f.pack()
        cases = [('iracing', 99.5, 'lap_time'), ('lmu', 135.514, 'lap_time'),
                 ('lmu', 130.228, 'personal_best')]
        records = []
        with TestClient(f.app) as client:
            for number, (game, seconds, key) in enumerate(cases):
                identity = dict(IDENTITY, game=game, track_path=f'test-{number}')
                f.pieces(f.wording(key, seconds))
                frames = []
                for i in range(-5, 4):
                    s = point(STEPS + i, lap_last_s=seconds if i >= 0 else 135.514 if key == 'personal_best' else None,
                              lap_best_s=seconds if i >= 0 else 135.514 if key == 'personal_best' else None)
                    f.now[0] = 1000. + number * 300 + s['session_time']
                    m = dict(metadata(s), game=game, session_type='Practice', position_source='OBSERVED',
                             position_age_s=0., scoring_sample_time=s['session_time'])
                    m['cars'][0].update(last_lap_s=s['lap_last_s'], class_est_lap_s=None)
                    f.live.ingest(identity, s, m)
                    if i >= 2:
                        frames.append(dict(type='spotter', active=True, occupied=False, raw_state=1, state=1,
                                           events=[], run_id=f.live.run_id, current_key=None,
                                           radio=f.live.radio.view(f.now[0]), sent_at=f.now[0]))
                road = frames[-1]['radio']
                self.assertEqual(f.live.game, game)
                self.assertEqual(road['speech_learned_laps'], 0)
                self.assertTrue(road['lap_window']['immediate_safe'])
                event, = [x for x in road['events'] if x.get('immediate')]
                self.assertEqual(event['key'], key)
                response = client.post(f'/api/live-coach/spotter/radio/{event["id"]}/render?prepared=1')
                self.assertEqual(response.status_code, 200)
                body = response.json()
                self.assertEqual(body['event']['speech_source'], 'prepared_numeric')
                self.assertEqual(body['event']['spoken_text'], f.wording(key, seconds))
                records.append(dict(game=game, preceding_frame=frames[0], frame=frames[1], render=body))
        f.speech.synthesize.assert_not_called()
        output = os.environ.get('FIRST_LAP_EVIDENCE')
        if output:
            (Path(output) / 'dual-finish.json').write_text(json.dumps(records), encoding='utf8')


class FinishLineTests(unittest.TestCase):
    def feed(self, game, traffic='CLEAR', **changes):
        from race_radio import RaceRadio
        radio = RaceRadio()
        for i in range(STEPS - 3, STEPS + 3):
            s = point(i, lap_workload_in_s=None, workload_in_s=None, speech_hold_s=1.,
                      speech_learned_laps=0)
            if i >= STEPS:
                s.update(changes)
            m = dict(metadata(s, traffic), game=game, position_source='OBSERVED', position_age_s=0.)
            if traffic == 'REAR_ONLY':
                own = m['cars'][0]
                m['cars'].append(dict(own, idx=1, distance_pct=(own['distance_pct'] - .003) % 1))
            radio.ingest(s, 'run', s['session_time'], m, game=game)
        return radio.view(s['session_time'])

    def test_numeric_first_timed_crossing_without_a_prediction(self):
        for game in ('lmu', 'iracing'):
            view = self.feed(game)
            self.assertTrue(view['lap_window']['immediate_safe'])
            self.assertFalse(view['lap_window']['safe'])
            event, = [x for x in view['events'] if x.get('immediate')]
            self.assertEqual(event['lap_content'], 'numeric_only')
            self.assertEqual(event['key'], 'lap_time')
            self.assertLessEqual(event['expires_in_ms'], 2000)

    def test_short_forecast_behind_only_has_one_official_owner_in_both_games(self):
        for game in ('lmu', 'iracing'):
            view = self.feed(game, 'REAR_ONLY', lap_workload_in_s=.08, workload_in_s=.08, speech_learned_laps=3)
            event, = [e for e in view['events'] if e.get('immediate')]
            self.assertEqual(view['lap_window']['traffic'], 'REAR_ONLY')
            self.assertEqual(view['lap_window']['immediate_id'], event['id'])
            self.assertFalse(view['lap_window']['strict_safe'])

    def test_immediate_requires_safe_current_road_in_both_games(self):
        for game in ('lmu', 'iracing'):
            for delta in (dict(brake=.2), dict(steering_rad=.3), dict(on_pit_road=True),
                          dict(is_replay=True), dict(on_track=False), dict(car_left_right=2),
                          dict(session_flags=8), dict(session_flags=0x4000), dict(session_flags=16),
                          dict(session_state=3), dict(session_flags=None), dict(speed_mps=0),
                          dict(traffic='CLOSE', car_left_right=2), dict(traffic='UNKNOWN')):
                with self.subTest(game=game, delta=delta):
                    self.assertFalse(self.feed(game, **delta)['lap_window']['immediate_safe'])

    def test_close_front_is_only_allowed_for_the_current_official_number(self):
        for game in ('iracing', 'lmu'):
            view = self.feed(game, 'CLOSE', workload_in_s=12., lap_workload_in_s=12.,
                             speech_window_s=12., lap_preparation_ready=True)
            window = view['lap_window']
            event, = [e for e in view['events'] if e.get('immediate')]
            self.assertEqual(window['traffic'], 'FRONT_NEAR')
            self.assertEqual(window['immediate_id'], event['id'])
            self.assertEqual(event['lap_content'], 'numeric_only')
            self.assertFalse(window['safe'] or window['preparable'])
            for conflict in (dict(brake=.2), dict(steering_rad=.3), dict(session_flags=8), dict(car_left_right=3)):
                self.assertFalse(self.feed(game, 'CLOSE', **conflict)['lap_window']['immediate_safe'])

    def test_front_exception_requires_complete_unambiguous_positions_across_the_line(self):
        from spotter_context import lap_traffic_context
        for game in ('iracing', 'lmu'):
            sample = point(STEPS-1, distance_pct=.999)
            race = dict(metadata(sample, 'CLOSE'), game=game)
            at = sample['session_time']
            own = race['cars'][0]
            race['cars'].append(dict(own, idx=2, distance_pct=.996))
            self.assertEqual(lap_traffic_context(race, at), 'BLOCKED')
            self.assertEqual(lap_traffic_context(race, at, immediate=True), 'FRONT_NEAR')
            for extra in (dict(own, idx=3), dict(own, idx=3, distance_pct=None),
                          dict(own, idx=3, track_surface=0)):
                mixed = dict(race, cars=race['cars'] + [extra])
                self.assertIn(lap_traffic_context(mixed, at, immediate=True), ('UNKNOWN', 'BLOCKED'))

    def test_timer_reset_cannot_publish_an_old_time_while_scoring_lags(self):
        from race_radio import RaceRadio
        for game in ('iracing', 'lmu'):
            r = RaceRadio()
            for i in range(2 * STEPS - 2, 2 * STEPS + 3):
                s = point(i, lap_workload_in_s=None, speech_hold_s=1.)
                m = dict(metadata(s), game=game)
                m['cars'][0]['lap_completed'] = 1
                r.ingest(s, 'run', s['session_time'], m, game=game)
                self.assertFalse(any(x.get('immediate') for x in r.view(s['session_time'])['events']))
            s = point(i+1, lap_last_s=109.5, lap_workload_in_s=None, speech_hold_s=1.)
            r.ingest(s, 'run', s['session_time'], dict(metadata(s), game=game), game=game)
            event, = [x for x in r.view(s['session_time'])['events'] if x.get('immediate')]
            self.assertIn('49.50', event['text'])

    def test_corrected_scoring_revokes_the_old_number(self):
        from race_radio import RaceRadio
        radio = RaceRadio()
        for i in range(STEPS-2, STEPS+2):
            s = point(i, lap_workload_in_s=None, speech_hold_s=1.)
            radio.ingest(s, 'run', s['session_time'], metadata(s), game='iracing')
        self.assertTrue(any(e.get('immediate') for e in radio.view(s['session_time'])['events']))
        s = point(STEPS+2, lap_last_s=105., lap_workload_in_s=None, speech_hold_s=1.)
        radio.ingest(s, 'run', s['session_time'], metadata(s), game='iracing')
        self.assertFalse(any(e.get('immediate') for e in radio.view(s['session_time'])['events']))


if __name__ == '__main__':
    unittest.main()
