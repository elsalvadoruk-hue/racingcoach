"""Offline regressions for the Monza McLaren tire call."""
from dataclasses import replace
import unittest

from test_tire_advisor import snapshot
from test_tire_performance import replay
from tire_reader.advisor import TireAdvisor
from tire_reader.performance import display_learning
from tire_reader.snapshot import WHEELS


MONZA = (((41, 39, 43, 40), (159, 159, 160, 159)),
         ((42, 40, 44, 41), (160, 159, 160, 159)))


def monza(s, index, cold):
    temps, pressures = MONZA[index]
    return replace(s, track='monza', session_type='Race', wheels={
        w: replace(s.wheels[w], temp_c=t, pressure_kpa=p,
                   temp_state='cold' if cold else None, pressure_state='low' if cold else None)
        for w, t, p in zip(WHEELS, temps, pressures)})


def change(s, wheel, **fields):
    return replace(s, wheels={**s.wheels, wheel: replace(s.wheels[wheel], **fields)})


class LiveTireTests(unittest.TestCase):
    def train(self, patch=None):
        learner, self.s, self.context = replay(patch=patch)
        self.assertEqual(learner.view['status'], 'ready', learner.view)
        self.a = TireAdvisor(clock=lambda: self.now)
        self.a.performance = learner
        self.a.identity, self.a.last_t, self.a.latest = self.s.identity, self.s.t, self.s

    def advance(self, s, delay=0):
        self.s = replace(s, t=s.t+1, observed_at=s.observed_at+1)
        self.now = self.s.observed_at+delay
        self.context['samples'] = [dict(r, session_time=r['session_time']+1)
                                   for r in self.context['samples']]
        self.a.observe(self.s.to_dict(), enabled=True, context=self.context)
        return self.a.current(self.now) or {}

    def test_monza_both_observations_override_matching_learned_passes(self):
        self.train(lambda s, c: (monza(s, s.lap % 2, False), c))
        for i in (0, 1):
            event = self.advance(monza(self.s, i, True))
            view = self.a.performance.view
            with self.subTest(index=i, check='voice'):
                self.assertNotEqual(event.get('key'), 'tires_ok')
            with self.subTest(index=i, check='overlay'):
                self.assertGreaterEqual(view['passes'], 12)
                self.assertNotEqual(view['status'], 'ready')
                self.assertFalse(view['front'] or view['rear'])

    def test_one_conflict_or_missing_number_revokes_learned_call_immediately(self):
        for fields in (dict(temp_state='hot'), dict(temp_state='cold'), dict(pressure_state='high'),
                       dict(pressure_state='low'), dict(temp_c=None), dict(pressure_kpa=None)):
            with self.subTest(fields=fields):
                self.train()
                event = self.advance(self.s)
                self.assertEqual(event['basis'], 'learned_performance')
                self.advance(change(self.s, 'RR', **fields))
                self.assertFalse(self.a.applicable(event, self.now))
                self.assertFalse(self.a.ack(event['id'], self.now))
                self.assertNotEqual(self.a.performance.view['status'], 'ready')
                self.assertFalse(self.a.performance.view['rear'])

    def test_pressure_only_requires_current_nonconflicting_pressures(self):
        def bmw(s, c):
            return replace(s, car='bmwm4gt3', wheels={
                w: replace(v, temp_c=None, temp_kind=None) for w, v in s.wheels.items()}), c
        self.train(bmw)
        event = self.advance(self.s)
        self.assertEqual(event['key'], 'tires_ok')
        self.assertEqual(self.a.performance.view['mode'], 'pressure_only')
        self.advance(change(self.s, 'FL', pressure_state='low'))
        self.assertFalse(self.a.ack(event['id'], self.now))
        self.assertFalse(self.a.performance.view['front'])

    def test_stale_observation_and_previous_overlay_message(self):
        self.train()
        s = self.s.to_dict()
        view = {k: s[k] for k in ('game', 'car', 'session_key', 'epoch')}
        view.update(self.a.performance.view, updated_at=self.s.observed_at)
        self.assertTrue(display_learning(view, s, self.s.observed_at)['front'])
        self.advance(change(self.s, 'FL', temp_state='cold'))
        self.assertFalse(display_learning(view, self.s.to_dict(), self.now)['front'])
        self.train()
        self.advance(self.s, delay=2.5)
        self.assertIsNone(self.a.pending)
        self.assertNotEqual(self.a.performance.view['status'], 'ready')

    def test_partial_color_loss_and_recovery_require_new_confirmation(self):
        self.train()
        normal = replace(self.s, wheels={w: replace(v, temp_state='ok', pressure_state='ok')
                                         for w, v in self.s.wheels.items()})
        event = self.advance(normal)
        self.assertEqual(event['key'], 'tires_ok')
        self.advance(change(self.s, 'RL', temp_state=None))
        self.assertFalse(self.a.ack(event['id'], self.now))
        self.assertNotEqual(self.a.performance.view['status'], 'ready')
        for i in range(4):
            event = self.advance(replace(self.s, wheels=normal.wheels))
            self.assertEqual(self.a.performance.view['status'], 'ready' if i == 3 else 'confirming')
        self.assertEqual(event['key'], 'tires_ok')
        self.assertTrue(self.a.ack(event['id'], self.now))

    def test_frozen_game_time_is_not_three_votes(self):
        a = TireAdvisor(clock=lambda: t)
        for t in range(3):
            a.observe(replace(snapshot(t, 'ok'), t=1.).to_dict(), enabled=True)
        self.assertIsNone(a.pending)

    def test_rear_warning_keeps_only_the_supported_front_axle(self):
        self.train()
        s = replace(self.s, wheels={w: replace(v, temp_state='cold' if w.startswith('R') else 'ok')
                                    for w, v in self.s.wheels.items()})
        self.assertNotEqual(self.advance(s).get('key'), 'tires_ok')
        view = self.a.performance.view
        self.assertEqual((view['status'], view['front'], view['rear']), ('partial', True, False))
        self.advance(replace(self.s, active=False, in_garage=True))
        self.assertFalse(view['front'] or view['rear'])

    def test_color_consensus_cannot_fill_a_hidden_wheel(self):
        a = TireAdvisor(clock=lambda: t)
        for t, missing in enumerate(('FR', None, None, 'FL')):
            s = snapshot(t, 'ok')
            if missing:
                s = change(s, missing, temp_c=None, pressure_kpa=None, temp_state=None, pressure_state=None)
            a.observe(s.to_dict(), enabled=True)
        self.assertIsNone(a.pending)

    def test_color_call_rechecked_at_playback_and_normal_lmu_still_works(self):
        for game in ('iracing', 'lmu'):
            a = TireAdvisor(clock=lambda: t)
            for t in range(3):
                a.observe(replace(snapshot(t, 'ok'), game=game).to_dict(), enabled=True)
            event = a.current(t)
            self.assertEqual(event['key'], 'tires_ok')
            if game == 'lmu':
                self.assertTrue(a.ack(event['id'], t))
                continue
            self.assertFalse(a.applicable(event, t+2.5))
            t += 1
            a.observe(change(snapshot(t, 'ok'), 'RL', pressure_kpa=None).to_dict(), enabled=True)
            self.assertFalse(a.ack(event['id'], t))
