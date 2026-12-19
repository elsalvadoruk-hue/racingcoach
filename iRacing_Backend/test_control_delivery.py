"""Playback receipts, independent queue deadlines and the shared driver cooldown."""
import unittest

import test_race_braking as brakes
import test_race_wheelspin as wheel
from control_delivery import control_fits
from radio_policy import TrackSpeechWindows
from test_speech_window_cache import drive_laps, point


class ApproachTests(unittest.TestCase):
    def test_old_quiet_history_has_no_record_of_fast_bends(self):
        history = drive_laps(TrackSpeechWindows())
        learner = TrackSpeechWindows()
        # Only these three-duration cells are restored by the speech cache.
        learner.laps.extend(dict(lap) for lap in history.laps)
        for i in range(501):
            s = point(i*.4, i%250/250, i//250+1, lat_accel_mps2=.3)
            learner.ingest(s)
            if i in (5,255,500):
                view = learner.view(s)
                self.assertGreater(view['workload_in_s'],15)
                if i < 500:
                    self.assertIsNone(view['control_workload_in_s'])
                else:
                    self.assertGreater(view['control_workload_in_s'],15)

    def test_learned_sweeper_shortens_only_control_advice(self):
        # Previous fast laps can stay below the usual 0.12 rad quiet limit
        # despite repeated lateral loads on a full-throttle bend.
        learner = TrackSpeechWindows()
        for i in range(501):
            s = point(i*.4, i%250/250, i//250+1,
                      lat_accel_mps2=6. if 12<=i%250<15 else .2, steering_rad=.09)
            learner.ingest(s)
        view = learner.view(s)
        self.assertGreater(view['workload_in_s'], 15)
        self.assertLess(view['control_workload_in_s'], 5)
        timing = dict(version=1, basis='selected_audio_bytes', duration_s=3., part_seconds=[3.])
        self.assertFalse(control_fits(view,timing))
        self.assertFalse(control_fits(dict(view,control_workload_in_s=None),timing))
        self.assertTrue(control_fits(dict(view,control_workload_in_s=8),timing,preparing=True))
        self.assertFalse(control_fits(dict(view,control_workload_in_s=7.2),timing,age=.3))
        self.assertEqual(learner.view(dict(s,lat_accel_mps2=-5.))['control_workload_in_s'],0)
        learner.reset()
        self.assertIsNone(learner.view(s)['workload_in_s'])


class PracticeDispatchTests(unittest.TestCase):
    def test_first_trial_reaches_the_queue_with_a_learned_approach(self):
        # Exercise the sampler, automatic selection and real speech window.
        # The driver never moved a control and no prior lap is injected.
        for control, key, current, target in (
            ('tc', 'control_tc_more', 3, 4),
            ('abs', 'control_abs_more', 3, 4),
            ('brake_bias', 'control_bias_forward', 51., 51.25),
        ):
            with self.subTest(control=control):
                event, card = self.drive(control)
                self.assertEqual((event['key'], event['control_level']), (key, 'B'))
                self.assertEqual(event['speech_parts'][0], '다음 9번 코너.')
                self.assertEqual((card['initial'], card['target']), (current, target))
                self.assertEqual(card['return_if_worse'], current)

    def drive(self, control):
        import test_corner_controls as corner
        from live_telemetry import LiveTelemetry
        base = corner.CornerControlTests()
        base.setUp()
        s = base.s.copy()
        s.pop('workload_in_s')
        live = LiveTelemetry(clock=lambda: s['session_time'])
        self.addCleanup(live.driving_learning.close)
        live.corners.lookup = lambda _: corner.CORNERS
        wheel.measured_clips(live.radio, 1.5)
        live.driving_audio_ready = lambda _: True
        tc = control == 'tc'
        car = dict(base.vehicle, car_id='1', track_id='2')
        if tc:
            car['car_path'] = 'mclaren720sgt3'
        for i in range(1725):
            lap, offset = divmod(i, 750)
            t, pct = i/10, offset/750
            braking = .30 <= pct <= .34
            power = tc and .34 < pct <= .39
            front = 31. if braking and control == 'abs' else 40.
            rear = 31. if braking and not tc else 45. if power else 40.
            s.update(lap_number=lap+1, distance_pct=pct, session_time=t, session_tick=i*6,
                     brake=.7 if braking else 0., throttle=0. if braking else .9,
                     steering_rad=-.105 if power or braking and control == 'brake_bias' else .1,
                     yaw_rate=.3, lat_accel_mps2=1., long_accel_mps2=0.,
                     LF_wheel_speed=front, RF_wheel_speed=front, LR_wheel_speed=rear, RR_wheel_speed=rear)
            race = dict(player_idx=0, sample_time=t, session_type='Practice', track_length_m=3000.,
                        cars=[dict(idx=0, lap_completed=lap, distance_pct=pct, on_pit_road=False,
                                   track_surface=3, class_est_lap_s=75.)],
                        car_rule_set_known=True, car_rule_set='IMSA', wet_compounds=[1]) if i%10 == 0 else None
            live.ingest(car, s.copy(), race)
            self.assertFalse(live._corner_failure)
            calls = [e for e in live.radio.pending if e['group']=='control_advice']
            if calls:
                event, = calls
                self.assertEqual(lap+1, 3)
                self.assertTrue(live.radio.valid(event, t))
                self.assertGreaterEqual(172.5-t, event['speech_required_s']+.5)
                return event, live.corner_controls.view()
        self.fail('No control trial before lap 3 braking')


class ControlDeliveryTests(unittest.TestCase):
    def fixture(self, kind):
        driver = wheel.WheelspinTests() if kind == 'tc' else brakes.RaceBrakingTests()
        driver.setUp()
        self.addCleanup(driver.doCleanups)
        if kind == 'tc':
            event = driver.drive()
        elif kind == 'bias':
            event = driver.drive_bias()
        else:
            event = driver.pit(30.1)
        self.assertIsNotNone(event)
        self.driver, self.live, self.event = driver, driver.live, event
        self.sample = self.live.samples[-1].copy()
        self.kind = kind
        self.race = dict(self.live.radio.metadata)
        self.track_length = self.live.radio.metadata['track_length_m']

    def advance(self, steps, **updates):
        events = {}
        for _ in range(steps):
            self.driver.t += .1
            s = self.sample
            s.update(updates)
            s['session_time'] = self.driver.t
            s['distance_pct'] += s['speed_mps'] * .1 / self.track_length
            m = dict(self.live.radio.metadata or self.race, sample_time=self.driver.t)
            m['cars'] = [dict(m['cars'][0], distance_pct=s['distance_pct'])]
            self.live.ingest(self.driver.car, s, m)
            self.assertFalse(self.live._corner_failure)
            for e in self.live.radio.view(self.driver.t)['events']:
                if e['group'] == 'control_advice':
                    events[e['id']] = e
        return list(events.values())

    def expire(self):
        self.advance(31)
        self.assertIsNone(self.live.radio.get(self.event['id'], self.driver.t))
        self.live.radio_delivery(self.event['id'], 'expired')
        self.assertFalse(self.advance(9))

    def test_tc_preplay_expiry_rechecks_once_on_the_same_clear_straight(self):
        self.fixture('tc')
        self.expire()
        again, = self.advance(4)
        self.assertNotEqual(again['id'], self.event['id'])
        self.assertEqual(again['text'], self.event['text'])
        self.assertEqual(again['control_attempt'], 2)
        self.live.radio_delivery(self.event['id'], 'cancelled')
        self.assertIsNotNone(self.live.radio.get(again['id'], self.driver.t))
        self.advance(32)
        self.live.radio_delivery(again['id'], 'expired')
        self.assertFalse(self.advance(60))
        self.assertNotIn('tc', self.live.control_recommendations.sent)

    def test_exported_attempt_serial_connects_each_offer_to_radio_without_text(self):
        for kind,control,level in (('tc','tc','B'),('bias','brake_bias','C'),('abs','abs','A')):
            with self.subTest(kind=kind):
                self.fixture(kind)
                self.live.radio_delivery(self.event['id'],'started')
                self.live.radio_delivery(self.event['id'],'completed')
                result=self.live.radio.control_trials.pending()[0][-1]
                trail=[r for r in result['trial_steps'] if r['control']==control and r.get('level')==level]
                queued,=[r for r in trail if r['stage']=='queued']
                self.assertEqual(queued['event_serial'],int(self.event['id'].split(':')[-1]))
                self.assertGreater(queued['speech_required_s'],0)
                if level!='A':
                    self.assertNotEqual(queued['initial'],queued['target'])
                else:
                    self.assertNotIn('target',queued)
                linked={r['stage'] for r in trail if r['opportunity']==queued['opportunity']}
                self.assertTrue({'audio_ready','queued','started','completed'}<=linked)
                self.assertIn('trial_evidence' if level!='A' else 'observation',linked)
                self.assertNotIn(self.event['id'],str(trail))

    def test_held_sample_cannot_authorize_retry_or_reopen_the_same_opportunity(self):
        self.fixture('tc')
        self.expire()
        # The adapter derives the flag from the source tick.
        self.assertFalse(self.advance(1,session_tick=500))
        self.assertFalse(self.advance(2,session_tick=500))
        self.assertTrue(self.live.samples[-1]['input_held'])
        for i in range(15):
            self.assertFalse(self.advance(1,session_tick=501+i))

    def test_measured_bias_expiry_does_not_consume_spoken_cooldown(self):
        self.fixture('bias')
        self.assertNotIn('brake_bias', self.live.control_recommendations.sent)
        self.expire()
        again, = self.advance(3)
        self.assertEqual(again['speech_parts'], self.event['speech_parts'])
        self.live.radio_delivery(again['id'], 'started')
        self.assertIn('brake_bias', self.live.control_recommendations.sent)
        self.live.radio_delivery(again['id'], 'failed')
        self.assertFalse(self.advance(35))

    def test_unconfirmed_ttl_and_late_negative_cannot_replay_started_tc(self):
        self.fixture('tc')
        self.advance(32)
        self.assertFalse(self.advance(14))
        self.live.radio_delivery(self.event['id'], 'started')
        self.live.radio_delivery(self.event['id'], 'expired')
        self.assertFalse(self.advance(30))
        self.assertEqual(len(self.live.wheelspin.sent_laps), 1)

    def test_muted_wet_check_is_silent_past_the_old_fifteen_second_timer(self):
        self.fixture('abs')
        self.live.radio_delivery(self.event['id'], 'muted')
        self.advance(32)
        self.assertFalse(self.advance(150))

    def test_retransmitted_source_tick_withdraws_stationary_wet_check_too(self):
        self.fixture('abs')
        self.assertTrue(self.advance(1,session_tick=501))
        events=self.advance(1,session_tick=501)
        self.assertTrue(self.live.samples[-1]['input_held'])
        self.assertFalse(events)

    def test_wet_ack_without_outcome_does_not_replay(self):
        self.fixture('abs')
        self.live.radio.ack(self.event['id'], self.driver.t)
        self.assertFalse(self.advance(160))

    def test_only_a_confirmed_prestarter_failure_can_release_tc(self):
        self.fixture('tc')
        self.live.radio_delivery(self.event['id'], 'failed', reason='control_start_failed',
                                 playback={'started': False})
        self.assertFalse(self.advance(8))
        again, = self.advance(6)
        self.assertEqual(again['control_attempt'], 2)
        self.live.radio_delivery(again['id'], 'muted')
        self.assertFalse(self.advance(40))

    def test_retry_busy_render_or_short_transport_budget_only_after_attempt_ends(self):
        for status,reason in (('failed','audio_preparation_busy'),('failed','audio_preparation_timeout'),
                              ('expired','event_deadline_expired')):
            with self.subTest(reason=reason):
                self.fixture('tc')
                if status=='expired':
                    self.advance(28)
                self.live.radio_delivery(self.event['id'],status,reason=reason,playback={'started':False})
                self.assertFalse(self.advance(11 if status=='expired' else 9))
                next_one,=self.advance(5)
                self.assertNotEqual(self.event['id'],next_one['id'])
                self.assertEqual(next_one['control_attempt'],2)

    def test_retry_and_partial_completion_are_not_two_opportunities(self):
        self.fixture('tc')
        self.expire()
        other, = self.advance(4)
        self.live.radio_delivery(other['id'], 'started')
        self.live.radio_delivery(other['id'], 'completed', dropped_parts=1)
        self.live.radio_delivery(other['id'], 'completed', dropped_parts=1)
        summary = self.live.radio.control_trials.pending()[0][-1]
        totals = summary['levels']['tc']['B']
        self.assertEqual([totals[k] for k in ('audio_ready','queued','expired','retry','started','partial')],
                         [1, 2, 1, 1, 1, 1])
        self.assertNotIn('completed',totals)
        steps = [r for r in summary['trial_steps'] if r.get('attempt')]
        self.assertEqual({r['attempt'] for r in steps}, {1,2})
        self.assertEqual(len({r['opportunity'] for r in steps}), 1)
        self.assertEqual(steps[-1]['stage'], 'partial')
        self.assertNotIn('applied',totals)
        self.assertIsNone(self.live.corner_controls.followup.current)

    def test_completed_wheelspin_trial_requires_a_stable_manual_change(self):
        self.fixture('tc')
        ident = self.event['id']
        trial = self.live.corner_controls.followup
        self.live.radio_delivery(ident, 'started')
        self.assertIsNone(trial.current)
        self.live.radio_delivery(ident, 'completed')
        self.assertEqual((trial.current['initial'], trial.current['target']), (2, 3))
        self.assertFalse(trial.current['applied'])
        self.advance(1)
        card = self.live.corner_controls.view()
        self.assertEqual((card['return_if_worse'],card['target']), (2, 3))
        self.advance(1,tc_setting=3)
        self.assertFalse(trial.current['applied'])
        self.assertIsNone(self.live.corner_controls.view())
        self.advance(1)
        self.assertTrue(trial.current['applied'])
        self.advance(1,abs_setting=4)
        self.assertIsNone(trial.current)
        self.live.radio_delivery(ident,'completed')
        self.assertIsNone(trial.current)
        counts=self.live.radio.control_trials.pending()[0][-1]['levels']['tc']['B']
        self.assertEqual((counts['applied'],counts['inconclusive']),(1,1))

    def test_late_complete_after_a_setting_change_cannot_start_a_trial(self):
        self.fixture('tc')
        self.live.radio_delivery(self.event['id'],'started')
        self.advance(1,abs_setting=4)
        self.live.radio_delivery(self.event['id'],'completed')
        self.assertIsNone(self.live.corner_controls.followup.current)

    def test_unheard_wheelspin_trial_never_starts_application_tracking(self):
        self.fixture('tc')
        self.live.radio_delivery(self.event['id'],'muted')
        self.advance(2,tc_setting=3)
        self.assertIsNone(self.live.corner_controls.followup.current)

    def test_disabled_reenabled_preference_invalidates_an_expired_opportunity(self):
        self.fixture('tc')
        self.expire()
        self.live.radio.configure_alerts(pitwall={'tc': False})
        self.live.radio.configure_alerts(pitwall={'tc': True})
        self.assertFalse(self.advance(36))

    def test_other_setting_change_invalidates_retry_even_if_restored(self):
        self.fixture('tc')
        self.expire()
        self.advance(1, abs_setting=4)
        self.assertFalse(self.advance(36, abs_setting=3))

    def test_delayed_start_consumes_only_that_opportunity_once(self):
        self.fixture('tc')
        self.expire()
        other, = self.advance(4)
        self.live.radio_delivery(self.event['id'], 'started')
        charged = self.live.control_recommendations.sent['tc']
        self.assertIsNone(self.live.radio.get(other['id'], self.driver.t))
        self.advance(2)
        self.live.radio_delivery(other['id'], 'started')
        self.live.radio_delivery(self.event['id'], 'completed')
        self.assertEqual(len(self.live.wheelspin.sent_laps), 1)
        self.assertEqual(self.live.control_recommendations.sent['tc'], charged)

    def test_started_partial_and_interruption_cannot_be_retried(self):
        self.fixture('tc')
        self.live.radio_delivery(self.event['id'], 'failed', reason='control_start_failed',
                                 playback={'started': True}, dropped_parts=1)
        self.assertFalse(self.advance(44))
        self.assertIn('tc', self.live.control_recommendations.sent)

    def test_preplay_interruption_is_terminal_but_never_charged_as_started(self):
        self.fixture('tc')
        self.live.radio_delivery(self.event['id'], 'interrupted', playback={'started': False})
        self.assertFalse(self.advance(44))
        self.assertNotIn('tc', self.live.control_recommendations.sent)
        self.assertFalse(self.live.wheelspin.sent_laps)

    def test_no_retry_if_the_next_lap_is_no_longer_available(self):
        self.fixture('tc')
        self.expire()
        self.assertFalse(self.advance(4, session_laps_remaining=1))
        self.assertFalse(self.advance(8, session_laps_remaining=3))

    def test_reconnect_or_session_change_cannot_reopen_the_old_trial(self):
        for boundary in ('reconnect','session'):
            with self.subTest(boundary=boundary):
                self.fixture('tc')
                original = self.event['id']
                self.expire()
                if boundary == 'reconnect':
                    self.live._reset_live('DISCONNECTED')
                else:
                    self.sample['session_num'] += 1
                self.assertFalse(self.advance(5))
                self.live.radio_delivery(original, 'completed')
                self.assertIsNone(self.live.corner_controls.followup.current)
                self.assertFalse(self.advance(20))
                self.assertFalse(self.live.wheelspin.offers)
                self.assertIsNone(self.live.radio.get(original,self.driver.t))

    def test_part_two_is_never_a_preplay_failure_even_if_start_receipt_was_lost(self):
        self.fixture('tc')
        self.advance(31)
        self.live.radio_delivery(self.event['id'],'expired',reason='no_playback_window',
                                 playback={'started':False,'part_index':1})
        self.assertFalse(self.advance(35))

    def test_selection_change_and_gap_retract_before_start(self):
        for method in ('selection', 'gap'):
            with self.subTest(method=method):
                self.fixture('tc')
                if method=='selection':
                    self.live.radio.brief_audio_generation=lambda _:'another pack'
                else:
                    self.driver.t+=.75
                self.assertFalse(self.advance(2))
