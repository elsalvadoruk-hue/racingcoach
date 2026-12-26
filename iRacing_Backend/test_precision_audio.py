from copy import deepcopy
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from precision_audio import LINES, wording


class PrecisionAudioTests(unittest.TestCase):
    def test_a_zero_fill_uses_the_existing_warning_only_if_a_longer_race_can_run_dry(self):
        from test_local_question_details import sample, buttons
        from local_question_answers import render
        context = sample()
        pit = context['pit_wall']
        pit.update(fuel_next_stop_l=0., fuel_recommended_l=0, fuel_finish_shortfall_l=0.,
                   finish_may_extend=True, fuel_extension_risk='SHORT',
                   fuel_evidence={'state':'OBSERVED','verdict':'SUFFICIENT_IN_OBSERVED_RANGE'})
        warning = wording('fuel_borderline')[1]
        for topic in ('fuel_add', 'fuel_finish', 'fuel_save'):
            self.assertEqual(render(topic, context, buttons())['spoken'][0], warning)
        self.assertEqual(render('fuel_add', context, buttons())['spoken'][1].count('0리터'), 1)
        self.assertNotIn(warning, render('fuel', context, buttons())['spoken'])
        incomplete = buttons(Mock(side_effect=[FileNotFoundError(), 'clip']))
        self.assertEqual(render('fuel_add', context, incomplete)['spoken'], [])
        # The standard pack starts at 1 L. A built-in clip says zero instead.
        spare = buttons(Mock(side_effect=['warning', FileNotFoundError(), 'zero']))
        result = render('fuel_add', context, spare)
        self.assertEqual((result['spoken'], result['parts']),
                         ([warning, '추가 급유량은 0리터입니다.'], ['warning', 'zero']))
        # Keep the caution on its own when that is missing too, and keep the exact amount on screen.
        for detail in ('short', 'default'):
            incomplete = buttons(Mock(side_effect=['warning', FileNotFoundError(), FileNotFoundError()]))
            result = render('fuel_add', context, incomplete, detail=detail)
            self.assertEqual(result['spoken'], [warning])
            self.assertEqual(result['parts'], ['warning'])
            self.assertIn('0리터', result['display'][1])
            self.assertTrue(result['missing_audio'])
            self.assertEqual(result['answer_evidence']['fuel_extension_risk'], 'SHORT')
        pit['fuel_extension_risk'] = 'RESERVE'
        self.assertNotIn(warning, render('fuel_add', context, buttons())['spoken'])

    def test_catalog_has_approved_short_words_in_both_styles(self):
        from radio_audio import fixed_catalog
        from race_radio import STATIC_CALLS
        self.assertEqual(STATIC_CALLS['blue'], (wording('blue_line')[1],))
        self.assertEqual(len(LINES),8)
        for role,text in LINES.values():
            if role != 'spotter':self.assertIn((role,text),fixed_catalog())

    def test_question_caveat_is_atomic_and_not_used_for_measured_tank_litres(self):
        from test_local_question_details import sample,buttons
        from local_question_answers import render
        context=sample();context['pit_wall']['fuel_evidence']={'state':'PROVISIONAL'}
        for topic in ('fuel_range','fuel_average','fuel_finish','fuel_add','fuel_save'):
            with self.subTest(topic=topic):
                result=render(topic,context,buttons())
                self.assertEqual(result['spoken'][0],wording('fuel_provisional')[1])
        self.assertNotIn(wording('fuel_provisional')[1],render('fuel',context,buttons())['spoken'])
        result=render('fuel_range',context,buttons(Mock(side_effect=FileNotFoundError())))
        self.assertEqual(result['spoken'],[])
        self.assertIn(wording('fuel_provisional')[1],result['display'])

    def test_borderline_question_qualifies_answer_and_deduplicates_caveat(self):
        from test_local_question_details import sample,buttons
        from local_question_answers import render
        context=sample();context['pit_wall']['fuel_evidence']={'state':'OBSERVED','verdict':'BORDERLINE'}
        for detail in ('default','short','explain','short_explain'):
            result=render('fuel_finish',context,buttons(),detail=detail)
            self.assertEqual(result['spoken'].count(wording('fuel_borderline')[1]),1)
            self.assertFalse(any('리터가 부족' in t for t in result['spoken']))

    def test_borderline_automatic_resource_calls_are_prepared_and_not_pit_orders(self):
        from race_engineer import RaceEngineer
        from radio_policy import report_speech_budget
        engine=RaceEngineer()
        view=dict(active=True,game='iracing',fuel_laps=4.,fuel_to_add_l=5.,fuel_finish_shortfall_l=1.,
                  remaining_laps=5.,fuel_evidence={'verdict':'BORDERLINE'},stops_needed=1)
        reports=engine.candidates(view,dict(session_time=100.,on_pit_road=False,lap_number=5,distance_pct=.1),{})
        report=next(r for r in reports if r['key']=='fuel_short')
        self.assertEqual(report['speech_text'],wording('fuel_borderline')[1]);self.assertTrue(report['prepared_only'])
        self.assertFalse(any(r['key'] in ('pit_soon','pit_two','pit_window') for r in reports))
        # Urgent resource warnings may interrupt; a complete-sentence window
        # must not delay them even when the warning uses a fixed recording.
        self.assertGreaterEqual(report['priority'], 2)
        self.assertIsNone(report_speech_budget(report))
        view.update(game='lmu',energy_pct=35.,energy_laps=5.,energy_pct_per_lap=7.,
                    energy_planning_laps=5.,energy_planning_pct_per_lap=7.,energy_planning_shortfall_pct=7.,
                    energy_evidence={'verdict':'BORDERLINE'},energy_target_pct_per_lap=5.)
        reports=engine.candidates(view,dict(session_time=100.,on_pit_road=False,lap_number=5,distance_pct=.1),{})
        report=next(r for r in reports if r.get('speech_text')==wording('energy_borderline')[1])
        self.assertTrue(report['prepared_only']);self.assertGreaterEqual(report['priority'], 2)
        self.assertIsNone(report_speech_budget(report))
        self.assertFalse(any(r['key']=='ve_need_stop' for r in reports))

    def result(self,state='IMPROVED'):
        from test_voice_precision import AutomaticCoachingTests
        service,sample,phrases=AutomaticCoachingTests().prepared()
        item=service.choose(100.,phrases)
        service.queued({'id':'instruction','expires_at':103.},item['token'])
        service.delivery('instruction','completed')
        service.assessment['state']=state
        service.current[1].update(lap_number=23,workload_in_s=20.,traffic_context='SOLO')
        return service,phrases

    def test_result_requires_complete_delivery_and_quiet_comparable_context(self):
        service,phrases=self.result()
        call=service.result_call(100.);self.assertEqual(call['text'],wording('coach_improved')[1])
        for field,value in [('brake',.8),('traffic_context','BATTLE'),('on_pit_road',True),
                            ('is_replay',True),('workload_in_s',1.),('car_left_right',2)]:
            old=service.current[1].get(field);service.current[1][field]=value
            self.assertFalse(service.valid_result(call['token'],100.),field)
            service.current[1][field]=old
        self.assertIsNone(service.choose(100.,phrases))
        self.assertFalse(service.valid_result(call['token'],103.))

    def test_result_failure_retries_but_completion_and_late_old_receipt_do_not_repeat(self):
        service,_=self.result();call=service.result_call(100.)
        service.result_queued(dict(id='result1',expires_at=112.),call['token'],100.)
        self.assertIsNone(service.result_call(100.))
        service.delivery('result1','completed',1)
        service.updated_at=102.;self.assertIsNotNone(service.result_call(102.))
        service.result_queued(dict(id='result2',expires_at=114.),call['token'],102.)
        service.delivery('result1','completed')
        self.assertFalse(service.valid_result(call['token'],102.));self.assertIsNone(service.result_call(102.))
        service.assessment['_result']['token']='new-result'
        service.assessment['_result']['delivered']=False
        service.delivery('result1','completed');self.assertFalse(service.assessment['_result']['delivered'])

    def test_result_bound_and_reset(self):
        for state,key in [('NO_CLEAR_CHANGE','coach_unclear'),('CONDITIONS_CHANGED','coach_conditions')]:
            service,_=self.result(state);call=service.result_call(100.)
            self.assertEqual(call['text'],wording(key)[1])
            for i in range(3):
                now=100.+i*3;service.updated_at=now
                self.assertIsNotNone(service.result_call(now))
                service.result_queued(dict(id=str(i),expires_at=now+12),call['token'],now)
                service.delivery(str(i),'failed')
            service.updated_at=110.;self.assertIsNone(service.result_call(110.))
            service.reset();self.assertFalse(service.valid_result(call['token'],110.))

    def test_result_expires_without_new_audio_or_telemetry(self):
        service,_=self.result();call=service.result_call(100.)
        service.current[1]['lap_number']=26
        self.assertFalse(service.valid_result(call['token'],100.))
        service,_=self.result('INSUFFICIENT_COMPARISONS')
        self.assertIsNone(service.result_call(100.))

    def test_ingestion_retains_measured_speech_window_for_result_guard(self):
        from test_driving_service import DrivingServiceTests
        from test_driving_observations import IDENTITY,CORNERS
        service,sample=DrivingServiceTests().prepared()
        service.ingest(IDENTITY,dict(sample,workload_in_s=1.,speech_hold_s=2.),'run',CORNERS,1000,100.)
        self.assertEqual(service.current[1]['workload_in_s'],1.)
        self.assertEqual(service.current[1]['speech_hold_s'],2.)

    def test_all_short_spotter_selections_use_the_matching_new_voice(self):
        import base64
        from custom_voice_packs import CustomVoicePacks
        from builtin_radio import PACKS
        from spotter import SpotterAudio
        from test_lap_radio_audio import LapRadioAudioTests
        text=wording('blue_line')[1]
        with tempfile.TemporaryDirectory() as folder,patch.dict('os.environ',IRACING_SPOTTER_AUDIO_DIR=folder):
            packs=CustomVoicePacks(Path(folder)/'packs',Path(folder)/'short_radio')
            fixture=SimpleNamespace(coach=SimpleNamespace(custom_packs=packs))
            speech=Mock()
            default=SpotterAudio(speech,lambda:'ko-KR-Chirp3-HD-Fenrir')
            for key,(role,voice) in PACKS.items():
                if role!='spotter':continue
                expected=b'ID3'+voice.encode()*60
                selected=SpotterAudio(speech,lambda:'ko-KR-Chirp3-HD-'+voice)
                selected.path(text).write_bytes(expected)
                # Bind only neutral repair to synthetic PCM. Blue must use its own prepared file.
                LapRadioAudioTests.pack(fixture,key=key,bindings=[('repair','repair')],voice=voice)
                with patch('spotter.VARIANTS',{'blue':(text,),'repair':('pit','repair')}), \
                     patch('oval_spotter.OPTIONAL_CLIPS',{}):
                    result=packs.spotter(default)
                self.assertEqual(base64.b64decode(result['clips']['blue']['audio_base64']),expected)
                self.assertEqual(result['clips']['blue']['voice'],selected.voice())
                self.assertEqual(result['clips']['repair']['source'],'selected_sentence')
                speech.synthesize.assert_not_called()

    def test_optional_repair_without_loss_evidence_adds_uncertainty_once(self):
        from live_coaching import LiveCoaching
        from live_telemetry import LiveTelemetry
        from test_driving_observations import IDENTITY
        live=LiveTelemetry(clock=lambda:100.)
        sample=dict(on_pit_road=True,session_time=100.,fuel_l=20.,pit_repair_left_s=0.,
                    pit_optional_repair_left_s=10.,pit_sv_flags=0,pit_sv_fuel=0)
        live._track_sectors(IDENTITY,sample,None,100.)
        event=next(e for e in live.radio.pending if e['key']=='repair_check')
        self.assertEqual(event['speech_parts'].count(wording('repair_uncertain')[1]),1)

    def test_missing_result_clip_never_synthesizes_and_selected_custom_is_respected(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from voice_coach import VoiceCoach,register_voice_routes
        from voice_notes import VoiceNoteStore
        from live_telemetry import LiveTelemetry
        from builtin_radio import PACKS
        with tempfile.TemporaryDirectory() as folder,patch.dict('os.environ',IRACING_RADIO_AUDIO_DIR=''):
            live=LiveTelemetry(clock=lambda:100.);live.radio.run_id='run';live.radio.last_sample=100.
            live.radio.latest=dict(on_track=True,is_replay=False)
            live.radio.driving_result_valid=lambda *_:True
            coach=VoiceCoach(live,VoiceNoteStore(Path(folder)/'notes.db'),speech=Mock())
            text=wording('coach_improved')[1]
            path=coach.fixed_audio.path('coach',text);path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(b'ID3'+b'x'*200)
            selected=next(k for k,(role,_) in PACKS.items() if role=='coach')
            coach.custom_packs.selections={'coach':selected}
            coach.custom_packs.loaded={selected:({'name':'QA short','entries':[]},{})}
            self.assertTrue(live.driving_audio_ready(text))
            app=FastAPI();register_voice_routes(app,coach,None,None,None,None)
            event=live.radio.emit('learned_technique',100.,text,role='coach',cooldown=0,
                condition=('driving_result','token'),speech_text=text,prepared_only=True)
            with TestClient(app) as client:
                result=client.post('/api/live-coach/spotter/radio/'+event['id']+'/render').json()
                self.assertTrue(result['audio_base64'])
                path.unlink()
                result=client.post('/api/live-coach/spotter/radio/'+event['id']+'/render').json()
                self.assertEqual(result,{'event':None,'missing_prepared_audio':True})
            coach.speech.synthesize.assert_not_called()


if __name__=='__main__':unittest.main()
