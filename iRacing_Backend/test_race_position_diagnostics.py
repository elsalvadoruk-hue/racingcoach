"""Scoring delay diagnosis without guessing a new rank or neighboring car."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import race_engineer as race
from instant_answers import instant_answer
from test_endurance_accuracy import race as race_fixture,sample


class RacePositionDiagnosticsTests(unittest.TestCase):
    def status(self,data=None,**changes):
        return race.position_status(data or race_fixture(),sample(**changes),100.)

    def test_scoring_progress_disagreement_is_explained_without_promotion(self):
        data=race_fixture();data['cars'][2]['distance_pct']=.6
        state=self.status(data)
        self.assertEqual(state['reason_code'],'SCORING_PROGRESS_DISAGREEMENT')
        self.assertEqual(state['observed_class_position'],2.)
        self.assertEqual((state['progress_rank_min'],state['progress_rank_max']),(3,3))
        self.assertIsNone(state['class_position']);self.assertIsNone(race.confirmed_position(data,sample(),100.))
        wall=race.RaceEngineer();wall.ingest(data,'run',100.)
        view=wall.view(sample());self.assertEqual(view['position_status'],state)
        self.assertIsNone(view['ahead']);self.assertIsNone(view['behind'])
        context={'snapshot':dict(sample(),position_confirmed=None),'pit_wall':view}
        for text in ('현재 순위','앞차 간격','뒤차 간격'):
            self.assertIsNone(instant_answer(text,context))

    def test_stale_scalar_and_unknown_progress_are_separate(self):
        for changes,reason in (({'session_time':103.},'SCORING_STALE'),
                               ({'session_time':99.},'SCORING_CLOCK_ORDER'),
                               ({'class_position':1},'SCALAR_DISAGREEMENT')):
            state=self.status(**changes)
            self.assertIsNone(state['class_position']);self.assertEqual(state['reason_code'],reason)
        data=race_fixture();data['cars'][2].update(distance_pct=-1,track_surface=-1)
        state=self.status(data)
        self.assertEqual(state['reason_code'],'PROGRESS_UNCERTAIN')
        self.assertEqual((state['progress_rank_min'],state['progress_rank_max']),(2,3))
        self.assertEqual(state['unknown_cars'],1)

    def test_confirmed_recovers_only_after_scoring_and_progress_agree(self):
        data=race_fixture();data['cars'][2]['distance_pct']=.6
        self.assertIsNone(self.status(data)['class_position'])
        data['cars'][1]['class_position']=3
        data['cars'][2]['class_position']=2
        state=self.status(data,class_position=3)
        self.assertEqual(state['reason_code'],'SCORING_PROGRESS_CHECKED')
        self.assertEqual(state['class_position'],3.)
        self.assertEqual(state['unknown_cars'],0)

    def test_class_zero_and_ai_flags_survive_actual_frozen_sdk_reader(self):
        sdk={'DriverInfo':{'DriverCarIdx':0,'Drivers':[
            {'CarIdx':0,'CarClassID':0,'CarIsAI':False},
            {'CarIdx':1,'CarClassID':0,'CarIsAI':True},
            {'CarIdx':2,'CarClassID':0,'CarIsPaceCar':True}]},
            'SessionInfo':{'Sessions':[{'SessionNum':0,'SessionType':'Race'}]},'WeekendInfo':{},
            'SessionTime':100.,'SessionState':4,'PlayerCarClassPosition':2,'PlayerCarPosition':2,
            'CarIdxClassPosition':[2,1,0],'CarIdxPosition':[2,1,0],
            'CarIdxLapCompleted':[3,3,-1],'CarIdxLapDistPct':[.5,.7,-1],
            'CarIdxTrackSurface':[3,3,-1],'CarIdxOnPitRoad':[False,False,False]}
        data=race.read_race(sdk,set(sdk),0)
        self.assertEqual(data['cars'][0]['class_id'],0)
        self.assertTrue(data['cars'][1]['is_ai']);self.assertTrue(data['cars'][2]['is_pace_car'])
        self.assertEqual(self.status(data)['class_position'],2.)
        changed=deepcopy(data);changed['cars'][1]['distance_pct']=.4
        self.assertIsNone(self.status(changed)['class_position'])

    def test_lmu_and_missing_data_do_not_acquire_progress_rank(self):
        state=self.status(race_fixture(game='lmu'))
        self.assertEqual(state['class_position'],2.)
        self.assertEqual(state['reason_code'],'NATIVE_SCORING')
        self.assertIsNone(state['progress_rank_min']);self.assertIsNone(state['progress_rank_max'])
        data=race_fixture();data['cars']=[]
        self.assertEqual(self.status(data)['reason_code'],'PLAYER_SCORING_MISSING')
        data=race_fixture();data['cars'][1]['class_position']=None
        self.assertEqual(self.status(data)['reason_code'],'SCORING_POSITION_MISSING')

    def test_question_reasons_describe_verified_missing_condition_not_recognition(self):
        from local_question_answers import missing_reason
        for reason,code in (('SCORING_PROGRESS_DISAGREEMENT','position_reconciling'),
                ('SCALAR_DISAGREEMENT','position_reconciling'),('SCORING_STALE','position_stale'),
                ('PROGRESS_UNCERTAIN','position_unconfirmed')):
            for topic in ('position','ahead','behind'):
                with self.subTest(reason=reason,topic=topic):
                    context={'pit_wall':{'position_status':{'class_position':None,'reason_code':reason}}}
                    result=missing_reason(topic,context)
                    self.assertEqual(result['code'],code)
                    self.assertNotIn('다시 말',result['message'])
                    if topic!='position':self.assertIn('확정되면 간격',result['message'])
        for value in (None,{}, {'class_position':2,'reason_code':'SCORING_PROGRESS_CHECKED'},'malformed'):
            context={'pit_wall':{'position_status':value}}
            self.assertEqual(missing_reason('position',context)['code'],'measurement_missing')
        self.assertEqual(missing_reason('fuel_range',{'pit_wall':{}})['code'],'fuel_level_missing')


class PositionQuestionServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from test_local_speech import QuestionTests
        QuestionTests.setUp(self)
        self.context['snapshot']['position_confirmed']=None
        self.context['pit_wall'].update(class_position=None,ahead=None,behind=None,
            position_status=dict(class_position=None,reason_code='SCORING_PROGRESS_DISAGREEMENT'))

    async def test_understood_question_saves_precise_reason_without_numeric_or_sdk_fallback(self):
        from local_speech import LocalQuestion
        for index,text in enumerate(('현재 순위','앞차 간격','뒤차 간격')):
            with self.subTest(text=text),patch('pit_voice_commands.execute')as execute,patch('pit_voice_commands.send_sdk')as sdk:
                result=await self.service.ask(LocalQuestion(owner='test-owner',capture_id='position-reason-'+str(index),
                                                           text=text,speak=False))
                detail=result['note']['context']['local_question']
                self.assertEqual(detail['result'],'data_unavailable')
                self.assertEqual(detail['missing_reasons'][0]['code'],'position_reconciling')
                self.assertIn('집계와 주행 위치',result['warning'])
                self.assertEqual(result['note']['original_text'],text)
                self.assertFalse(result['audio_parts']);self.assertFalse(result['spoken_text'])
                execute.assert_not_called();sdk.assert_not_called()


if __name__=='__main__':unittest.main()
