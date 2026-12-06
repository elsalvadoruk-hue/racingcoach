"""Streaming optional evidence through the existing prepared coaching routes."""
import base64
import hashlib
import math
import unittest

import test_slip_practical_coaching_integration as integration
from test_slip_live_passes import IDENTITY,CORNERS,SETUP,sample
from test_slip_pipeline import NOW


def streamed(f, *, body='quiet', raw=True):
    current=dict(f.sample,lap_number=4)
    f.service.ingest(IDENTITY,current,'run-live',CORNERS,1000.,NOW)
    producer=f.service.slip_live
    producer.configure(IDENTITY,'run-live',CORNERS,1000.,setup=SETUP)
    shadow=f.service.slip_shadow;stamp=100.
    for index in range(1205):
        lap,position=1+index//400,index%400
        pct=position/400;step=.0625 if lap==4 else .0525 if lap==3 else .05
        if index:stamp+=step
        frame=sample(index,lap=lap,pct=pct,stamp=stamp)
        steer=.4*max(0.,min(1.,(pct-.15)/.15,(.7-pct)/.1))
        gear=4 if position<183 else 0 if position==183 else 3
        throttle_raw=frame['throttle']
        frame.update(steering_rad=steer,gear=gear,vert_accel_mps2=9.8,LF_shock=0.,
            brake=(.3 if lap==3 else .1) if .2<=pct<.38 else 0.,speed_mps=2.5/step)
        frame['slip_observation'].update(vx_mps=2.5/step,vy_mps=-1.5 if lap==3 else -.5)
        extra={'Gear':''}
        if raw:
            extra.update(ThrottleRaw='%',BrakeRaw='%')
            frame.update(throttle_raw=throttle_raw,brake_raw=frame['brake'])
            if 182<=position<=185:frame['throttle']=.75
        if body!='missing':
            extra.update(PitchRate='rad/s',RollRate='rad/s')
            frame.update(pitch_rate=0.,roll_rate=0.)
            if body=='invalid' and lap==3:extra['RollRate']='deg/s'
            if body=='unsettled' and lap==3:
                frame.update(vert_accel_mps2=14.8 if 225<=position<229 else 9.8,
                             LF_shock=.003 if 225<=position<229 else 0.)
                if position>=225:
                    frame['roll_rate']=.2*math.sin(2*math.pi*3*(position-225)*step)
        frame['slip_observation']['channel_units'].update(extra)
        frame['slip_observation']['unit_counts'].update(dict.fromkeys(extra,1))
        batch=producer.ingest(frame,now=stamp+1000.,occurred_at=NOW+stamp-100.)
        job=shadow.job('run-live',batch,f.safety,producer.status())
        if job:shadow.process(job)
    now=NOW+stamp-100.;current.update(frame)
    f.service.ingest(IDENTITY,current,'run-live',CORNERS,1000.,now)
    f.safety['practical_observed_at']=now
    f.service.slip_coaching.observe(shadow,f.safety)
    f.service.slip_coaching.process(shadow,producer,f.service.definitions,now=now)
    f.live.clock=lambda:now;f.live.run_id=f.live.radio.run_id='run-live'
    f.live.radio.last_sample=now;f.live.radio.latest=current
    f.live.corners.definitions=CORNERS;f.live.corners.focus={'id':'T1'}
    f.live._coach_driving(IDENTITY,current,'SOLO',now)
    events=[e for e in f.live.radio.pending if e['condition'][0]=='driving_learning']
    return producer,shadow,current,now,events


class PedalBodyCoachingIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):integration.PracticalCoachingIntegrationTests.setUpClass()

    def test_verified_raw_and_quiet_body_reach_existing_exact_prepared_voice(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from voice_coach import register_voice_routes
        case=integration.PracticalCoachingIntegrationTests()
        with case.fixture() as f:
            producer,shadow,current,now,events=streamed(f)
            self.assertEqual(len(events),1,f.service.slip_coaching.status())
            self.assertTrue(all(r['practical'].get('measurement_basis') for r in shadow.rows.values()))
            event=events[0];app=FastAPI();register_voice_routes(app,f.coach,None,None,None,None)
            with TestClient(app) as client:
                reply=client.post('/api/live-coach/spotter/radio/'+event['id']+'/render').json()
            self.assertEqual(reply['dropped_parts'],0)
            self.assertEqual(hashlib.sha256(base64.b64decode(reply['audio_base64'])).hexdigest(),
                case.recordings['slip_turnin_brake_lower']['sha256'])
            f.service.delivery(event['id'],'started');f.service.delivery(event['id'],'completed')
            self.assertEqual(f.service.assessment['state'],'OBSERVING')
            self.assertFalse(any(r['checks']['origin_verified'] or r['checks']['geometry_verified']
                                 for r in shadow.rows.values()))

    def test_observed_unsettled_or_invalid_pair_cannot_motivate_a_voice_task(self):
        case=integration.PracticalCoachingIntegrationTests()
        for mode in ('unsettled','invalid'):
            with self.subTest(mode=mode),case.fixture() as f:
                producer,shadow,current,now,events=streamed(f,body=mode)
                self.assertEqual(events,[],f.service.slip_coaching.status())
                states={r['practical'].get('settling_state') for r in shadow.rows.values() if r['lap']==3}
                self.assertIn('unsettled' if mode=='unsettled' else 'unavailable',states)

    def test_absent_optional_channels_preserve_the_existing_voice_path(self):
        case=integration.PracticalCoachingIntegrationTests()
        with case.fixture() as f:
            *_,events=streamed(f,body='missing',raw=False)
            self.assertEqual(len(events),1,f.service.slip_coaching.status())


if __name__=='__main__':unittest.main()
