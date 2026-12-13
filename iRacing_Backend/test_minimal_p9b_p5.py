"""Isolated prepared-topic and lap coverage contracts; no SDK or TTS."""
import unittest
import copy
from unittest.mock import patch
import test_straight_brief as fixtures
import spotter_context
import test_race_radio as radio_fixtures
from fastapi.testclient import TestClient
from test_speech_duration import pcm
import voice_coach
import test_radio_end_wait as diagnostic_fixtures


class PreparedBriefTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.StraightBriefTests()
        self.f.setUp()

    def test_missing_first_topic_does_not_consume_global_interval(self):
        live = self.f.live
        live.brief_audio_ready = lambda role, parts: all('missing' not in part for part in parts)
        options = [('corner', 'coach', [['missing']]), ('position', 'spotter', [['ready']])]
        with patch.object(live, '_brief_options', return_value=(options, {})):
            event = self.f.brief()
        self.assertEqual(event['speech_text'], 'ready')
        self.assertTrue(event['prepared_only'])
        self.assertNotIn('corner', live._brief_attempts)

    def test_every_mandatory_piece_of_first_group_must_exist(self):
        live = self.f.live
        live.brief_audio_ready = lambda role, parts: 'missing' not in parts
        with patch.object(live, '_brief_options', return_value=([('theoretical', 'spotter', [['ready', 'missing']])], {})):
            self.assertIsNone(self.f.brief())
        self.assertNotIn('at', live._briefed)

    def test_cancelled_attempt_uses_short_interval_not_delivered_40_seconds(self):
        live = self.f.live
        live.brief_audio_ready = lambda role, parts: True
        with patch.object(live, '_brief_options', return_value=([('position', 'spotter', [['ready']])], {})):
            sample = fixtures.sample(0, workload_in_s=12)
            live.radio.latest, live.radio.last_sample = sample, self.f.clock[0]
            live._brief_straight(sample, self.f.clock[0])
            live.radio_delivery(live.radio.pending[-1]['id'], 'cancelled')
            live.radio.pending.clear()
            self.f.clock[0] += 3
            live.radio.last_sample = self.f.clock[0]
            live._brief_straight(sample, self.f.clock[0])
        self.assertEqual(live.radio.serial, 2)


    def raw_brief(self):
        live = self.f.live
        sample = fixtures.sample(0, workload_in_s=12)
        live.radio.latest, live.radio.last_sample = sample, self.f.clock[0]
        serial = live.radio.serial
        live._brief_straight(sample, self.f.clock[0])
        return next((e for e in live.radio.pending if e['serial'] > serial), None)

    def test_ack_waits_for_completion_without_consuming_delivery_cooldown(self):
        live = self.f.live
        with patch.object(live, '_brief_options', return_value=([('gap_ahead', 'race', [['ready']])], {})):
            event = self.raw_brief()
            live.radio_delivery(event['id'], 'started')
            self.f.clock[0] += 3
            live.radio.last_sample = self.f.clock[0]
            self.assertTrue(live.radio.ack(event['id'], self.f.clock[0]))
            self.assertNotIn('at', live._briefed)
            self.assertIsNone(self.raw_brief())
            live.radio_delivery(event['id'], 'completed')
            completed_at = live._briefed['at']
            self.f.clock[0] += 1
            live.radio_delivery(event['id'], 'started')
            live.radio_delivery(event['id'], 'cancelled')
            live.radio_delivery(event['id'], 'completed')
            self.assertEqual(live._briefed['at'], completed_at)
            self.assertIsNone(self.raw_brief())

    def test_negative_receipt_releases_lease_and_late_completion_retires_new_candidate(self):
        for status in ('cancelled', 'failed', 'expired', 'interrupted'):
            self.f.setUp(); live = self.f.live
            with self.subTest(status=status), patch.object(live, '_brief_options', return_value=([('gap_ahead', 'race', [['ready']])], {})):
                first = self.raw_brief()
                live.radio_delivery(first['id'], status)
                live.radio.pending.clear(); self.f.clock[0] += 3
                second = self.raw_brief()
                self.assertIsNotNone(second)
                live.radio_delivery(first['id'], 'completed')
                self.assertFalse(any(e['id'] == second['id'] for e in live.radio.pending))
                self.assertIn('at', live._briefed)

    def test_lost_feedback_lease_is_bounded_and_ack_is_not_completion(self):
        live = self.f.live
        with patch.object(live, '_brief_options', return_value=([('gap_ahead', 'race', [['ready']])], {})):
            first = self.raw_brief()
            live.radio.ack(first['id'], self.f.clock[0])
            self.f.clock[0] += 39
            self.assertIsNone(self.raw_brief())
            self.assertNotIn('at', live._briefed)
            self.f.clock[0] += 2
            self.assertIsNotNone(self.raw_brief())


