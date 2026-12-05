"""Actual synthetic producer -> worker -> bounded current-question context."""
from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import patch

from slip_live_passes import analyze_live_pass
from slip_shadow import SlipShadow
from test_slip_live_passes import producer, sample, CORNERS, SETUP, IDENTITY


class QuestionContextTests(unittest.TestCase):
    def setUp(self):
        self.producer = producer()
        self.shadow = SlipShadow()

    def feed(self, first, last, *, process=True):
        queued = []
        for i in range(first, last+1):
            frame = sample(i, lap=1+i//400, pct=(i%400)/400)
            batch = self.producer.ingest(frame, now=frame['session_time']+1000,
                occurred_at=1700000000+frame['session_time'])
            job = self.shadow.job('run-live', batch, {}, self.producer.status())
            if job:
                queued.append(job)
                if process: self.shadow.process(job)
        return queued

    def test_complete_current_corner_has_measured_phases_and_no_comparison_approval(self):
        self.feed(0, 370)
        value = self.shadow.question_context()
        packet, scope = value['slip_question'], value['slip_question_scope']
        self.assertEqual(packet['source'], 'IRACING_LIVE')
        self.assertEqual(packet['corner_id'], 'T1')
        self.assertEqual(packet['validity'], 'PROVISIONAL')
        self.assertEqual(packet['expires_at']-packet['completed_at'], 30)
        self.assertEqual(len(packet['observations']), 3)
        self.assertFalse(packet['checks']['origin_verified'])
        self.assertFalse(packet['checks']['geometry_verified'])
        self.assertFalse(scope['corner_in_progress'])
        self.assertGreater(scope['observed_at'], packet['completed_at'])
        self.assertFalse(self.shadow.view()['live_enabled'])
        packet['observations'][0]['peak_deg'] = 99
        self.assertNotEqual(self.shadow.question_context()['slip_question']['observations'][0]['peak_deg'], 99)

    def test_exit_only_does_not_create_completed_answer(self):
        self.feed(0, 270)
        context = self.shadow.question_context()
        self.assertIsNone(context['slip_question'])
        self.assertTrue(context['slip_question_scope']['corner_in_progress'])

    def test_next_lap_or_next_corner_blocks_previous_answer_before_worker_runs(self):
        corners = [dict(id='T1',entry_pct=.1,apex_pct=.2,exit_pct=.3),
                   dict(id='T2',entry_pct=.7,apex_pct=.75,exit_pct=.8)]
        self.producer.configure(IDENTITY,'run-live',corners,1000.,setup=SETUP,boundaries_verified=True)
        self.feed(0, 250)
        self.assertFalse(self.shadow.question_context()['slip_question_scope']['corner_in_progress'])
        self.feed(251, 285, process=False)
        context=self.shadow.question_context()
        self.assertEqual(context['slip_question_scope']['corner_id'], 'T2')
        self.assertTrue(context['slip_question_scope']['corner_in_progress'])
        self.feed(286, 405, process=False)
        self.assertTrue(self.shadow.question_context()['slip_question_scope']['corner_in_progress'])

    def test_pause_invalidation_and_late_result_cannot_restore_answer(self):
        self.feed(0, 350)
        pending = self.feed(351, 370, process=False)
        batch = self.producer.pause('REPLAY')
        self.shadow.job('run-live',batch,{},self.producer.status())
        for job in pending:self.shadow.process(job)
        self.assertIsNone(self.shadow.question_context()['slip_question'])
        self.assertTrue(self.shadow.question_context()['slip_question_scope']['corner_in_progress'])

    def test_reset_and_malformed_outcome_never_keep_old_packet(self):
        jobs=self.feed(0, 370)
        self.shadow.reset()
        self.shadow.process(jobs[-1])
        self.assertIsNone(self.shadow.question_context()['slip_question'])
        self.setUp()
        jobs=self.feed(0, 370,process=False)
        for job in jobs:
            if not job.windows:continue
            windows=tuple(replace(window,finished_at=None) for window in job.windows)
            self.shadow.process(replace(job,windows=windows))
        self.assertIsNone(self.shadow.question_context()['slip_question'])


if __name__=='__main__':unittest.main()
