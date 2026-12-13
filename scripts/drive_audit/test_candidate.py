import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from .candidate import analyze


def fixture(game='iracing', side=1):
    head = dict(run_id='test', identity=dict(game=game, session_type='Race'), track_length_m=5000,
                fields=['idx', 'class_id', 'lap_completed', 'distance_pct', 'last_lap_s', 'track_surface',
                        'on_pit_road', 'class_position'])
    road = dict(run_id='test', game=game, player_idx=0,
                own_fields=['lap_completed', 'distance_pct', 'speed_mps', 'brake', 'throttle',
                            'steering_rad', 'car_left_right', 'on_pit_road'])
    ticks = [dict(t=0, state=4, flags=4, own=0, c=[[0, 1, 0, .99, -1, 3, 0, 1]]),
             dict(t=.4, state=4, flags=4, own=0, c=[[0, 1, 1, .002, 100, 3, 0, 1]])]
    rows = [dict(t=i / 10, own=[int(i >= 2), ((i - 2) / 1000) % 1, 50, 0, 1, 0, side, 0], c=[])
            for i in range(24)]
    return (head, ticks), (road, rows)


class CandidateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {'IRACING_AI_ENABLED': '0', 'GARAGE61_AUTO_COLLECT': '0', 'IRACING_DATA_DIR': tmp.name}
        for key in ('TUNER_DB_PATH', 'VOICE_DB_PATH', 'FILE_INDEX_PATH', 'RADIO_AUDIO_DIR',
                    'SPOTTER_AUDIO_DIR', 'PIT_KNOWLEDGE_PATH', 'SPEECH_WINDOW_CACHE_PATH'):
            env['IRACING_' + key] = str(Path(tmp.name) / key)
        settings = patch.dict(os.environ, env)
        settings.start()
        self.addCleanup(settings.stop)
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'iRacing_Backend'))
        self.addCleanup(sys.path.pop, 0)

    def test_official_time_is_causal_and_unique(self):
        for game in ('iracing', 'lmu'):
            args = (game, *fixture(game), [{'text': 'private'}], [{}])
            before = copy.deepcopy(args)
            output = analyze(*args)
            self.assertEqual(before, args)
            self.assertNotIn('private', json.dumps(output, allow_nan=False))
            lap, = [r for r in output if r['kind'] == 'lap_time']
            status = 'conditional' if game == 'lmu' else 'candidate'
            self.assertEqual((lap['status'], lap['t'], lap['details']['lap']), (status, .4, 1))

    def test_lmu_scoring_provenance(self):
        timing, traffic = fixture('lmu')
        tick = timing[1][-1]
        tick.update(position_source='OBSERVED', scoring_sample_time=.4, position_age_s=0.)
        self.assertEqual(analyze('lmu', timing, traffic, [], [])[0]['status'], 'candidate')
        tick['scoring_sample_time'] = None
        self.assertEqual(analyze('lmu', timing, traffic, [], [])[0]['status'], 'conditional')
        tick.update(position_source='HELD', scoring_sample_time=.2, position_age_s=.2)
        self.assertEqual(analyze('lmu', timing, traffic, [], [])[0]['status'], 'unknown')

    def test_missing_previous_lap_time_is_not_evidence_of_change(self):
        for game in ('iracing', 'lmu'):
            timing, traffic = fixture(game)
            for tick in timing[1]:
                tick['c'][0][2] += 1
            for row in traffic[1]:
                row['own'][0] += 1
            for previous in (None, -1, 0, 3600, 100):
                timing[1][0]['c'][0][4] = previous
                self.assertEqual(analyze(game, timing, traffic, [], [])[0]['status'], 'unknown')
            timing[1][0]['c'][0][4] = None
            timing[1][1]['t'] = 2.2
            self.assertEqual(analyze(game, timing, traffic, [], [])[0]['status'], 'unknown')

    def test_iracing_four_front_near_laps_then_occupied(self):
        (head, _), (road, _) = fixture()
        ticks, rows = [], []
        for i in range(5024):
            t, lap, pct = i / 10, i // 1000, (i % 1000) / 1000
            rows.append(dict(t=t, own=[lap, pct, 50, 0, 1, 0, 2 if lap == 5 else 1, 0]))
            if i % 10 == 2:
                ticks.append(dict(t=t, state=4, flags=4, own=0, c=[
                    [0, 1, lap, pct, 100 + lap / 10 if lap else None, 3, 0, 2],
                    [1, 1, lap, (pct + .01) % 1, 100, 3, 0, 1]]))
        results = analyze('iracing', (head, ticks), (road, rows), [], [])
        laps = [r for r in results if r['kind'] == 'lap_time']
        self.assertEqual([r['status'] for r in laps], ['candidate'] * 4 + ['blocked'])
        self.assertTrue(all(r['details']['traffic'] == 'FRONT_NEAR' for r in laps[:4]))

    def test_missing_inputs_and_incomplete_start_window(self):
        for game in ('iracing', 'lmu'):
            for index in (2, 3, 4, 5, 6, 7):
                with self.subTest(game=game, index=index):
                    timing, traffic = fixture(game)
                    for row in traffic[1]:
                        row['own'][index] = None
                    self.assertEqual(analyze(game, timing, traffic, [], [])[0]['status'], 'unknown')
            timing, traffic = fixture(game)
            traffic[1][4]['own'][3] = .8
            self.assertEqual(analyze(game, timing, traffic, [], [])[0]['t'], .5)
            gap = (traffic[0], traffic[1][:5] + traffic[1][11:])
            self.assertEqual(analyze(game, timing, gap, [], [])[0]['status'], 'unknown')
            del traffic[1][5:]
            self.assertEqual(analyze(game, timing, traffic, [], [])[0]['status'], 'unknown')

    def test_side_speed_is_required_for_unconditional_call(self):
        for game in ('iracing', 'lmu'):
            timing, traffic = fixture(game, side=2)
            del traffic[1][6:]

            def left():
                return [r['status'] for r in analyze(game, timing, traffic, [], []) if r['kind'] == 'left']

            self.assertEqual(left(), ['conditional'])
            traffic[0]['own_fields'].extend(['side_closing_mps', 'side_relative_mps'])
            for row in traffic[1]:
                row['own'].extend([0., None])
            self.assertEqual(left(), ['conditional'])
            for row in traffic[1]:
                row['own'][-1] = 0.
            self.assertEqual(left(), ['candidate'])
            for row in traffic[1]:
                row['own'][-2] = 8.
            self.assertEqual(left(), [])

    def test_occupied_and_later_release(self):
        timing, traffic = fixture(side=2)
        output = analyze('iracing', timing, traffic, [], [])
        self.assertIn('left', [r['kind'] for r in output])
        lap, = [r for r in output if r['kind'] == 'lap_time']
        self.assertEqual(lap['status'], 'blocked')
        for row in traffic[1][7:]:
            row['own'][6] = 1
        lap, = [r for r in analyze('iracing', timing, traffic, [], []) if r['kind'] == 'lap_time']
        self.assertEqual(lap['status'], 'candidate')
        self.assertGreater(lap['t'], .7)

    def test_no_lookahead_or_unrelated_scoring(self):
        timing, traffic = fixture()
        timing[1][-1]['t'] = 3
        for inputs in ((timing, traffic), (timing, ({}, []))):
            result = analyze('iracing', *inputs, [], [])
            self.assertTrue(result)
            self.assertTrue(all(r['status'] == 'unknown' for r in result))
        timing[0]['run_id'] = 'other'
        self.assertEqual(analyze('iracing', timing, traffic, [], [])[0]['status'], 'unknown')

    def test_wrong_lap_and_missing_controls(self):
        timing, traffic = fixture('lmu')
        timing[1][-1]['c'][0][2] = 0
        lap, = [r for r in analyze('lmu', timing, traffic, [], []) if r['kind'] == 'lap_time']
        self.assertEqual(lap['status'], 'unknown')
        timing[1][-1]['c'][0][2] = 1
        for row in traffic[1]:
            row['own'][5] = None
        lap, = [r for r in analyze('lmu', timing, traffic, [], []) if r['kind'] == 'lap_time']
        self.assertEqual(lap['status'], 'unknown')
        self.assertEqual(lap['details']['steering_missing'], 1)
        traffic[0]['own_fields'].append('steering_lock_ratio')
        for row in traffic[1]:
            row['own'].append(.01)
        lap, = [r for r in analyze('lmu', timing, traffic, [], []) if r['kind'] == 'lap_time']
        self.assertEqual(lap['status'], 'conditional')

    def test_publication_at_deadline_never_counts_as_immediate(self):
        timing, traffic = fixture()
        timing[1][1]['t'] = 2.2
        lap, = [r for r in analyze('iracing', timing, traffic, [], []) if r['kind'] == 'lap_time']
        self.assertEqual(lap['status'], 'blocked')

    def test_game_specific_flags_and_pit(self):
        for game in ('iracing', 'lmu'):
            timing, traffic = fixture(game)
            timing[1][0]['flags'] = 0x8
            timing[1][1]['flags'] = 0x4000
            traffic[1][2]['own'][-1] = 1
            keys = [r['kind'] for r in analyze(game, timing, traffic, [], [])]
            self.assertEqual('yellow' in keys, game == 'iracing')
            self.assertEqual(keys.count('fcy'), 1)
            self.assertEqual(keys.count('pit_enter'), 1)
            self.assertEqual(keys.count('pit_exit'), 1)

    def test_stale_scoring_preserves_side_feed_and_bounds_views(self):
        from race_radio import RaceRadio
        timing, traffic = fixture()
        timing[1].pop()
        for row in traffic[1]:
            row['own'][0] = 0
            if row['t'] >= 1.9:
                row['own'][6] = 2
        with patch.object(RaceRadio, 'view', side_effect=AssertionError('no lap to check')):
            output = analyze('iracing', timing, traffic, [], [])
        self.assertIn('left', [r['kind'] for r in output])
        issue, = [r for r in output if r['status'] == 'unknown']
        self.assertEqual(issue['details']['rows'], 3)

    def test_invalid_sequence_or_schema(self):
        timing, traffic = fixture()
        traffic[1].reverse()
        self.assertEqual(analyze('iracing', timing, traffic, [], [])[0]['status'], 'unknown')
        traffic[1].reverse()
        traffic[1][-1]['own'].append(.1)
        failure, = analyze('iracing', timing, traffic, [], [])
        self.assertEqual((failure['kind'], failure['status']), ('simulation', 'unknown'))
        self.assertNotIn('rows', failure['details'])

    def test_no_paired_frames_is_unreplayable(self):
        timing, traffic = fixture()
        traffic[0]['player_idx'] = 1
        for source in (timing, None, (None, timing[1]), ({}, [])):
            failure, = analyze('iracing', source, traffic, [], [])
            self.assertEqual((failure['kind'], failure['status']), ('simulation', 'unknown'))
            self.assertNotIn('rows', failure['details'])

    def test_backend_failures_are_visible_to_runner(self):
        from race_radio import RaceRadio
        with patch.object(RaceRadio, 'ingest', side_effect=ValueError('backend')):
            with self.assertRaisesRegex(ValueError, 'backend'):
                analyze('iracing', *fixture(), [], [])

    def test_race_type_in_archive_only(self):
        from . import evaluate, sources
        for game in ('iracing','lmu'):
            (head, ticks), (road, rows) = fixture(game)
            del head['identity']['session_type']
            head.update(session_duration_s=1800)
            for tick in ticks:
                tick.update(state=3, flags=0)
            for i, row in enumerate(rows):
                row['own'][:2] = [0, i / 1000]
            with patch.object(sources,'load',return_value=((head,ticks),(road,rows),[],[],[],None)):
                entry = dict(run='test',game=game,session='Race')
                def check(expected):
                    result = evaluate.evaluate(entry)
                    self.assertNotIn('error',result)
                    self.assertEqual(any(x['kind']=='formation' for x in result['simulation']),expected)
                    if expected:
                        self.assertEqual(result['session_from_manifest'], 'archive' in entry)
                    return result['evidence']
                with tempfile.TemporaryDirectory() as tmp:
                    entry['archive'] = Path(tmp)/'sample.zip'
                    entry['archive'].write_bytes(b'synthetic')
                    check(True)
                    del entry['archive']
                initial = check(True)
                self.assertNotIn('session_type',road)
                self.assertNotIn('session_type',head['identity'])
                entry['session'] = None
                self.assertNotEqual(initial,check(False))
                entry['session'] = 'Race'
                head['identity']['session_type']='Practice'
                check(False)

    def test_formation_enqueues_then_green(self):
        (header, _), (road, _) = fixture('lmu')
        header['session_duration_s'] = 1800
        ticks, rows = [], []
        for i in range(1001):
            t, pct = i / 5, (i % 1000) / 1000
            rows.append(dict(t=t, own=[0, pct, 25, 0, 1, None, 1, 0], c=[]))
            if i % 5 == 0:
                ticks.append(dict(t=t, state=3 if i < 1000 else 4, flags=0 if i < 1000 else 4,
                                  own=0, c=[[0, 1, 0, pct, -1, 3, 0, 1]]))
        output = analyze('lmu', (header, ticks), (road, rows), [], [])
        calls = [r for r in output if r['kind'] == 'formation' and r['status'] == 'candidate']
        self.assertEqual([r['details']['order'] for r in calls], [1, 2, 3, 4, 5])
        self.assertTrue(all(r['t'] < 200 for r in calls))
        self.assertEqual([r['t'] for r in output if r['kind'] == 'green'], [200.])
        del header['session_duration_s']
        limited = analyze('lmu', (header, ticks), (road, rows), [], [])
        self.assertEqual(sum(r['kind'] == 'formation' for r in limited), 4)
