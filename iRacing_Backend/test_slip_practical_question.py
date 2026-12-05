"""Actual producer-owned practical receipts, separate from physical approvals."""
from copy import deepcopy
from unittest.mock import patch
import unittest

from slip_live_passes import SlipLivePassProducer
from slip_shadow import SlipShadow
from slip_question_comparison import SlipQuestionComparison
import slip_question
from test_slip_live_passes import sample, IDENTITY, CORNERS, SETUP


def fixture(lap=5):
    producer = SlipLivePassProducer()
    producer.configure(IDENTITY,'run-live',CORNERS,1000.,setup=SETUP)
    shadow = SlipShadow()
    for i in range((lap-1)*400+371):
        frame = sample(i,lap=1+i//400,pct=(i%400)/400)
        now = frame['session_time']+1700000000
        batch = producer.ingest(frame,now=frame['session_time']+1000,occurred_at=now)
        job = shadow.job('run-live',batch,{},producer.status())
        if job is not None:
            shadow.process(job)
    context = dict(connected=True,game='iracing',identity=producer.identity,captured_at=now,
        snapshot=dict(frame,run_id='run-live'),**shadow.question_context())
    return shadow,producer,context,now


class PracticalQuestionTests(unittest.TestCase):
    def test_observation_provisional_and_range_use_ordinary_source_with_false_physical_flags(self):
        for lap,count,state in ((1,0,'observation'),(3,1,'provisional'),(5,3,'range')):
            with self.subTest(state=state):
                shadow,producer,context,now = fixture(lap)
                result = slip_question.evaluate(context,now=now)
                self.assertTrue(result['available'])
                comparison = result['facts']['comparison']
                self.assertEqual(comparison['capability'],'estimated_observation')
                self.assertTrue(all(row['prior_count']==count for row in comparison['phases']))
                self.assertTrue(all(row['reference_state']==state for row in comparison['phases']))
                self.assertEqual(result['facts']['comparison_eligible'],count>0)
                self.assertFalse(result['facts']['physical_validation'])
                self.assertFalse(result['facts']['learning_eligible'])
                self.assertEqual(comparison['voice_key'],'slip_recent_observation')
                self.assertTrue(all(not context['slip_question']['checks'][key]
                    for key in ('origin_verified','geometry_verified','full_window')))
                if count:
                    self.assertIn('결과 구간:', ' '.join(result['display']))
                    self.assertIn('입력·속도 차이:', ' '.join(result['display']))

    def test_forgery_unknown_owner_and_changed_scope_do_not_create_receipt(self):
        shadow,producer,context,now = fixture()
        for field,value in (('producer_generation',999),('practical_stint_id','0'*64)):
            changed = deepcopy(context);changed['slip_question_scope'][field] = value
            self.assertNotIn('comparison',slip_question.evaluate(changed,now=now)['facts'])
        forged = deepcopy(context);forged['slip_question']['observations'][0]['peak_deg'] += 1
        self.assertNotIn('comparison',slip_question.evaluate(forged,now=now)['facts'])
        forged = deepcopy(context);forged['slip_question']['comparison_token'] = 'a'*48
        self.assertNotIn('comparison',slip_question.evaluate(forged,now=now)['facts'])
        self.assertIsNone(SlipQuestionComparison().receipt)

    def test_actual_settings_incident_and_source_scope_change_revoke_prepared_answer(self):
        shadow,producer,context,now = fixture()
        for field,value in (('setup_fingerprint','b'*24),('tire_compound',1),('brake_bias',51),
                            ('incidents',1),('tc_setting',None),('fuel_l',42),('track_temp_c',29)):
            with self.subTest(field=field):
                changed = deepcopy(context);changed['snapshot'][field] = value
                self.assertNotIn('comparison',slip_question.evaluate(changed,now=now)['facts'])
                with patch('slip_question.time.time',return_value=now):
                    self.assertTrue(slip_question.changed(context,changed))

    def test_support_lap_invalidation_revokes_even_identical_captured_packet(self):
        shadow,producer,context,now = fixture()
        target = slip_question.playback_target(context,available=True)
        self.assertTrue(slip_question.playback_valid(target,context,now=now))
        support = next(pair for pair in shadow.question_comparison.receipt['laps'] if pair[1]<5)
        shadow.question_comparison.invalidate((support,))
        self.assertNotIn('comparison',slip_question.evaluate(context,now=now)['facts'])
        self.assertFalse(slip_question.playback_valid(target,context,now=now))
        with patch('slip_question.time.time',return_value=now):
            self.assertTrue(slip_question.changed(context,deepcopy(context)))

    def test_zero_prior_receipt_is_also_bound_and_revoked_before_playback(self):
        shadow,producer,context,now = fixture(1)
        target = slip_question.playback_target(context,available=True)
        self.assertFalse(slip_question.evaluate(context,now=now)['facts']['comparison_eligible'])
        self.assertTrue(slip_question.playback_valid(target,context,now=now))
        shadow.question_comparison.reset()
        self.assertFalse(slip_question.playback_valid(target,context,now=now))

    def test_old_packet_cannot_survive_next_corner_lap_or_expiry(self):
        shadow,producer,context,now = fixture()
        self.assertFalse(slip_question.evaluate(context,now=now+31)['available'])
        for field,value in (('corner_id','other'),('lap',6),('generation',999)):
            changed=deepcopy(context);changed['slip_question_scope'][field]=value
            self.assertFalse(slip_question.evaluate(changed,now=now)['available'])


if __name__=='__main__':unittest.main()
