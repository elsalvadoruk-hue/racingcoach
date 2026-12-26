"""Independent passes, changing fuel and confounded controls: synthetic only."""
import copy
import io
import json
import os
from unittest.mock import patch
from pathlib import Path
import tempfile
import unittest
import time

from driving_learning import DrivingHistory, learn, applicable


def passes(feature='release_m', kind='corner'):
    rows = []
    for lap in range(1, 17):
        low = lap % 2 == 1
        rows.append(dict(id=str(lap), scope='car-track', window='C1', kind=kind,
                         members=['C1'], run='run', lap=lap, ordinal=lap, created=time.time(), source='LIVE', traffic='SOLO',
                         start_pct=.1, end_pct=.3, conditions=dict(fuel=80.-lap*3.9, temp=35., compound=0., wet=0.),
                         controls=dict(bb=52., abs=3., tc=5.), setup='fixed-mechanical',
                         metrics=dict(time_s=10. if low else 10.4, entry_speed=40., end_speed=45.,
                                      release_m=20., corrections=0., relifts=0., time_error_s=.02)))
        rows[-1]['metrics'][feature] = 10. if low else 20.
    return rows


class DrivingLearningTests(unittest.TestCase):
    def test_byte_limit_keeps_exact_utf8_suffix_without_rewriting_each_prefix(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            template = passes()[0]
            rows = [dict(template, id=str(i), members=['구간', str(i)], setup='시험조건') for i in range(171)]
            full = DrivingHistory().update(rows)
            def encode(part):
                return json.dumps(dict(version=1, rows=part), ensure_ascii=False,
                                  allow_nan=False, separators=(',', ':')).encode('utf8')

            for first in (31, 32, 33, 128, 170, 171):
                expected = encode(full[first:])
                with self.subTest(first=first), patch('driving_learning.MAX_BYTES', len(expected)):
                    history = DrivingHistory(path)
                    path.unlink(missing_ok=True)
                    with patch('driving_learning.json.dumps', wraps=json.dumps) as dumps:
                        kept = history.update(rows)
                        # Bound total rows serialized, including the clipping boundary.
                        work = 0
                        for call in dumps.call_args_list:
                            value = call.args[0]
                            if isinstance(value, dict):
                                value = value.get('rows', [value])
                            work += len(value)
                        self.assertLessEqual(work, 3*len(rows))
                    self.assertEqual(kept, full[first:])
                    self.assertEqual(path.read_bytes(), expected)
                    self.assertEqual(DrivingHistory().update(rows), kept)
                    self.assertEqual(DrivingHistory(path).rows(), kept)
                    self.assertFalse(list(path.parent.glob('*.tmp')))

    def test_partial_history_write_leaves_previous_file_and_cache_intact(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            history = DrivingHistory(path)
            before = history.update(passes()[:2])
            raw = path.read_bytes()
            real_open = Path.open
            class ShortWrite:
                def __init__(self, handle):
                    self.handle = handle

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    self.handle.close()

                def write(self, block):
                    return self.handle.write(block[:-1])

            def open_target(target, *args, **kwargs):
                handle = real_open(target, *args, **kwargs)
                if target.suffix == '.tmp':
                    return ShortWrite(handle)
                return handle
            with patch.object(Path, 'open', open_target):
                with self.assertRaises(OSError):
                    history.update(passes()[2:4])
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(history.rows(), before)
            self.assertFalse(list(path.parent.glob('*.tmp')))

    def test_malformed_row_cannot_hide_valid_history_or_block_the_next_save(self):
        valid = passes()
        for bad in (dict(lap=10**400), dict(members=None), dict(members=4),
                    dict(members='C1'), dict(members={'C1':1}),
                    dict(metrics={'time_s':10**400})):
            with self.subTest(field=next(iter(bad))), tempfile.TemporaryDirectory() as folder:
                path = Path(folder)/'history.json'
                rows = [valid[0], dict(valid[1], **bad), valid[2]]
                path.write_text(json.dumps(dict(version=1, rows=rows)), encoding='utf8')
                history = DrivingHistory(path)
                self.assertEqual([r['id'] for r in history.rows()], ['1', '3'])
                self.assertEqual(learn(rows)['observations'], 2)
                self.assertEqual([r['id'] for r in history.update([valid[3]])], ['1', '3', '4'])
                self.assertEqual(history.rows(), DrivingHistory(path).rows())

    def test_invalid_nested_document_keeps_last_valid_profile_and_recovers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            history = DrivingHistory(path)
            expected = history.update(passes()[:1])
            path.write_bytes(b'{"version":1,"rows":' + b'[' * 8000)
            self.assertEqual(history.rows(), expected)
            self.assertEqual(DrivingHistory(path).rows(), [])
            path.write_text(json.dumps(dict(version=1, rows=passes()[1:3])), encoding='utf8')
            self.assertEqual([r['id'] for r in history.rows()], ['2', '3'])

    def test_members_are_bounded_after_filtering_and_unknown_metrics_are_unavailable(self):
        item = passes()[0]
        item['members'] = (None, 'C1', 'bad.', '한글', '3', 'extra')
        item['metrics']['entry_speed'] = 10**400
        rows = DrivingHistory().update([item])
        self.assertEqual(rows[0]['members'], ['C1', '한글', '3'])
        self.assertIsNone(rows[0]['metrics']['entry_speed'])

    def test_private_history_and_each_returned_snapshot_have_independent_fields(self):
        history = DrivingHistory()
        source = passes()[:3]
        source[1]['scope'] = 'other'
        with patch('driving_learning.deepcopy', side_effect=AssertionError('recursive history copy')):
            added = history.update(source, scope='car-track')
            entire = history.rows()
            scoped = history.rows(scope='car-track')
        self.assertEqual([r['id'] for r in scoped], ['1', '3'])
        self.assertEqual(added, scoped)
        expected = copy.deepcopy(entire)
        for result in (source, added, scoped, entire):
            result[0]['id'] = 'edited'
            for value in result[0].values():
                if isinstance(value, (dict, list)):
                    value.clear()
            self.assertEqual(history.rows(), expected)
            if result is not entire:
                self.assertEqual(entire, expected)

    def test_a_damaged_history_is_kept_and_learning_starts_again(self):
        for damage in (bytes(200), b'{"version":1,"rows":[{"id":', b'[]'):
            with self.subTest(damage=damage[:9]), tempfile.TemporaryDirectory() as folder:
                path = Path(folder)/'history.json'
                path.write_bytes(damage)
                history, rows = DrivingHistory(path), passes()[:3]
                self.assertEqual([len(history.update([row])) for row in rows], [1, 2, 3])
                kept, = Path(folder).glob('history.damaged-*.json')
                self.assertEqual(kept.read_bytes(), damage)
                self.assertEqual(len(DrivingHistory(path).rows()), 3)
                # Damage while the app runs: what was already read is not lost.
                path.write_bytes(damage)
                self.assertEqual(len(history.update(passes()[3:4])), 4)

    def test_a_pass_measured_while_the_file_was_locked_is_saved_later(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            history, rows = DrivingHistory(path), passes()[:5]
            history.update(rows[:3])
            with patch.object(Path, 'open', side_effect=PermissionError('locked')):
                self.assertEqual(len(history.update(rows[3:4])), 4)      # the result goes on with the pass
            self.assertEqual(len(json.loads(path.read_text(encoding='utf-8'))['rows']), 3)
            self.assertEqual(len(history.update(rows[4:5])), 5)
            self.assertEqual(len(DrivingHistory(path).rows()), 5)
            self.assertEqual(list(Path(folder).glob('*damaged*')), [])

    def test_nothing_measured_is_lost_when_saving_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            path, rows = Path(folder)/'history.json', passes()[:5]
            history = DrivingHistory(path)
            history.update(rows[:3])
            path.write_bytes(b'{"version":1,"rows":[')
            with patch.object(Path, 'replace', side_effect=OSError('locked')), self.assertRaises(OSError):
                history.update(rows[3:4])                            # the damaged file is away, the new one not written
            self.assertEqual(len(history.rows(_for_fit=True)), 4)
            self.assertEqual(len(history.update(rows[4:5])), 5)
            self.assertEqual(len(DrivingHistory(path).rows()), 5)
            with patch.object(Path, 'open', side_effect=PermissionError('locked')):
                history.update([dict(rows[0], id='6')])
            self.assertEqual((len(history.rows()), len(history.rows(_for_fit=True))), (5, 6))

    def test_unchanged_history_hashes_all_bytes_in_bounded_reads(self):
        class ReadProbe(io.BytesIO):
            def __init__(self, raw):
                super().__init__(raw)
                self.requests = []
                self.consumed = 0

            def read(self, size=-1):
                self.requests.append(size)
                data = super().read(size)
                self.consumed += len(data)
                return data

            def readinto(self, target):
                self.requests.append(len(target))
                # Even short reads must continue until EOF or the size limit.
                count = super().readinto(target[:31001])
                self.consumed += count
                return count

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            history = DrivingHistory(path)
            template = passes()[0]
            expected = history.update([dict(template,id=str(i)) for i in range(800)])
            raw = path.read_bytes()
            self.assertGreater(len(raw), 256*1024)
            stream = ReadProbe(raw)
            with patch.object(Path, 'open', return_value=stream):
                self.assertEqual(history.rows(), expected)
            self.assertEqual(stream.consumed, len(raw))
            self.assertGreater(min(stream.requests), 0)
            self.assertLessEqual(max(stream.requests), 256*1024)
            boundary = len(raw)-5
            oversized = ReadProbe(raw)
            with patch('driving_learning.MAX_BYTES', boundary), patch.object(Path, 'open', return_value=oversized):
                self.assertEqual(history.rows(), [])
            self.assertEqual(oversized.consumed, boundary+1)
            self.assertEqual(history.rows(), expected)

    def test_scope_reads_skip_reparsing_but_detect_same_size_edit_and_other_writer(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            history = DrivingHistory(path)
            rows = passes()[:3]
            rows[1]['scope'] = 'elsewhere'
            selected = history.update(rows, scope='car-track')
            self.assertEqual([r['id'] for r in selected], ['1','3'])
            selected[0]['members'].clear()
            selected[0]['metrics']['time_s'] = 0
            rows[0]['conditions'].clear()
            with patch('driving_learning.json.loads', wraps=json.loads) as loads:
                one = history.rows(scope='car-track')
                self.assertEqual(one[0]['members'], ['C1'])
                self.assertTrue(one[0]['conditions'])
                self.assertEqual(one[0]['metrics']['time_s'], 10.)
                loads.assert_not_called()
                stat = path.stat()
                path.write_bytes(path.read_bytes().replace(b'car-track', b'new-track'))
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                self.assertEqual(history.rows(scope='car-track'), [])
                self.assertEqual(len(history.rows(scope='new-track')), 2)
                self.assertEqual(loads.call_count, 1)
            DrivingHistory(path).update(passes()[3:4])
            history.update(passes()[4:5])
            self.assertEqual(history.rows(), DrivingHistory(path).rows())
            self.assertEqual([r['id'] for r in history.rows()], ['1','2','3','4','5'])

    def test_failed_replace_keeps_previous_ordinals_and_input_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'history.json'
            history = DrivingHistory(path, limit=3)
            before = history.update(passes()[:3])
            raw = path.read_bytes()
            with patch.object(Path,'replace',side_effect=OSError('synthetic')):
                with self.assertRaises(OSError):
                    history.update(passes()[3:5])
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(history.rows(), before)
            self.assertFalse(list(path.parent.glob('*.tmp')))
            self.assertEqual([r['id'] for r in history.rows(_for_fit=True)], ['3','4','5'])
            self.assertEqual([r['id'] for r in DrivingHistory(path).update([{},*passes()[:1]])], ['1','2','3'])
            self.assertEqual([r['id'] for r in history.update([{}])], ['3','4','5'])     # saved with the next write
            path.write_bytes(raw)
            self.assertEqual(history.rows(), before)
            path.write_text('bad',encoding='utf8')
            self.assertEqual(history.rows(), before)
            with patch('driving_learning.MAX_BYTES', 2):
                self.assertEqual(history.rows(), [])
            path.write_bytes(raw)
            self.assertEqual(history.rows(), before)

    def test_fuel_burn_keeps_local_matched_pairs_and_independent_confirmation(self):
        result = learn(passes())
        item = result['technique'][0]
        self.assertEqual(item['state'], 'CONFIRMED')
        self.assertEqual(item['action'], 'release_earlier')
        self.assertGreaterEqual(item['pairs'], 4)
        self.assertGreaterEqual(item['validation_pairs'], 2)
        self.assertAlmostEqual(item['gain_s'], .4)
        self.assertEqual(len(item['evidence_ids']), len(set(item['evidence_ids'])))

    def test_copying_one_pass_never_creates_support(self):
        rows = passes()[:2]
        self.assertFalse(learn(rows * 30)['technique'])

    def test_future_results_must_confirm_the_discovery(self):
        rows = passes()
        for row in rows[8:]:
            row['metrics']['time_s'] = 10.5 if row['lap'] % 2 else 10.
        self.assertFalse(learn(rows)['technique'])

    def test_unknown_conditions_and_different_controls_do_not_match(self):
        for key in ('fuel', 'temp', 'compound', 'wet'):
            rows = passes()
            for row in rows:
                row['conditions'][key] = None
            self.assertFalse(learn(rows)['technique'], key)
        rows = passes()
        for row in rows:
            if row['lap'] % 2:
                row['controls']['tc'] = 7.
        self.assertFalse(learn(rows)['technique'])

    def test_faster_boundary_with_slower_exit_is_not_promoted(self):
        rows = passes()
        for row in rows:
            if row['lap'] % 2:
                row['metrics']['end_speed'] = 40.
        self.assertFalse(learn(rows)['technique'])

    def test_settings_are_reported_by_observed_value_without_map_order_assumptions(self):
        rows = passes()
        for row in rows:
            row['controls']['abs'] = 7. if row['lap'] % 2 else 3.
            row['metrics']['release_m'] = 20.
            row['metrics']['end_speed'] = 47. if row['lap'] % 2 else 45.
        item = learn(rows)['settings'][0]
        self.assertEqual(item['control'], 'abs')
        self.assertEqual(item['preferred_value'], 7.)
        self.assertFalse(item['causal'])
        self.assertFalse(item['actionable'])

    def test_setting_time_alone_and_one_way_warmup_are_inconclusive(self):
        for alternating in (True, False):
            rows = passes()
            for row in rows:
                row['conditions']['fuel'] = 20.
                first = row['lap']%2 == 1 if alternating else row['lap']<=8
                row['controls']['tc'] = 3 if first else 4
                row['metrics'].update(time_s=10. if first else 9.5,
                                      end_speed=45 if alternating or first else 47)
            item = learn(rows)['settings'][0]
            self.assertIsNone(item['preferred_value'])
            self.assertEqual(item['state'], 'INCONCLUSIVE')

    def test_two_control_changes_do_not_become_a_single_setting_result(self):
        rows = passes()
        for row in rows:
            if row['lap'] % 2:
                row['controls'].update(bb=53., abs=4.)
        self.assertFalse(learn(rows)['settings'])

    def test_connected_corner_result_uses_full_window(self):
        rows = passes(feature='entry_speed', kind='chain')
        for row in rows:
            row['metrics']['entry_speed'] += 25.
            row['metrics']['corner_time_s'] = 4.08 if row['lap'] % 2 else 4.
        item = learn(rows)['chains'][0]
        self.assertEqual(item['action'], 'chain_entry_slower')
        self.assertAlmostEqual(item['gain_s'], .4)

    def test_impact_without_a_kerb_signal_is_named_as_an_impact(self):
        rows = passes(feature='impact_score')
        for row in rows:
            row['impact_verified'] = False
        item = learn(rows)['impacts'][0]
        self.assertFalse(item['kerb_verified'])
        self.assertIn('충격', item['text'])

    def test_current_condition_extrapolation_and_same_lap_are_rejected(self):
        rows = passes()
        model = learn(rows)['technique'][0]
        current = copy.deepcopy(rows[-1])
        current['lap'] = 20
        current['conditions']['fuel'] = rows[-1]['conditions']['fuel']
        self.assertTrue(applicable(model, current))
        current['conditions']['temp'] = 60.
        self.assertFalse(applicable(model, current))
        current = copy.deepcopy(rows[-1])
        self.assertFalse(applicable(model, current))

    def test_history_is_bounded_deduplicated_and_atomic_in_isolated_storage(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'driving.json'
            history = DrivingHistory(path, limit=12)
            history.update(passes())
            history.update(passes())
            loaded = DrivingHistory(path, limit=12).rows()
            self.assertEqual(len(loaded), 12)
            self.assertEqual(len({r['id'] for r in loaded}), 12)
            self.assertFalse(list(Path(folder).glob('*.tmp')))

    def test_setting_stability_gain_is_separate_from_time_gain(self):
        rows=passes()
        for row in rows:
            low=row['lap']%2==1
            row['controls']['abs']=7. if low else 3.
            row['metrics'].update(time_s=10.,release_m=20.,corrections=0 if low else 3)
        item=learn(rows)['settings'][0]
        self.assertEqual(item['state'],'STABILITY_CONFIRMED')
        self.assertEqual(item['preferred_value'],7.)
        self.assertNotIn('gain_s',item)

    def test_setting_faster_with_worse_stability_has_no_preferred_value(self):
        rows=passes()
        for row in rows:
            low=row['lap']%2==1
            row['controls']['abs']=7. if low else 3.
            row['metrics'].update(release_m=20.,corrections=3 if low else 0)
        item=learn(rows)['settings'][0]
        self.assertEqual(item['state'],'INCONCLUSIVE')
        self.assertIsNone(item['preferred_value'])


if __name__ == '__main__':
    unittest.main()
