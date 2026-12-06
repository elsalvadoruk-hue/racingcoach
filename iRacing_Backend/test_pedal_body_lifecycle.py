"""Current optional evidence must remain usable through advice delivery."""
import unittest

import test_driving_service as driving_fixture
from driving_phrases import VARIANTS
from precision_audio import RESULT_LINES


class PedalBodyLifecycleTests(unittest.TestCase):
    def queued(self):
        service,_=driving_fixture.DrivingServiceTests().prepared()
        item=service.choose(100.,{k:v[0] for k,v in VARIANTS.items()})
        self.assertIsNotNone(item)
        service.queued({'id':'queued','expires_at':110.},item['token'])
        return service

    def change(self,service,mode):
        frame=service.current[1]
        if mode=='basis':frame['measurement_basis']='f'*64
        elif mode=='raw':
            frame.update(raw_evidence_method='shift_guarded_processed_v1',throttle_raw=float('nan'),gear=3.)
        elif mode=='rates':
            frame.update(body_evidence_method='driving_stability_v2',pitch_rate=0.,roll_rate=float('nan'))

    def test_changed_evidence_between_queue_and_completion_cannot_start_observation(self):
        for mode in ('basis','raw','rates'):
            with self.subTest(mode=mode):
                service=self.queued();self.change(service,mode)
                service.delivery('queued','started');service.delivery('queued','completed')
                self.assertIsNone(service.assessment)
                self.assertFalse(service.receipts['queued']['completed'])
                self.assertNotIn('queued',service.pending_calls)

    def test_changed_evidence_revokes_prepared_success_result(self):
        for mode in ('basis','raw','rates'):
            with self.subTest(mode=mode):
                service=self.queued();service.delivery('queued','completed')
                self.assertEqual(service.assessment['state'],'OBSERVING')
                service.assessment['state']=next(iter(RESULT_LINES))
                self.assertTrue(service.result_pending(100.))
                token=service.assessment['_result']['token']
                self.change(service,mode)
                self.assertFalse(service.valid_result(token,100.))
                self.assertNotIn('_result',service.assessment)
                self.assertEqual(service.assessment['state'],'CONDITIONS_CHANGED')

    def test_late_result_receipt_cannot_certify_changed_evidence(self):
        for mode in ('basis','raw','rates'):
            with self.subTest(mode=mode):
                service=self.queued();service.delivery('queued','completed')
                service.assessment['state']=next(iter(RESULT_LINES))
                self.assertTrue(service.result_pending(100.))
                token=service.assessment['_result']['token']
                service.result_queued({'id':'result','expires_at':110.},token,100.)
                self.change(service,mode)
                service.delivery('result','completed')
                self.assertNotIn('_result',service.assessment)
                self.assertEqual(service.assessment['state'],'CONDITIONS_CHANGED')


if __name__=='__main__':unittest.main()
