"""The checks that would have caught a fuel defect that never raised an error."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from . import evaluate, fuel, races, report, sources, telemetry

sys.path.insert(0, str(sources.ROOT / 'iRacing_Backend'))


def row(status, **details):
    return dict(kind='fuel', t=None, status=status, reason='이유', details=details)


def race(**sections):
    return dict(game='iracing', run='12345678-1', session='Race', track='T', evidence='pin', simulation=[], expected=[],
                delivery=[], **sections)


class FuelVerdict(unittest.TestCase):
    def judge(self, litres, need=20., per_lap=3., learned=True, **view):
        return fuel.verdict(dict(dict(fuel_recommended_l=litres, finish_leader_stop_s=40., finish_own_stop_s=40.), **view),
                            need, per_lap, learned=learned)[0]

    def test_too_little_and_a_whole_lap_too_much_are_defects(self):
        for litres, expected in ((None, 'review'), (19, 'review'), (20, 'observed'), (22, 'observed'), (23, 'review'),
                                 (30, 'review')):
            self.assertEqual(self.judge(litres), expected, litres)

    def test_only_an_announced_limit_excuses_extra_fuel(self):
        self.assertEqual(self.judge(23, finish_may_extend=True), 'limited')
        self.assertEqual(self.judge(23, finish_may_shorten=True), 'limited')
        self.assertEqual(self.judge(23, learned=False), 'limited')
        self.assertEqual(self.judge(23, finish_provisional=True), 'review')
        for excuse in (dict(finish_may_extend=True), dict(learned=False)):
            self.assertEqual(self.judge(25.9, **excuse), 'limited')
            self.assertEqual(self.judge(26, **excuse), 'review')          # one lap can be explained, two cannot
        self.assertEqual(self.judge(23, finish_may_extend=True, finish_leader_stop_s=0.), 'review')
        # Running dry is never excused.
        self.assertEqual(self.judge(19, finish_may_extend=True, learned=False), 'review')

    def test_an_unknown_stop_counted_as_zero_is_a_defect(self):
        for field in ('finish_leader_stop_s', 'finish_own_stop_s'):
            view = dict(fuel_recommended_l=21, finish_leader_stop_s=40., finish_own_stop_s=40.)
            view[field] = 0.
            self.assertEqual(fuel.verdict(view, 20., 3.)[0], 'review')
            view[field] = None
            self.assertEqual(fuel.verdict(view, 20., 3.)[0], 'observed')

    def test_only_what_the_card_shows_is_judged(self):
        shown = dict(fuel_quantity_status='CURRENT', fuel_recommended_l=20, stops_needed=1, fuel_l_per_lap=3., remaining_laps=9.)
        self.assertTrue(fuel.visible(shown))
        for hidden in (dict(finish_provisional=True), dict(fuel_quantity_status='HOLD'), dict(fuel_recommended_l=None),
                       dict(fuel_l_per_lap=None), dict(remaining_laps=None)):
            self.assertFalse(fuel.visible(dict(shown, **hidden)), hidden)

        def judged(views):
            now = np.arange(len(views) + 1.)
            driver = SimpleNamespace(ingest=lambda *_: None, view=lambda s: views[int(s['session_time'])])
            frames = ((i, dict(session_time=float(i), session_state=4, on_pit_road=False), None) for i in range(len(views)))
            recording = type('Recording', (dict,), dict(identity={}))(SessionTime=now, FuelLevel=np.append(np.full(len(views), 5.), 5.))
            with patch.object(fuel.telemetry, 'strategist', lambda *_: driver), \
                    patch.object(fuel.telemetry, 'frames', lambda *_: frames), patch.object(fuel, 'burned', lambda *_: 25.):
                return fuel.replay(recording, {}, [], 'r', (len(views), len(views), len(views)), dict(tracks={'a': 1}))
        self.assertEqual(judged([shown] * 40)['status'], 'observed')
        self.assertIsNone(judged([shown] * 40)['details']['hidden_s'])
        late = judged([shown] * 32 + [dict(shown, finish_provisional=True)] * 8)
        self.assertEqual((late['status'], late['details']['hidden_s']), ('observed', 8.))
        self.assertIn('8.0초 전', '\n'.join(report.replays([race(fuel=[late])])))
        # The card names a full tank for this stop and the total for the rest of the race: only the total compares.
        for total, expected in ((20.4, 'observed'), (19., 'review'), (30., 'review'), (None, 'unknown')):
            got = judged([dict(shown, fuel_recommended_l=60, stops_needed=2, fuel_to_add_l=total)] * 40)
            self.assertEqual((got['status'], got['details']['stops']), (expected, 2), total)
        gone = judged([shown] * 20 + [dict(shown, finish_provisional=True)] * 20)
        self.assertEqual((gone['status'], gone['details']['missing_s']), ('review', 20.))
        self.assertIn('한 번도', judged([dict(shown, finish_provisional=True)] * 40)['reason'])
        self.assertIn('소모량', judged([dict(shown, fuel_l_per_lap=None)] * 40)['reason'])

    def test_the_last_refuel_before_the_finish(self):
        def recording(level, pit, state=None, laps=None):
            n = len(level)
            return dict(FuelLevel=np.array(level, float), OnPitRoad=np.array(pit, bool),
                        LapCompleted=np.array(laps or [0] * (n - 1) + [1]), SessionState=np.array(state or [4] * (n - 1) + [5]))
        self.assertEqual(fuel.last_stop(recording([9, 8, 8, 20, 19, 18], [0, 0, 1, 1, 0, 0]))[0], (2, 4, 5))
        self.assertIsNone(fuel.last_stop(recording([9, 8, 8, 8, 7, 6], [0, 0, 1, 1, 0, 0]))[0])  # drive-through
        self.assertIsNone(fuel.last_stop(recording([9, 8, 8, 20, 19, 18], [0, 0, 1, 1, 0, 0], state=[4] * 6))[0])
        self.assertEqual(fuel.burned(recording([9, 8, 7.5, 20, 19, 18], [0] * 6), 0, 5), 3.5)

    def test_a_season_never_learns_from_the_race_it_replays(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / 'pit-knowledge.json').write_text(
                '{"tracks": {"5|a": 1, "5|b": 2, "6|a": 3}, "cars": {"7|5": 1, "7|6": 2, "8|5": 3, "8|6": 4}}')
            got = list(fuel.conditions(folder, dict(car_id='7', track_id='5', track_config='a')))
        self.assertEqual([n for n, *_ in got], ['새 차·새 트랙', '기록 전혀 없음'])
        self.assertEqual(got[0][1], dict(tracks={'6|a': 3}, cars={'8|6': 4}))
        self.assertEqual(got[1][1], {})


class Reporting(unittest.TestCase):
    def report(self, *runs, changes=()):
        return dict(errors=[], runs=list(runs), changes=list(changes), baseline=None, inputs={})

    def test_exit_codes(self):
        for status, code in (('observed', 0), ('limited', 0), ('unknown', 0), ('review', 1), ('error', 2)):
            self.assertEqual(evaluate.exit_code(self.report(race(fuel=[row(status)]))), code, status)

    def test_a_crash_in_fuel_replay_is_reported_as_an_error(self):
        entry = dict(game='iracing', run='r', learned=Path('.'), files=dict(timing=Path('timing')))
        recording = SimpleNamespace(kind='Race', path=Path('missing.ibt'))
        with patch.object(telemetry, 'find', return_value=recording.path), \
                patch.object(telemetry, 'Recording', return_value=recording), \
                patch.object(telemetry, 'matches', return_value=True), patch.object(races, 'evidence', return_value='pin'), \
                patch.object(fuel, 'analyze', side_effect=KeyError('x')):
            result = races.analyze(entry, 'Race', ({}, [{}]))
        self.assertEqual(set(result), {'fuel', 'replay_evidence'})
        got, = result['fuel']
        self.assertEqual((got['status'], got['details']['error']), ('error', 'KeyError'))
        self.assertTrue(races.broken(result))

    def test_what_cannot_be_replayed_is_unknown(self):
        entry = dict(game='iracing', run='r', files={})
        got = races.analyze(entry, 'Race', ({}, []))
        self.assertEqual({r['status'] for part in got.values() for r in part}, {'unknown'})
        self.assertEqual(races.analyze(dict(entry, game='lmu'), 'Race', ({}, []))['fuel'][0]['status'], 'unknown')
        self.assertEqual(races.analyze(entry, 'Practice', ({}, [])), dict(fuel=[]))

    def test_changes_between_versions(self):
        def run(litres, pin='same', status='observed'):
            return race(fuel=[row(status, condition='a', recommended_l=litres)], replay_evidence=pin)
        self.assertEqual(list(races.compare(run(20), run(20))), [])
        old = dict(schema=evaluate.SCHEMA, runs=[dict(run(20), retired=[dict(status='error')])])
        self.assertEqual(evaluate.compare(old, [run(20)]), [])
        for current in (run(23), run(20, status='review'), dict(run(20), fuel=[])):
            changes = evaluate.compare(old, [current])
            self.assertEqual([c['change'] for c in changes], ['replay_changed'])
            self.assertEqual(evaluate.exit_code(self.report(current, changes=changes)), 1)
        change, = races.compare(run(20), run(23))
        self.assertEqual((change['change'], change['before'], change['now']), ('replay_changed', 20, 23))
        self.assertEqual([c['change'] for c in races.compare(run(20), run(23, 'grown'))], ['replay_incomparable'])
        old = dict(schema=evaluate.SCHEMA, runs=[run(20)])
        now = run(23, 'grown')
        self.assertEqual(evaluate.exit_code(self.report(now, changes=evaluate.compare(old, [now]))), 0)

    def test_the_report_counts_every_condition_on_its_own(self):
        runs = [race(fuel=[row('observed', condition='a'), row('review', condition='b', recommended_l=40, needed_l=20)])]
        lines = report.replays(runs)
        self.assertIn('| 연료 · a | 1 | 1 | 0 | 0 | 0 | 0 |', lines)
        self.assertIn('| 연료 · b | 1 | 0 | 1 | 0 | 0 | 0 |', lines)
        self.assertTrue(any('추천 40 L, 필요 20 L' in line for line in lines))


class Positions(unittest.TestCase):
    def test_fuel_frames_use_only_logged_positions_once_their_time_arrives(self):
        recording = SimpleNamespace(rows=4, tank_l=60, channels=lambda _: dict(session_time=np.array([0., .5, .5, 1.])))
        head = dict(fields=['idx', 'distance_pct'])
        ticks = [dict(t=t, state=4, flags=0, own=0, remain_s=100, c=[[0, t]]) for t in (.25, 1.)]
        frames = list(telemetry.frames(recording, head, ticks, 'r', telemetry.CHANNELS, 1))
        self.assertEqual([i for i, _, _ in frames], [0, 1, 3])
        self.assertIsNone(frames[0][2])
        self.assertEqual([race['cars'][0]['distance_pct'] for _, _, race in frames[1:]], [.25, 1.])

    def test_the_telemetry_must_be_the_same_race(self):
        class Fake(dict):
            own, track_length_m = 3, 4000.
        clock = Fake(SessionTime=np.array([10., 50.]))
        ticks = [dict(t=t, own=3) for t in (20, 30, 40)]
        self.assertTrue(telemetry.matches(clock, dict(track_length_m=4010.), ticks))
        self.assertFalse(telemetry.matches(clock, dict(track_length_m=5000.), ticks))
        self.assertFalse(telemetry.matches(clock, dict(track_length_m=4010.), [dict(t, own=4) for t in ticks]))
        self.assertFalse(telemetry.matches(clock, dict(track_length_m=4010.), [dict(t, t=t['t'] + 100) for t in ticks]))


if __name__ == '__main__':
    unittest.main()