class BriefRestartTests(unittest.TestCase):
    def setUp(self):
        self.f = PreparedBriefTests(); self.f.setUp(); self.live = self.f.f.live
        self.clock = self.f.f.clock
        self.options = patch.object(self.live, '_brief_options', return_value=([('gap_ahead', 'race', [['ready']])], {}))
        self.options.start(); self.addCleanup(self.options.stop)
        self.event = self.f.raw_brief()

    def attempt(self, serial, started=True, owner='page:1'):
        return {'attempt_id': f'page:{serial}', 'owner_generation': owner,
                'created_at': 1000. + serial, 'started': started, 'stage': 'playing' if started else 'play'}

    def deliver(self, status, attempt):
        self.live.radio_delivery(self.event['id'], status, playback=attempt)

    def test_real_restarts_and_ack_before_started_batch_reserve_once(self):
        for negative in ('failed', 'interrupted'):
            for started_first in (False, True):
                with self.subTest(negative=negative, started_first=started_first):
                    self.setUp()
                    first, second = self.attempt(1, negative != 'failed'), self.attempt(2)
                    if negative == 'interrupted': self.deliver('started', first)
                    self.deliver(negative, first)
                    self.clock[0] += 3; self.live.radio.last_sample = self.clock[0]
                    if started_first: self.deliver('started', second)
                    self.assertTrue(self.live.radio.ack(self.event['id'], self.clock[0], status='completed', playback=second))
                    self.assertIsNone(self.f.raw_brief()); self.assertNotIn('at', self.live._briefed)
                    receipt = self.live.radio._deliveries[self.event['id']]; until = receipt['reserve_until']
                    self.clock[0] += 1
                    self.deliver('started', first); self.deliver('failed', first)
                    self.deliver('started', second)
                    self.assertFalse(self.live.radio.ack(self.event['id'], self.clock[0], status='completed', playback=second))
                    self.assertEqual(receipt['reserve_until'], until); self.assertEqual(receipt['brief_state'], 'ack_wait')
                    self.deliver('completed', second); at = self.live._briefed['at']
                    self.clock[0] += 1; self.deliver('completed', second); self.deliver('failed', second)
                    self.assertEqual(self.live._briefed['at'], at)

    def test_closed_old_unknown_or_changed_owner_attempt_cannot_revive(self):
        first = self.attempt(2); self.deliver('started', first); self.deliver('interrupted', first)
        for attempt in (first, self.attempt(1), self.attempt(3, owner='page:2'), None):
            self.deliver('started', attempt)
            self.assertEqual(self.live.radio._deliveries[self.event['id']]['brief_state'], 'terminal')
        self.clock[0] += 3; self.live.radio.last_sample = self.clock[0]
        self.deliver('started', self.attempt(3))
        receipt = self.live.radio._deliveries[self.event['id']]; until = receipt['reserve_until']
        self.clock[0] += 1; self.deliver('started', self.attempt(3))
        self.assertEqual(receipt['reserve_until'], until)
        self.assertEqual(receipt['brief_state'], 'started')

    def test_final_failed_ack_retains_original_queue_without_delivery_cooldown(self):
        first = self.attempt(1, False); self.deliver('failed', first)
        self.clock[0] += 3; self.live.radio.last_sample = self.clock[0]
        self.assertFalse(self.live.radio.ack(self.event['id'], self.clock[0], status='failed', playback=self.attempt(2, False)))
        self.assertIsNone(self.f.raw_brief()); self.assertNotIn('at', self.live._briefed)
        self.clock[0]+=1;self.assertIsNotNone(self.f.raw_brief())

    def test_expired_or_removed_pending_and_other_run_never_rearm(self):
        first = self.attempt(1); self.deliver('started', first); self.deliver('interrupted', first)
        self.live.radio.pending.clear(); self.deliver('started', self.attempt(2))
        self.assertFalse(self.live.radio.ack(self.event['id'], self.clock[0], status='completed', playback=self.attempt(2)))
        self.assertEqual(self.live.radio._deliveries[self.event['id']]['brief_state'], 'terminal')
        self.live.radio.run_id = 'next-run'; self.deliver('completed', first)
        self.assertNotIn('at', self.live._briefed)

    def test_old_ack_cannot_remove_new_attempt_and_expired_ack_does_not_reserve(self):
        first, second = self.attempt(1), self.attempt(2)
        self.deliver('started', first); self.deliver('interrupted', first)
        self.clock[0] += 3; self.live.radio.last_sample = self.clock[0]; self.deliver('started', second)
        for status in ('failed', 'completed'):
            self.assertFalse(self.live.radio.ack(self.event['id'], self.clock[0], status=status, playback=first))
            self.assertIsNotNone(self.live.radio.get(self.event['id'], self.clock[0]))
        receipt = self.live.radio._deliveries[self.event['id']]; until = receipt['reserve_until']
        self.event['expires_at'] = self.clock[0] - 1
        self.assertFalse(self.live.radio.ack(self.event['id'], self.clock[0], status='completed', playback=second))
        self.assertEqual(receipt['reserve_until'], until)

    def test_completed_callback_ack_keeps_lease_on_reordered_negative_and_legacy_ambiguity(self):
        attempt = self.attempt(1); self.deliver('started', attempt)
        self.assertTrue(self.live.radio.ack(self.event['id'], self.clock[0], status='completed', playback=attempt))
        for status in ('failed', 'interrupted', 'cancelled'):
            self.deliver(status, attempt)
        self.clock[0] += 3
        self.assertIsNone(self.f.raw_brief()); self.assertNotIn('at', self.live._briefed)
        self.clock[0] += 40
        self.assertIsNotNone(self.f.raw_brief())  # missing completion never reserves forever
        event = self.live.radio.pending[-1]
        self.live.radio_delivery(event['id'], 'interrupted')
        self.live.radio_delivery(event['id'], 'started')  # no evidence: do not guess a new attempt
        self.assertFalse(self.live.radio.ack(event['id'], self.clock[0]))
        self.assertIsNotNone(self.live.radio.get(event['id'], self.clock[0]))


