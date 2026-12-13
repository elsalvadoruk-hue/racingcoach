"""Registered report/render/ACK fences with the real A decision predicate."""
import base64
from collections import deque
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from live_telemetry import LiveTelemetry
from race_engineer import RaceEngineer
from voice_coach import VoiceCoach, register_voice_routes
from voice_notes import VoiceNoteStore


class ReportRevalidationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.delivered_positive_ids=set()
        env = patch.dict(os.environ,IRACING_RADIO_AUDIO_DIR=str(self.root/'radio'),
                         IRACING_SPOTTER_AUDIO_DIR=str(self.root/'spotter'))
        env.start(); self.addCleanup(env.stop)
        self.speech=Mock(); self.speech.synthesize.side_effect=AssertionError('No TTS')
        self.live=LiveTelemetry(sdk_factory=Mock(side_effect=AssertionError('No SDK')))
        self.store=VoiceNoteStore(self.root/'notes.sqlite3')
        self.coach=VoiceCoach(self.live,self.store,speech=self.speech)
        self.addCleanup(self.coach.audio_preparation.close)
        self.engineer=RaceEngineer(); self.live.pit_wall=self.engineer
        self.snapshot=dict(session_time=100.,run_id='run',game='iracing',lap_number=4,lap_completed=3,
            distance_pct=.5,fuel_l=20.,speed_mps=50.,brake=0.,steering_rad=0.,throttle=1.,
            on_track=True,is_replay=False,on_pit_road=False,session_state=4,session_flags=0,incidents=0)
        def car(idx,pct,cl):
            return dict(idx=idx,name=str(idx),class_id=cl,class_position=idx+1,position=idx+1,
                        lap_completed=3,distance_pct=pct,last_lap_s=100.,on_pit_road=False,track_surface=3)
        self.race=dict(game='iracing',sample_time=100.,scoring_sample_time=100.,position_source='OBSERVED',position_age_s=0.,
            session_type='Race',state=4,flags=0,total_laps=10,player_idx=0,tank_capacity_l=30.,
            cars=[car(0,.5,10),car(1,.52,20)])
        self.engineer.ingest(self.race,'run',100.)
        self.engineer.paces={0:deque([100.]*3),1:deque([100.]*3)}
        context=lambda: dict(connected=True,snapshot=self.snapshot,game='iracing',identity={})
        self.live.context=Mock(side_effect=context)
        self.live.race_view=Mock(side_effect=lambda **kw:self.engineer.view(self.snapshot))
        self.expected=self.decision()
        self.bytes=b'ID3'+b'x'*300
        self.path=self.coach.fixed_audio.path(self.expected['engineer'], self.expected['spoken_text'])
        self.path.parent.mkdir(parents=True,exist_ok=True); self.path.write_bytes(self.bytes)
        self.app=FastAPI(); register_voice_routes(self.app,self.coach,None,None,None,None)
        self.client=TestClient(self.app); self.addCleanup(self.client.close)

    def decision(self):
        view=self.engineer.view(self.snapshot)
        return next(c for c in self.engineer.candidates(view,self.snapshot,{'snapshot':self.snapshot}) if c['key']=='class_traffic')

    def report(self):
        response=self.client.post('/api/live-coach/reports',json={'basic_spotter':False,'level':'all'})
        self.assertEqual(response.status_code,200,response.text)
        return response.json()['report']

    def revoke(self, kind='HELD'):
        row=deepcopy(self.race)
        if kind=='HELD': row.update(position_source='HELD',position_age_s=4.)
        elif kind=='rewind': row.update(sample_time=99.,scoring_sample_time=99.)
        else: row.update(position_age_s=4.)
        self.engineer.ingest(row,'run',100.)

    def recover(self):
        next_time = self.snapshot['session_time'] + 1.
        self.snapshot={**self.snapshot,'session_time':next_time}
        self.race={**self.race,'sample_time':next_time,'scoring_sample_time':next_time}
        self.engineer.ingest(self.race,'run',next_time)
        self.engineer.paces={0:deque([100.]*3),1:deque([100.]*3)}

    def assert_undelivered(self):
        self.assertFalse(self.engineer.reported)
        self.assertFalse(self.engineer.spoken)
        self.assertIsNone(self.coach.pending_report)
        self.assertFalse(self.live.radio.class_notice_recent(1,'ahead',101.))
        # Earlier independent positive controls in this fixture may be delivered.
        delivered={str(row['id']) for row in self.store.list() if row.get('context',{}).get('report_delivery')=='DELIVERED'}
        self.assertFalse(delivered-self.delivered_positive_ids)

    def assert_positive(self):
        report=self.report(); self.assertIsNotNone(report)
        self.assertEqual(report['note']['context']['report_key'],'class_traffic')
        self.assertEqual(report['note']['reply'],self.expected['text'])
        self.assertEqual(report['spoken_text'],self.expected['spoken_text'])
        self.assertEqual(base64.b64decode(report['audio_base64'].split(',')[-1]),self.bytes)
        ack=self.client.post('/api/live-coach/reports/'+report['note']['id']+'/ack',json={'audio_completed':True})
        self.assertEqual(ack.status_code,200,ack.text)
        self.assertTrue(ack.json()['accepted'])
        self.delivered_positive_ids.add(str(report['note']['id']))
        self.assertTrue(self.engineer.reported)
        return report

    def test_current_valid_exact_audio_and_registered_ack(self):
        self.assert_positive(); self.speech.synthesize.assert_not_called()

    def test_both_games_sides_and_fresh_one_hz_lease_preserve_class_delivery(self):
        for game in ('iracing','lmu'):
            for side in ('ahead','behind'):
                with self.subTest(game=game,side=side):
                    self.engineer=RaceEngineer(); self.live.pit_wall=self.engineer
                    self.live.radio.class_notices.clear()
                    self.coach.pending_report=None; self.coach.prepared_reports=[]
                    self.snapshot={**self.snapshot,'session_time':100.,'game':game}
                    self.race=deepcopy(self.race)
                    self.race.update(game=game,sample_time=100.,scoring_sample_time=100.)
                    self.race['cars'][1]['distance_pct']=.52 if side=='ahead' else .48
                    self.engineer.ingest(self.race,'run',100.)
                    self.engineer.paces={0:deque([100.]*3),1:deque([100.]*3)}
                    self.expected=self.decision()
                    self.path=self.coach.fixed_audio.path('race',self.expected['spoken_text'])
                    self.path.write_bytes(self.bytes)
                    for frame in range(1,25):
                        self.snapshot={**self.snapshot,'session_time':100.+frame/30}
                    self.assertEqual(self.engineer.traffic_validity(self.snapshot)['status'],'CURRENT')
                    self.assert_positive()

    def test_stale_age_and_rewind_refuse_original_event_without_consuming(self):
        for mode in ('age','rewind'):
            with self.subTest(mode=mode):
                self.engineer=RaceEngineer();self.live.pit_wall=self.engineer
                self.live.radio.class_notices.clear()
                self.coach.pending_report=None;self.coach.prepared_reports=[]
                self.snapshot={**self.snapshot,'session_time':100.}
                self.race.update(sample_time=100.,scoring_sample_time=100.)
                self.engineer.ingest(self.race,'run',100.)
                self.engineer.paces={0:deque([100.]*3),1:deque([100.]*3)}
                report=self.report();self.assertIsNotNone(report)
                self.revoke(mode)
                self.assertFalse(self.coach.acknowledge_report(report['note']['id'])['accepted'])
                self.assert_undelivered()
                self.recover()
                self.assert_positive()

    def test_revoke_during_renderer_no_note_then_genuine_new_recovery(self):
        reader=self.coach.fixed_audio.rendition
        def render(*args,**kwargs):
            result=reader(*args,**kwargs); self.revoke(); return result
        with patch.object(self.coach.fixed_audio,'rendition',side_effect=render):
            self.assertIsNone(self.report())
        self.assertEqual(self.store.list(),[])
        self.assert_undelivered()
        self.recover(); self.assert_positive()

    def test_revoke_during_each_store_await_never_delivers(self):
        for method in ('save','update'):
            with self.subTest(method=method):
                original=getattr(self.store,method)
                def write(*args,**kwargs):
                    note=original(*args,**kwargs); self.revoke(); return note
                with patch.object(self.store,method,side_effect=write):
                    self.assertIsNone(self.report())
                self.assert_undelivered()
                self.recover()
        self.assert_positive()

    def test_old_ack_refuses_held_and_cannot_revive_on_fresh_recovery(self):
        report=self.report(); self.assertIsNotNone(report)
        pending=self.coach.pending_report
        self.revoke(); self.recover()
        self.assertFalse(self.coach.report_is_current(pending))
        ack=self.client.post('/api/live-coach/reports/'+report['note']['id']+'/ack',json={'audio_completed':True})
        self.assertEqual(ack.status_code,200,ack.text); self.assertFalse(ack.json()['accepted'])
        self.assert_undelivered()
        self.assert_positive()

    def test_selection_or_engineer_switch_while_awaiting_refuses(self):
        reader=self.coach.fixed_audio.rendition
        def render(*args,**kwargs):
            result=reader(*args,**kwargs); self.coach.custom_packs.generation+=1; return result
        with patch.object(self.coach.fixed_audio,'rendition',side_effect=render):
            self.assertIsNone(self.report())
        self.assert_undelivered()
        report=self.report(); self.assertIsNotNone(report)
        self.live.pit_wall=RaceEngineer()
        self.assertFalse(self.coach.acknowledge_report(report['note']['id'])['accepted'])
        self.assert_undelivered()


if __name__ == '__main__':
    unittest.main()
