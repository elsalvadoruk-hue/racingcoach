"""Saved-language and controlled telemetry regressions; no game or paid calls."""
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from instant_answers import instant_answer
from live_damage import PitStopWatch, repair_verdict
from race_engineer import choose_role
from race_radio import RaceRadio
from voice_coach import VoiceCoach, FEELING_SAVED


class LanguageRoutingTests(unittest.TestCase):
    def test_handling_statements_do_not_answer_unasked_fuel_questions(self):
        coach = VoiceCoach.__new__(VoiceCoach)
        coach.ai_client = None
        for text in ('선방은 회전이랑 끝까지 다 오, 언더나', '코너 끝까지 언더가 나',
                     '코너 끝까지 오버가 나', '앞차 따라가다 코너 끝까지 밀려',
                     '연료가 무거워서 언더가 나', '언더가 나는데 얼마나 밀린 거야'):
            with self.subTest(text=text):
                self.assertEqual(choose_role(text, [{'engineer': 'strategy'}]), 'coach')
                context = {'connected': True, 'engineer': 'strategy', 'snapshot': {},
                           'pit_wall': {'active': True, 'finish_laps_to_go': 12}}
                self.assertIsNone(instant_answer(text, context))
                self.assertEqual(coach.answer(text, context), (FEELING_SAVED, 'LOCAL'))

    def test_finish_and_strategy_questions_still_route(self):
        for text in ('끝까지 갈 수 있어?', '연료가 끝까지 버텨?', '완주 가능해?',
                     '언더컷 가능해?', '오버컷 할까?', '피트 급유 15리터'):
            with self.subTest(text=text):
                self.assertEqual(choose_role(text), 'strategy')
        self.assertEqual(choose_role('뒤차가 얼마나 밀린 거야'), 'race')
        self.assertEqual(choose_role('오버레이 연료 알려줘'), 'strategy')


class RepairEvidenceTests(unittest.TestCase):
    def test_unknown_fuel_is_not_zero_or_known_overlap(self):
        damage = {'loss_per_lap_s': 1.}
        for stop in ({'fuel_s': None}, {'fuel_s': 25.}, {'fuel_s': float('nan')},
                     {'fuel_s': -1., 'repair_rule': 'CONCURRENT'}):
            with self.subTest(stop=stop):
                self.assertIsNone(repair_verdict(dict(kind='optional', repair_s=30., **stop), damage, 10))
        for fuel, rule, expected in ((0., 'UNKNOWN', -20.), (25., 'CONCURRENT', 5.), (25., 'SEQUENTIAL', -20.)):
            self.assertEqual(repair_verdict(dict(kind='optional', repair_s=30., fuel_s=fuel,
                                                repair_rule=rule), damage, 10), expected)

    def test_no_fuel_service_is_zero_but_missing_flags_are_unknown(self):
        for flags, expected in ((0, 0.), (None, None), (0x10, None)):
            watch = PitStopWatch()
            result = watch.ingest(dict(session_time=100., on_pit_road=True, fuel_l=10.,
                                      pit_sv_flags=flags, pit_sv_fuel=20., pit_optional_repair_left_s=30.))
            self.assertEqual(result['fuel_s'], expected)

    def test_remaining_fuel_excludes_already_added_amount(self):
        watch = PitStopWatch(); watch.rates.append(1.)
        sample = dict(session_time=100., on_pit_road=True, fuel_l=10., pit_sv_flags=0x10,
                      pit_sv_fuel=20., pit_optional_repair_left_s=0.)
        watch.ingest(sample)
        result = watch.ingest(dict(sample, session_time=110., fuel_l=20., pit_optional_repair_left_s=30.))
        self.assertEqual(result['fuel_s'], 10.)
        self.assertIsNone(repair_verdict(dict(result,repair_rule='CONCURRENT'),
                                       dict(loss_per_lap_s=2.,loss_estimated_from_speed=True),10))