class BriefOwnershipContractTests(unittest.TestCase):
    setUp = BriefRestartTests.setUp
    deliver = BriefRestartTests.deliver

    def attempt(self, n, started=True, owner='page:1', created=None):
        return {'attempt_id': f'action:{n}', 'owner_generation': owner,
                'created_at': 1000. + n if created is None else created,
                'stage': 'playing' if started else 'play', 'started': started}

    @property
    def receipt(self):
        return self.live.radio._deliveries[self.event['id']]

    def negative(self, status, evidence, ack):
        if ack:
            self.assertFalse(self.live.radio.ack(self.event['id'], self.clock[0], status=status, playback=evidence))
        else:
            self.deliver(status, evidence)

    def test_negative_ack_and_feedback_preserve_queue_in_both_start_orders(self):
        for ack in (False, True):
            for first in (True, False):
                for evidence_kind in ('missing', 'old_owned', 'foreign'):
                    with self.subTest(ack=ack, first=first, evidence=evidence_kind):
                        self.setUp()
                        old=self.attempt(1); new=self.attempt(2)
                        if evidence_kind=='old_owned': self.deliver('started', old)
                        negative=None if evidence_kind=='missing' else old if evidence_kind=='old_owned' else self.attempt(3,False,owner='elsewhere')
                        if first: self.negative('failed',negative,ack)
                        self.deliver('started',new)
                        if not first: self.negative('failed',negative,ack)
                        self.assertIsNotNone(self.live.radio.get(self.event['id'],self.clock[0]))
                        self.assertTrue(self.live.radio.brief_in_flight(self.clock[0]+5))
                        self.assertFalse(self.live.radio.history)
                        self.assertNotIn('at',self.live._briefed)

    def test_eight_closed_no_owner_and_ninth_negative_is_rejected_without_effect(self):
        for n in range(8): self.deliver('failed',self.attempt(n,False))
        self.assertEqual(len(self.receipt['brief_attempts']),8)
        self.assertFalse(self.receipt.get('brief_attempt'))
        before=copy.deepcopy(self.receipt)
        self.negative('failed',self.attempt(8,False),True)
        self.assertEqual(self.receipt,before)
        self.assertFalse(self.receipt.get('brief_uncertain_until'))
        self.deliver('started',self.attempt(8))
        self.assertEqual(len(self.receipt['brief_attempts']),8)
        self.assertEqual(self.receipt['brief_uncertain_until'],1040.)
        self.assertFalse(self.receipt.get('brief_attempt'))
        self.clock[0]=1003.;self.live.radio.last_sample=self.clock[0]
        for n in (8,9,10):
            self.deliver('started',self.attempt(n))
            self.negative('failed',self.attempt(n,False),True)
        self.assertEqual(self.receipt['brief_uncertain_until'],1040.)
        self.assertFalse(self.live.radio.brief_in_flight(1040.))

    def test_every_stored_closed_and_same_id_contradiction_precede_capacity(self):
        for n in range(8): self.deliver('failed',self.attempt(n,False))
        before=copy.deepcopy(self.receipt)
        for n in range(8):
            for evidence in (self.attempt(n), self.attempt(n,owner='other'),self.attempt(n,created=999.)):
                self.deliver('started',evidence)
                self.assertFalse(self.live.radio.ack(self.event['id'],self.clock[0],status='completed',playback=evidence))
                self.assertEqual(self.receipt,before)

    def test_owned_plus_seven_closed_exact_negative_closes_only_owned_guard(self):
        owned=self.attempt(0);self.deliver('started',owned)
        for n in range(1,8): self.deliver('failed',self.attempt(n,False))
        self.assertEqual(self.receipt['brief_attempt']['id'],owned['attempt_id'])
        self.assertEqual(len(self.receipt['brief_attempts']),8)
        self.assertTrue(self.live.radio.brief_in_flight(1005.))
        self.negative('interrupted',owned,True)
        self.assertFalse(self.live.radio.brief_in_flight(1005.))
        self.assertIsNotNone(self.live.radio.get(self.event['id'],self.clock[0]))
        before=copy.deepcopy(self.receipt);self.deliver('started',owned)
        self.assertEqual(self.receipt,before)

    def test_retired_owned_identity_is_not_forgotten(self):
        for n in range(8): self.deliver('started',self.attempt(n))
        self.assertEqual(len(self.receipt['brief_attempts']),8)
        before=copy.deepcopy(self.receipt)
        for n in range(7):
            self.deliver('started',self.attempt(n));self.negative('failed',self.attempt(n),True)
            self.assertEqual(self.receipt,before)
        self.deliver('started',self.attempt(8))
        self.assertEqual(len(self.receipt['brief_attempts']),8)
        self.assertTrue(self.receipt['brief_uncertain_until'])
        self.assertEqual(self.receipt['brief_attempt']['id'],'action:7')

    def test_foreign_equal_and_regressed_actual_start_fix_u_not_new_owner(self):
        for evidence in (self.attempt(2,owner='foreign'),self.attempt(2,created=1001.),self.attempt(2,created=999.)):
            with self.subTest(evidence=evidence):
                self.setUp();owned=self.attempt(1);self.deliver('started',owned)
                self.clock[0]=1001.;self.live.radio.last_sample=self.clock[0]
                self.deliver('started',evidence);until=self.receipt['brief_uncertain_until']
                self.assertEqual(until,1041.);self.assertEqual(len(self.receipt['brief_attempts']),1)
                self.clock[0]=1003.;self.live.radio.last_sample=self.clock[0]
                self.assertFalse(self.live.radio.ack(self.event['id'],self.clock[0],status='completed',playback=evidence))
                self.negative('failed',owned,True);self.deliver('started',evidence)
                self.assertEqual(self.receipt['brief_uncertain_until'],until)
                self.assertTrue(self.live.radio.brief_in_flight(1040.5))
                self.assertFalse(self.live.radio.brief_in_flight(until))

    def test_preparation_muted_has_no_media_slot_or_guard(self):
        evidence={**self.attempt(1,False),'stage':'preparation'}
        before=copy.deepcopy(self.receipt)
        self.negative('muted',evidence,True);self.deliver('muted',evidence)
        self.assertEqual(self.receipt,before)
        self.assertIsNone(self.f.raw_brief())
        self.clock[0]=1004.;self.assertIsNotNone(self.f.raw_brief())
        self.assertNotIn('at',self.live._briefed)

    def test_closed_negative_only_never_becomes_latest_started_reference(self):
        self.deliver('failed',self.attempt(100,False,owner='negative-owner'))
        self.deliver('started',self.attempt(1,owner='actual-owner'))
        self.assertEqual(self.receipt['brief_attempt']['owner'],'actual-owner')
        self.assertFalse(self.receipt.get('brief_uncertain_until'))

    def test_completed_ack_and_legacy_fences_survive_all_negative_inputs(self):
        for modern in (False,True):
            with self.subTest(modern=modern):
                self.setUp();owned=self.attempt(1);self.deliver('started',owned)
                args={'status':'completed','playback':owned} if modern else {}
                self.assertTrue(self.live.radio.ack(self.event['id'],self.clock[0],**args))
                until=self.receipt['reserve_until']
                for evidence in (None,owned,self.attempt(2),self.attempt(3,owner='other')):
                    for status in ('failed','interrupted','cancelled','muted'):
                        self.negative(status,evidence,True);self.deliver(status,evidence)
                self.assertEqual(self.receipt['reserve_until'],until)
                self.assertTrue(self.live.radio.brief_in_flight(until-.01))
                self.assertFalse(self.live.radio.brief_in_flight(until))
                self.assertNotIn('at',self.live._briefed)

    def test_no_q_or_expired_or_other_run_adds_no_guard_but_does_not_end_one(self):
        for mode in ('clear','expire','run'):
            with self.subTest(mode=mode):
                self.setUp();self.deliver('started',self.attempt(1));before=copy.deepcopy(self.receipt)
                if mode=='clear':self.live.radio.pending.clear()
                elif mode=='expire':self.clock[0]=1004.;self.live.radio.last_sample=self.clock[0]
                else:self.live.radio.run_id='other'
                self.deliver('started',self.attempt(2,owner='other'))
                self.assertFalse(self.live.radio.ack(self.event['id'],self.clock[0],status='completed',playback=self.attempt(3)))
                self.assertEqual(self.receipt,before)

    def test_dropped_completion_is_negative_and_late_real_completion_commits_once(self):
        owned=self.attempt(1);self.deliver('started',owned)
        self.live.radio_delivery(self.event['id'],'completed',dropped_parts=1,playback=self.attempt(2))
        self.assertTrue(self.live.radio.brief_in_flight(1005.));self.assertNotIn('at',self.live._briefed)
        self.clock[0]=1041.;new=self.f.raw_brief();self.assertIsNotNone(new)
        self.deliver('completed',owned);at=self.live._briefed['at']
        self.assertFalse(self.live.radio.pending)
        self.clock[0]+=1;self.deliver('completed',owned);self.assertEqual(self.live._briefed['at'],at)

    def test_classifier_is_pure_and_invalid_evidence_is_a_noop(self):
        from race_radio import brief_attempt_relation
        owned=self.attempt(1);self.deliver('started',owned)
        for evidence in (owned,None,{},self.attempt(2),self.attempt(3,owner='other'),{**owned,'created_at':float('nan')}):
            before=copy.deepcopy(self.receipt)
            brief_attempt_relation(self.receipt,evidence,has_candidate=True,actual_start=True)
            self.assertEqual(self.receipt,before)
        before=copy.deepcopy(self.receipt)
        for evidence in (None,{}, {**owned,'created_at':float('nan')},{**owned,'owner_generation':'bad space'}):
            self.negative('failed',evidence,True);self.deliver('failed',evidence)
            # Existing one-time diagnostic logging is not an ownership transition.
            self.assertEqual({k:v for k,v in self.receipt.items() if k!='diagnosed'},before)
            self.assertFalse(self.live.radio.history)
            self.assertIsNotNone(self.live.radio.get(self.event['id'],self.clock[0]))

    def test_dynamic_validity_restores_only_original_candidate_and_receipts_are_bounded(self):
        owned=self.attempt(1)
        self.live.radio.latest['workload_in_s']=1.
        self.deliver('started',owned)
        self.assertFalse(self.receipt.get('brief_attempt'))
        self.live.radio.latest['workload_in_s']=12.
        self.deliver('started',owned)
        self.assertEqual(self.receipt['brief_attempt']['id'],owned['attempt_id'])
        for n in range(140):
            event=self.live.radio.emit('straight_brief',self.clock[0],'synthetic',cooldown=0)
            self.live.radio.track_delivery(event,brief={'synthetic':self.clock[0]})
        self.assertEqual(len(self.live.radio._deliveries),128)

    def test_missing_topic_probe_keeps_two_second_spacing_without_delivery_cooldown(self):
        self.live.radio.pending.clear();self.live.radio._deliveries.clear()
        self.live.brief_audio_ready=lambda role,parts:False
        self.clock[0]=1002.;self.f.raw_brief()
        self.assertEqual(self.live._brief_attempts['_probe'],1002.)
        self.clock[0]=1003.;self.f.raw_brief()
        self.assertEqual(self.live._brief_attempts['_probe'],1002.)
        self.clock[0]=1004.;self.f.raw_brief()
        self.assertEqual(self.live._brief_attempts['_probe'],1004.)
        self.assertNotIn('at',self.live._briefed)


