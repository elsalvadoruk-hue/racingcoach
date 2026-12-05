"""Read-only capture/IBT matching and occurrence clock boundaries."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from slip_capture_anchor import capture_anchor, UNITS

RUN = '9e71beac-2d66-4b28-82d8-2ca718d238ca'
OFFSET = 1_700_000_000.


def fixture():
    times = 1000.+np.arange(64)*.05
    channels = dict(SessionTime=times, SessionTick=np.arange(60000,60192,3),
                    SessionNum=np.zeros(64,dtype=int), Lap=np.ones(64,dtype=int),
                    LapDistPct=.1+np.arange(64)*.001,
                    VelocityX=40.+np.arange(64)*.01, VelocityY=np.linspace(-1.,1.,64),
                    YawRate=np.linspace(-.1,.1,64))
    info = dict(WeekendInfo=dict(SessionID=12,SubSessionID=34,TrackID=252,
                                TrackName='example-track',TrackConfigName='GP'),
                DriverInfo=dict(DriverCarIdx=0,Drivers=[dict(CarIdx=0,CarID=132,CarPath='example-car')]))
    telemetry = SimpleNamespace(channels=channels,session_info=info,metadata=dict(game='iracing'),
                                variables={k:SimpleNamespace(unit=v,count=1) for k,v in UNITS.items()})
    identity = dict(game='iracing',session_id='12',subsession_id='34',track_id='252',track_path='example-track',
                    track_config='GP',car_id='132',car_path='example-car',session_num=0)
    header = dict(type='header',format='slip-source-capture',version=1,game='iracing',
                  capture_method='EXISTING_LIVE_TELEMETRY',duration_limit_s=1800,
                  started_utc=datetime.fromtimestamp(OFFSET+999.,timezone.utc).isoformat())
    rows = []
    for i, stamp in enumerate(times):
        sample = dict(session_time=float(stamp),wall_time=OFFSET+float(stamp),
                      session_num=0,lap_number=1,distance_pct=float(channels['LapDistPct'][i]),
                      on_track=True,is_replay=False)
        sample['slip_observation'] = dict(source='IRACING_LIVE',coordinate_version='iracing_forward_left_v1',
              source_contract_version=1,session_epoch=RUN,timestamp_s=float(stamp),
              received_monotonic_s=float(stamp)+100.,sample_seq=int(channels['SessionTick'][i]),
              vx_mps=float(channels['VelocityX'][i]),vy_mps=float(channels['VelocityY'][i]),
              yaw_left_radps=float(channels['YawRate'][i]),channel_units=dict(UNITS),unit_counts=dict.fromkeys(UNITS,1))
        rows.append(dict(type='sample',run_id=RUN,identity=deepcopy(identity),sample=sample))
    return telemetry,header,rows


class SlipCaptureAnchorTests(unittest.TestCase):
    def check_anchor(self, telemetry, header, rows):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'capture.jsonl'
            content='\n'.join(json.dumps(v) for v in [header,*rows])+'\n'
            path.write_text(content,encoding='utf-8')
            before=path.read_bytes(),path.stat().st_mtime_ns
            result=capture_anchor(telemetry,path)
            self.assertEqual((path.read_bytes(),path.stat().st_mtime_ns),before)
            return result

    def test_exact_capture_has_bounded_occurrence_and_stable_key(self):
        data,header,rows=fixture()
        result=self.check_anchor(data,header,rows)
        self.assertEqual(result['occurrence_offset_s'],OFFSET)
        self.assertEqual(result['matched_rows'],64)
        self.assertEqual(result['session_start_s'],1000.)
        self.assertEqual(result['session_end_s'],1003.15)
        self.assertEqual(result['identity_quality'],'VERIFIED_IDS')
        self.assertFalse(result['extrapolation_allowed'])
        self.assertEqual(len(result['session_key']),64)
        self.assertEqual(self.check_anchor(data,header,rows)['session_key'],result['session_key'])

    def test_zero_session_ids_remain_conditional(self):
        data,header,rows=fixture()
        data.session_info['WeekendInfo'].update(SessionID=0,SubSessionID=0)
        for row in rows:
            row['identity'].update(session_id='',subsession_id='')
        result=self.check_anchor(data,header,rows)
        self.assertEqual(result['occurrence_offset_s'],OFFSET)
        self.assertEqual(result['identity_quality'],'CONDITIONAL_CAPTURE_MATCH')
        self.assertEqual(result['reason_codes'],['SESSION_IDENTITY_CONDITIONAL'])

    def test_only_real_native_overlap_is_anchored(self):
        data,header,rows=fixture()
        data.channels={k:v[10:-10] for k,v in data.channels.items()}
        result=self.check_anchor(data,header,rows)
        self.assertEqual(result['matched_rows'],44)
        self.assertEqual(result['session_start_s'],1000.5)
        self.assertEqual(result['session_end_s'],1002.65)

    def test_different_native_session_track_or_layout_is_rejected(self):
        for field,value in (('SessionID',13),('SubSessionID',35),('TrackID',253),('TrackConfigName','Other')):
            data,header,rows=fixture()
            data.session_info['WeekendInfo'][field]=value
            with self.subTest(field=field):
                self.assertIsNone(self.check_anchor(data,header,rows)['occurrence_offset_s'])

    def test_different_or_missing_clocks_are_unknown(self):
        changes=(lambda s:s.pop('wall_time'),
                 lambda s:s.update(wall_time=float('nan')),
                 lambda s:s.update(wall_time=10**400),
                 lambda s:s['slip_observation'].pop('received_monotonic_s'),
                 lambda s:s['slip_observation'].update(timestamp_s=s['session_time']+.1),
                 lambda s:s.update(is_replay=True))
        for change in changes:
            data,header,rows=fixture();change(rows[20]['sample'])
            result=self.check_anchor(data,header,rows)
            self.assertIsNone(result['occurrence_offset_s'])
            self.assertIsNone(result['session_key'])

    def test_duplicate_and_reordered_capture_do_not_weight_anchor(self):
        for duplicate in (True,False):
            data,header,rows=fixture()
            if duplicate:rows.insert(20,deepcopy(rows[20]))
            else:rows[20],rows[21]=rows[21],rows[20]
            result=self.check_anchor(data,header,rows)
            self.assertEqual(result['reason_codes'],['CAPTURE_CLOCK_REWIND_OR_DUPLICATE'])

    def test_backward_wall_or_lap_and_large_drift_are_rejected(self):
        data,header,rows=fixture();rows[20]['sample']['wall_time']-=1.
        self.assertIsNone(self.check_anchor(data,header,rows)['occurrence_offset_s'])
        data,header,rows=fixture();rows[20]['sample']['lap_number']=0
        self.assertIsNone(self.check_anchor(data,header,rows)['occurrence_offset_s'])
        data,header,rows=fixture()
        for row in rows[20:]:row['sample']['wall_time']+=.4
        self.assertEqual(self.check_anchor(data,header,rows)['reason_codes'],['CAPTURE_CLOCK_DRIFT'])

    def test_large_source_gap_is_not_covered_by_a_range(self):
        data,header,rows=fixture()
        for row in rows[20:]:
            sample=row['sample'];sample['session_time']+=1.;sample['wall_time']+=1.
            sample['slip_observation']['timestamp_s']+=1.;sample['slip_observation']['received_monotonic_s']+=1.
        self.assertEqual(self.check_anchor(data,header,rows)['reason_codes'],['CAPTURE_SOURCE_GAP'])

    def test_capture_cannot_merge_runs_or_sessions(self):
        for field in ('run_id','session_num'):
            data,header,rows=fixture()
            if field=='run_id':rows[20]['run_id']='ce21bcbe-7b94-47b1-b172-4cb868f6a8a5'
            else:rows[20]['sample']['session_num']=1
            self.assertIsNone(self.check_anchor(data,header,rows)['occurrence_offset_s'])

    def test_same_tick_wrong_time_values_lap_or_distance_are_rejected(self):
        for key,delta in (('SessionTime',.001),('VelocityX',.01),('VelocityY',.01),('YawRate',.01),
                          ('Lap',1),('LapDistPct',.01)):
            data,header,rows=fixture();data.channels[key][20]+=delta
            with self.subTest(key=key):
                self.assertIsNone(self.check_anchor(data,header,rows)['occurrence_offset_s'])

    def test_duplicate_or_missing_native_tick_is_not_repaired(self):
        data,header,rows=fixture();data.channels['SessionTick'][20]=data.channels['SessionTick'][19]
        self.assertEqual(self.check_anchor(data,header,rows)['reason_codes'],['IBT_CLOCK_REWIND_OR_AMBIGUOUS'])
        data,header,rows=fixture();data.channels['SessionTick'][20]+=1
        self.assertEqual(self.check_anchor(data,header,rows)['reason_codes'],['ANCHOR_NATIVE_TICK_MISSING'])

    def test_native_duplicate_time_is_disambiguated_by_unique_tick(self):
        data,header,rows=fixture()
        # Native has a second tick with the same time but different dynamics;
        # this capture selected only the next tick, not both duplicate times.
        for key, values in data.channels.items():
            extra=values[20]
            if key=='SessionTick':extra-=1
            elif key in ('VelocityX','VelocityY','YawRate'):extra+=.01
            data.channels[key]=np.insert(values,20,extra)
        result=self.check_anchor(data,header,rows)
        self.assertEqual(result['matched_rows'],64)
        self.assertEqual(result['native_duplicate_times'],1)
        self.assertIn('IBT_DUPLICATE_TIME_DISTINCT_TICKS',result['reason_codes'])
        self.assertEqual(result['occurrence_offset_s'],OFFSET)

    def test_native_time_regression_remains_rejected(self):
        data,header,rows=fixture()
        data.channels['SessionTime'][20]=data.channels['SessionTime'][19]-.001
        self.assertEqual(self.check_anchor(data,header,rows)['reason_codes'],['IBT_CLOCK_REWIND_OR_AMBIGUOUS'])

    def test_verified_session_key_survives_another_capture_run(self):
        data,header,rows=fixture()
        before=self.check_anchor(data,header,rows)['session_key']
        for row in rows:
            row['run_id']='ce21bcbe-7b94-47b1-b172-4cb868f6a8a5'
            row['sample']['slip_observation']['session_epoch']=row['run_id']
        self.assertEqual(self.check_anchor(data,header,rows)['session_key'],before)
        data.session_info['WeekendInfo'].update(SessionID=0,SubSessionID=0)
        for row in rows:row['identity'].update(session_id='',subsession_id='')
        conditional=self.check_anchor(data,header,rows)['session_key']
        for row in rows:
            row['run_id']=RUN;row['sample']['slip_observation']['session_epoch']=RUN
        self.assertNotEqual(self.check_anchor(data,header,rows)['session_key'],conditional)

    def test_unknown_units_counts_and_missing_native_channels_are_withheld(self):
        data,header,rows=fixture();rows[20]['sample']['slip_observation']['unit_counts']['VelocityX']=True
        self.assertIsNone(self.check_anchor(data,header,rows)['occurrence_offset_s'])
        data,header,rows=fixture();data.variables['YawRate'].unit='deg/s'
        self.assertIsNone(self.check_anchor(data,header,rows)['occurrence_offset_s'])
        data,header,rows=fixture();data.channels.pop('SessionTick')
        self.assertIsNone(self.check_anchor(data,header,rows)['occurrence_offset_s'])

    def test_size_rows_and_line_limits_apply_before_an_anchor(self):
        data,header,rows=fixture()
        for name,value in (('MAX_BYTES',100),('MAX_ROWS',2),('MAX_LINE_BYTES',50)):
            with patch('slip_capture_anchor.'+name,value):
                self.assertIsNone(self.check_anchor(data,header,rows)['occurrence_offset_s'])

    def test_missing_file_and_duplicate_json_keys_return_unknown(self):
        data,header,rows=fixture()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'missing.jsonl'
            self.assertEqual(capture_anchor(data,path)['identity_quality'],'UNAVAILABLE')
            path.write_text('{"version":1,"version":1}\n',encoding='utf-8')
            self.assertEqual(capture_anchor(data,path)['reason_codes'],['CAPTURE_DUPLICATE_JSON_KEY'])


if __name__=='__main__':
    unittest.main()