class FlagContinuityTests(unittest.TestCase):
    def feed(self, radio, at, flags, run='r', **extra):
        radio.ingest(dict(session_time=at, on_track=True, is_replay=False, on_pit_road=False,
                          session_state=4, session_flags=flags, lap_completed=2, speed_mps=40.,
                          brake=0., steering_rad=0., **extra), run, at,
                     {'game': 'iracing', 'session_type': 'Race'})

    def test_same_episode_survives_brief_gap_and_unknown_flag(self):
        for flag, key in ((0x20, 'blue'), (0x100000, 'repair'), (0x40, 'debris'), (0x10, 'red')):
            for missing in (False, True):
                with self.subTest(key=key, missing=missing):
                    radio = RaceRadio()
                    for i in range(21): self.feed(radio, 100.+i*.1, flag)
                    if missing: self.feed(radio, 102.2, None)
                    for i in range(21): self.feed(radio, 102.6+i*.1, flag)
                    self.assertEqual(radio.variant_counts.get(key), 1)
                    self.feed(radio, 120., 0)
                    for i in range(21): self.feed(radio, 120.1+i*.1, flag)
                    self.assertEqual(radio.variant_counts.get(key), 2)

    def test_new_run_or_clock_reversal_starts_new_episode(self):
        radio = RaceRadio()
        self.feed(radio, 100., 0x40)
        self.feed(radio, 100.6, 0x40, run='other')
        self.feed(radio, 1., 0x40, run='other')
        self.assertEqual(radio.variant_counts.get('debris'), 3)

    def test_blue_completion_coordinates_only_the_same_contact(self):
        radio = RaceRadio()
        self.feed(radio,100.,0x20)
        car = dict(idx=7,side='behind',kind='faster_class',gap_estimate_s=1.5)
        with patch.object(radio.traffic,'view',return_value={'nearby':[car]}):
            radio._blue_flag(dict(radio.latest,session_flags=0x20),101.6)
            event = next(e for e in radio.pending if e['key']=='blue')
            radio.delivery(event['id'],'interrupted',session_time=101.8)
            self.assertFalse(radio.class_notice_recent(7,'behind',101.8))
            radio.delivery(event['id'],'completed',dropped_parts=1,session_time=101.9)
            self.assertFalse(radio.class_notice_recent(7,'behind',101.9))
            radio.delivery(event['id'],'completed',session_time=102.)
            self.assertTrue(radio.class_notice_recent(7,'behind',102.))
            self.assertFalse(radio.class_notice_recent(8,'behind',102.))
            self.assertFalse(radio.class_notice_recent(7,'ahead',102.))

    def test_failed_flag_can_retry_and_late_completion_cancels_same_episode_retry(self):
        for flag,key in ((0x40,'debris'),(0x100000,'repair'),(0x10,'red'),(0x20,'blue')):
            with self.subTest(key=key):
                radio=RaceRadio()
                for i in range(21):self.feed(radio,100.+i*.1,flag)
                first=next(e for e in radio.pending if e['key']==key)
                radio.delivery(first['id'],'failed');radio.ack(first['id'],102.)
                for i in range(21):self.feed(radio,102.1+i*.1,flag)
                retry=next(e for e in radio.pending if e['key']==key)
                self.assertNotEqual(first['id'],retry['id'])
                radio.delivery(first['id'],'completed')
                self.assertFalse(radio.valid(retry,104.1))
                self.feed(radio,104.2,0)
                for i in range(21):self.feed(radio,120.+i*.1,flag)
                new=next(e for e in radio.pending if e['key']==key)
                radio.delivery(first['id'],'completed')
                self.assertTrue(radio.valid(new,122.))


class LapAndWordingTests(unittest.TestCase):
    def test_braking_lap_keeps_immediate_numeric_time_without_optional_pace(self):
        from test_race_radio import RaceRadioTests
        for changes, expected_parts in (({'brake':.5},1), ({'speech_window_s':1.},1), ({},2)):
            fixture=RaceRadioTests(); fixture.setUp()
            for lap,last in zip(range(3,6),(100.9,101.,101.1)):
                fixture.tick(lap_completed=lap,lap_last_s=last); fixture.wait(.3)
            fixture.tick(lap_completed=6,lap_last_s=103.,**changes)
            event=next(e for e in fixture.events() if e['key']=='lap_time')
            self.assertTrue(event['immediate'])
            self.assertLessEqual(event['expires_at']-event['at'],2.)
            self.assertEqual(len(event.get('speech_parts') or [event['speech_text']]),expected_parts)
            self.assertIn('43',event['speech_text'])

    def test_blue_uses_preexisting_neutral_recordings(self):
        from race_radio import STATIC_CALLS
        self.assertTrue(STATIC_CALLS['blue'])
        self.assertFalse(any('길 내' in text for text in STATIC_CALLS['blue']))