class LapCoverageTests(unittest.TestCase):
    def context(self, delta=-.005, **other):
        own = dict(idx=1, lap_completed=3, distance_pct=.5, on_pit_road=False, track_surface=3, last_lap_s=100.)
        car = dict(own, idx=2, distance_pct=.5+delta, **other)
        return dict(sample_time=10., player_idx=1, cars=[own, car])

    def test_rear_only_is_confirmed_without_relaxing_shared_context(self):
        race = self.context()
        self.assertEqual(spotter_context.traffic_context(race, 10.), 'TRAFFIC_PRESENT')
        self.assertEqual(spotter_context.lap_traffic_context(race, 10.), 'REAR_ONLY')

    def test_front_side_missing_and_stale_coverage_hold(self):
        for race, at in [(self.context(.005), 10.), (self.context(0), 10.),
                         (self.context(track_surface=None), 10.), (self.context(), 13.)]:
            with self.subTest(race=race, at=at):
                self.assertIn(spotter_context.lap_traffic_context(race, at), ('UNKNOWN', 'BLOCKED'))

    def test_front_and_missing_third_car_cannot_hide_behind_rear(self):
        race = self.context()
        race['cars'].append(dict(race['cars'][1], idx=3, distance_pct=None))
        self.assertEqual(spotter_context.lap_traffic_context(race, 10.), 'UNKNOWN')
        race['cars'][2]['distance_pct'] = .51
        self.assertEqual(spotter_context.lap_traffic_context(race, 10.), 'BLOCKED')

    def test_actual_rear_lap_candidate_has_no_pace_and_explicit_live_window(self):
        fixture = radio_fixtures.RaceRadioTests()
        fixture.setUp()
        fixture.meta.update(self.context(), sample_time=.2)
        fixture.radio.laps.extend([{'lap':n,'time':100.,'incidents':0} for n in range(3)])
        view = fixture.tick(lap_completed=3, lap_last_s=103., workload_in_s=8.)
        event = next(e for e in view['events'] if e['key']=='lap_time')
        self.assertEqual(view['lap_window'], {'safe':True,'traffic':'REAR_ONLY','basis':'strict_legacy',
                                              'single_lap':False,'preparable':False,'strict_safe':True})
        self.assertLessEqual(len(event.get('speech_parts') or [event['speech_text']]), 1)
        self.assertNotIn('느립', event['speech_text'])
        self.assertTrue(event['lap_delivery_key'])
        self.assertLessEqual(event['expires_in_ms'], 2000)
        for updates in ({'brake':.1},{'steering_rad':.5},{'session_flags':8},{'on_pit_road':True},
                        {'car_left_right':None},{'workload_in_s':None},{'speed_mps':None}):
            with self.subTest(updates=updates):
                prior = dict(fixture.radio.latest)
                fixture.radio.latest.update(updates)
                self.assertFalse(fixture.radio.view(fixture.now)['lap_window']['safe'])
                fixture.radio.latest = prior


    def test_real_read_race_keeps_explicit_noncontact_separate_from_unknown(self):
        from race_engineer import read_race
        class Sdk(dict): game = 'iracing'
        sdk = Sdk(SessionTime=10., LmuScoringSampleTime=10., LmuScoringHeld=False, DriverInfo={'DriverCarIdx': 0, 'Drivers': [{'CarIdx': n, 'CarClassEstLapTime': 100.} for n in range(2)]},
                  SessionInfo={'Sessions': [{'SessionNum': 0, 'SessionType': 'Race'}]},
                  CarIdxLapCompleted=[3, -1], CarIdxLapDistPct=[.5, -1],
                  CarIdxOnPitRoad=[False, False], CarIdxTrackSurface=[3, -1])
        for game in ('iracing', 'lmu'):
            sdk.game = game
            for surface, expected in [(-1, 'CLEAR'), (1, 'CLEAR'), (None, 'UNKNOWN'), (0, 'UNKNOWN'), (2, 'UNKNOWN'), (3, 'UNKNOWN')]:
                with self.subTest(game=game, surface=surface):
                    sdk['CarIdxTrackSurface'][1] = surface
                    race = read_race(sdk, set(sdk), 0)
                    self.assertEqual(spotter_context.lap_traffic_context(race, 10.), expected)
                    self.assertEqual(spotter_context.lap_traffic_context(race, 13.), 'UNKNOWN')

    def test_filtered_pace_is_not_tagged_as_numeric_lap(self):
        f = radio_fixtures.RaceRadioTests(); f.setUp()
        f.meta.update(self.context(delta=-.1), sample_time=.2)
        f.radio.configure_alerts({'lap_time': False})
        f.radio.laps.extend([{'lap': n, 'time': 100., 'incidents': 0} for n in range(3)])
        view = f.tick(lap_completed=3, lap_last_s=103., workload_in_s=12.)
        event = next(e for e in view['events'] if e['key'] == 'lap_time')
        self.assertEqual(len(event.get('speech_parts') or [event['speech_text']]), 1)
        self.assertEqual(event['lap_content'], 'mixed')
        self.assertEqual(event['alert_categories'], ['pitwall.battle'])


