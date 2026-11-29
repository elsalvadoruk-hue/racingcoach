"""Synthetic regressions for external log022. No SDK, services or personal files."""
from collections import deque
from copy import deepcopy
import unittest

from race_engineer import RaceEngineer
from race_radio import RaceRadio
from local_question_dialogue import Dialogue
from local_question_intents import classify
from pit_voice_commands import parse


def race_fixture():
    own = dict(idx=19, name='Player', class_id=2, position=16, class_position=10,
               lap_completed=59, distance_pct=.71, on_pit_road=False, track_surface=3)
    leader = dict(idx=0, name='Leader', class_id=1, position=1, class_position=1,
                  lap_completed=75, distance_pct=.72, on_pit_road=False, track_surface=3)
    race = dict(game='iracing', session_type='Race', state=4, flags=2, time_remaining_s=0,
                session_duration_s=7200, player_idx=19, tank_capacity_l=60, cars=[own, leader])
    snapshot = dict(run_id='run', session_time=7462., session_state=5, session_flags=2,
                    session_time_remaining_s=145., lap_completed=59, lap_number=60,
                    distance_pct=.71, fuel_l=1.666, on_track=True, is_replay=False,
                    on_pit_road=False, speed_mps=44., brake=0., steering_rad=0.)
    engine = RaceEngineer()
    engine.ingest(race, 'run', 7461.8)
    engine.paces = {19:deque([106.68]*3), 0:deque([95.]*3)}
    return engine, snapshot


class FinishAndPitTests(unittest.TestCase):
    def test_new_finish_state_cannot_reopen_positive_race_clock(self):
        engine, sample = race_fixture()
        view = engine.view(sample, 2., 5)
        self.assertEqual(view['state'], 5)
        self.assertEqual(view['finish_method'], 'PLAYER_FINAL_LAP')
        self.assertAlmostEqual(view['remaining_laps'], .29)
        self.assertEqual(view['fuel_to_add_l'], 0)
        self.assertNotIn('fuel_critical', [c['key'] for c in engine.candidates(view,sample,{})])

    def test_cached_mixed_state_view_cannot_send_old_fuel_plan(self):
        engine, sample = race_fixture()
        old = {**sample, 'session_state':4}
        view = engine.view(old, 2., 5)
        self.assertIn('fuel_critical', [c['key'] for c in engine.candidates(view,old,{})])
        self.assertNotIn('fuel_critical', [c['key'] for c in engine.candidates(view,sample,{})])

    def test_final_crossing_survives_next_metadata_and_real_shortage_still_warns(self):
        engine, sample = race_fixture()
        engine.view(sample, 2., 5)
        next_race=deepcopy(engine.race);next_race['state']=5
        next_race['cars'][0].update(lap_completed=60,distance_pct=.01)
        engine.ingest(next_race,'run',7463.)
        view=engine.view({**sample,'session_time':7463.,'lap_completed':60,'distance_pct':.01},2.,5)
        self.assertEqual(view['remaining_laps'],0)
        engine,sample=race_fixture();sample['fuel_l']=.1
        view=engine.view(sample,2.,5)
        self.assertGreater(view['fuel_finish_shortfall_l'],0)
        self.assertIn('fuel_critical',[c['key'] for c in engine.candidates(view,sample,{})])

    def test_unknown_stale_or_other_run_finish_sample_is_not_guessed(self):
        for changes in ({'lap_completed':None},{'distance_pct':None},
                        {'session_time':7500.},{'run_id':'other'}):
            with self.subTest(changes=changes):
                engine,sample=race_fixture();sample.update(changes)
                view=engine.view(sample,2.,5)
                self.assertIsNone(view['remaining_laps'])
                self.assertNotIn('fuel_critical',[c['key'] for c in engine.candidates(view,sample,{})])

    def test_new_run_and_time_reversal_do_not_reuse_finish_crossing(self):
        for run_id in ('run','next'):
            engine,sample=race_fixture();engine.view(sample,2.,5)
            new=deepcopy(engine.race);new.update(state=4,time_remaining_s=500.)
            engine.ingest(new,run_id,100.)
            self.assertIsNone(engine.final_progress)

    def test_pit_traffic_is_suppressed_in_view_and_cached_candidate(self):
        engine,sample=race_fixture();sample.update(session_state=4,session_time_remaining_s=100.)
        on_track=engine.view(sample,2.,5)
        self.assertTrue(on_track['other_class_traffic'])
        for pit in (True,None):
            sample['on_pit_road']=pit
            self.assertFalse(engine.view(sample,2.,5)['other_class_traffic'])
            self.assertNotIn('class_traffic',[c['key'] for c in engine.candidates(on_track,sample,{})])
        sample['on_pit_road']=False
        self.assertIn('class_traffic',[c['key'] for c in engine.candidates(on_track,sample,{})])