class ResourceEvidenceTests(unittest.TestCase):
    def test_range_reserve_and_extra_lap_are_separate(self):
        from resource_evidence import consumption_evidence
        result=consumption_evidence([2.,2.1,2.2],21.,10.,.5,True)
        self.assertEqual(result['verdict'],'BORDERLINE')
        self.assertEqual(result['finish_margin_range'],[-1.,1.])
        self.assertEqual(result['additional_range'],[0.,2.1])
        self.assertEqual(result['extra_lap_additional_range'],[2.,4.3])
        self.assertEqual(result['observed_laps'],3)
        for values in ([],[2.],[2.,float('nan'),-1.,True]):
            self.assertEqual(consumption_evidence(values,21.,10.)['verdict'],'UNKNOWN')
        self.assertIsNone(consumption_evidence([2.]*3,21.,None)['additional_range'])
        self.assertIsNone(consumption_evidence([2.]*3,21.,0.,.5,True)['extra_lap_additional_range'])

    def test_fuel_view_and_lmu_energy_keep_own_units(self):
        from test_exlog022_regressions import race_fixture
        from live_energy import EnergyWatch
        engine,sample=race_fixture()
        sample['fuel_consumption_samples']=[2.,2.1,2.2]
        fuel=engine.view(sample,2.2,3)['fuel_evidence']
        self.assertEqual(fuel['consumption_range'],[2.,2.2])
        watch=EnergyWatch(); watch.history.extend([5.,6.,7.])
        watch.current=60.; watch.current_at=watch.observed_at=100.
        view=watch.view({'remaining_laps':10.,'finish_may_extend':True},100.)
        self.assertEqual(view['energy_evidence']['consumption_range'],[5.,7.])
        self.assertEqual(view['energy_evidence']['verdict'],'BORDERLINE')
        from test_live_energy import EnergyCallTests
        keys=EnergyCallTests().calls(dict(view,remaining_laps=10.,race_fraction=.55,time_remaining_s=800.))
        self.assertNotIn('ve_finish_ok',keys)
        self.assertNotIn('ve_spare',keys)
        self.assertNotIn('ve_need_stop',keys)
        generous=dict(view,energy_planning_laps=20.,energy_planning_pct_per_lap=3.,
                      energy_planning_shortfall_pct=0.,remaining_laps=10.,race_fraction=.55,
                      time_remaining_s=800.,finish_may_extend=True)
        self.assertNotIn('ve_finish_ok',EnergyCallTests().calls(generous))
        self.assertNotIn('ve_spare',EnergyCallTests().calls(generous))
        self.assertEqual(watch.view({'remaining_laps':10.},103.),{})