class PreparedRouteTests(unittest.TestCase):
    setUp = radio_fixtures.RadioRouteTests.setUp

    def brief(self):
        return self.live.radio.emit('straight_brief', self.now[0], 'synthetic', role='spotter',
            speech_parts=['first', 'second'], speech_text='first second', prepared_only=True, cooldown=0)

    def test_all_selected_parts_are_required_even_when_cloud_is_busy(self):
        event = self.brief()
        with patch.object(self.coach.fixed_audio, 'cached', side_effect=lambda role, text: text == 'first'):
            self.assertEqual(self.coach.radio_audio_mode(event), (False, True))
        self.speech.synthesize.assert_not_called()

    def test_piece_disappearing_after_ready_cancels_whole_topic(self):
        event = self.brief()
        with patch.object(self.coach, 'radio_audio_mode', return_value=(True, True)), \
             patch.object(self.coach.fixed_audio, 'read_prepared', side_effect=[pcm(.1), FileNotFoundError()]), \
             TestClient(self.app) as client:
            result = client.post(f'/api/live-coach/spotter/radio/{event["id"]}/render').json()
        self.assertEqual(result, {'event': None, 'missing_prepared_audio': True})
        self.speech.synthesize.assert_not_called()

    def test_late_old_pack_failure_cannot_be_a_current_missing_result(self):
        event = self.brief()
        def read(*_):
            self.coach.custom_packs.selections['spotter'] = 'synthetic@2'
            raise FileNotFoundError()
        with patch.object(self.coach, 'radio_audio_mode', return_value=(True, True)), \
             patch.object(self.coach.fixed_audio, 'read_prepared', side_effect=read), TestClient(self.app) as client:
            result = client.post(f'/api/live-coach/spotter/radio/{event["id"]}/render').json()
        self.assertEqual(result, {'event': None})
        self.speech.synthesize.assert_not_called()

    def test_custom_and_short_missing_are_terminal_even_in_background_preparation(self):
        for selection in ('standard-short-spotter-fenrir@2.5.0', 'synthetic@1'):
            with self.subTest(selection=selection):
                self.coach.custom_packs.selections['spotter'] = selection
                event = self.brief()
                with patch.object(self.coach, 'radio_audio_mode', return_value=(False, True)), \
                     patch.object(self.coach.custom_packs, 'has_selection', return_value=True), TestClient(self.app) as client:
                    result = client.post(f'/api/live-coach/spotter/radio/{event["id"]}/render?prepared=1').json()
                self.assertEqual(result, {'event': None, 'missing_custom_audio': True})
        self.speech.synthesize.assert_not_called()

    def test_selection_miss_cannot_borrow_a_public_cache_hit(self):
        with patch.object(self.coach.custom_packs, 'has_selection', return_value=True), \
             patch.object(self.coach.custom_packs, 'has', return_value=False), \
             patch.object(self.coach.fixed_audio, 'cached', return_value=True):
            self.assertFalse(self.live.brief_audio_ready('spotter', ['45분 남았습니다.']))


    def test_real_selected_file_disappearance_never_falls_through_to_public_cache(self):
        import base64
        packs = self.coach.custom_packs
        for key in ('straight_brief', 'lap_time', 'lap_time_deferred'):
            with self.subTest(key=key):
                text = 'synthetic selected topic'
                packs.selections['spotter'] = 'synthetic@1'
                packs.loaded['synthetic@1'] = ({'name': 'synthetic'}, {('spotter', text): {'audio': 'clip.ogg'}})
                selected = packs._folder('synthetic@1')/'clip.ogg'
                selected.parent.mkdir(parents=True, exist_ok=True); selected.write_bytes(b'synthetic only')
                public = self.coach.fixed_audio.path('spotter', text)
                public.parent.mkdir(parents=True, exist_ok=True); public.write_bytes(base64.b64decode(pcm(.1)))
                event = self.live.radio.emit(key, self.now[0], text, speech_text=text, prepared_only=True, cooldown=0,
                                             immediate=key == 'lap_time')
                if key.endswith('_deferred'): event['deferred_lap'] = True
                original = self.coach.radio_audio_mode
                def remove_after_check(item):
                    result = original(item); self.assertEqual(result, (True, True)); selected.unlink(); return result
                with patch.object(self.coach, 'radio_audio_mode', side_effect=remove_after_check), TestClient(self.app) as client:
                    result = client.post(f'/api/live-coach/spotter/radio/{event["id"]}/render').json()
                self.assertEqual(result, {'event': None, 'missing_custom_audio': True})
                self.speech.synthesize.assert_not_called()


    def test_missing_numeric_does_not_use_selected_or_public_update_clip(self):
        import base64, hashlib
        packs = self.coach.custom_packs
        text = voice_coach.fixed_texts('lap_time')[0]
        selected_data = base64.b64decode(pcm(.6)); public_data = base64.b64decode(pcm(.1))
        packs.selections['spotter'] = 'synthetic@1'
        packs.loaded['synthetic@1'] = ({'name': 'synthetic'}, {('spotter', text): {
            'audio': 'fallback.wav', 'sha256': hashlib.sha256(selected_data).hexdigest(), 'duration': .6}})
        selected = packs._folder('synthetic@1')/'fallback.wav'
        selected.parent.mkdir(parents=True, exist_ok=True); selected.write_bytes(selected_data)
        public = self.coach.fixed_audio.path('spotter', text)
        public.parent.mkdir(parents=True, exist_ok=True); public.write_bytes(public_data)
        event = self.live.radio.emit('lap_time', self.now[0], '2분 5초 0입니다.', speech_text='2분 5초 0입니다.',
                                    prepared_only=True, immediate=True, cooldown=0)
        route = f'/api/live-coach/spotter/radio/{event["id"]}/render'
        with TestClient(self.app) as client:
            result = client.post(route).json()
        self.assertEqual(result, {'event': None, 'missing_custom_audio': True})
        self.assertEqual(selected.read_bytes(), selected_data)
        selected.unlink()
        with TestClient(self.app) as client:
            self.assertEqual(client.post(route).json(), {'event': None, 'missing_custom_audio': True})
        selected.write_bytes(selected_data)
        packs.selections.clear()
        with TestClient(self.app) as client:
            self.assertEqual(client.post(route).json(), {'event': None, 'missing_prepared_audio': True})
        self.assertEqual(public.read_bytes(), public_data)
        self.speech.synthesize.assert_not_called()


