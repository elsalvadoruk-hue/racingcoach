"""Track number suggestions stay separate from the driver-confirmed radio calls."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from analysis_support import CornerDefinitionStore
from test_corner_comparison import api
from test_corner_names import circuit, gps, segments, write_map
import corner_names
import track_turns

CAR = ('132', 'car', 'Car')


def identity(track_id, name='Track', config='GP', length=5000):
    return (*CAR, str(track_id), 'path', name, config, 'v1', length)


def live(track_id, config='GP', **more):
    return dict(car_id='132', track_id=str(track_id), track_config=config, game='iracing', **more)


class NumberTests(unittest.TestCase):
    def test_a_number_drawn_as_two_digits_is_read_as_one(self):
        def texts(track):
            return [text for text, _, _ in corner_names.labels(track) if corner_names.first_number(text)]
        self.assertEqual(texts(18), '1 2 3 3a 4 5 6 7 8 9 10 11 11a 11b 12 13 13a 14'.split())   # "1" "1a" on the map
        for track, count in ((219, 23), (319, 14), (509, 15), (147, 14)):                          # "1" "1"
            self.assertEqual(sorted(map(int, texts(track))), list(range(1, count + 1)), track)
        self.assertEqual(texts(14), ['1', '2', '3', '4'])

    def test_a_straight_line_of_the_map_has_points_along_it(self):
        points = np.array(corner_names.sample_path('M0,0 L400,0 v300 h-400 z', corner_names.LINE_STEP))
        self.assertLessEqual(np.hypot(*np.diff(points, axis=0).T).max(), corner_names.LINE_STEP + 1e-9)
        np.testing.assert_allclose(points[-1], (0, 0))
        moved = np.array(corner_names.sample_path('M0,0 L10,0 M100,0 L110,0', corner_names.LINE_STEP))    # nothing is drawn between two pieces
        self.assertFalse(((moved[:, 0] > 10) & (moved[:, 0] < 100)).any())

    def test_only_numbers_that_count_upwards_are_kept(self):
        def kept(text):
            return ' '.join(p['number'] for p in corner_names.in_order(track_turns._points(text)))
        self.assertEqual(kept('10@.58 11@.66 1-1a@.72 11b@.76 12@.79 13@.82 13a@.84'), '10 11 11b 12 13 13a')
        self.assertEqual(kept('1@.1 2@.2 7@.25 3@.3 4@.4'), '1 2 3 4')
        self.assertEqual(kept('1@.1 1@.2 2@.3'), '2')   # nobody knows which one is turn 1
        self.assertEqual(kept(''), '')
        self.assertIsNone(corner_names.first_number('100R'))
        self.assertIsNone(corner_names.first_number('Hatzenbach'))

    def test_a_doubtful_map_gives_no_automatic_number(self):
        rows = segments(.1, .3, .5, .7, .9)
        good = {'status': 'SUGGESTED', 'kind': 'numbered', 'corners': {f'C{n}': {'number': str(n)} for n in range(1, 6)}}
        self.assertEqual([p['number'] for p in corner_names.automatic(rows, good)], list('12345'))
        turned = {**good, 'corners': {f'C{n}': {'number': str(m)} for n, m in zip(range(1, 6), (4, 5, 1, 2, 3))}}
        self.assertEqual(corner_names.automatic(rows, turned), [])
        for change in ({'status': 'MAP_FIT_FAILED'}, {'kind': 'named'}, {'corners': {'C1': {'number': '1'}, 'C2': {'number': '2'}}}):
            self.assertEqual(corner_names.automatic(rows, {**good, **change}), [])

    def test_the_built_in_list_is_well_formed(self):
        for track, points in track_turns.POINTS.items():
            with self.subTest(track):
                self.assertTrue(track.isdigit())
                self.assertEqual(points, sorted(points, key=lambda p: p['pct']))
                self.assertEqual(corner_names.in_order(points), points)
                self.assertTrue(all(0 < p['pct'] < 1 for p in points))
                self.assertGreaterEqual(len(points), 3)
                drawn = {corner_names.first_number(t) for t, _, _ in corner_names.labels(track)}
                if track not in ('596', '606'):                     # these two have no official map here
                    self.assertTrue(all(corner_names.first_number(p['number']) in drawn for p in points))


class TrackNumberTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'corners.json'
        self.store = CornerDefinitionStore(self.path)
        patcher = patch.object(api, '_CORNER_DEFINITION_STORE', self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def calls(self, who):
        return [d['call'] for d in track_turns.with_numbers(self.store, who, api.live_corner_definitions(who))]

    def test_unconfirmed_circuit_numbers_do_not_change_live_calls(self):
        self.store.put(identity(586), segments(.058, .126, .216, .53))
        self.assertEqual(self.calls(live(586)), ['1번 코너', '2번 코너', '3번 코너', '6번 코너'])
        self.assertEqual([d['call'] for d in api.live_corner_definitions(live(586))], [None] * 4)
        self.assertIsNone(self.store.track_names('586', 'GP'))

    def test_the_drivers_own_numbers_come_first(self):
        self.store.put(identity(586), segments(.058, .126, .216))
        self.store.set_automatic('586', 'GP', [{'pct': .058, 'number': '8'}])
        self.assertEqual(self.calls(live(586)), ['8번 코너', None, None])
        self.store.set_track_names('586', 'GP', [{'pct': .126, 'number': '5'}])
        self.assertEqual(self.calls(live(586)), [None, '5번 코너', None])      # a corner left out stays left out

    def test_a_confirmed_number_out_of_order_is_not_said(self):
        self.store.put(identity(900), segments(.05, .1, .3, .5, .7))
        points = [{'pct': p, 'number': n, 'name': None, 'spoken': None}
                  for p, n in ((.05, '10'), (.1, '11'), (.3, '1-1a'), (.5, '11b'), (.7, '12'))]
        self.store.set_track_names('900', 'GP', points)
        self.assertEqual(self.calls(live(900)), ['10번 코너', '11번 코너', None, '11b번 코너', '12번 코너'])
        points[2]['spoken'] = '케틀 바텀스'                                      # the driver's own wording is theirs
        self.store.set_track_names('900', 'GP', points)
        self.assertEqual(self.calls(live(900))[2], '케틀 바텀스')

    def test_a_layout_the_driver_settled_gets_no_other_numbers(self):
        self.store.put(identity(586), segments(.058, .126, .216))
        self.assertEqual(self.calls(live(586)), ['1번 코너', '2번 코너', '3번 코너'])
        for points in ([], [{'pct': .85, 'number': '9', 'name': None, 'spoken': None}]):   # left empty; another car's corner
            self.store.set_track_names('586', 'GP', points)
            self.assertEqual(self.calls(live(586)), [None] * 3)

    def test_live_coach_keeps_the_confirmed_numbers_only(self):
        from live_corners import LiveCornerCoach
        pcts = (.126, .297, .535)
        self.store.put(identity(586), segments(*pcts))
        for points in (None, (7, 2, 3), (2, 4, 6), ()):
            if points is not None:
                self.store.set_track_names('586', 'GP', [{'pct': p, 'number': str(n), 'name': None, 'spoken': None}
                                                         for p, n in zip(pcts, points)])
            who = dict(live(586), car_name='Car', track_name='x')
            coach = LiveCornerCoach(api.live_telemetry.corners.lookup)
            rows = coach._definitions(who, 1.)
            self.assertEqual([r['call'] for r in rows],              # the shared coach keeps to the confirmed ones
                             [f'{n}번 코너' for n in points] if points else [None] * 3)

    def test_a_number_out_of_order_is_not_said_in_the_other_game_either(self):
        rows = [dict(row, call=f'{n}번 코너') for row, n in zip(segments(.1, .3, .5, .7), (1, 7, 2, 3))]   # its registry of windows
        who = {'game': 'lmu', 'car_name': 'c', 'track_name': 'Autodromo Nazionale Monza'}
        self.assertEqual([r['call'] for r in track_turns.with_numbers(self.store, who, rows)], ['1번 코너', None, '2번 코너', '3번 코너'])

    def test_an_lmu_track_settled_without_numbers_on_the_earlier_screen_stays_so(self):
        from lmu_irsdk import stable_id
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / 'logs').mkdir()
        name = 'Autodromo Nazionale Monza'
        (root / 'logs/lmu-corner-names.json').write_text(json.dumps({'tracks': {name: {
            'track_name': name, 'track_layout': name, 'confirmed': True, 'points': []}}}), encoding='utf-8')
        with patch.object(api, '__file__', str(root / 'iRacing_Backend/backend_api.py')):
            self.assertEqual(api.import_lmu_corner_names(), 1)
        self.assertTrue(self.store.confirmed(stable_id('track', name), ''))

    def test_numbers_settled_while_the_earlier_ones_are_carried_over_stay(self):
        self.store.set_track_names('5', '', [{'pct': .168, 'number': '7'}])
        self.assertIs(self.store.set_track_names('5', '', [], only_new=True), False)
        self.assertEqual([p['number'] for p in self.store.track_names('5', '')['points']], ['7'])
        self.store.set_track_names('6', '', [], only_new=True)
        self.assertTrue(self.store.confirmed('6', ''))

    def test_numbers_settled_during_a_drive_are_used_at_once(self):
        from live_corners import LiveCornerCoach
        self.store.put(identity(586), segments(.126, .297, .535))
        coach = LiveCornerCoach(api.live_telemetry.corners.lookup)
        who = live(586)
        calls = lambda now: [r['call'] for r in coach._definitions(who, now)]
        self.assertEqual(calls(1.), [None] * 3)
        self.store.set_track_names('586', 'GP', [{'pct': .126, 'number': '1'}])
        self.assertEqual(calls(1.1), ['1번 코너', None, None])
        self.store.set_track_names('586', 'GP', [])
        self.assertEqual(calls(1.2), [None] * 3)
        rows = coach.definitions
        calls(1.3)
        self.assertIs(coach.definitions, rows)               # and otherwise only now and then

    def test_the_numbers_belong_to_the_very_windows_they_are_sent_with(self):
        self.store.put(identity(586), segments(.058, .126, .216))
        self.store.set_track_names('586', 'GP', [{'pct': p, 'number': str(n)}
                                                  for n, p in enumerate((.058, .126, .216), 1)])
        read = self.store.live_segments
        def replaced_meanwhile(*args):
            rows = read(*args)
            self.store.live_segments = read
            self.store.put(identity(586)[:7] + ('v2', 5000), segments(.126, .216, .297))
            return rows
        self.store.live_segments = replaced_meanwhile
        rows = api.live_corner_definitions(live(586))
        self.assertEqual([(r['apex_pct'], r['call']) for r in rows],
                         [(.058, '1번 코너'), (.126, '2번 코너'), (.216, '3번 코너')])

    def test_a_number_drawn_between_two_corners_is_not_saved_for_one_of_them(self):
        at = .4008  # where the drawing's own fit puts the second number
        rows = segments(.1, at - .01, at + .01, .7, .85)
        rows[1].update(entry_pct=at - .025, exit_pct=at - .001)
        rows[2].update(entry_pct=at + .001, exit_pct=at + .025)
        lap = circuit()
        lat, lon = gps(lap)
        with tempfile.TemporaryDirectory() as maps:
            write_map(maps, 777002, lap, [(.1, '1'), (.4, '2'), (.7, '3'), (.85, '4')])
            found = corner_names.suggest(rows, np.arange(len(lap)) / len(lap), lat, lon, '777002', root=maps)
        self.assertEqual([p['number'] for p in corner_names.automatic(rows, found)], ['1', '3', '4'])

    def test_a_number_between_two_corners_belongs_to_neither(self):
        rows = [dict(id=i, entry_pct=a, apex_pct=p, exit_pct=b, call=None)
                for i, a, p, b in ((0, .103, .116, .125), (1, .127, .136, .157), (2, .19, .216, .23))]
        self.assertEqual([r['call'] for r in track_turns.with_numbers(self.store, live(586), rows)], [None, None, '3번 코너'])

    def test_a_number_is_not_used_before_it_is_saved(self):
        self.store.put(identity(900), segments(.1, .3, .5))
        seen = []
        def fail():
            seen.append(self.calls(live(900)))
            raise OSError
        self.store._save = fail
        with self.assertRaises(OSError):
            self.store.set_automatic('900', 'GP', [{'pct': .1, 'number': '1'}])
        self.assertEqual(seen + [self.calls(live(900))], [[None] * 3] * 2)

    def test_another_layout_of_an_lmu_track_has_no_numbers(self):
        self.assertTrue(track_turns.points({'game': 'lmu', 'track_name': 'Monza', 'track_config': ''}))
        self.assertEqual(track_turns.points({'game': 'lmu', 'track_name': 'Monza', 'track_config': 'Junior'}), [])
        for name in ('Autodromo Nazionale Monza Curva Grande Circuit', 'Fuji Speedway Classic', 'Circuit of the Americas National Circuit'):
            self.assertEqual(track_turns.points({'game': 'lmu', 'track_name': name}), [], name)
        for name in ('Autodromo Nazionale Monza', 'Sebring International Raceway', 'Circuit of the Americas'):
            self.assertTrue(track_turns.points({'game': 'lmu', 'track_name': name}) or name.startswith('Circuit of'), name)

    def test_numbers_read_from_the_map_are_not_used_on_another_layout_either(self):
        track = 'lmu-track-x'
        self.store.set_automatic(track, '', [{'pct': p, 'number': str(n)} for n, p in ((1, .1), (2, .3), (3, .5))])
        rows = [dict(d, call=None) for d in segments(.1, .3, .5)]
        for name, calls in (('Autodromo Nazionale Monza Curva Grande Circuit', [None] * 3), ('Somewhere', ['1번 코너', '2번 코너', '3번 코너'])):
            who = {'game': 'lmu', 'track_id': track, 'track_config': '', 'track_name': name}
            self.assertEqual([r['call'] for r in track_turns.with_numbers(self.store, who, rows)], calls)

    def test_le_mans_ultimate_drives_the_same_circuit(self):
        self.store.put(identity('lmu-track-spa', config=''), segments(.055, .145, .97))
        who = dict(live('lmu-track-spa', '', track_name='Circuit de Spa-Francorchamps'), game='lmu')
        self.assertEqual(self.calls(who), ['1번 코너', '2번 코너', '18번 코너'])
        self.assertEqual(self.calls({**who, 'track_name': 'Bahrain'}), [None] * 3)

    def test_an_unknown_track_or_no_corners_stays_as_it_was(self):
        self.assertIsNone(api.live_corner_definitions(live(1)))
        self.store.put(identity(999999), segments(.2, .4))
        self.assertEqual(self.calls(live(999999)), [None, None])

    def test_a_new_track_learns_its_numbers_from_the_map_and_keeps_them(self):
        lap = circuit()
        lat, lon = gps(lap)
        pct = np.arange(len(lap)) / len(lap)
        rows = segments(.1, .3, .5, .7, .9)
        with tempfile.TemporaryDirectory() as maps:
            write_map(maps, 777001, lap, [(p, str(n)) for n, p in enumerate((.1, .3, .5, .7, .9), 1)])
            with (patch.object(corner_names.labels, '__defaults__', (maps,)),
                  patch.object(corner_names.suggest, '__defaults__', (maps,))):
                self.store.put(identity(777001), rows)
                metadata = {'track_platform_id': '777001', 'track_config': 'GP'}
                grid = {'distance_pct': pct, 'Lat': lat, 'Lon': lon}
                api.number_new_track(metadata, rows, grid).join(30)
                self.assertEqual(self.calls(live(777001)), [f'{n}번 코너' for n in range(1, 6)])
                self.assertIsNone(api.number_new_track(metadata, rows, grid))             # once is enough
                self.assertIsNone(api.number_new_track({**metadata, 'track_config': 'x'}, rows, {'distance_pct': pct}))
        self.assertIsNone(self.store.track_names('777001', 'GP'))                         # never as confirmed
        again = CornerDefinitionStore(self.path)
        again.prepare_live()
        self.assertEqual(len(again.automatic_points('777001', 'GP')), 5)
        self.store.set_track_names('777001', 'GP', [{'pct': .1, 'number': '4'}])
        self.assertIn('automatic', json.loads(self.path.read_text(encoding='utf-8')))

    def test_a_file_without_automatic_numbers_is_written_as_before(self):
        self.store.put(identity(1), segments(.2))
        self.assertEqual(set(json.loads(self.path.read_text(encoding='utf-8'))), {'version', 'items', 'tracks'})


if __name__ == '__main__':
    unittest.main()
