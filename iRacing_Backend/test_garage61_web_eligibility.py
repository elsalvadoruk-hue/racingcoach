"""Real metadata/registration, owned CSVs and reached web admission barriers."""
import ast
import copy
import json
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, Optional
import unittest
from unittest.mock import Mock, patch

import numpy as np
import garage61_reader as reader
from garage61_filename import garage61_filename_metadata
from overlay_reference import OverlayReference, live_request
from test_overlay_reference import live, metadata, wait_for

OBSERVATIONS = []


def production(folder):
    source = Path(__file__).with_name('backend_api.py')
    tree = ast.parse(source.read_text(encoding='utf-8-sig'))
    names = {'_read_json_object', '_reference_catalog', '_reference_sidecar', 'garage61_reference_metadata'}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    nodes += [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Garage61ReferenceReader']
    ns = dict(Path=Path, Any=Any, Optional=Optional, json=json, garage61_filename_metadata=garage61_filename_metadata,
        _Garage61ReferenceReader=reader.Garage61ReferenceReader, RegisteredGarage61Provider=reader.RegisteredGarage61Provider,
        EXTERNAL_REFERENCE_DIR=folder, EXTERNAL_REFERENCE_CATALOG_PATH=folder/'garage61_catalog.json',
        OverlayReference=OverlayReference, load_task_overlay_reference=Mock(side_effect=AssertionError('No pinned load')),
        PersonalOverlayLoader=lambda *args: Mock(return_value=None), overlay_personal_paths=lambda game: (), TelemetryAnalyzer=object)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), ns)
    assignment = next(n for n in tree.body if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == 'overlay_controller' for t in n.targets))
    expression = next(k.value for k in assignment.value.keywords if k.arg == 'reference')
    return eval(compile(ast.Expression(body=expression), str(source), 'eval'), ns), ns


class WebEligibilityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('overlay_reference.g61._token_from_sources', return_value=(None, None)))
        self.raw = ('Speed,LapDistPct,Brake,Throttle,SteeringWheelAngle\n'
            +'\n'.join(f'50,{i/1000},0.2,0.8,0' for i in range(1001))).encode()
        self.view = live()
        self.view['identity'].update(game='iracing', car_name='Test Car', track_name='Test Track', track_config='Full')
        self.serial = 0

    def case(self, *, in_live=False):
        self.serial += 1
        folder = self.root/str(self.serial)
        folder.mkdir()
        parent = folder/'live' if in_live else folder
        parent.mkdir(exist_ok=True)
        path = parent/'Garage 61 - Driver - Test Car - Test Track (Full) - 01.40.000 - WEB.csv'
        path.write_bytes(self.raw)
        service, ns = production(folder)
        self.addCleanup(service.close)
        return service, ns, path

    def mutate(self, ns, path, kind):
        api = dict(source_type='GARAGE61_API', lap_id='WEB', game='iracing', clean=False)
        if kind == 'null-sidecar':
            api.pop('game')
            api['simulator'] = None
        if kind in ('catalog', 'items'):
            target = ns['EXTERNAL_REFERENCE_CATALOG_PATH']
            payload = {'laps': {'WEB': api}} if kind == 'catalog' else {'items': [api]}
        else:
            target = Path(str(path)+'.meta.json') if kind == 'second-sidecar' else path.with_suffix('.meta.json')
            payload = api
        self.assertFalse(target.exists())
        target.write_text(json.dumps(payload), encoding='utf-8')
        return target

    def healthy(self, service, path):
        self.assertEqual(service.status()['state'], 'READY')
        self.assertTrue(service.status()['unverified_conditions'])
        self.assertIn('180일', service.status()['condition_note'])
        self.assertIsNotNone(service.enrich(self.view)['comparison'])
        for key in ('game', 'simulator', 'clean', 'weather_declared_wet', 'fuel_l', 'tire_compound', 'start_time'):
            self.assertNotIn(key, service.reference.meta)
        np.testing.assert_allclose(service.reference.grid['Brake'], .2)
        np.testing.assert_allclose(service.reference.grid['Throttle'], .8)
        self.assertEqual(path.read_bytes(), self.raw)

    def race(self, boundary, kind, *, in_live=False, same_run=False):
        service, ns, path = self.case(in_live=in_live)
        entered, release = threading.Event(), threading.Event()
        calls, parses = [], []
        clock = [1000.]
        service.clock = lambda: clock[0]
        owner, method = {
            'selection': (reader.RegisteredGarage61Provider, 'parse_web'),
            'parsed': (reader.Garage61ReferenceReader, 'parse'),
            'issued': (reader.RegisteredGarage61Provider, 'parse_web'),
            'metadata-validated': (reader.RegisteredGarage61Provider, 'compatibility_metadata'),
            'consumed': (reader.RegisteredGarage61Provider, 'consume'),
            'prepared': (OverlayReference, '_prepare'),
        }[boundary]
        original = getattr(owner, method)
        ordinary = reader.Garage61ReferenceReader.parse
        def counted(obj):
            result = ordinary(obj)
            parses.append(result)
            return result
        def reached(obj, *args, **kwargs):
            if boundary == 'selection' and not calls:
                calls.append(True)
                entered.set()
                self.assertTrue(release.wait(3))
                return original(obj, *args, **kwargs)
            result = original(obj, *args, **kwargs)
            if not calls:
                calls.append(True)
                entered.set()
                self.assertTrue(release.wait(3))
            return result
        record = dict(boundary=boundary, mutation=kind, in_live=in_live, same_run=same_run)
        with patch.object(reader.Garage61ReferenceReader, 'parse', new=counted):
            # When the reached body is parse itself, count its genuine result here.
            if boundary == 'parsed':
                original = counted
            with patch.object(owner, method, new=reached):
                try:
                    service.observe(self.view, True)
                    self.assertTrue(entered.wait(3), record)
                    target = self.mutate(ns, path, kind)
                    release.set()
                    wait_for(lambda: service.status()['state'] != 'LOADING')
                    record.update(reached=True, result=service.status(), parses_before_recovery=len(parses),
                        incorrect_publication=service.reference is not None)
                    self.assertIsNone(service.reference, record)
                    self.assertIsNone(service.enrich(self.view)['comparison'])
                    target.unlink()
                    # A fresh normal request in the same run is permitted after retry.
                    clock[0] += 301
                    recovery = self.view if same_run else {**self.view, 'run_id': 'current-recovery'}
                    service.observe(recovery, True)
                    wait_for(lambda: service.status()['state'] == 'READY')
                    self.healthy(service, path)
                    record.update(recovery=service.status(), recovery_parses=len(parses)-record['parses_before_recovery'])
                    self.assertEqual(record['recovery_parses'], 1)
                finally:
                    release.set()
                    service.close()
                    record['worker_joined'] = not service.worker.is_alive()
                    OBSERVATIONS.append(record)
        self.assertTrue(record['worker_joined'])

    def test_original_late_api_sidecar_red_and_current_recovery(self):
        self.race('selection', 'sidecar')

    def test_original_late_api_catalog_red_and_current_recovery(self):
        self.race('selection', 'catalog')

    def test_original_late_api_null_simulator_red_and_current_recovery(self):
        self.race('selection', 'null-sidecar')

    def test_real_parser_return_before_issuance_rechecks_all_eligibility_inputs(self):
        for kind in ('sidecar', 'second-sidecar', 'catalog', 'items', 'null-sidecar'):
            with self.subTest(kind=kind):
                self.race('parsed', kind)

    def test_real_issuance_return_before_validation_rechecks_eligibility(self):
        for kind in ('sidecar', 'second-sidecar', 'catalog', 'items', 'null-sidecar'):
            with self.subTest(kind=kind):
                self.race('issued', kind)

    def test_real_metadata_validation_return_before_consume_rechecks_eligibility(self):
        for kind in ('sidecar', 'second-sidecar', 'catalog', 'items', 'null-sidecar'):
            with self.subTest(kind=kind):
                self.race('metadata-validated', kind)

    def test_real_consume_return_before_publication_rechecks_eligibility(self):
        for kind in ('sidecar', 'second-sidecar', 'catalog', 'items', 'null-sidecar'):
            with self.subTest(kind=kind):
                self.race('consumed', kind)

    def test_real_prepare_return_before_worker_publication_rechecks_eligibility(self):
        for kind in ('sidecar', 'second-sidecar', 'catalog', 'items', 'null-sidecar'):
            with self.subTest(kind=kind):
                self.race('prepared', kind)

    def test_live_source_checks_actual_root_catalog_and_same_run_recovery(self):
        self.race('consumed', 'catalog', in_live=True, same_run=True)
        self.race('prepared', 'second-sidecar', in_live=True, same_run=True)

    def test_observed_sidecar_and_catalog_aba_revokes_original_operation(self):
        for kind in ('sidecar', 'second-sidecar', 'catalog', 'items'):
            with self.subTest(kind=kind):
                service, ns, path = self.case()
                provider = service.web_provider
                origin = provider.parse_web(path, 5000)
                target = self.mutate(ns, path, kind)
                with self.assertRaises(ValueError):
                    provider.compatibility_metadata(origin, path, 5000)
                target.unlink()
                with self.assertRaises(ValueError):
                    provider.consume(origin, path, 5000)
                current = provider.parse_web(path, 5000)
                provider.consume(current, path, 5000)
                provider.validate_publication(current, path, 5000)

    def test_consumed_operation_aba_and_publication_reuse_are_refused(self):
        service, ns, path = self.case()
        provider = service.web_provider
        cap = provider.parse_web(path, 5000)
        provider.consume(cap, path, 5000)
        target = self.mutate(ns, path, 'catalog')
        with self.assertRaises(ValueError):
            provider.validate_publication(cap, path, 5000)
        target.unlink()
        with self.assertRaises(ValueError):
            provider.validate_publication(cap, path, 5000)
        current = provider.parse_web(path, 5000)
        provider.consume(current, path, 5000)
        provider.validate_publication(current, path, 5000)
        with self.assertRaises(ValueError):
            provider.validate_publication(current, path, 5000)

    def test_catalog_file_binding_survives_same_size_mtime_and_inode_mutations(self):
        service, ns, path = self.case()
        catalog = ns['EXTERNAL_REFERENCE_CATALOG_PATH']
        raw = b'{"laps":{"OTHER":{"clean":false}}}'
        catalog.write_bytes(raw)
        provider = service.web_provider
        for replace_inode in (False, True):
            cap = provider.parse_web(path, 5000)
            stamp = catalog.stat()
            if replace_inode:
                other = catalog.with_name('replacement.json')
                other.write_bytes(raw)
                os.utime(other, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                other.replace(catalog)
                self.assertNotEqual(stamp.st_ino, catalog.stat().st_ino)
            else:
                catalog.write_bytes(raw.replace(b'OTHER', b'OTHER'.lower()))
                os.utime(catalog, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                self.assertEqual(stamp.st_size, catalog.stat().st_size)
            with self.assertRaises(ValueError):
                provider.consume(cap, path, 5000)
            catalog.write_bytes(raw)
        self.assertIsNotNone(provider.consume(provider.parse_web(path, 5000), path, 5000))

    def test_genuine_metadata_association_cannot_be_erased_with_one_surface_marker(self):
        for removed in ('source_type', 'metadata_source', 'metadata_enriched'):
            service, ns, path = self.case()
            genuine = ns['garage61_reference_metadata']
            returned = []
            def lookup(value):
                target = self.mutate(ns, path, 'null-sidecar')
                try:
                    result = genuine(value)
                    returned.append(copy.deepcopy(result))
                finally:
                    target.unlink()
                result.pop(removed)
                return result
            provider = reader.RegisteredGarage61Provider(lookup)
            with self.subTest(removed=removed):
                with self.assertRaises(ValueError):
                    provider.parse_web(path, 5000)
                self.assertTrue(returned[0]['metadata_enriched'])
                self.assertEqual(returned[0]['metadata_source'], 'GARAGE61_API')
                self.assertNotIn('simulator', returned[0])  # Ordinary merge stays unchanged.
                self.assertEqual(len(provider._issued), 0)

    def test_lookup_metadata_change_and_observed_aba_revoke_without_reparsing(self):
        service, ns, path = self.case()
        changes = {}
        genuine = ns['garage61_reference_metadata']
        provider = reader.RegisteredGarage61Provider(lambda value: {**genuine(value), **changes})
        for change in ({'metadata_enriched': True}, {'metadata_source': 'GARAGE61_API'},
                       {'source_type': 'GARAGE61_API'}, {'simulator': None}, {'game': ''}):
            cap = provider.parse_web(path, 5000)
            changes.update(change)
            with self.assertRaises(ValueError):
                provider.compatibility_metadata(cap, path, 5000)
            changes.clear()
            with self.assertRaises(ValueError):
                provider.consume(cap, path, 5000)
        self.assertIsNotNone(provider.consume(provider.parse_web(path, 5000), path, 5000))

    def test_actual_parsed_metadata_association_is_checked_before_issuance(self):
        service, ns, path = self.case()
        ordinary = reader.Garage61ReferenceReader.parse
        for fields in ({'metadata_enriched': True}, {'metadata_source': 'SIDECAR'}, {'source_type': 'GARAGE61_API'}):
            def parsed(obj):
                lap = ordinary(obj)
                lap.metadata.update(fields)
                return lap
            with patch.object(reader.Garage61ReferenceReader, 'parse', new=parsed):
                with self.assertRaises(ValueError):
                    service.web_provider.parse_web(path, 5000)
            self.assertEqual(len(service.web_provider._issued), 0)

    def test_new_verified_api_request_recovers_via_ordinary_priority_path(self):
        service, ns, path = self.case()
        target = self.mutate(ns, path, 'sidecar')
        service.observe(self.view, True)
        wait_for(lambda: service.status()['state'] != 'LOADING')
        self.assertIsNone(service.reference)
        verified = metadata(lap_id='WEB', game='iracing', source_type='GARAGE61_API')
        target.write_text(json.dumps(verified), encoding='utf-8')
        service.observe({**self.view, 'run_id': 'new-verified-request'}, True)
        wait_for(lambda: service.status()['state'] == 'READY')
        self.assertFalse(service.status().get('unverified_conditions', False))
        self.assertTrue(service.reference.meta['metadata_enriched'])
        self.assertEqual(service.reference.meta['metadata_source'], 'GARAGE61_API')
        np.testing.assert_allclose(service.reference.grid['Brake'], .2)
        self.assertEqual(path.read_bytes(), self.raw)


if __name__ == '__main__':
    unittest.main()


REVOCATION_OBSERVATIONS = []


class ObservedWebBindingRevocationTests(unittest.TestCase):
    """Observed owned changes spend authority; invalid caller arguments do not."""
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder/'Garage 61 - Driver - Test Car - Test Track (Full) - 01.40.000 - WEB.csv'
        self.raw = ('Speed,LapDistPct,Brake,Throttle,SteeringWheelAngle\n'
            +'\n'.join(f'50,{i/1000},0.2,0.8,0' for i in range(1001))).encode()
        self.path.write_bytes(self.raw)
        self.service, self.ns = production(self.folder)
        self.addCleanup(self.service.close)
        self.provider = self.service.web_provider

    def fresh(self):
        cap = self.provider.parse_web(self.path, 5000)
        self.provider.consume(cap, self.path, 5000)
        self.provider.validate_publication(cap, self.path, 5000)
        np.testing.assert_allclose(cap.lap.channels['Brake'], .2)
        np.testing.assert_allclose(cap.lap.channels['Throttle'], .8)
        for key in ('game', 'simulator', 'clean', 'start_time', 'weather_declared_wet', 'fuel_l', 'tire_compound'):
            self.assertNotIn(key, cap.lap.metadata)
        self.assertEqual(self.path.read_bytes(), self.raw)
        return cap

    def observed_aba(self, kind, pending, validator=None):
        cap = self.provider.parse_web(self.path, 5000)
        if pending:
            self.provider.consume(cap, self.path, 5000)
        stamp = self.path.stat()
        saved = copy.deepcopy(cap.lap.metadata)
        saved_path = cap.lap.path
        if kind in ('source_type', 'metadata_source', 'metadata_enriched'):
            cap.lap.metadata[kind] = True if kind == 'metadata_enriched' else 'GARAGE61_API'
        elif kind == 'csv':
            self.path.write_bytes(self.raw.replace(b'0.2,0.8', b'0.3,0.8', 1))
            os.utime(self.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            after = self.path.stat()
            self.assertEqual((after.st_size, after.st_ino, after.st_mtime_ns),
                             (stamp.st_size, stamp.st_ino, stamp.st_mtime_ns))
        elif kind == 'array':
            cap.lap.channels['Brake'][50] = .7
        elif kind == 'lap_path':
            cap.lap.path = self.folder/'elsewhere.csv'
        else:
            raise AssertionError(kind)
        method = getattr(self.provider, validator or ('validate_publication' if pending else 'compatibility_metadata'))
        with self.assertRaises(ValueError):
            method(cap, self.path, 5000)
        retained = cap in self.provider._issued or cap in self.provider._consumed
        cap.lap.metadata.clear()
        cap.lap.metadata.update(saved)
        cap.lap.path = saved_path
        if kind == 'csv':
            self.path.write_bytes(self.raw)
            os.utime(self.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        elif kind == 'array':
            cap.lap.channels['Brake'][50] = .2
        revived = False
        try:
            if not pending:
                self.provider.consume(cap, self.path, 5000)
            self.provider.validate_publication(cap, self.path, 5000)
            revived = True
        except ValueError:
            pass
        fresh = self.fresh()
        self.assertIsNot(fresh, cap)
        REVOCATION_OBSERVATIONS.append(dict(kind=kind, pending=pending, validator=method.__name__,
            first_refused=True, membership_retained=retained, old_operation_revived=revived, fresh_recovery=True))
        self.assertFalse(retained, 'Observed owned binding failure retained an authorization')
        self.assertFalse(revived, 'Restoring observed changed data revived an old authorization')

    def test_observed_three_parsed_markers_spend_issued_and_pending_operations(self):
        for pending in (False, True):
            for key in ('source_type', 'metadata_source', 'metadata_enriched'):
                with self.subTest(pending=pending, marker=key):
                    self.observed_aba(key, pending)

    def test_observed_same_stat_csv_and_brake_array_spend_issued_and_pending_operations(self):
        for pending in (False, True):
            for kind in ('csv', 'array'):
                with self.subTest(pending=pending, kind=kind):
                    self.observed_aba(kind, pending)

    def test_mutated_owned_lap_path_is_observation_and_consume_also_spends(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                self.observed_aba('lap_path', pending)
        self.observed_aba('array', False, validator='consume')

    def test_wrong_caller_path_length_or_foreign_origin_preserve_genuine_operation(self):
        other = self.folder/'same.csv'
        other.write_bytes(self.raw)
        foreign = reader.RegisteredGarage61Provider(self.ns['garage61_reference_metadata'])
        for name in ('compatibility_metadata', 'consume', 'validate_publication'):
            pending = name == 'validate_publication'
            cap = self.provider.parse_web(self.path, 5000)
            if pending:
                self.provider.consume(cap, self.path, 5000)
            method = getattr(self.provider, name)
            for source, length in ((other, 5000), (self.folder/'absent.csv', 5000),
                                   (self.path, 4000), (self.path, None), (self.path, float('nan')),
                                   (self.path, float('inf'))):
                with self.subTest(method=name, source=source.name, length=length):
                    with patch.object(reader, '_web_source_binding', side_effect=AssertionError('Caller admission performed source I/O')):
                        with self.assertRaises((ValueError, TypeError)):
                            method(cap, source, length)
                    self.assertIn(cap, self.provider._consumed if pending else self.provider._issued)
            with self.assertRaises(ValueError):
                getattr(foreign, name)(cap, self.path, 5000)
            for bad in (vars(cap), copy.copy(cap)):
                with self.assertRaises(ValueError):
                    method(bad, self.path, 5000)
            if not pending:
                self.provider.consume(cap, self.path, 5000)
            self.provider.validate_publication(cap, self.path, 5000)
            with self.assertRaises(ValueError):
                self.provider.validate_publication(cap, self.path, 5000)
            REVOCATION_OBSERVATIONS.append(dict(control='caller_admission', method=name,
                bad_calls_preserve_genuine=True, genuine_correct_call_succeeds=True, second_publication_refused=True))

    def test_missing_owned_source_observation_spends_before_restoration(self):
        for pending in (False, True):
            cap = self.provider.parse_web(self.path, 5000)
            if pending:
                self.provider.consume(cap, self.path, 5000)
            moved = self.folder/'held.csv'
            self.path.rename(moved)
            try:
                method = self.provider.validate_publication if pending else self.provider.consume
                with self.assertRaises(OSError):
                    method(cap, self.path, 5000)
            finally:
                moved.rename(self.path)
            retained = cap in self.provider._issued or cap in self.provider._consumed
            self.fresh()
            with self.assertRaises(ValueError):
                method(cap, self.path, 5000)
            self.assertFalse(retained)
            REVOCATION_OBSERVATIONS.append(dict(control='missing_owned_source', pending=pending,
                observed_refusal=True, membership_retained=retained, fresh_recovery=True))

    def test_caller_symlink_alias_does_not_spend_but_owned_path_replacement_does(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                cap = self.provider.parse_web(self.path, 5000)
                if pending:
                    self.provider.consume(cap, self.path, 5000)
                method = self.provider.validate_publication if pending else self.provider.consume
                alias = self.folder/'alias.csv'
                alias.symlink_to(self.path)
                try:
                    with self.assertRaises(ValueError):
                        method(cap, alias, 5000)
                    alias_retained = cap in (self.provider._consumed if pending else self.provider._issued)
                    self.assertTrue(alias_retained)
                finally:
                    alias.unlink()
                held = self.folder/'held.csv'
                self.path.rename(held)
                self.path.symlink_to(held)
                try:
                    with self.assertRaises(ValueError):
                        method(cap, self.path, 5000)
                    owned_retained = cap in self.provider._issued or cap in self.provider._consumed
                finally:
                    self.path.unlink()
                    held.rename(self.path)
                self.fresh()
                with self.assertRaises(ValueError):
                    method(cap, self.path, 5000)
                self.assertFalse(owned_retained)
                REVOCATION_OBSERVATIONS.append(dict(control='symlink_caller_vs_owned_path', pending=pending,
                    invalid_caller_preserves=alias_retained, owned_change_spends=not owned_retained,
                    fresh_recovery=True))

    def test_existing_directory_alias_calls_remain_valid_without_second_parse(self):
        alias = self.folder/'directory-alias'
        alias.symlink_to(self.folder, target_is_directory=True)
        try:
            alias_path = alias/self.path.name
            self.assertEqual(alias_path.resolve(), self.path.resolve())
            self.assertFalse(alias_path.is_symlink())
            ordinary = reader.Garage61ReferenceReader.parse
            parsed = []
            def counted(obj):
                result = ordinary(obj)
                parsed.append(result)
                return result
            for issued_path in (self.path, alias_path):
                with self.subTest(issued_via_alias=issued_path == alias_path):
                    with patch.object(reader.Garage61ReferenceReader, 'parse', new=counted):
                        cap = self.provider.parse_web(issued_path, 5000)
                        self.assertEqual(self.provider.compatibility_metadata(cap, alias_path, 5000)['game'], 'iracing')
                        self.provider.consume(cap, alias_path, 5000)
                        self.provider.validate_publication(cap, alias_path, 5000)
                    np.testing.assert_allclose(cap.lap.channels['Brake'], .2)
                    np.testing.assert_allclose(cap.lap.channels['Throttle'], .8)
            self.assertEqual(len(parsed), 2)
            REVOCATION_OBSERVATIONS.append(dict(control='existing_directory_alias',
                real_and_alias_issuance=True,correct_alias_call_succeeds=True,parses_per_issuance=1))
        finally:
            alias.unlink()


OWNED_PATH_ALIAS_OBSERVATIONS = []


class WebOwnedPathAliasMatrixTests(unittest.TestCase):
    """Directory-entry admission is independent of observing the owned leaf."""
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.real = self.folder/'real'
        self.real.mkdir()
        self.path = self.real/'Garage 61 - Driver - Test Car - Test Track (Full) - 01.40.000 - WEB.csv'
        self.raw = ('Speed,LapDistPct,Brake,Throttle,SteeringWheelAngle\n'
            +'\n'.join(f'50,{i/1000},0.2,0.8,0' for i in range(1001))).encode()
        self.path.write_bytes(self.raw)
        self.alias = self.folder/'directory-alias'
        self.alias.symlink_to(self.real, target_is_directory=True)
        self.alias_path = self.alias/self.path.name
        self.service, self.ns = production(self.real)
        self.addCleanup(self.service.close)
        self.provider = self.service.web_provider

    def issue(self, issuance, pending):
        cap = self.provider.parse_web(issuance, 5000)
        if pending:
            self.provider.consume(cap, issuance, 5000)
        return cap

    def finish(self, cap, caller, pending):
        if not pending:
            self.assertEqual(self.provider.compatibility_metadata(cap, caller, 5000)['game'], 'iracing')
            self.provider.consume(cap, caller, 5000)
        self.provider.validate_publication(cap, caller, 5000)

    def evidence(self, cap):
        np.testing.assert_allclose(cap.lap.channels['Brake'], .2)
        np.testing.assert_allclose(cap.lap.channels['Throttle'], .8)
        for key in ('game', 'simulator', 'clean', 'start_time', 'weather_declared_wet', 'fuel_l', 'tire_compound'):
            self.assertNotIn(key, cap.lap.metadata)
        self.assertEqual(self.path.read_bytes(), self.raw)

    def recovered(self):
        fresh = self.issue(self.path, False)
        self.finish(fresh, self.path, False)
        self.evidence(fresh)
        return fresh

    def test_real_alias_issued_pending_owned_leaf_matrix(self):
        rows = []
        for issued_alias in (False, True):
            for caller_alias in (False, True):
                for pending in (False, True):
                    for kind in ('unchanged', 'missing', 'leaf-symlink', 'replacement'):
                        with self.subTest(issued_alias=issued_alias, caller_alias=caller_alias, pending=pending, kind=kind):
                            issuance = self.alias_path if issued_alias else self.path
                            caller = self.alias_path if caller_alias else self.path
                            parses = []
                            actual_parse = reader.Garage61ReferenceReader.parse
                            def counted(obj):
                                lap = actual_parse(obj)
                                parses.append(lap)
                                return lap
                            with patch.object(reader.Garage61ReferenceReader, 'parse', new=counted):
                                cap = self.issue(issuance, pending)
                            self.assertEqual(len(parses), 1)
                            before = self.path.stat()
                            held = self.real/'held.csv'
                            row = dict(matrix='owned_leaf', issued_alias=issued_alias, caller_alias=caller_alias,
                                       pending=pending, mutation=kind, parses=1)
                            if kind == 'unchanged':
                                self.finish(cap, caller, pending)
                                self.assertNotIn(cap, self.provider._issued)
                                self.assertNotIn(cap, self.provider._consumed)
                                with self.assertRaises(ValueError):
                                    self.provider.validate_publication(cap, caller, 5000)
                                row.update(success=True, second_publication_refused=True)
                            else:
                                self.path.rename(held)
                                if kind == 'leaf-symlink':
                                    self.path.symlink_to(held)
                                elif kind == 'replacement':
                                    self.path.write_bytes(self.raw)
                                    self.assertNotEqual(self.path.stat().st_ino, before.st_ino)
                                source_calls = []
                                actual_binding = reader._web_source_binding
                                def observed(path):
                                    source_calls.append(str(path))
                                    return actual_binding(path)
                                try:
                                    method = self.provider.validate_publication if pending else self.provider.consume
                                    with patch.object(reader, '_web_source_binding', new=observed):
                                        with self.assertRaises((OSError, ValueError)):
                                            method(cap, caller, 5000)
                                    retained = cap in self.provider._issued or cap in self.provider._consumed
                                finally:
                                    if kind != 'missing':
                                        self.path.unlink()
                                    held.rename(self.path)
                                try:
                                    self.finish(cap, caller, pending)
                                    revived = True
                                except (OSError, ValueError):
                                    revived = False
                                row.update(first_refused=True, source_calls=source_calls,
                                           membership_retained=retained, old_operation_revived=revived)
                            after = self.path.stat()
                            self.assertEqual((before.st_ino, before.st_size, before.st_mtime_ns),
                                             (after.st_ino, after.st_size, after.st_mtime_ns))
                            self.evidence(cap)
                            self.assertIsNot(self.recovered(), cap)
                            row.update(restored_inode_size_nsmtime=True, fresh_recovery=True)
                            rows.append(row)
                            OWNED_PATH_ALIAS_OBSERVATIONS.append(row)
        self.assertEqual(len(rows), 32)
        changed = [row for row in rows if row['mutation'] != 'unchanged']
        self.assertEqual(len(changed), 24)
        self.assertEqual([row for row in changed if row['membership_retained'] or row['old_operation_revived']], [])
        self.assertTrue(all(row['source_calls'] and Path(row['source_calls'][0]) == self.path for row in changed))

    def test_invalid_arguments_preserve_unchanged_origin_without_source_io(self):
        other = self.real/'other.csv'
        other.write_bytes(self.raw)
        leaf_alias = self.real/'other-leaf.csv'
        leaf_alias.symlink_to(self.path)
        foreign = reader.RegisteredGarage61Provider(self.ns['garage61_reference_metadata'])
        for issued_alias in (False, True):
            for name in ('compatibility_metadata', 'consume', 'validate_publication'):
                pending = name == 'validate_publication'
                cap = self.issue(self.alias_path if issued_alias else self.path, pending)
                foreign_cap = foreign.parse_web(self.path, 5000)
                method = getattr(self.provider, name)
                bad = [(cap, other, 5000), (cap, self.real/'missing.csv', 5000),
                       (cap, leaf_alias, 5000), (cap, self.path, 4000), (cap, self.path, None),
                       (cap, self.path, float('nan')), (cap, self.path, float('inf')),
                       (copy.copy(cap), self.path, 5000), (vars(cap), self.path, 5000),
                       (foreign_cap, self.path, 5000)]
                for origin, path, length in bad:
                    with patch.object(reader, '_web_source_binding', side_effect=AssertionError('Invalid caller observed source')):
                        with self.assertRaises((ValueError, TypeError)):
                            method(origin, path, length)
                    self.assertIn(cap, self.provider._consumed if pending else self.provider._issued)
                with patch.object(reader, '_web_source_binding', side_effect=AssertionError('Foreign registration observed source')):
                    with self.assertRaises(ValueError):
                        getattr(foreign, name)(cap, self.path, 5000)
                self.finish(cap, self.path, pending)
                self.evidence(cap)
                OWNED_PATH_ALIAS_OBSERVATIONS.append(dict(control='invalid_arguments', issued_alias=issued_alias,
                    method=name, invalid_calls=len(bad)+1, no_source_io=True, genuine_operation_succeeded=True))

    def test_directory_alias_retarget_restore_separates_caller_from_owned_lap(self):
        other = self.folder/'other'
        other.mkdir()
        (other/self.path.name).write_bytes(self.raw)
        for issued_alias in (False, True):
            for caller_alias in (False, True):
                for pending in (False, True):
                    cap = self.issue(self.alias_path if issued_alias else self.path, pending)
                    self.alias.unlink()
                    self.alias.symlink_to(other, target_is_directory=True)
                    caller = self.alias_path if caller_alias else self.path
                    observed_lap_failure = issued_alias and not caller_alias
                    refused = caller_alias or observed_lap_failure
                    try:
                        if refused:
                            with self.assertRaises(ValueError):
                                (self.provider.validate_publication if pending else self.provider.consume)(cap, caller, 5000)
                            kept = cap in self.provider._issued or cap in self.provider._consumed
                            self.assertEqual(kept, caller_alias)
                        else:
                            self.finish(cap, caller, pending)
                            kept = False
                    finally:
                        self.alias.unlink()
                        self.alias.symlink_to(self.real, target_is_directory=True)
                    if observed_lap_failure:
                        with self.assertRaises(ValueError):
                            self.finish(cap, self.path, pending)
                    elif caller_alias:
                        self.finish(cap, self.path, pending)
                    self.evidence(cap)
                    self.recovered()
                    OWNED_PATH_ALIAS_OBSERVATIONS.append(dict(control='directory_retarget', issued_alias=issued_alias,
                        caller_alias=caller_alias, pending=pending, first_refused=refused,
                        observed_owned_lap_failure=observed_lap_failure, retained_after_first=kept,
                        restore_preserves_only_unobserved_operation=caller_alias, fresh_recovery=True))

    def test_actual_lap_path_missing_or_symlink_observation_permanently_spends(self):
        lap_path = self.folder/'owned-lap.csv'
        for pending in (False, True):
            for kind in ('missing', 'symlink'):
                cap = self.issue(self.path, pending)
                original = cap.lap.path
                cap.lap.path = lap_path
                if kind == 'symlink':
                    other = self.folder/'actual-other.csv'
                    other.write_bytes(self.raw)
                    lap_path.symlink_to(other)
                    self.assertEqual(lap_path.resolve(), other)
                try:
                    with self.assertRaises(ValueError):
                        (self.provider.validate_publication if pending else self.provider.compatibility_metadata)(cap, self.alias_path, 5000)
                    self.assertNotIn(cap, self.provider._issued)
                    self.assertNotIn(cap, self.provider._consumed)
                finally:
                    cap.lap.path = original
                    if kind == 'symlink':
                        lap_path.unlink()
                with self.assertRaises(ValueError):
                    self.finish(cap, self.path, pending)
                self.recovered()
                OWNED_PATH_ALIAS_OBSERVATIONS.append(dict(control='actual_owned_lap_path', pending=pending,
                    mutation=kind, actual_observation=True, old_replay_refused=True, fresh_recovery=True))


LIVE_ALIAS_CONTEXT_OBSERVATIONS = []


class WebLiveAliasMetadataContextTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.raw = ('Speed,LapDistPct,Brake,Throttle,SteeringWheelAngle\n'
            +'\n'.join(f'50,{i/1000},0.2,0.8,0' for i in range(1001))).encode()
        self.serial = 0

    def context_case(self, canonical_live, unrelated):
        self.serial += 1
        root = self.folder/str(self.serial)
        application = root/'application'
        real = application/('live' if canonical_live else 'exports')
        real.mkdir(parents=True)
        aliases = root/'aliases'
        aliases.mkdir()
        alias = aliases/('directory-alias' if canonical_live else 'live')
        alias.symlink_to(real, target_is_directory=True)
        path = real/'Garage 61 - Driver - Test Car - Test Track (Full) - 01.40.000 - WEB.csv'
        path.write_bytes(self.raw)
        service, ns = production(application)
        self.addCleanup(service.close)
        if unrelated:
            ns['EXTERNAL_REFERENCE_CATALOG_PATH'].write_text(json.dumps(
                {'laps': {'OTHER': {'lap_id': 'OTHER', 'source_type': 'GARAGE61_API', 'game': 'lmu'}}}), encoding='utf-8')
        return path, alias/path.name, service.web_provider, ns

    def context_boundary(self, canonical_live, unrelated, issued_alias, caller_alias, method, issue_dot=False):
        path, alias, provider, ns = self.context_case(canonical_live, unrelated)
        issuance = alias if issued_alias else path
        caller = alias if caller_alias else path
        if issue_dot:
            (issuance.parent/'ordinary-child').mkdir()
            issuance = issuance.parent/'ordinary-child'/'..'/issuance.name
        source = reader._web_source_binding(path)
        eligibility = reader._web_eligibility_binding(issuance)
        actual_metadata = ns['garage61_reference_metadata'](issuance)
        self.assertEqual(actual_metadata, ns['garage61_reference_metadata'](path))
        self.assertEqual(actual_metadata, ns['garage61_reference_metadata'](alias))
        self.assertNotEqual(reader._web_eligibility_binding(path), reader._web_eligibility_binding(alias))
        parses, lookups = [], []
        actual_parse = reader.Garage61ReferenceReader.parse
        actual_lookup = provider._metadata_lookup
        def counted(obj):
            lap = actual_parse(obj)
            parses.append(lap)
            return lap
        def lookup(value):
            lookups.append(Path(value))
            return actual_lookup(value)
        with patch.object(reader.Garage61ReferenceReader, 'parse', new=counted), patch.object(provider, '_metadata_lookup', new=lookup):
            cap = provider.parse_web(issuance, 5000)
            self.assertEqual(cap.eligibility_binding, eligibility)
            if method == 'validate_publication':
                provider.consume(cap, issuance, 5000)
            getattr(provider, method)(cap, caller, 5000)
            if method == 'compatibility_metadata':
                provider.consume(cap, caller, 5000)
            if method != 'validate_publication':
                provider.validate_publication(cap, caller, 5000)
            self.assertEqual(len(parses), 1)
            self.assertTrue(lookups)
            self.assertTrue(all(value == issuance for value in lookups))
        self.assertNotIn(cap, provider._issued)
        self.assertNotIn(cap, provider._consumed)
        with self.assertRaises(ValueError):
            provider.validate_publication(cap, caller, 5000)
        self.assertEqual(reader._web_source_binding(path), source)
        self.assertEqual(cap.eligibility_binding, eligibility)
        self.assertEqual(ns['garage61_reference_metadata'](issuance), actual_metadata)
        for lap in (cap.lap, provider(path), provider(alias)):
            np.testing.assert_allclose(lap.channels['Brake'], .2)
            np.testing.assert_allclose(lap.channels['Throttle'], .8)
            for key in ('game', 'simulator', 'clean', 'start_time', 'weather_declared_wet', 'fuel_l', 'tire_compound'):
                self.assertNotIn(key, lap.metadata)
        fresh = provider.parse_web(alias, 5000)
        self.assertEqual(provider.compatibility_metadata(fresh, alias, 5000)['game'], 'iracing')
        self.assertNotIn('game', fresh.lap.metadata)
        provider.consume(fresh, alias, 5000)
        provider.validate_publication(fresh, alias, 5000)
        self.assertEqual(path.read_bytes(), self.raw)
        LIVE_ALIAS_CONTEXT_OBSERVATIONS.append(dict(canonical_live=canonical_live, unrelated=unrelated,
            issued_alias=issued_alias, caller_alias=caller_alias, method=method, boundary_reached=method,
            original_lookup_context_preserved=True, one_parse=True, fresh_same_alias_succeeded=True,
            unchanged_owned_binding=True, ordinary_unknowns_and_pedals_preserved=True, issue_dot=issue_dot))

    def test_live_parent_same_alias_boundaries_and_fresh_alias(self):
        for canonical_live in (False, True):
            for unrelated in (False, True):
                for method in ('compatibility_metadata', 'consume', 'validate_publication'):
                    with self.subTest(canonical_live=canonical_live, unrelated=unrelated, method=method):
                        self.context_boundary(canonical_live, unrelated, True, True, method)

    def test_live_parent_cross_spelling_keeps_original_issuance_context(self):
        for canonical_live in (False, True):
            for unrelated in (False, True):
                for issued_alias, caller_alias in ((False, False), (False, True), (True, False)):
                    for method in ('compatibility_metadata', 'consume', 'validate_publication'):
                        with self.subTest(canonical_live=canonical_live, unrelated=unrelated,
                                          issued_alias=issued_alias, caller_alias=caller_alias, method=method):
                            self.context_boundary(canonical_live, unrelated, issued_alias, caller_alias, method)

    def test_live_parent_dot_issuance_preserves_lexical_lookup_context(self):
        for canonical_live in (False, True):
            for unrelated in (False, True):
                for method in ('compatibility_metadata', 'consume', 'validate_publication'):
                    with self.subTest(canonical_live=canonical_live, unrelated=unrelated, method=method):
                        self.context_boundary(canonical_live, unrelated, not canonical_live, False, method, issue_dot=True)