class MinimalDiagnosticsTests(unittest.TestCase):
    def test_new_counters_and_real_boundaries_survive_actual_api_store_export(self):
        test = diagnostic_fixtures.QueueWaitTests()
        expected = test.waiting()
        expected['preparation'] = dict(requests=2, responses=1, media_attempts=0,
            render_attempt_id='radio-synthetic:2', selection_generation=3,
            elapsed_clock='wall_ms', requested_ms=500, ended_ms=1500, status='network_error')
        with patch.object(test, 'waiting', return_value=expected):
            test.test_actual_api_store_and_export_preserve_waiting_and_legacy_rows()

    def test_unknown_diagnostic_keys_and_overflows_are_rejected(self):
        from pydantic import ValidationError
        for extra in ({'media_attempts':256}, {'device_name':'private'}, {'status':'invented'}):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                voice_coach.RadioPreparationDiagnostics(**dict({'requests':1,'status':'pending'}, **extra))

    def test_scope_only_observations_export_but_never_acknowledge_a_candidate(self):
        import tempfile
        import threading
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock
        from fastapi import FastAPI
        from voice_notes import VoiceNoteStore
        import session_log
        with tempfile.TemporaryDirectory() as folder:
            store=VoiceNoteStore(str(Path(folder)/'notes.sqlite3'))
            live=SimpleNamespace(lock=threading.Lock(),run_id='synthetic',identity={'game':'iracing'},
                pit_wall=SimpleNamespace(race={'session_type':'Race'}),radio_delivery=Mock())
            app=FastAPI()
            with patch.object(voice_coach,'SpotterAudio'):
                voice_coach.register_voice_routes(app,SimpleNamespace(live=live,store=store,speech=None),None,None,None,None)
            observation=dict(scope='SPOTTER_QUEUE',transport='websocket_push',elapsed_clock='wall_ms',elapsed_ms=1000.,
                counts={'no_candidate':20,'standby_skip':1},reason='standby_skip',counter_limit=65535,feedback_capacity=512,
                game='iracing',generation=1,selection_generation=2)
            client=TestClient(app)
            row=dict(event_id='scope:1',run_id='synthetic',key='radio_path_observation',status='observed',observation=observation)
            self.assertEqual(client.post('/api/live-coach/radio-delivery',json={'events':[row]}).status_code,200)
            live.radio_delivery.assert_not_called()
            _, archive=session_log.export(store,'synthetic','2.7.3')
            _, rows, _=session_log.read(archive)
            self.assertEqual(rows[0]['observation'],observation)
            row['observation']['device_id']='private'
            self.assertEqual(client.post('/api/live-coach/radio-delivery',json={'events':[row]}).status_code,422)

if __name__ == '__main__':
    unittest.main()
