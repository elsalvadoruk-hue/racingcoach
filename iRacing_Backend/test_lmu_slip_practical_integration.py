"""LMU joins the existing descriptive slip flow without physical promotion."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from slip_history import CHECKS, clean_pass, digest
from slip_live_passes import VERSION, corner_key
from slip_lmu_passes import SlipLmuPassProducer
from slip_lmu_passes import LmuSlipWindow
from slip_practical_coaching import PracticalSlipCoaching
from slip_question_context import completed_packet
from slip_shadow import SlipShadow
from driving_observations import windows
from driving_service import DrivingLearningService
from slip_safety import SlipSafety
from slip_question_comparison import SlipQuestionComparison
import slip_question
from test_slip_question import context as question_fixture
from test_slip_practical_coaching import prepared, NOW
from test_slip_lmu_passes import sample, SOURCE, CORNERS
from test_slip_measurements import fixture as input_fixture
from slip_measurements import measure_inputs


BASIS = 'lmu_sdk_body_beta_v1'


def lmu_fixture():
    coach, shadow, old, rows, safety, current = prepared()
    identity = dict(old.identity, game='lmu')
    producer = SlipLmuPassProducer()
    producer.configure(identity, old.run_id, list(old.corners.values()), old.length,
                       source_key=SOURCE, player_id=77)
    # Source-shaped fixture metadata; no stored record can authenticate a live owner.
    producer.definitions = old.definitions
    producer.practical_stint_id = digest(['lmu-test-stint'])
    producer.previous = dict(current[1])
    current = (identity, dict(current[1]), producer.run_id)
    for row in rows:
        row.update(game='lmu', source='LMU_PYTHON', method='body_beta_v1',
                   session=producer.session, scope=digest(identity))
        row['checks'] = dict.fromkeys(CHECKS, False)
        row['practical'].update(source_basis=BASIS, stint_id=producer.practical_stint_id,
                                producer_generation=producer.generation)
    shadow.rows = {row['id']: row for row in rows}
    shadow.producer = producer.status()
    shadow.producer['practical_stint_id'] = producer.practical_stint_id
    shadow.completed = {(row['session'], row['lap']) for row in rows}
    coach.reset()
    coach.observe(shadow, safety)
    return coach, shadow, producer, rows, safety, current


class LmuPracticalIntegrationTests(unittest.TestCase):
    def test_live_session_extras_do_not_change_the_shared_comparison_identity(self):
        identity = dict(game='lmu',car_id=77,car_path='m4',track_id=9,track_path='monza',track_config='',
                        session_num=3,car_name='BMW M4 LMGT3',track_name='Monza')
        producer = SlipLmuPassProducer()
        producer.configure(identity,'run-lmu',CORNERS,1000.,source_key=SOURCE,player_id=77)
        self.assertEqual(producer.identity,dict(game='lmu',car_id='77',car_path='m4',track_id='9',track_path='monza',track_config=''))
        self.assertNotIn('session_num',producer.identity)

    def test_lmu_native_input_arrays_reuse_the_existing_measurements_without_source_alias(self):
        raw, corner, window = input_fixture()
        expected = measure_inputs(raw, corner, window)
        lmu = replace(raw, source='LMU_PYTHON')
        actual = measure_inputs(lmu, corner, window)
        self.assertEqual(actual['metrics'], expected['metrics'])
        self.assertEqual(actual['measurement_basis'], expected['measurement_basis'])
        self.assertEqual(lmu.source, 'LMU_PYTHON')

    def test_history_keeps_lmu_basis_without_changing_physical_checks(self):
        _, _, _, rows, _, _ = lmu_fixture()
        original = deepcopy(rows[0])
        cleaned = clean_pass(original)
        self.assertEqual(cleaned['practical'].get('source_basis'), BASIS)
        self.assertFalse(any(cleaned['checks'].values()))
        self.assertEqual(original, rows[0])

    def test_existing_observational_coach_accepts_matching_lmu_source_owner(self):
        coach, shadow, producer, rows, safety, current = lmu_fixture()
        before = deepcopy(rows)
        coach.process(shadow, producer, producer.definitions, now=NOW)
        found = coach.candidates(current, producer.definitions, NOW, lambda _: True, lambda _: 3.)
        self.assertEqual([row['action'] for row in found], ['slip_turnin_brake_lower'])
        self.assertFalse(found[0]['learning_eligible'])
        self.assertFalse(found[0]['causal'])
        self.assertEqual(rows, before)
        self.assertFalse(any(rows[0]['checks'].values()))

    def test_mixed_game_or_missing_lmu_basis_never_makes_a_cue(self):
        for mutation in ('source', 'game', 'basis', 'method'):
            with self.subTest(mutation=mutation):
                coach, shadow, producer, rows, _, current = lmu_fixture()
                if mutation == 'source':
                    rows[-1]['source'] = 'IRACING_LIVE'
                elif mutation == 'game':
                    rows[-1]['game'] = 'iracing'
                elif mutation == 'basis':
                    rows[-1]['practical'].pop('source_basis')
                else:
                    rows[-1]['method'] = 'body_rear_v1'
                coach.process(shadow, producer, producer.definitions, now=NOW)
                self.assertEqual(coach.candidates(current, producer.definitions, NOW, lambda _: True, lambda _: 3.), [])

    def test_completed_question_packet_preserves_game_and_measurement_basis(self):
        _, _, producer, rows, _, _ = lmu_fixture()
        window = SimpleNamespace(kind='outcome', finished_at=NOW, exit_at=NOW-1,
                                 corner={'id': 'C1'})
        packet = completed_packet([rows[-1]], window, run_id=producer.run_id, generation=3)
        self.assertIsNotNone(packet)
        self.assertEqual((packet['game'], packet['source'], packet['source_basis']), ('lmu', 'LMU_PYTHON', BASIS))
        self.assertFalse(any(packet['checks'].values()))

    def test_lmu_ingest_updates_only_the_existing_slip_slot_not_general_learning(self):
        with tempfile.TemporaryDirectory() as folder:
            service = DrivingLearningService(path=folder+'/history.json', slip_path=folder+'/slip.json')
            self.addCleanup(service.close)
            frame = sample(10)
            identity = dict(game='lmu', car_id='synthetic', track_id='synthetic')
            with patch.object(service, '_submit') as general, patch.object(service, '_submit_slip_shadow'):
                service.ingest(identity, frame, 'run-lmu', CORNERS, 1000., NOW)
                service.observe_slip(identity, frame, 'run-lmu', CORNERS, 1000., NOW,
                                     received_now=frame['session_time']+1000)
            self.assertIsNotNone(service.current)
            self.assertEqual(service.current[0]['game'], 'lmu')
            self.assertEqual(service.definitions, windows(CORNERS, 1000.))
            self.assertEqual(service.history.rows(), [])
            general.assert_not_called()

    def test_lmu_quiet_gate_uses_existing_lock_ratio_without_inventing_angle(self):
        safety = SlipSafety()
        frame = dict(session_time=10., lap_number=2, wall_time=NOW, distance_pct=.7,
                     on_track=True, on_pit_road=False, is_replay=False, speed_mps=40.,
                     brake=0., throttle=1., steering_rad=None, steering_lock_ratio=.001,
                     car_left_right=1, session_flags=4, lmu_parts_detached=False, lmu_overheating=False)
        for index in range(4):
            value = dict(frame, session_time=10.+index*.1, wall_time=NOW+index*.1)
            safety.observe_telemetry(value, run_id='lmu-run', game='lmu',
                corner_zones=[dict(entry_pct=.3, exit_pct=.6)], traffic_context='SOLO',
                track_length_m=1000., now=NOW+index*.1)
        self.assertTrue(safety.telemetry['quiet_inputs'])
        self.assertIsNone(frame['steering_rad'])
        value.update(session_time=10.4, wall_time=NOW+.4, steering_lock_ratio=.2)
        safety.observe_telemetry(value, run_id='lmu-run', game='lmu',
            corner_zones=[dict(entry_pct=.3, exit_pct=.6)], traffic_context='SOLO',
            track_length_m=1000., now=NOW+.4)
        self.assertFalse(safety.telemetry['quiet_inputs'])

    def test_lmu_recent_question_uses_body_estimate_and_rejects_other_sources(self):
        data = question_fixture(NOW)
        data['game'] = data['slip_question_scope']['game'] = 'lmu'
        packet = data['slip_question']
        packet.update(game='lmu', source='LMU_PYTHON', method='body_beta_v1', source_basis=BASIS)
        packet['checks'] = dict.fromkeys(CHECKS, False)
        for phase in packet['observations']:
            phase['method'] = 'body_beta_v1'
        before = deepcopy(data)
        answer = slip_question.evaluate(data, now=NOW)
        self.assertTrue(answer['available'])
        self.assertFalse(answer['facts']['learning_eligible'])
        self.assertIn('차체 진행각', ' '.join(answer['display']))
        self.assertEqual(data, before)
        for values in (dict(source='IRACING_LIVE'), dict(game='iracing'),
                       dict(source_basis=None), dict(method='body_rear_v1')):
            wrong = deepcopy(data)
            wrong['slip_question'].update(values)
            self.assertFalse(slip_question.evaluate(wrong, now=NOW)['available'])

    def test_private_comparison_receipt_can_use_an_actual_lmu_window_type(self):
        _, _, producer, rows, _, current = lmu_fixture()
        window = LmuSlipWindow(run_id=producer.run_id, session=producer.session,
            lap=rows[-1]['lap'], frames=(dict(current[1]),), corner={'id':'C1'},
            window=producer.definitions[0], identity=producer.identity, method='body_beta_v1',
            nominal_hz=20., track_length_m=1000., reason_codes=(),
            generation=producer.generation, practical_stint_id=producer.practical_stint_id,
            exit_at=NOW-1, finished_at=NOW)
        packet = completed_packet([rows[-1]], window, run_id=producer.run_id, generation=3)
        comparison = SlipQuestionComparison(practical=True)
        proposal = comparison.build(packet, [rows[-1]], rows[:-1], window)
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal['outcomes'][0]['prior_count'], 1)
        self.assertIsNone(proposal['validation'])
        self.assertFalse(proposal['outcomes'][0]['learning_eligible'])


if __name__ == '__main__':
    unittest.main()