class WhiteFlagTests(unittest.TestCase):
    def ingest(self, radio, t, flags=2, run='run', session_time=None):
        radio.ingest(dict(session_time=t if session_time is None else session_time,on_track=True,
                         is_replay=False,on_pit_road=False,session_state=4,session_flags=flags,
                         speed_mps=40.,brake=0.,throttle=1.,steering_rad=0.),run,t,
                     dict(game='iracing',session_type='Race'))

    def test_pending_and_completed_white_survive_short_gaps(self):
        radio=RaceRadio()
        for t in (100.,100.6,101.2):self.ingest(radio,t)
        self.assertEqual(radio.variant_counts.get('white'),1)
        event=next(e for e in radio.pending if e['key']=='white')
        radio.delivery(event['id'],'completed')
        self.ingest(radio,130.,0);self.ingest(radio,131.)
        self.assertEqual(radio.variant_counts.get('white'),1)
        self.ingest(radio,132.,2|8)
        self.assertIn('yellow',[e['key'] for e in radio.pending])

    def test_failed_white_can_retry_but_other_run_and_rewind_reset_it(self):
        radio=RaceRadio();self.ingest(radio,100.)
        event=next(e for e in radio.pending if e['key']=='white')
        radio.delivery(event['id'],'failed');self.ingest(radio,120.)
        self.assertEqual(radio.variant_counts.get('white'),2)
        event=next(e for e in radio.pending if e['key']=='white')
        radio.delivery(event['id'],'completed')
        self.ingest(radio,121.,run='next')
        self.assertEqual(radio.variant_counts.get('white'),3)
        event=next(e for e in radio.pending if e['key']=='white')
        radio.delivery(event['id'],'completed')
        self.ingest(radio,122.,run='next',session_time=1.)
        self.assertEqual(radio.variant_counts.get('white'),4)

    def test_late_completion_cancels_retry_but_partial_and_old_run_do_not(self):
        radio=RaceRadio();self.ingest(radio,100.)
        first=next(e for e in radio.pending if e['key']=='white')
        self.ingest(radio,119.)
        retry=next(e for e in radio.pending if e['key']=='white')
        self.assertNotEqual(first['id'],retry['id'])
        radio.delivery(first['id'],'completed',dropped_parts=1)
        self.assertTrue(radio.valid(retry,119.))
        radio.delivery(first['id'],'completed')
        self.assertFalse(radio.valid(retry,119.))
        self.ingest(radio,140.)
        self.assertEqual(radio.variant_counts.get('white'),2)
        self.ingest(radio,141.,run='next')
        radio.delivery(first['id'],'completed')
        current=next(e for e in radio.pending if e['key']=='white')
        self.assertTrue(radio.valid(current,141.))


class MissingTargetTests(unittest.TestCase):
    def interpret(self,text):
        return Dialogue(lambda:0).interpret(text,classify(text),('owner','iracing','run',6))[0]

    def test_targetless_car_gap_asks_existing_confirmation(self):
        for text in ('차 간격 알려 줘.','차와 간격 알려 줘.','차와의 간격 알려주세요','차 간격 몇 초야'):
            with self.subTest(text=text):
                result=self.interpret(text)
                self.assertEqual(result['reason'],'clarification_needed')
                self.assertEqual(result['choices'],['ahead','behind'])
                self.assertIsNone(result['topic'])
                self.assertIsNone(parse(text))

    def test_no_guessing_negation_numbers_types_commands_or_mixed_subjects(self):
        for text in ('주차의 간격','2차 와의 간격 알려줘','차 간격 말하지 마',
                     '앞차 간격이랑 뒤차 간격','피트 차 간격 알려줘',
                     '피트 급유 시보리터','키트 슬리 타이어 교체'):
            self.assertNotEqual(self.interpret(text)['reason'],'clarification_needed',text)


if __name__=='__main__':unittest.main()
