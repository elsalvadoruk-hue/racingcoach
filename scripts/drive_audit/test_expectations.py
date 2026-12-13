import copy
import json
import unittest

from .expectations import analyze


def scoring(t, state=4, flags=0, lap=0, last=-1, pit=0):
    return dict(t=t, state=state, flags=flags, own=8,
                c=[[99, 3, 77, 1], [lap, 8, last, pit]])


def event(key, t, status='started', **values):
    return dict(key=key, session_time=t, status=status, **values)


def audit(rows, events=(), traffic=(), game='iracing', health=()):
    timing = (dict(fields=['lap_completed', 'idx', 'last_lap_s', 'on_pit_road'], run_id='r'), rows)
    road = (dict(own_fields=['on_pit_road', 'lap_completed', 'speed_mps', 'distance_pct']),
            [dict(t=t, own=own) for t, *own in traffic])
    args = game, timing, road, events, health
    before = copy.deepcopy(args)
    result = analyze(*args)
    assert before == args
    json.dumps(result, allow_nan=False)
    for e in result:
        assert set(e) == {'kind', 't', 'status', 'reason', 'details'}
    return result


class Expectations(unittest.TestCase):
    def test_completion_requires_same_valid_attempt_in_export_order(self):
        rows = [scoring(0), scoring(1, flags=8), scoring(2)]
        start = event('yellow', 1, event_id='x', at=10, playback=dict(attempt_id='A'))
        end = event('yellow', 2.1, 'completed', event_id='x', at=11, playback=dict(attempt_id='A'))
        for calls in ([start, dict(end, playback=dict(attempt_id='B'))],
                      [start, dict(end, at=9)], [start, dict(end, dropped_parts=1)],
                      [start, dict(end, playback=dict(attempt_id='A', started=False))],
                      [dict(start, playback=dict(attempt_id='A', started=False)), end],
                      [start, dict(end, status='interrupted'), end], [end, start]):
            self.assertEqual(audit(rows, calls)[0]['details']['completed'], 0, calls)
        details = audit(rows, [start, end])[0]['details']
        self.assertEqual((details['completed'], details['end_s']), (1, 2))

    def test_interruption_and_retry_have_distinct_completions(self):
        rows = [scoring(0), scoring(1, flags=8), scoring(2)]
        calls = [event('yellow', t, state, event_id='x', playback=dict(attempt_id=attempt))
                 for t, state, attempt in [(1, 'started', 'A'), (1.1, 'interrupted', 'A'),
                                           (1.2, 'started', 'B'), (1.3, 'completed', 'B')]]
        details = audit(rows, calls + [calls[-1]])[0]['details']
        self.assertEqual((details['started'], details['completed']), (2, 1))

    def test_missing_previous_official_time_is_not_a_publication(self):
        for game in ('iracing', 'lmu'):
            for baseline in (None, -1, 0, 100, 101):
                rows = [scoring(0, lap=1, last=baseline), scoring(.4, lap=2, last=100)]
                lap, = audit(rows, [event('lap_time', .4, lap_number=3)], game=game)
                self.assertEqual(lap['status'], 'observed' if baseline == 101 else 'unknown')
            rows = [scoring(0, last=None), scoring(.4, lap=1, last=100)]
            lap, = audit(rows, [event('lap_time', .4, lap_number=2)], game=game)
            self.assertEqual(lap['status'], 'unknown')

    def test_traffic_pit_cuts_deferred_playback_even_after_exit(self):
        rows = [scoring(0, lap=1, last=93)] + [scoring(t, lap=2, last=90) for t in (1, 2, 3)]
        road = [(.1, 0, 1), (.2, 0, 2), (1.1, 0, 2), (1.2, 1, 2), (1.8, 0, 2)]
        lap, enter, leave = audit(rows, [event('lap_time_deferred', 2.5, lap_number=3)], road)
        self.assertEqual((lap['details']['started'], lap['details']['defer_end']), (0, 1.2))
        self.assertEqual((enter['details']['end_s'], leave['t']), (1.8, 1.8))

    def test_partial_streams_preserve_uncovered_transitions(self):
        rows = [scoring(t, pit=p) for t, p in enumerate((0, 0, 1, 1, 0, 0))]
        for road in ([(0, 0, 0)], [(0, 0, 0), (5, 0, 0)], [(1.9, 0, 0), (2, 1, 0)]):
            self.assertEqual([(e['kind'], e['t']) for e in audit(rows, traffic=road)],
                             [('pit_enter', 2), ('pit_exit', 4)])
        lap, = audit([scoring(0)], traffic=[(1, 0, 0), (1.1, 0, 1)])
        self.assertEqual((lap['t'], lap['status']), (1.1, 'unknown'))

    def test_pit_reentry_does_not_reuse_closed_episode(self):
        road = [(i / 10, p, 0) for i, p in enumerate((0, 1, 0, 1))]
        first, leave, second = audit([scoring(0)], [event('pit_enter', .3)], road)
        self.assertEqual([e['details']['end_s'] for e in (first, leave)], [.2, .3])
        self.assertEqual([e['details']['started'] for e in (first, second)], [0, 1])

    def test_formation_and_once_only_race_start(self):
        rows = [scoring(0, 2), scoring(1, 3), scoring(2, 3), scoring(3, 4, 4),
                scoring(4, 4, 4), scoring(5, 4, 0x4000), scoring(6, 4, 4)]
        calls = [event('formation_brief', 1.6, event_id='x'), event('green', 3),
                 event('formation_brief', 4, 'completed', event_id='x'), event('caution', 5)]
        for game in ('iracing', 'lmu'):
            result = audit(rows, calls, [(1, 0, 0, 10, .5)], game)
            self.assertEqual([e['kind'] for e in result], ['formation', 'green', 'fcy'])
            self.assertEqual([e['status'] for e in result], ['observed'] * 3)
            self.assertEqual(result[0]['details']['completed'], 1)

    def test_no_retroactive_or_queued_formation(self):
        rows = [scoring(t, 3) for t in range(4)] + [scoring(4)]
        calls = [event('briefing', 0), event('formation_brief', 4)]
        road = [(2, 0, 0, 12, .3)]
        self.assertEqual(audit(rows, calls)[0]['status'], 'unknown')
        self.assertEqual(audit(rows, calls, road, health=[dict(session_time=2, formation=dict(queued=1))])[0]['status'], 'review')
        self.assertEqual(audit(rows, calls, road, health=[dict(session_time=1, formation=dict(calls=0))])[0]['status'], 'blocked')

    def test_lmu_dropped_ticks_do_not_multiply_formation(self):
        rows = [scoring(t, 3) for t in (0, 2.07, 5.14, 6.2)] + [scoring(7, flags=4)]
        calls = [event('other', 0), event('formation_brief', 2), event('green', 7)]
        output = audit(rows, calls, game='lmu', health=[dict(session_time=6, formation=dict(queued=3))])
        self.assertEqual([(e['kind'], e['status']) for e in output], [('formation', 'review'), ('green', 'observed')])
        self.assertEqual(output[0]['details']['queued'], 3)

    def test_flags_policy_priority_and_episode_matching(self):
        rows = [scoring(t, flags=f) for t, f in enumerate([4, 8, 256, 0, 8, 0x4008, 0x8008, 0])]
        calls = [event('other', 0), event('yellow', 1, event_id='a'), event('yellow', 4, event_id='a'),
                 event('yellow', 5), event('other', 7)]
        self.assertEqual([(e['kind'], e['status']) for e in audit(rows, calls)],
                         [('yellow', 'observed'), ('yellow', 'review'), ('fcy', 'review')])
        self.assertEqual([e['status'] for e in audit(rows, calls, game='lmu')], ['conflict', 'blocked', 'review'])
        self.assertEqual([e['status'] for e in audit(rows, calls[::-1])], ['observed', 'review', 'review'])

    def test_single_tick_warning_ends_before_clear(self):
        rows = [scoring(0), scoring(1, flags=8), scoring(2)]
        calls = [event('yellow', 1.1), event('yellow', 2)]
        self.assertEqual(audit(rows, calls)[0]['details']['started'], 1)

    def test_lap_publication_lags_line_and_rejects_stale_time(self):
        rows = [scoring(90, lap=1, last=91)] + [scoring(t, lap=2, last=91 if t < 92 else 90)
                                               for t in range(91, 98)]
        road = [(90.1, 0, 1), (90.2, 0, 2)]
        for game in ('iracing', 'lmu'):
            calls = [event('personal_best', 90.3, lap_delivery_key='r:lap:2:139.43')]
            lap, = audit(rows, calls, road, game)
            self.assertEqual((lap['kind'], lap['status'], lap['t']), ('lap_time', 'observed', 90.2))
            self.assertEqual(lap['details']['lap'], 2)
            self.assertIs(type(lap['details']['lap']), int)
            self.assertEqual(audit(rows[:2], calls, road, game)[0]['status'], 'unknown')

    def test_wrong_lap_run_missing_and_late_start(self):
        rows = [scoring(0)] + [scoring(t, lap=1, last=93) for t in range(1, 31)]
        for call in [event('lap_time', 1, lap_delivery_key='r:lap:2:44', lap_number=2),
                     event('lap_time', 1, lap_delivery_key='wrong:lap:1:44'),
                     event('lap_time', 1, lap_delivery_key='r:lap:1:44', lap_number=3),
                     event('lap_time', 1, lap_number=1), event('lap_time', 1),
                     event('lap_time', 3, lap_number=2), event('lap_time_deferred', 26, lap_number=2),
                     event('lap_time', 1, lap_number=2, run_id='foreign')]:
            result, = audit(rows, [event('other', 0), call, event('other', 31)])
            self.assertEqual(result['status'], 'review', call)
        for key, t in [('lap_time', 1.5), ('personal_best_deferred', 29), ('lap_time_deferred', 15)]:
            self.assertEqual(audit(rows, [event(key, t, lap_number=2)])[0]['status'], 'observed')

    def test_no_official_channel_or_delayed_publication(self):
        traffic = [(0, 0, 0), (.1, 0, 1)]
        calls = [event('lap_time', .1, lap_number=2)]
        for rows in ([], [scoring(0), scoring(1, lap=1), scoring(3.2, lap=1, last=100)]):
            lap, = audit(rows, calls, traffic)
            self.assertEqual((lap['status'], lap['details']['lap']), ('unknown', 1))

    def test_distinct_playback_id_and_muting(self):
        rows = [scoring(0), scoring(1, flags=8), scoring(2, flags=8)]
        calls = [event('yellow', 1, event_id='a'), event('yellow', 2, 'completed', event_id='b')]
        self.assertEqual(audit(rows, calls)[0]['details']['completed'], 0)
        self.assertEqual(audit(rows, [event('yellow', 1, 'muted')])[0]['status'], 'blocked')
        self.assertEqual(audit(rows, [event('yellow', 1, 'completed')])[0]['status'], 'unknown')

    def test_deferred_lap_cannot_cross_pit_or_next_lap(self):
        for change in (dict(lap=1, pit=1), dict(lap=2)):
            rows = [scoring(0), scoring(1, lap=1, last=90), scoring(2, last=90, **change),
                    scoring(3, last=90, **change)]
            self.assertNotEqual(audit(rows, [event('lap_time_deferred', 3, lap_number=2)])[0]['status'], 'observed')

    def test_pits_from_traffic_or_scoring(self):
        road = [(i, pit, 0) for i, pit in enumerate([0, 1, 1, 0, 0])]
        calls = [event('pit_enter', 1), event('pit_exit', 3, 'expired')]
        for rows, traffic in [([], road), ([scoring(t, pit=pit) for t, pit, _ in road], [])]:
            result = audit(rows, calls, traffic)
            self.assertEqual([(e['kind'], e['status']) for e in result], [('pit_enter', 'observed'), ('pit_exit', 'review')])
            self.assertEqual(result[1]['details']['expired'], 1)

    def test_missing_data_gap_and_nonfinite_values(self):
        self.assertEqual(analyze('lmu', ({}, []), ({}, []), [], []), [])
        self.assertEqual(audit([scoring(0), scoring(9, lap=4, pit=1), scoring(float('nan'))]), [])
        self.assertEqual(audit([scoring(0), scoring(1, flags=8)])[0]['status'], 'unknown')

    def test_no_content_export_and_no_frame_output(self):
        rows = [scoring(t, flags=0x4000) for t in range(5000)]
        result = audit(rows, [event('caution', 35, text='private', reason='private')])
        self.assertEqual(len(result), 1)
        self.assertNotEqual(result[0]['status'], 'observed')
        self.assertNotIn('private', json.dumps(result))