class AutomaticCoachingTests(unittest.TestCase):
    def prepared(self):
        from test_driving_service import DrivingServiceTests
        from driving_phrases import VARIANTS
        service,sample=DrivingServiceTests().prepared()
        return service,sample,{k:v[0] for k,v in VARIANTS.items()}

    def test_highest_confirmed_issue_waits_for_its_corner(self):
        service,sample,phrases=self.prepared()
        result=next(iter(service.results.values()))
        first=result['technique'][0]
        later=deepcopy(first)
        definition=next(d for d in service.definitions if d['kind']=='corner' and d['members']==['C2'])
        later.update(window=definition['id'],members=['C2'],entry_pct=.36,gain_s=2.)
        for row in later['support']:row['window']=definition['id']
        result['technique'].append(later)
        self.assertIsNone(service.choose(100.,phrases))
        self.assertEqual(service.focus,(definition['id'],later['action']))
        service.current[1].update(distance_pct=.21)
        self.assertEqual(service.choose(100.,phrases)['window'],definition['id'])

    def test_failed_preparation_does_not_consume_coaching_lap(self):
        service,_,phrases=self.prepared()
        item=service.choose(100.,phrases)
        service.queued({'id':'event','expires_at':103.},item['token'])
        self.assertIsNone(service.choose(100.,phrases))
        service.delivery('event','failed')
        self.assertIsNotNone(service.choose(100.,phrases))
        self.assertIsNone(service.assessment)

    def test_completion_after_start_deadline_still_begins_assessment(self):
        service,_,phrases=self.prepared()
        item=service.choose(100.,phrases)
        service.queued({'id':'event','expires_at':103.},item['token'])
        service.delivery('event','started')
        service.updated_at=104.;service.choose(104.,phrases)
        service.delivery('event','completed')
        self.assertIsNotNone(service.assessment)
        self.assertEqual(service.assessment['state'],'OBSERVING')

    def test_three_independent_comparable_passes_follow_real_delivery(self):
        service,_,phrases=self.prepared()
        item=service.choose(100.,phrases)
        service.queued({'id':'event','expires_at':103.},item['token'])
        service.delivery('event','completed')
        self.assertEqual(service.view()['assessment']['state'],'OBSERVING')
        model=service.assessment['_model']
        for lap in (20,21,22):
            row=deepcopy(model['support'][0]); row.update(id=f'new{lap}',lap=lap,run='run')
            row['metrics'].update(time_s=9.7,release_m=model['observed_range'][0],end_speed=45.)
            service.completed_passes.extend([row,row])
            service._assess_completed()
        view=service.view()['assessment']
        self.assertEqual(view['compared_passes'],3)
        self.assertEqual(view['state'],'IMPROVED')
        self.assertFalse(view['causal'])
        self.assertNotIn('_model',view)
        service.reset();self.assertIsNone(service.assessment)

    def test_unknown_conditions_never_count_as_improvement(self):
        service,_,phrases=self.prepared()
        item=service.choose(100.,phrases)
        service.queued({'id':'event','expires_at':103.},item['token']);service.delivery('event','completed')
        model=service.assessment['_model']
        for lap in (20,21,22):
            row=deepcopy(model['support'][0]);row.update(id=f'bad{lap}',lap=lap)
            row['conditions']['compound']=None
            service.completed_passes.append(row)
        service._assess_completed()
        self.assertEqual(service.view()['assessment']['state'],'CONDITIONS_CHANGED')
        self.assertEqual(service.view()['assessment']['compared_passes'],0)

    def test_recurring_corner_loss_beats_one_outlier(self):
        from live_corners import LiveCornerCoach
        coach=LiveCornerCoach();coach.key=('iracing','car','track','layout')
        scope=dict(comparison_clean=True,comparison_traffic_context='CLEAR',comparison_key=('synthetic',),
                   comparison_generation=0,comparison_conditions=(30.,24.,0,1),entry_speed_mps=40.,run_id='recurring-fixture')
        coach.best[coach.key]={k:dict(id=k,duration_s=10.,brake_pct=.2,lap=1,exit_at=120.+i*20,**scope) for i,k in enumerate(('C1','C2'))}
        for key,reference in coach.best[coach.key].items():coach.references[key].append(reference)
        for lap in (2,3,4):
            coach.lap={k:dict(id=k,duration_s=10.3,entry_pct=.2,clean=True,traffic_context='SOLO',lap=lap,
                              exit_at=lap*100.+20.3+i*20,**scope) for i,k in enumerate(('C1','C2'))}
            def comparison(p,reference,length):
                return dict(id=p['id'],number=int(p['id'][1:]),delta_s=.3 if p['id']=='C1' else 2. if lap==4 else 0.,
                            cause='time',findings=[])
            with patch('live_corners.compare',side_effect=comparison):coach._lap_finished(lap,1000.)
        self.assertEqual(coach.review['losses'][0]['id'],'C2')
        self.assertEqual(coach.focus['id'],'C1')
        self.assertEqual(coach.focus['recurring_laps'],3)

    def test_quicker_time_with_more_corrections_is_not_improved(self):
        service,_,phrases=self.prepared();item=service.choose(100.,phrases)
        service.queued({'id':'event','expires_at':103.},item['token']);service.delivery('event','completed')
        model=service.assessment['_model']
        for lap in (20,21,22):
            row=deepcopy(model['support'][0]);row.update(id=f'bad-stability{lap}',lap=lap)
            row['metrics'].update(time_s=9.,release_m=model['observed_range'][0],corrections=4)
            service.completed_passes.append(row)
        service._assess_completed()
        self.assertEqual(service.view()['assessment']['state'],'NO_CLEAR_CHANGE')


if __name__ == '__main__':
    unittest.main()
