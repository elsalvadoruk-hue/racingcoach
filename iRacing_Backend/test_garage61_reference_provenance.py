"""Registered Garage61 parser authority; synthetic CSVs and owned worker lifetimes."""
import ast
import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from garage61_filename import garage61_filename_metadata
from garage61_reader import Garage61ReferenceReader, RegisteredGarage61Provider
from overlay_reference import OverlayReference, live_request
from reference_conditions import observed_weather
from test_overlay_reference import live, wait_for


class RegisteredWebProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('overlay_reference.g61._token_from_sources', return_value=(None, None)))
        self.provider = RegisteredGarage61Provider(garage61_filename_metadata)
        self.fetch = Mock(side_effect=AssertionError('No provider or network calls'))
        self.service = self.make_service()
        self.view = live()
        self.view['identity'].update(game='iracing', car_name='Test Car', track_name='Test Track', track_config='Full')
        self.path = self.root/'Garage 61 - Driver - Test Car - Test Track (Full) - 01.40.000 - WEB.csv'
        self.path.write_text('Speed,LapDistPct,Brake,Throttle,SteeringWheelAngle\n'
            +'\n'.join(f'50,{i/1000},0.2,0.8,0' for i in range(1001)), encoding='utf-8')

    def make_service(self, loader=None, provider=True):
        service = OverlayReference(self.root, loader or self.provider, fetch=self.fetch,
            web_provider=self.provider if provider else None)
        self.addCleanup(service.close)
        return service

    def fallback(self, view=None):
        return self.service._web_fallback(None, live_request(view or self.view), 5000)

    def test_trusted_web_worker_reader_calculator_preserves_unknowns_and_pedals(self):
        raw = self.path.read_bytes()
        self.service.observe(self.view, True)
        wait_for(lambda: self.service.status()['state'] == 'READY')
        reference = self.service.reference
        np.testing.assert_allclose(reference.grid['Brake'], .2)
        np.testing.assert_allclose(reference.grid['Throttle'], .8)
        self.assertIsNotNone(self.service.enrich(self.view)['comparison'])
        self.assertTrue(self.service.status()['unverified_conditions'])
        self.assertIn('180일', self.service.status()['condition_note'])
        self.assertNotIn('clean', reference.meta)
        self.assertIsNone(observed_weather(reference.meta))
        self.assertNotIn('game', reference.meta)
        self.assertEqual(raw, self.path.read_bytes())
        self.fetch.assert_not_called()

    def test_unregistered_reader_and_source_marker_dictionaries_never_attest(self):
        for metadata in ({'source': 'GARAGE61'}, {'source_type': 'GARAGE61_API'},
                         {'game': 'iracing', 'parser': 'GARAGE61_CSV_V1', 'schema_version': 1}):
            loader = Mock(return_value=Mock(metadata=metadata))
            service = self.make_service(loader, provider=False)
            self.assertIsNone(service._web_fallback(None, live_request(self.view), 5000))
            loader.assert_not_called()
        plain = Garage61ReferenceReader(self.path, metadata_lookup=garage61_filename_metadata).parse()
        self.assertNotIn('game', plain.metadata)
        self.assertNotIn('source_type', plain.metadata)
        fake = Mock(return_value=plain)
        service = self.make_service(fake, provider=False)
        self.assertIsNone(service._web_fallback(None, live_request(self.view), 5000))
        fake.assert_not_called()

    def test_arbitrary_provider_object_and_subclass_cannot_impersonate_registration(self):
        for provider in (Mock(), {'provider': 'GARAGE61', 'schema_version': 1}):
            self.service.web_provider = provider
            self.assertIsNone(self.fallback())
        class Other(RegisteredGarage61Provider):
            pass
        self.service.web_provider = Other(garage61_filename_metadata)
        self.assertIsNone(self.fallback())

    def test_unknown_lmu_unsupported_and_conflicting_raw_source_labels_are_preserved(self):
        for changes in ({'game': 'lmu'}, {'simulator': 'lmu'}, {'game': 'unknown'},
                        {'simulator': 'unsupported'}, {'game': None}, {'game': 'iracing', 'simulator': 'lmu'}):
            raw = {**garage61_filename_metadata(self.path), **changes}
            before = copy.deepcopy(raw)
            self.service.web_provider = RegisteredGarage61Provider(lambda path: raw)
            self.assertIsNone(self.fallback(), changes)
            self.assertEqual(raw, before)

    def test_unknown_missing_lmu_target_names_layout_and_weather_remain_refused(self):
        for changes in ({'game': 'unknown'}, {'game': 'lmu'}, {'game': None},
                        {'car_name': 'Other Car'}, {'track_name': 'Other Track'}, {'track_config': 'Short'}):
            view = copy.deepcopy(self.view)
            view['identity'].update(changes)
            self.assertIsNone(self.fallback(view), changes)
        for wetness in (None, 3):
            view = copy.deepcopy(self.view)
            view['snapshot']['track_wetness'] = wetness
            self.assertIsNone(self.fallback(view))
        self.assertIsNotNone(self.fallback())

    def test_capsules_are_instance_source_length_and_single_use_bound(self):
        origin = self.provider.parse_web(self.path, 5000)
        self.assertEqual(origin.schema_version, 1)
        other = RegisteredGarage61Provider(garage61_filename_metadata)
        for capability, capsule, source, length in (
                (other, origin, self.path, 5000), (self.provider, vars(origin), self.path, 5000),
                (self.provider, copy.copy(origin), self.path, 5000), (self.provider, origin, self.path, 4000)):
            with self.assertRaises(ValueError):
                capability.compatibility_metadata(capsule, source, length)
        second = self.root/'same.csv';second.write_bytes(self.path.read_bytes())
        with self.assertRaises(ValueError):
            self.provider.consume(origin, second, 5000)
        self.provider.consume(origin, self.path, 5000)
        with self.assertRaises(ValueError):
            self.provider.consume(origin, self.path, 5000)

    def test_changed_source_metadata_or_arrays_revoke_capsule(self):
        origin = self.provider.parse_web(self.path, 5000)
        original = self.path.read_bytes()
        self.path.write_bytes(original.replace(b'0.2,0.8', b'0.3,0.8', 1))
        with self.assertRaises(ValueError):
            self.provider.consume(origin, self.path, 5000)
        self.path.write_bytes(original)
        for mutate in (lambda lap: lap.metadata.update(car_name='Changed'),
                       lambda lap: lap.channels['Brake'].__setitem__(50, .7)):
            origin = self.provider.parse_web(self.path, 5000)
            mutate(origin.lap)
            with self.assertRaises(ValueError):
                self.provider.consume(origin, self.path, 5000)

    def test_parser_called_once_and_raw_metadata_arrays_equal_plain_reader(self):
        raw = garage61_filename_metadata(self.path)
        saved = copy.deepcopy(raw)
        self.provider = RegisteredGarage61Provider(lambda path: raw)
        self.service.web_provider = self.provider
        plain = Garage61ReferenceReader(self.path, metadata_lookup=lambda path: copy.deepcopy(raw)).parse()
        original = Garage61ReferenceReader.parse
        calls = []
        def parse(reader):
            calls.append(reader.path)
            return original(reader)
        with patch.object(Garage61ReferenceReader, 'parse', new=parse):
            result = self.fallback()
        self.assertIsNotNone(result)
        self.assertEqual(calls, [self.path])
        self.assertEqual(raw, saved)
        self.assertEqual(result[0].meta, plain.metadata)
        self.assertNotIn('game', raw)
        np.testing.assert_allclose(result[0].grid['Brake'], .2)
        np.testing.assert_allclose(result[0].grid['Throttle'], .8)

    def test_quality_failure_never_issues_an_origin(self):
        self.path.write_text(self.path.read_text().replace('50,', '5,'))
        with self.assertRaises(ValueError):
            self.provider.parse_web(self.path, 5000)
        self.assertIsNone(self.fallback())
        self.assertEqual(len(self.provider._issued), 0)

    def test_cancelled_worker_cannot_publish_and_current_request_recovers(self):
        entered, release = threading.Event(), threading.Event()
        original = RegisteredGarage61Provider.parse_web
        first = []
        def held(provider, path, length):
            origin = original(provider, path, length)
            if not first:
                first.append(origin);entered.set()
                self.assertTrue(release.wait(2))
            return origin
        with patch.object(RegisteredGarage61Provider, 'parse_web', new=held):
            try:
                self.service.observe(self.view, True)
                self.assertTrue(entered.wait(2))
                self.service.observe(self.view, False)
                release.set()
                self.assertIsNone(self.service.reference)
                self.service.observe(self.view, True)
                wait_for(lambda: self.service.status()['state'] == 'READY')
            finally:
                release.set();self.service.close()
        self.assertFalse(self.service.worker.is_alive())

    def test_aba_request_discards_old_origin_before_loading(self):
        entered, release = threading.Event(), threading.Event()
        original_parse, original_consume = RegisteredGarage61Provider.parse_web, RegisteredGarage61Provider.consume
        parsed, consumed = [], []
        def held(provider, path, length):
            origin = original_parse(provider, path, length);parsed.append(origin)
            if len(parsed) == 1:
                entered.set();self.assertTrue(release.wait(2))
            return origin
        def consume(provider, origin, path, length):
            consumed.append(origin)
            return original_consume(provider, origin, path, length)
        with patch.object(RegisteredGarage61Provider, 'parse_web', new=held), patch.object(RegisteredGarage61Provider, 'consume', new=consume):
            try:
                self.service.observe(self.view, True);self.assertTrue(entered.wait(2))
                self.service.observe({**self.view, 'run_id': 'other-run'}, True)
                self.service.observe(self.view, True)
                release.set();wait_for(lambda: self.service.status()['state'] == 'READY')
            finally:
                release.set();self.service.close()
        self.assertEqual(len(parsed), 2)
        self.assertEqual(consumed, [parsed[1]])
        self.assertFalse(self.service.worker.is_alive())

    def test_backend_explicitly_registers_actual_garage61_metadata_reader(self):
        tree = ast.parse(Path(__file__).with_name('backend_api.py').read_text(encoding='utf-8-sig'))
        node = next(item for item in tree.body if isinstance(item, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == 'overlay_controller' for target in item.targets))
        reference = next(item.value for item in node.value.keywords if item.arg == 'reference')
        provider = next(item.value for item in reference.keywords if item.arg == 'web_provider')
        self.assertIsInstance(provider, ast.Call)
        self.assertEqual(provider.func.id, 'RegisteredGarage61Provider')
        self.assertEqual(provider.args[0].id, 'garage61_reference_metadata')


if __name__ == '__main__':
    unittest.main()
