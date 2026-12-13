"""Durability, chronological updates, identity isolation and real offline reading."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np

from personal_bests import PersonalBestStore, classification_for, digest, recording_records, scope_for
from personal_best_library import PersonalBestLibrary, register_routes


SCOPE = dict(game='iracing', car='7', track='8', layout='')


def source(rows, *, scope=None, source_id=None, car_name='', classification=None):
    scope = scope or SCOPE
    return dict(game=scope['game'], source_id=source_id or 'a' * 64, scope=scope, labels={'car': car_name}, classification=classification,
        laps=[dict(event_id=digest([scope, stamp, number, milliseconds]), recorded_at=stamp,
                   lap_number=number, lap_time_ms=milliseconds) for number, (stamp, milliseconds) in enumerate(rows, 1)])


class PersonalBestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.store = PersonalBestStore(self.folder / 'personal.sqlite3')
        self.enterContext(patch.dict('os.environ', {'IRACING_LMU_CAR_MODELS_PATH': str(self.folder / 'models.json')}))

    def view(self, scope=SCOPE):
        return self.store.view(digest(scope), scope['game'])

    def test_cross_car_course_best_never_mixes_classes_in_either_game(self):
        classes = ('GT3', 'GT4', 'Porsche Cup', 'LMP2')
        for game in ('iracing', 'lmu'):
            scopes = {}
            for index, name in enumerate(classes):
                scope = dict(game=game, track='multiclass-course', layout='GP', car=name+'-own')
                scopes[name] = scope
                cls = dict(key=game+':name:'+name.casefold(), name=name)
                self.store.remember(source([(None, 120000-index*10000)], scope=scope, car_name=name+' own', classification=cls))
                self.store.remember(source([(None, 119000-index*10000)], scope={**scope, 'car':name+'-other'}, car_name=name+' other', classification=cls))
            # A still faster unclassified car cannot enter any class summary.
            self.store.remember(source([(None, 50000)], scope={**scopes['GT3'], 'car':'unknown'}, car_name='Unknown'))
            for index, name in enumerate(classes):
                with self.subTest(game=game, selected_class=name):
                    view = self.view(scopes[name])
                    self.assertEqual(view['course_best']['car_name'], name+' other')
                    self.assertEqual(view['course_best']['lap_time_ms'], 119000-index*10000)
                    self.assertEqual(view['course_best_scope'], 'SAME_CLASS')
                    self.assertEqual(view['course_class'], name)

    def test_legacy_unclassified_scope_only_uses_its_own_car(self):
        self.store.remember(source([(None, 120000)], car_name='Own'))
        self.store.remember(source([(None, 80000)], scope={**SCOPE, 'car':'other'}, car_name='LMP2'))
        before = self.store.path.read_bytes()
        view = self.view()
        self.assertEqual(view['course_best']['car_name'], 'Own')
        self.assertEqual(view['course_best_scope'], 'SAME_CAR')
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_recording_class_comes_from_own_driver_not_first_or_display_name(self):
        item = self.telemetry()
        item.metadata['car_name'] = 'Porsche 911 GT3 Cup'
        item.session_info = {'DriverInfo': {'DriverCarIdx': 8, 'Drivers': [
            {'CarIdx': 2, 'CarClassID': 74, 'CarClassShortName': 'GT3'},
            {'CarIdx': 8, 'CarClassID': 999, 'CarClassShortName': 'Porsche Cup'}]}}
        payload = recording_records(item, 'a'*64)
        self.assertEqual(payload['classification'], dict(key='iracing:class:porsche-cup', name='Porsche Cup'))
        item.session_info['DriverInfo']['DriverCarIdx'] = 12
        self.assertIsNone(recording_records(item, 'a'*64)['classification'])
        item.metadata.update(game='lmu', car_class='LMP2')
        self.assertEqual(recording_records(item, 'a'*64)['classification'], dict(key='lmu:name:lmp2', name='LMP2'))

    def test_native_car_class_is_stable_across_series_ids_and_never_shares_gtp(self):
        item = self.telemetry()
        item.session_info = {'DriverInfo': {'DriverCarIdx': 0, 'Drivers': [
            {'CarIdx':0, 'CarClassID':4029, 'CarClassShortName':'bmwm4gt3'}]}}
        for path, expected in [('bmwm4gt3','gt3'), ('bmwlmdh','gtp'), ('porsche9922cup','porsche-cup'),
                               ('dallarap217','lmp2'), ('porsche718gt4','gt4')]:
            item.metadata['car_path'] = path
            for class_id in (2708, 4011, 4029, 4098):
                with self.subTest(car_path=path, session_class=class_id):
                    item.session_info['DriverInfo']['Drivers'][0]['CarClassID'] = class_id
                    item.session_info['DriverInfo']['Drivers'][0]['CarClassShortName'] = path
                    self.assertEqual(recording_records(item, 'a'*64)['classification']['key'], 'iracing:class:'+expected)

    def test_generic_series_class_id_without_a_known_vehicle_cannot_group_cars(self):
        item = self.telemetry()
        item.session_info = {'DriverInfo': {'DriverCarIdx':0, 'Drivers':[
            {'CarIdx':0, 'CarClassID':4011, 'CarClassShortName':'IMSA23'}]}}
        self.assertIsNone(recording_records(item, 'a'*64)['classification'])

    def temerario(self):
        item = self.telemetry()
        item.metadata.update(car_path='lamborghinitemerariogt3', car_name='Lamborghini Temerario GT3',
                             track_name='Monza')
        item.channels['SessionTime'] = np.array([100., 154.6655, 209.331, 263.2865, 317.242])
        item.laps = [SimpleNamespace(valid=True, complete=True, lap_time_s=seconds,
                                     start_idx=start, end_idx=end, lap_number=number)
                     for number, (seconds, start, end) in enumerate(((109.331, 0, 2), (107.911, 2, 4)), 1)]
        return item

    def stored_laps(self):
        with self.store.connection() as db:
            return [tuple(row) for row in db.execute('SELECT * FROM laps ORDER BY event_id')]

    def test_temerario_exact_path_has_stable_gt3_class_across_event_ids(self):
        item = self.temerario()
        for path in ('lamborghinitemerariogt3', '/LAMBORGHINITEMERARIOGT3/', '\\lamborghinitemerariogt3\\'):
            item.metadata['car_path'] = path
            for event_id in (2708, 4011, 4029, 4098):
                with self.subTest(path=path, event_class_id=event_id):
                    item.session_info = {'DriverInfo': {'DriverCarIdx': 0, 'Drivers': [
                        {'CarIdx': 0, 'CarClassID': event_id, 'CarClassShortName': 'IMSA23'}]}}
                    self.assertEqual(classification_for(item, 'iracing'),
                                     dict(key='iracing:class:gt3', name='GT3'))

    def test_temerario_names_similar_paths_and_foreign_game_do_not_supply_class(self):
        item = self.temerario()
        item.metadata['car_class'] = 'GT3'
        item.session_info = {'DriverInfo': {'DriverCarIdx': 0, 'Drivers': [
            {'CarIdx': 0, 'CarClassID': 4011, 'CarClassShortName': 'IMSA23'}]}}
        for path in ('', 'lamborghinitemerario', 'lamborghinitemerariogt3evo',
                     'other/lamborghinitemerariogt3', 'unknown-gt3'):
            with self.subTest(path=path):
                item.metadata['car_path'] = path
                self.assertIsNone(classification_for(item, 'iracing'))
        item.metadata.update(game='lmu', car_path='lamborghinitemerariogt3', car_class=None)
        self.assertIsNone(recording_records(item, 'a' * 64)['classification'])
        item.metadata['car_class'] = 'LMP2'
        self.assertEqual(classification_for(item, 'lmu'), dict(key='lmu:name:lmp2', name='LMP2'))

    def test_temerario_class_does_not_grant_unverified_model_settings(self):
        from race_braking import BIAS_STEP, DRY_ABS, bias_ticks
        from race_wheelspin import MAPS
        from setup_capabilities import GT3, profile_for
        from slip_vehicle_geometry import WHEELBASE_M, geometry
        car = 'lamborghinitemerariogt3'
        self.assertEqual(classification_for(self.temerario(), 'iracing')['name'], 'GT3')
        self.assertNotIn(car, GT3)
        self.assertEqual(profile_for(dict(game='iracing', car_path=car)), {})
        # Tire-dependent TC and wet ABS support grant no pit, BB or geometry privilege.
        self.assertEqual(DRY_ABS[car], range(2, 8))
        from temerario_controls import tc_positions
        self.assertEqual(tc_positions(0), range(2, 8))
        self.assertEqual(tc_positions(1), range(8, 13))
        for mapping in (MAPS, BIAS_STEP, WHEELBASE_M):
            self.assertNotIn(car, mapping)
        self.assertIsNone(bias_ticks(car, 50.))
        unknown_geometry = geometry(car, '')
        self.assertIsNone(unknown_geometry['wheelbase_m'])
        self.assertIsNone(unknown_geometry['rear_offset_m'])
        self.assertFalse(unknown_geometry['coaching_eligible'])
        self.assertIn('GEOMETRY_UNKNOWN', unknown_geometry['reason_codes'])

    def test_temerario_new_recording_compares_only_same_class_course_and_keeps_own_laps(self):
        payload = recording_records(self.temerario(), 'a' * 64)
        self.assertEqual(self.store.remember(payload), 2)
        cls = dict(key='iracing:class:gt3', name='GT3')
        scope = payload['scope']
        other = {**scope, 'car': 'bmwm4gt3'}
        self.store.remember(source([(None, 106000)], scope=other, car_name='BMW M4 GT3', classification=cls))
        for change, classification in [({'game': 'lmu'}, dict(key='lmu:name:gt3', name='GT3')),
                                       ({'track': 'other'}, cls), ({'layout': 'short'}, cls),
                                       ({'car': 'gtp'}, dict(key='iracing:class:gtp', name='GTP')),
                                       ({'car': 'unknown'}, None)]:
            self.store.remember(source([(None, 80000)], scope={**other, **change}, classification=classification))
        view = self.view(scope)
        self.assertEqual(view['course_class'], 'GT3')
        self.assertEqual(view['course_best']['car_name'], 'BMW M4 GT3')
        self.assertEqual(view['course_best']['scope_id'], digest(other))
        self.assertEqual(view['lap_count'], 2)
        self.assertEqual(view['best']['lap_time_ms'], 107911)
        self.assertEqual(sorted(row[5] for row in self.stored_laps() if row[1] == digest(scope)), [107911, 109331])
        self.assertIsNone(self.store.view(digest(scope), 'lmu')['best'])

    def test_temerario_reimport_enriches_unknown_class_without_changing_lap_rows(self):
        payload = recording_records(self.temerario(), 'a' * 64)
        self.store.remember({**payload, 'classification': None})
        before = self.stored_laps()
        self.assertEqual(self.view()['course_best_scope'], 'SAME_CAR')
        self.assertEqual(self.store.remember(payload), 0)
        self.assertEqual(self.stored_laps(), before)
        self.assertEqual(self.view()['course_class'], 'GT3')
        self.assertEqual(self.view()['lap_count'], 2)

    def test_temerario_v2_checkpoint_rechecks_once_and_retains_all_existing_lap_rows(self):
        path = self.folder / 'drive.ibt'
        path.write_bytes(b'fake telemetry')
        item = self.temerario()
        item.path = path
        source_id = hashlib.sha256(path.read_bytes()).hexdigest()
        payload = recording_records(item, source_id)
        key = digest(os.path.normcase(str(path.resolve())))
        self.store.remember({**payload, 'classification': None},
                            ('iracing', key, path.stat().st_size, path.stat().st_mtime_ns))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE files SET version='personal-bests-v2-class'")
        self.store.remember(source([(None, 106000)], scope={**SCOPE, 'car': 'bmwm4gt3'},
                                   car_name='BMW M4 GT3', classification=dict(key='iracing:class:gt3', name='GT3')))
        before = self.stored_laps()
        summarize = unittest.mock.Mock(side_effect=lambda path, source_id, stopped: recording_records(item, source_id))
        service = PersonalBestLibrary(allowed_paths=lambda game: [path],
                                      store_factory=lambda: self.store, summarize=summarize)
        for run in range(2):
            service.start('iracing'); service.thread.join(5)
            self.assertEqual(service.status('iracing')['status'], 'COMPLETE')
            self.assertEqual(service.status('iracing')['added'], 0)
        self.assertEqual(summarize.call_count, 1)
        self.assertEqual(self.stored_laps(), before)
        self.assertEqual(self.view()['course_class'], 'GT3')
        self.assertEqual(self.view()['course_best']['car_name'], 'BMW M4 GT3')
        self.assertEqual(self.view()['lap_count'], 2)
        self.assertEqual(self.store.checkpoints('iracing')[key], (path.stat().st_size, path.stat().st_mtime_ns))

    def test_temerario_deleted_unknown_and_legacy_records_survive_recheck_without_inference(self):
        item = self.temerario()
        item.path.write_bytes(b'fake telemetry')
        payload = recording_records(item, 'a' * 64)
        self.store.remember({**payload, 'classification': None},
                            ('iracing', digest(os.path.normcase(str(item.path.resolve()))),
                             item.path.stat().st_size, item.path.stat().st_mtime_ns))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE files SET version='personal-bests-v2-class'")
        item.path.unlink()
        self.store.remember(source([(None, 80000)], scope={**SCOPE, 'car': 'bmwm4gt3'},
                                   classification=dict(key='iracing:class:gt3', name='GT3')))
        before = self.stored_laps()
        summarize = unittest.mock.Mock()
        service = PersonalBestLibrary(allowed_paths=lambda game: [],
                                      store_factory=lambda: self.store, summarize=summarize)
        service.start('iracing'); service.thread.join(5)
        self.assertEqual(service.status('iracing')['status'], 'COMPLETE')
        summarize.assert_not_called()
        self.assertEqual(self.stored_laps(), before)
        view = PersonalBestStore(self.store.path).view(digest(SCOPE), 'iracing')
        self.assertEqual(view['course_best_scope'], 'SAME_CAR')
        self.assertIsNone(view['course_class'])
        self.assertEqual(view['best']['lap_time_ms'], 107911)
        self.assertEqual(view['lap_count'], 2)

    def test_temerario_conflicting_class_is_preserved_after_reimport_and_restart(self):
        payload = recording_records(self.temerario(), 'a' * 64)
        self.store.remember({**payload, 'classification': dict(key='iracing:class:gtp', name='GTP')})
        before = self.stored_laps()
        self.assertEqual(self.store.remember(payload), 0)
        self.assertEqual(self.stored_laps(), before)
        view = PersonalBestStore(self.store.path).view(digest(SCOPE), 'iracing')
        self.assertTrue(view['labels'].get('class_conflict'))
        self.assertEqual(view['course_best_scope'], 'SAME_CAR')
        self.assertIsNone(view['course_class'])
        self.store.remember(payload)
        self.assertTrue(self.view()['labels'].get('class_conflict'))

    def test_temerario_failed_v2_recheck_retains_unknown_records_for_later_retry(self):
        item = self.temerario()
        item.path.write_bytes(b'fake telemetry')
        payload = recording_records(item, 'a' * 64)
        key = digest(os.path.normcase(str(item.path.resolve())))
        self.store.remember({**payload, 'classification': None},
                            ('iracing', key, item.path.stat().st_size, item.path.stat().st_mtime_ns))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE files SET version='personal-bests-v2-class'")
        before = self.stored_laps()
        summarize = unittest.mock.Mock(side_effect=ValueError('Fake corrupt source'))
        service = PersonalBestLibrary(allowed_paths=lambda game: [item.path],
                                      store_factory=lambda: self.store, summarize=summarize)
        service.start('iracing'); service.thread.join(5)
        self.assertEqual(service.status('iracing')['failed'], 1)
        self.assertEqual(summarize.call_count, 1)
        self.assertEqual(self.stored_laps(), before)
        self.assertEqual(self.view()['course_best_scope'], 'SAME_CAR')
        self.assertNotIn(key, self.store.checkpoints('iracing'))

    def test_temerario_actual_synthetic_ibt_child_supplies_exact_class_and_keeps_source(self):
        from test_driver_history_worker import synthetic_ibt
        from driver_history_worker import personal_bests_in_process
        path = self.folder / 'temerario.ibt'
        synthetic_ibt(path)
        raw = bytearray(path.read_bytes())
        size, offset = struct.unpack_from('<2i', raw, 16)
        info = json.loads(raw[offset:offset + size])
        info['DriverInfo']['Drivers'][0].update(CarPath='lamborghinitemerariogt3',
                                               CarClassID=4011, CarClassShortName='IMSA23')
        session = json.dumps(info).encode()
        struct.pack_into('<i', raw, 16, len(session))
        struct.pack_into('<i', raw, 40, struct.unpack_from('<i', raw, 40)[0] + len(session) - size)
        path.write_bytes(raw[:offset] + session + raw[offset + size:])
        before = path.read_bytes(), path.stat().st_mtime_ns
        payload = personal_bests_in_process(path, hashlib.sha256(before[0]).hexdigest(), lambda: False)
        self.assertEqual(payload['classification'], dict(key='iracing:class:gt3', name='GT3'))
        self.assertEqual(payload['scope'], SCOPE)
        self.assertTrue(payload['laps'])
        self.store.remember(payload)
        self.assertEqual(self.view()['course_class'], 'GT3')
        self.assertEqual(self.view()['lap_count'], len(payload['laps']))
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_reimport_enriches_class_without_changing_scope_or_duplicating_laps(self):
        original = source([(None, 100000)], car_name='Own')
        self.store.remember(original)
        cls = dict(key='iracing:id:74', name='GT3')
        self.assertEqual(self.store.remember({**original, 'classification':cls}), 0)
        self.store.remember(source([(None, 99000)], scope={**SCOPE, 'car':'other'}, classification=cls))
        self.assertEqual(self.view()['lap_count'], 1)
        self.assertEqual(self.view()['course_best']['lap_time_ms'], 99000)

    def test_conflicting_class_evidence_never_groups_other_cars(self):
        original = source([(None, 100000)])
        self.store.remember({**original,'classification':dict(key='iracing:id:74',name='GT3')})
        self.store.remember({**original,'classification':dict(key='iracing:id:75',name='Cup')})
        self.store.remember(source([(None, 80000)],scope={**SCOPE,'car':'other'},classification=dict(key='iracing:id:75',name='Cup')))
        self.assertEqual(self.view()['course_best']['lap_time_ms'], 100000)
        self.assertEqual(self.view()['course_best_scope'], 'SAME_CAR')

    def test_out_of_order_import_builds_only_actual_improvements_fastest_first(self):
        self.store.remember(source([('2026-12-05T00:00:00+00:00', 100000)]))
        self.store.remember(source([('2026-11-01T00:00:00+00:00', 110000),
                                   ('2026-11-02T00:00:00+00:00', 112000),
                                   ('2026-11-03T00:00:00+00:00', 105000)]))
        history = self.view()['history']
        self.assertEqual([row['lap_time_ms'] for row in history], [100000, 105000, 110000])
        self.assertEqual([row['improvement_ms'] for row in history], [5000, 5000, None])

    def test_restart_and_deleted_sources_keep_records_and_allow_further_improvements(self):
        original = self.folder / 'old.ibt'
        original.write_bytes(b'original')
        self.store.remember(source([('2026-11-01T00:00:00+00:00', 100000)]))
        original.unlink()
        reopened = PersonalBestStore(self.store.path)
        self.assertEqual(reopened.view(digest(SCOPE), 'iracing')['best']['lap_time_ms'], 100000)
        reopened.remember(source([('2026-12-05T00:00:00+00:00', 99000)]))
        self.assertEqual(len(reopened.view(digest(SCOPE), 'iracing')['history']), 2)

    def test_renamed_copies_and_reimports_do_not_duplicate_updates(self):
        payload = source([('2026-12-05T00:00:00+00:00', 100000)])
        self.assertEqual(self.store.remember(payload), 1)
        self.assertEqual(self.store.remember(payload), 0)
        self.store.remember({**payload, 'source_id': 'b' * 64})
        self.assertEqual(self.view()['lap_count'], 1)

    def test_games_cars_and_layouts_never_mix(self):
        self.store.remember(source([(None, 100000)]))
        for change in [dict(game='lmu'), dict(car='other'), dict(track='other'), dict(layout='short')]:
            scope = {**SCOPE, **change}
            self.store.remember(source([(None, 90000)], scope=scope))
            self.assertEqual(self.view(scope)['best']['lap_time_ms'], 90000)
        self.assertEqual(self.view()['best']['lap_time_ms'], 100000)
        self.assertIsNone(self.store.view(digest(SCOPE), 'lmu')['best'])

    def test_course_best_includes_other_cars_but_isolates_game_track_and_layout(self):
        for game in ('iracing', 'lmu'):
            with self.subTest(game=game):
                scope = {**SCOPE, 'game': game, 'track': 'course-' + game}
                classification = dict(key=game+':name:gt3', name='GT3')
                self.store.remember(source([(None, 100000)], scope=scope, car_name='BMW M4 GT3 EVO', classification=classification))
                self.store.remember(source([(None, 99000)], scope={**scope, 'car': 'mclaren'}, car_name='McLaren 720S GT3 EVO', classification=classification))
                for other in ({'game': 'lmu' if game == 'iracing' else 'iracing', 'car': 'foreign'},
                              {'track': 'elsewhere'}, {'layout': 'short'}):
                    self.store.remember(source([(None, 80000)], scope={**scope, **other}, car_name='Excluded car',
                                               classification={**classification, 'key':({**scope, **other})['game']+':name:gt3'}))
                view = self.view(scope)
                self.assertEqual(view['best']['lap_time_ms'], 100000)
                self.assertEqual(len(view['history']), 1)
                self.assertEqual(view['course_best']['lap_time_ms'], 99000)
                self.assertEqual(view['course_best']['car_name'], 'McLaren 720S GT3 EVO')
                self.assertEqual(view['course_best']['scope_id'], digest({**scope, 'car': 'mclaren'}))

    def test_course_best_survives_restart_and_can_exist_without_current_car_laps(self):
        classification = dict(key='iracing:id:74', name='GT3')
        self.store.remember(source([], classification=classification))
        other = {**SCOPE, 'car': 'other'}
        self.store.remember(source([(None, 99000)], scope=other, car_name='McLaren', classification=classification))
        before = self.store.path.read_bytes()
        view = PersonalBestStore(self.store.path).view(digest(SCOPE), 'iracing')
        self.assertIsNone(view['best'])
        self.assertEqual(view['history'], [])
        self.assertEqual(view['course_best']['car_name'], 'McLaren')
        self.assertEqual(self.store.path.read_bytes(), before)
        self.store.remember(source([(None, 98000)], car_name='BMW'))
        self.assertEqual(self.view()['course_best']['car_name'], 'BMW')

    def test_lmu_course_best_resolves_known_vehicle_model_without_saving(self):
        scope = {**SCOPE, 'game': 'lmu', 'car': 'model-fingerprint'}
        self.store.remember(source([(None, 99000)], scope=scope, car_name='Team WRT #69'))
        with patch('lmu_car_models.model_for', return_value='BMW M4 LMGT3') as resolve:
            self.assertEqual(self.view(scope)['course_best']['car_name'], 'BMW M4 LMGT3')
        resolve.assert_called_once_with('Team WRT #69', 'model-fingerprint')

    def test_empty_course_has_no_invented_time_or_vehicle(self):
        self.assertIsNone(self.view()['course_best'])
        self.store.remember(source([]))
        self.assertIsNone(self.view()['course_best'])

    def test_missing_dates_do_not_invent_a_chronology_or_improvement_amount(self):
        self.store.remember(source([('2026-12-05T00:00:00+00:00', 100000), (None, 99000), (None, 101000)]))
        history = self.view()['history']
        self.assertEqual(len(history), 2)
        self.assertIsNone(history[0]['recorded_at'])
        self.assertIsNone(history[0]['improvement_ms'])

    def test_reading_an_absent_store_does_not_create_it(self):
        self.assertIsNone(self.view()['best'])
        self.assertFalse(self.store.path.exists())

    def test_lmu_model_and_track_layout_identity(self):
        metadata = dict(car_name='Team A #1', car_model_key='mclaren-720s-gt3', track_name='Monza', track_config='GP')
        self.assertEqual(scope_for(metadata, 'lmu'), scope_for({**metadata, 'car_name': 'Team B #9'}, 'lmu'))
        self.assertNotEqual(scope_for(metadata, 'lmu'), scope_for({**metadata, 'track_config': 'Short'}, 'lmu'))

    def telemetry(self):
        lap = SimpleNamespace(valid=True, complete=True, lap_time_s=90., start_idx=0, end_idx=2, lap_number=1)
        return SimpleNamespace(path=self.folder / 'recording.ibt', metadata=dict(car_platform_id=7, track_platform_id=8),
            session_info={}, tick_rate=1., channels={'SessionTime': np.array([100., 145., 190.])}, laps=[lap])

    def test_extraction_uses_native_date_and_never_file_mtime(self):
        telemetry = self.telemetry()
        with patch('session_log_extras.recording_window', return_value=(1800000000., 1800000090.)):
            records = recording_records(telemetry, 'a' * 64)
        self.assertEqual(records['laps'][0]['recorded_at'], datetime.fromtimestamp(1800000090., timezone.utc).isoformat(timespec='milliseconds'))
        with patch('session_log_extras.recording_window', return_value=None):
            self.assertIsNone(recording_records(telemetry, 'a' * 64)['laps'][0]['recorded_at'])

    def test_partial_invalid_replay_and_session_crossings_are_excluded(self):
        for change in ('partial', 'invalid', 'replay', 'session'):
            with self.subTest(change=change):
                telemetry = self.telemetry()
                if change == 'partial': telemetry.laps[0].complete = False
                if change == 'invalid': telemetry.laps[0].valid = False
                if change == 'replay': telemetry.channels['IsReplayPlaying'] = [0, 1, 0]
                if change == 'session': telemetry.channels['SessionNum'] = [0, 1, 1]
                self.assertEqual(recording_records(telemetry, 'a' * 64)['laps'], [])

    def test_imported_reference_is_not_a_personal_record(self):
        telemetry = self.telemetry()
        telemetry.metadata['imported'] = True
        self.assertEqual(recording_records(telemetry, 'a' * 64), {'skip_reason': 'IMPORTED_REFERENCE'})

    def test_actual_reader_child_is_offline_and_keeps_only_valid_complete_laps(self):
        from test_driver_history_worker import synthetic_ibt
        from driver_history_worker import personal_bests_in_process
        path = self.folder / 'native.ibt'
        source_id = synthetic_ibt(path)
        with patch.dict('os.environ', {'IRACING_DATA_DIR': str(self.folder), 'IRACING_TUNER_DB_PATH': str(self.folder/'unused.sqlite3')}):
            payload = personal_bests_in_process(path, source_id, lambda: False)
        self.assertTrue(payload['laps'])
        self.store.remember(payload)
        self.assertEqual(self.store.view(digest(payload['scope']), 'iracing')['lap_count'], len(payload['laps']))
        self.assertFalse((self.folder / 'unused.sqlite3').exists())

    def test_background_import_checkpoint_restart_and_source_deletion(self):
        path = self.folder / 'drive.ibt'
        path.write_bytes(b'recording')
        calls = []
        def summarize(path, source_id, stopped):
            calls.append(path)
            return source([(None, 100000)], source_id=source_id)
        service = PersonalBestLibrary(allowed_paths=lambda game: [path] if path.exists() else [],
            store_factory=lambda: self.store, summarize=summarize)
        service.start('iracing'); service.thread.join(5)
        self.assertEqual(service.status('iracing')['status'], 'COMPLETE')
        service.start('iracing'); service.thread.join(5)
        self.assertEqual(len(calls), 1)
        path.unlink()
        service.start('iracing'); service.thread.join(5)
        self.assertEqual(self.view()['best']['lap_time_ms'], 100000)

    def test_previous_checkpoints_are_reparsed_once_to_enrich_classes_without_duplicate_laps(self):
        path = self.folder/'drive.ibt'
        path.write_bytes(b'recording')
        payload = source([(None,100000)])
        self.store.remember(payload, ('iracing',digest(str(path)),path.stat().st_size,path.stat().st_mtime_ns))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE files SET version='personal-bests-v1'")
        summarize = unittest.mock.Mock(return_value={**payload,'classification':dict(key='iracing:class:gt3',name='GT3')})
        service = PersonalBestLibrary(allowed_paths=lambda game:[path],store_factory=lambda:self.store,summarize=summarize)
        service.start('iracing');service.thread.join(5)
        self.assertEqual(service.status('iracing')['status'],'COMPLETE')
        self.assertEqual(summarize.call_count,1)
        service.start('iracing');service.thread.join(5)
        self.assertEqual(summarize.call_count,1)
        self.assertEqual(self.view()['lap_count'],1)
        self.assertEqual(self.view()['course_class'],'GT3')

    def test_wal_is_not_read_and_driving_waits_without_losing_the_file(self):
        path = self.folder / 'drive.duckdb'
        path.write_bytes(b'recording')
        wal = Path(str(path) + '.wal'); wal.write_bytes(b'writing')
        summarize = unittest.mock.Mock()
        service = PersonalBestLibrary(allowed_paths=lambda game: [path], store_factory=lambda: self.store, summarize=summarize)
        service.start('lmu'); service.thread.join(5)
        summarize.assert_not_called()
        busy = threading.Event(); busy.set()
        service = PersonalBestLibrary(allowed_paths=lambda game: [path], can_run=busy.is_set,
            store_factory=lambda: self.store, summarize=summarize)
        service.start('lmu'); service.shutdown(wait=True, timeout=5)
        summarize.assert_not_called()

    def test_routes_validate_context_and_read_persisted_records_without_sources(self):
        classification = dict(key='iracing:id:74', name='GT3')
        self.store.remember(source([(None, 100000)], classification=classification))
        self.store.remember(source([(None, 99000)], scope={**SCOPE, 'car': 'other'}, car_name='McLaren', classification=classification))
        library = PersonalBestLibrary(allowed_paths=lambda game: [], store_factory=lambda: self.store)
        app = FastAPI(); register_routes(app, library, lambda game, filename: SCOPE)
        client = TestClient(app)
        self.assertEqual(client.post('/api/personal-bests/context', json=dict(game='iracing', filename='own.ibt')).json()['scope_id'], digest(SCOPE))
        self.assertEqual(client.get('/api/personal-bests/' + digest(SCOPE)).json()['best']['lap_time_ms'], 100000)
        self.assertEqual(client.get('/api/personal-bests/' + digest(SCOPE)).json()['course_best']['car_name'], 'McLaren')
        self.assertEqual(client.get('/api/personal-bests/invalid').status_code, 422)
        self.assertEqual(client.post('/api/personal-bests/context', json=dict(game='unknown', filename='own.ibt')).status_code, 422)


if __name__ == '__main__':
    unittest.main()
