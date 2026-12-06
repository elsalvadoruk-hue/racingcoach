"""Measured streaming gaps through ordinary queue and prepared voice routes."""
import base64
import hashlib
import unittest

import test_slip_practical_coaching_integration as integration
from test_slip_live_passes import IDENTITY,CORNERS,SETUP,sample
from test_slip_pipeline import NOW


def streamed(f, drop=()):
    current=dict(f.sample,lap_number=4)
    f.service.ingest(IDENTITY,current,'run-live',CORNERS,1000.,NOW)
    producer=f.service.slip_live
    producer.configure(IDENTITY,'run-live',CORNERS,1000.,setup=SETUP)
    shadow=f.service.slip_shadow
    stamp=100.
    for index in range(1205):
        lap,pct=1+index//400,(index%400)/400
        step=.0625 if lap==4 else .0525 if lap==3 else .05
        if index:stamp+=step
        if index in drop:continue
        frame=sample(index,lap=lap,pct=pct,stamp=stamp)
        steer=.4*max(0.,min(1.,(pct-.15)/.15,(.7-pct)/.1))
        frame.update(traffic_context='SOLO',steering_rad=steer,
            brake=(.3 if lap==3 else .1) if .2<=pct<.38 else 0.,speed_mps=2.5/step)
        frame['slip_observation'].update(vx_mps=2.5/step,vy_mps=-1.5 if lap==3 else -.5)
        batch=producer.ingest(frame,now=stamp+1000.,occurred_at=NOW+stamp-100.)
        job=shadow.job('run-live',batch,f.safety,producer.status())
        if job:shadow.process(job)
    now=NOW+stamp-100.
    current.update(frame)
    f.service.ingest(IDENTITY,current,'run-live',CORNERS,1000.,now)
    f.safety['practical_observed_at']=now
    f.service.slip_coaching.observe(shadow,f.safety)
    f.service.slip_coaching.process(shadow,producer,f.service.definitions,now=now)
    f.live.clock=lambda:now
    f.live.run_id=f.live.radio.run_id='run-live'
    f.live.radio.last_sample=now;f.live.radio.latest=current
    f.live.corners.definitions=CORNERS
    f.live.corners.focus={'id':'T1'}
    f.live._coach_driving(IDENTITY,current,'SOLO',now)
    events=[event for event in f.live.radio.pending if event['condition'][0]=='driving_learning']
    return producer,shadow,current,now,events


class GapAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        integration.PracticalCoachingIntegrationTests.setUpClass()

    def test_gap_outside_measured_corner_reaches_exact_prepared_audio(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from voice_coach import register_voice_routes
        case=integration.PracticalCoachingIntegrationTests()
        with case.fixture() as f:
            producer,shadow,current,now,events=streamed(f,{420,820})
            self.assertEqual(producer.status()['source_gaps']['local'],2)
            self.assertEqual(len(events),1,f.service.slip_coaching.status())
            event=events[0]
            self.assertTrue(event['prepared_only'])
            app=FastAPI();register_voice_routes(app,f.coach,None,None,None,None)
            with TestClient(app) as client:
                response=client.post('/api/live-coach/spotter/radio/'+event['id']+'/render')
            self.assertEqual(response.status_code,200)
            result=response.json()
            self.assertEqual(result['dropped_parts'],0)
            self.assertEqual(hashlib.sha256(base64.b64decode(result['audio_base64'])).hexdigest(),
                case.recordings['slip_turnin_brake_lower']['sha256'])
            self.assertIsNone(f.service.assessment)
            f.service.delivery(event['id'],'started')
            f.service.delivery(event['id'],'completed')
            self.assertEqual(f.service.assessment['state'],'OBSERVING')
            self.assertFalse(any(row['checks']['origin_verified'] for row in shadow.rows.values()))

    def test_gap_inside_latest_corner_cannot_reuse_previous_action(self):
        case=integration.PracticalCoachingIntegrationTests()
        with case.fixture() as f:
            producer,shadow,current,now,events=streamed(f,{1000})
            self.assertEqual(producer.status()['source_gaps']['local'],1)
            self.assertEqual(events,[])
            self.assertIsNone(f.service.assessment)


if __name__=='__main__':unittest.main()
