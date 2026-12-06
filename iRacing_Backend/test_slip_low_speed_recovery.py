"""Invalid low-speed motion cannot poison the remaining native-clock run."""
from copy import deepcopy
import queue
import unittest
from unittest.mock import patch

from driving_service import DrivingLearningService
from slip_history import clean_pass
from slip_live_passes import analyze_live_pass
from slip_shadow import SlipShadow
from test_slip_events import passes
from test_slip_live_passes import CORNERS, IDENTITY, SETUP, feed, producer, sample


def low_frame(index, *, vx=.03, lap=1, pct=.4, stamp=None):
    frame=sample(index,lap=lap,pct=pct,stamp=stamp)
    frame['speed_mps']=abs(vx)
    frame['slip_observation']['vx_mps']=vx
    return frame


class LowSpeedRecoveryTests(unittest.TestCase):
    def test_received_incident_pulse_invalidates_even_when_cumulative_count_is_unchanged(self):
        value=producer()
        frames=[sample(i,lap=1+i//400,pct=(i%400)/400,incidents=4) for i in range(801)]
        frames[500]['incident_severity']=1031
        jobs,invalid,completed=feed(value,frames)
        self.assertIn((value.session,2),invalid);self.assertFalse(completed)
        self.assertEqual({f['incidents'] for f in frames},{4})
        result=analyze_live_pass(next(j for j in jobs if j.lap==2 and j.kind=='outcome'))
        self.assertIn('INCIDENT_EVENT',result['reason_codes'])
        self.assertTrue(all(r['validity']=='INVALID' for r in result['rows']))

    def test_incident_packed_high_byte_uses_existing_ibt_meaning(self):
        for packed,penalised in ((0,False),(7,False),(0x0107,False),(0x0202,True),(1031,True),(0x7fffffff,True)):
            with self.subTest(packed=packed):
                value=producer();frame=sample(100);frame['incident_severity']=packed
                result=value.ingest(frame,now=1105.,occurred_at=1700000105.)
                self.assertEqual('INCIDENT_EVENT' in result['reason_codes'],penalised)
                self.assertEqual(bool(result['invalidate_laps']),penalised)

    def test_unverified_incident_event_never_becomes_zero_or_late_valid_history(self):
        mutations=[lambda f:f.pop('incident_severity'),lambda f:f.update(incident_severity=None),
                   lambda f:f.update(incident_severity=True),lambda f:f.update(incident_severity=float('nan')),
                   lambda f:f.update(incident_severity=1.5),lambda f:f.update(incident_severity=0.),
                   lambda f:f.update(incident_severity=-1),lambda f:f.update(incident_severity=0x80000000),
                   lambda f:f['slip_observation']['channel_units'].pop('PlayerIncidents'),
                   lambda f:f['slip_observation']['channel_units'].update(PlayerIncidents=''),
                   lambda f:f['slip_observation']['unit_counts'].update(PlayerIncidents=True),
                   lambda f:f['slip_observation']['unit_counts'].update(PlayerIncidents=2)]
        for mutate in mutations:
            with self.subTest(mutation=mutations.index(mutate)):
                value=producer();frames=[sample(i) for i in range(401)]
                mutate(frames[200])
                jobs,invalid,_=feed(value,frames)
                self.assertIn((value.session,1),invalid)
                shadow=SlipShadow()
                job=shadow.job('run-live',dict(jobs=jobs,completed_laps=((value.session,1),)),{},value.status())
                shadow.job('run-live',dict(invalidate_laps=invalid),{},value.status())
                shadow.process(job)
                view=shadow.view(details=True)
                self.assertTrue(view['passes'])
                self.assertTrue(all(r['validity']=='INVALID' for r in view['passes']))
                self.assertIn('INCIDENT_EVENT_UNVERIFIED',view['latest']['reason_codes'])
                self.assertIsNone(shadow.question)

    def test_positive_low_speed_is_local_to_its_window_and_preserves_other_corner(self):
        value=producer()
        corners=[dict(id='A',entry_pct=.1,apex_pct=.15,exit_pct=.2),
                 dict(id='B',entry_pct=.65,apex_pct=.75,exit_pct=.85)]
        value.configure(IDENTITY,'run-live',corners,1000.,setup=SETUP,boundaries_verified=True)
        frames=[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(1201)]
        frames[460]=low_frame(460,vx=13.9,lap=2,pct=.15)
        jobs,invalid,completed=feed(value,frames)
        self.assertFalse(invalid)
        self.assertEqual(completed,[(value.session,2),(value.session,3)])
        selected=[job for job in jobs if job.lap==2 and job.kind=='outcome']
        analyzed={job.corner['id']:analyze_live_pass(job) for job in selected}
        self.assertEqual(set(analyzed),{'A','B'})
        self.assertTrue(analyzed['A']['rows']);self.assertTrue(analyzed['B']['rows'])
        self.assertTrue(all(r['validity']=='INVALID' for r in analyzed['A']['rows']))
        self.assertIn('LOW_SPEED',analyzed['A']['reason_codes'])
        self.assertNotIn('LOW_SPEED',analyzed['B']['reason_codes'])
        self.assertTrue(all('LOW_SPEED' not in job.reason_codes for job in selected))
        shadow=SlipShadow()
        shadow.process(shadow.job('run-live',dict(jobs=selected,completed_laps=completed),{},value.status()))
        published={r['id']:r for r in shadow.view(details=True)['passes']}
        self.assertTrue(all(published[r['id']]['validity']=='INVALID' for r in analyzed['A']['rows']))
        self.assertTrue(all(published[r['id']]['validity']=='VALID' for r in analyzed['B']['rows']))
        self.assertTrue(all(not r['checks']['origin_verified'] and not r['checks']['geometry_verified'] for r in published.values()))

    def test_positive_low_speed_start_line_still_proves_full_lap_traversal(self):
        value=producer()
        frames=[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(801)]
        for i in (400,800):frames[i]=low_frame(i,vx=13.9,lap=1+i//400,pct=0.)
        _,invalid,completed=feed(value,frames)
        self.assertFalse(invalid)
        self.assertEqual(completed,[(value.session,2)])

    def test_low_speed_with_pit_incident_or_gap_still_invalidates_lap(self):
        for failure in ('pit','incident','gap'):
            with self.subTest(failure=failure):
                value=producer()
                frames=[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(801)]
                frames[500]=low_frame(500,vx=13.9,lap=2,pct=.25)
                if failure=='pit':frames[500]['on_pit_road']=True
                elif failure=='incident':
                    for frame in frames[500:]:frame['incidents']=1
                else:frames=frames[:501]+frames[507:]
                _,invalid,completed=feed(value,frames)
                self.assertIn((value.session,2),invalid)
                self.assertFalse(completed)

    def test_recorded_tiny_low_speed_retreat_invalidates_lap_without_blocking_run(self):
        for vx in (.03,-.03):
            with self.subTest(vx=vx):
                value=producer()
                first=low_frame(10,vx=.0195641294,pct=.40967315435409546)
                later=low_frame(11,vx=vx,pct=.40967312455177307)
                jobs,invalid,completed=feed(value,[first,later])
                self.assertFalse(value.blocked)
                self.assertFalse(jobs);self.assertFalse(completed)
                self.assertIn((value.session,1),invalid)
                self.assertEqual(len(value.frames),0)
                self.assertIsNone(value.question_position())

    def test_recovery_needs_next_whole_start_to_finish_and_keeps_invalid_lap(self):
        value=producer()
        frames=[sample(i,lap=1+i//400,pct=(i%400)/400) for i in range(1201)]
        frames[500]=low_frame(500,lap=2,pct=frames[499]['distance_pct']-.00000003,vx=-.02)
        jobs,invalid,completed=feed(value,frames)
        self.assertFalse(value.blocked)
        self.assertIn((value.session,2),invalid)
        self.assertEqual(completed,[(value.session,3)])
        resumed=[job for job in jobs if job.lap==2]
        self.assertTrue(resumed)
        self.assertTrue(all('LAP_PARTIAL' in job.reason_codes for job in resumed))
        self.assertTrue(any(job.lap==3 for job in jobs))
        self.assertFalse(value.status()['live_enabled'])
        self.assertFalse(value.status()['learning_eligible'])

    def test_low_speed_duplicate_is_ignored_but_changed_same_tick_is_still_rewind(self):
        value=producer();frame=low_frame(10)
        feed(value,[frame,deepcopy(frame)])
        self.assertEqual(value.duplicates,1)
        changed=deepcopy(frame);changed['brake']=.8
        feed(value,[changed])
        self.assertTrue(value.blocked)

    def test_real_time_tick_lap_session_or_receipt_rewind_still_blocks(self):
        for kind in ('time','tick','lap','session','receipt'):
            with self.subTest(kind=kind):
                value=producer();frame=low_frame(10,lap=2)
                feed(value,[frame])
                later=low_frame(11,lap=2)
                now=later['session_time']+1000
                if kind=='time':
                    later['session_time']=frame['session_time']-.01
                    later['slip_observation']['timestamp_s']=later['session_time']
                elif kind=='tick':later['slip_observation']['sample_seq']-=2
                elif kind=='lap':
                    later['lap_number']=1;later['slip_observation']['lap']=1
                elif kind=='session':later['session_num']=1
                else:now=frame['session_time']+999.9
                value.ingest(later,now=now,occurred_at=1700000000+later['session_time'])
                self.assertTrue(value.blocked)

    def test_forward_speed_distance_rewind_still_blocks(self):
        value=producer()
        feed(value,[sample(100),sample(101,pct=.249)])
        self.assertTrue(value.blocked)

    def test_low_speed_invalidation_reaches_shadow_even_with_full_queue(self):
        service=DrivingLearningService();self.addCleanup(service.close)
        frame=sample(200)
        service.observe_slip(IDENTITY,frame,'run-live',CORNERS,1000.,1700000000.,setup=SETUP,received_now=1110.)
        service.slip_queue.join()
        shadow=service.slip_shadow;generation=shadow.generation
        raw=passes(source='IRACING_LIVE')[-1]
        raw.update(session=service.slip_live.session,lap=1,validity='PROVISIONAL')
        row=clean_pass(raw);shadow.rows[row['id']]=row
        prior_raw=passes(source='IRACING_LIVE')[-2]
        prior_raw.update(session=service.slip_live.session,lap=0,validity='VALID')
        prior=clean_pass(prior_raw);shadow.rows[prior['id']]=prior
        shadow.publication={'old':True};shadow.question={'old':True}
        stopped=low_frame(201,vx=-.02,pct=frame['distance_pct']-.00000003)
        with patch.object(service.slip_queue,'put_nowait',side_effect=queue.Full):
            service.observe_slip(IDENTITY,stopped,'run-live',CORNERS,1000.,1700000000.05,
                                 setup=SETUP,received_now=1110.05)
        self.assertFalse(service.slip_live.blocked)
        self.assertEqual(shadow.generation,generation)
        self.assertEqual(shadow.rows[row['id']]['validity'],'INVALID')
        self.assertEqual(shadow.rows[prior['id']]['validity'],'VALID')
        self.assertIsNone(shadow.publication);self.assertIsNone(shadow.question)
        self.assertEqual(shadow.dropped,1)


if __name__=='__main__':unittest.main()
