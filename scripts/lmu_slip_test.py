"""Explicit Monza/M4 LMU test recording through the running app; no game control."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import sys
import urllib.error
import urllib.request
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'iRacing_Backend'))
from lmu_slip_quality import wheel_quality
API='http://127.0.0.1:24158'
HOME=ROOT/'logs/lmu-slip-test'
# The existing journal checks its byte cap after writing one bounded frame.
MAX_BYTES=129*1024*1024
MAX_ROWS=100002
POSITIONS=('LF','RF','LR','RR')


def finite(value):
    return type(value) in (int,float) and math.isfinite(value)


def identity_matches(identity):
    if not isinstance(identity,dict):return False
    track=str(identity.get('track_path') or '').lower()
    car=str(identity.get('car_path') or '').lower()
    return (track in ('lmu-track-monza','lmu-track-autodromo-nazionale-monza')
            and car in ('lmu-car-bmw-m4-lmgt3','lmu-car-bmw-m4-gt3'))


def request(path, body=None):
    encoded=json.dumps(body).encode('utf-8') if body is not None else None
    req=urllib.request.Request(API+path,data=encoded,headers={'Content-Type':'application/json'})
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req,timeout=5) as response:
            raw=response.read(2*1024*1024+1)
    except urllib.error.HTTPError as exc:
        try:detail=json.loads(exc.read(65536)).get('detail')
        except (ValueError,OSError):detail=None
        raise ValueError(str(detail or f'앱 요청 실패: HTTP {exc.code}')) from exc
    if len(raw)>2*1024*1024:raise ValueError('앱 응답이 너무 큽니다.')
    return json.loads(raw)


def write_json(path,value,*,exclusive=False):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('x' if exclusive else 'w',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2,allow_nan=False)


def prepare():
    # ABI/header/lock probe does not open a process, mapping, or game event.
    sys.path.insert(0,str(ROOT/'iRacing_Backend'))
    from lmu_python_reader import PythonSharedMemorySource
    from lmu_sdk_layout import OPTIONAL_SLIP_FIELDS,load_layout
    source=PythonSharedMemorySource()
    try:
        value=source.probe();layout=load_layout(source.sdk_dir)
        fields={}
        for name in OPTIONAL_SLIP_FIELDS['TelemWheelV01']:
            try:
                field=layout.types['TelemWheelV01'].find(name)
                fields[name]=field.type.kind=='float' and field.type.size==8
            except (KeyError,ValueError):fields[name]=False
        result=dict(state='READY' if all(fields.values()) else 'FIELDS_MISSING',attached=value['attached'],
                    header_fingerprint=layout.fingerprint,protocol_fingerprint=layout.protocol_fingerprint,
                    wheel_fields=fields,game_version_support=value['game_version_support'],
                    plan='Monza / BMW M4 LMGT3',recording=False,live_coaching_enabled=False,
                    axis_basis='installed_sdk_header',origin_verified=False,wheel_coordinates_verified=False)
        assert not result['attached']
        return result
    finally:source.close()


def start(*,api=request,folder=HOME,preflight=prepare):
    state=api('/api/lmu/live/journal')
    if 'slip-test' not in state.get('supported_profiles',[]):
        raise ValueError('실행 중 앱이 테스트 기록을 지원하지 않습니다. 앱과 실행창을 닫고 실행.bat으로 다시 켜세요.')
    if state.get('recording'):
        raise ValueError('이미 LMU 진단 기록이 진행 중입니다. 기존 기록을 먼저 확인하세요.')
    live=api('/api/live-coach/status')
    if live.get('connected') is not True or live.get('game')!='lmu':
        raise ValueError('코치 앱에서 LMU에 연결한 뒤 몬자 / BMW M4 LMGT3 차량에 탑승하세요.')
    identity=live.get('identity') or {}
    if not identity_matches(identity):raise ValueError('이번 테스트는 몬자 / BMW M4 LMGT3 조합에서 시작하세요.')
    sample=live.get('snapshot') or {};obs=sample.get('slip_observation') or {}
    captured=live.get('captured_at');observed=sample.get('wall_time')
    if (not finite(captured) or not finite(observed) or not 0<=captured-observed<.5
            or sample.get('on_track') is not True or sample.get('is_replay') is not False
            or obs.get('realtime') is not True or obs.get('paused') is not False or obs.get('control_code')!=0):
        raise ValueError('현재 차량의 최신 주행 상태를 확인하지 못했습니다. LMU 차량에 탑승해 연결을 확인하세요.')
    if obs.get('source')!='LMU_PYTHON' or not all(finite(obs.get(k)) for k in ('vx_mps','vy_mps','yaw_left_radps')):
        raise ValueError('차체 속도·요레이트 원천이 없습니다. 주행 전에 앱 연결과 슬립 원천 설정을 확인하세요.')
    wheels=obs.get('wheels')
    if not (isinstance(wheels,list) and len(wheels)==4 and all(
        isinstance(w,dict) and w.get('position')==p and all(finite(w.get(k)) for k in
        ('longitudinal_ground_mps','lateral_ground_mps','load_n')) for p,w in zip(POSITIONS,wheels))):
        raise ValueError('네 바퀴의 접지 속도·하중이 부족합니다. 이 상태에서는 테스트를 시작하지 않습니다.')
    preparation=preflight()
    if preparation.get('state')!='READY' or preparation.get('attached') is not False:
        raise ValueError('설치 SDK와 테스트 필수 채널의 준비 확인이 필요합니다.')
    quality=wheel_quality(wheels)
    warnings=[]
    if quality['load_state'] in ('ALL_ZERO_UNCONFIRMED','PARTIAL_ZERO_UNCONFIRMED'):
        warnings.append('WHEEL_LOAD_ZERO_UNCONFIRMED')
    elif quality['load_state']!='POSITIVE_OBSERVED':warnings.append('WHEEL_LOAD_UNCONFIRMED')
    if quality['sliding_fraction_state']=='ALL_ZERO_UNCONFIRMED':warnings.append('WHEEL_SLIDING_FRACTION_ZERO_UNCONFIRMED')
    # Reserve a writable receipt before changing the existing journal state.
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    receipt_file=folder/f'receipt-{uuid.uuid4().hex}.json'
    receipt=dict(format='lmu-slip-test-receipt',version=1,state='PREPARED',
                 created_utc=datetime.now(timezone.utc).isoformat(),
                 identity={k:identity.get(k) for k in ('game','track_path','car_path','track_config')},
                 preparation=preparation,
                 initial_wheel_quality=quality,warnings=warnings,
                 live_coaching_enabled=False)
    write_json(receipt_file,receipt,exclusive=True)
    result=api('/api/lmu/live/journal/start',{'profile':'slip-test','require_idle':True})
    if result.get('recording') is not True or result.get('profile')!='slip-test' or not result.get('path'):
        raise ValueError('앱이 슬립 테스트 기록 시작을 확인하지 못했습니다. 기록 상태를 확인하세요.')
    receipt.update(state='RECORDING',path=result['path'])
    write_json(receipt_file,receipt)
    write_json(folder/'active.json',dict(receipt=str(receipt_file)))
    return dict(state='RECORDING',path=result['path'],receipt=str(receipt_file),
                plan='Monza / BMW M4 LMGT3',warnings=warnings,live_coaching_enabled=False)


def percentile(values,share):
    if not values:return None
    a=sorted(values);return a[min(len(a)-1,max(0,math.ceil(share*len(a))-1))]


def stats(values):
    return dict(count=len(values),median=median(values) if values else None,
                p95=percentile(values,.95),maximum=max(values) if values else None)


def analyse(path):
    path=Path(path).resolve();before=path.stat()
    if before.st_size>MAX_BYTES:raise ValueError('기록 크기가 검사 제한을 넘습니다.')
    counters=Counter();exclusions=Counter();deltas=[];receive=[];ages=[];beta=[];directions=Counter();signs=Counter()
    wheels={p:Counter() for p in POSITIONS};sessions=set();identities=set();laps=set();previous={}
    load_states=Counter();sliding_states=Counter()
    header=None;footer=None;count=0;sha=hashlib.sha256();last_sequence=None;body_present=0;wheel_present=0
    with path.open('rb') as stream:
        for index in range(MAX_ROWS+1):
            line=stream.readline(1024*1024+1)
            if not line:break
            if index>=MAX_ROWS or len(line)>1024*1024:raise ValueError('기록의 행 또는 크기 제한을 넘습니다.')
            sha.update(line);row=json.loads(line)
            if not isinstance(row,dict) or row.get('schema_version')!=3:raise ValueError('지원하는 LMU 진단 기록 형식이 아닙니다.')
            if header is None:
                header=row
                if row.get('type')!='LIFECYCLE' or row.get('reason_code')!='STARTED' or row.get('capture_profile')!='slip-test':
                    raise ValueError('슬립 전용 테스트 기록이 아닙니다. 일반 진단 기록에는 필수 값이 없습니다.')
                continue
            if row.get('type')=='LIFECYCLE':footer=row;continue
            if row.get('type')!='SNAPSHOT':raise ValueError('알 수 없는 기록 행입니다.')
            if footer is not None:raise ValueError('종료 뒤에 표본이 추가된 기록입니다.')
            sequence=row.get('sequence')
            if type(sequence) is not int or last_sequence is not None and sequence!=last_sequence+1:
                raise ValueError('기록 표본 순서가 누락되거나 역행했습니다.')
            last_sequence=sequence;count+=1
            snapshot=row.get('snapshot');snapshot=snapshot if isinstance(snapshot,dict) else {}
            identity=snapshot.get('slip_test_identity') or {}
            if not identity_matches(identity):exclusions['WRONG_OR_UNKNOWN_CAR_TRACK']+=1
            identities.add((identity.get('track_path'),identity.get('car_path')))
            obs=snapshot.get('slip_observation');obs=obs if isinstance(obs,dict) else {}
            if obs.get('source')!='LMU_PYTHON':exclusions['SOURCE_UNAVAILABLE']+=1;continue
            if any(obs.get(k) is not False for k in ('axis_verified','origin_verified','wheel_coordinates_verified','live_validated','coaching_eligible')):
                exclusions['UNEXPECTED_VALIDATION_STATE']+=1
            source=obs.get('source_session_key');player=obs.get('player_id')
            if (not isinstance(source,str) or len(source)!=64 or any(c not in '0123456789abcdef' for c in source)
                    or type(player) is not int or not 0<=player<=65535):
                exclusions['SOURCE_ID_MISSING']+=1;continue
            key=(source,player);sessions.add(key)
            stamp=obs.get('timestamp_s');telemetry=obs.get('telemetry_timestamp_s');clocks=obs.get('channel_timestamps_s') or {}
            if not finite(stamp) or stamp!=telemetry or clocks.get('telemetry')!=stamp:
                exclusions['SOURCE_CLOCK_MISSING_OR_MIXED']+=1;continue
            scoring=clocks.get('scoring');age=stamp-scoring if finite(scoring) else None
            if age is not None:ages.append(age)
            if age is None or not 0<=age<=.25:exclusions['SCORING_STALE_OR_MISSING']+=1
            current=row.get('observed_elapsed_s')
            old=previous.get(key)
            duplicate=old is not None and stamp==old[0]
            if duplicate:counters['scoring_only_or_duplicate_rows']+=1
            else:
                counters['unique_telemetry_rows']+=1
                if old is not None:
                    dt=stamp-old[0]
                    if not finite(dt) or dt<=0:exclusions['SOURCE_CLOCK_REWOUND']+=1
                    else:
                        deltas.append(dt)
                        if dt>.25:exclusions['SOURCE_GAP_OVER_250MS']+=1
                    if finite(current) and finite(old[1]):
                        gap=current-old[1]
                        if not finite(gap) or gap<0:exclusions['RECEIVE_CLOCK_REWOUND']+=1
                        else:
                            receive.append(gap)
                            if gap>.25:exclusions['RECEIVE_GAP_OVER_250MS']+=1
                previous[key]=(stamp,current)
            body=all(finite(obs.get(k)) for k in ('vx_mps','vy_mps','yaw_left_radps'))
            body_present+=body
            if not body:exclusions['BODY_CHANNEL_MISSING']+=1
            rows=obs.get('wheels');complete=isinstance(rows,list) and len(rows)==4
            quality=wheel_quality(rows)
            load_states[quality['load_state']]+=1;sliding_states[quality['sliding_fraction_state']]+=1
            for p,w in zip(POSITIONS,rows if complete else [None]*4):
                if not isinstance(w,dict) or w.get('position')!=p:
                    wheels[p]['missing']+=1;complete=False;continue
                good=all(finite(w.get(k)) for k in ('longitudinal_ground_mps','lateral_ground_mps','load_n'))
                wheels[p]['present' if good else 'missing']+=1;complete=complete and good
                if w.get('timestamp_s')!=stamp:exclusions['WHEEL_CLOCK_MIXED']+=1
                if not finite(w.get('load_n')):exclusions['WHEEL_LOAD_MISSING']+=1
                elif w['load_n']<0:exclusions['WHEEL_LOAD_INVALID']+=1
                elif w['load_n']==0:exclusions['WHEEL_LOAD_ZERO_UNCONFIRMED']+=1
                if w.get('flat') is not False or w.get('detached') is not False:exclusions['WHEEL_DAMAGE_OR_UNKNOWN']+=1
            wheel_present+=complete
            if obs.get('realtime') is not True or obs.get('paused') is not False or obs.get('control_code')!=0:
                exclusions['NOT_CONFIRMED_PLAYER_DRIVING']+=1
            if snapshot.get('in_pits') is True:exclusions['PIT_SAMPLE']+=1
            if obs.get('lap_invalidated') is not False:exclusions['LAP_INVALID_OR_UNKNOWN']+=1
            if obs.get('overheating') is not False or obs.get('parts_detached') is not False:exclusions['BODY_DAMAGE_OR_UNKNOWN']+=1
            impact=obs.get('last_impact_et_raw')
            if impact is None:exclusions['IMPACT_CHANNEL_MISSING']+=1
            elif impact>0 and stamp-impact<5:exclusions['RECENT_IMPACT']+=1
            lap=obs.get('scoring_lap_number')
            if type(lap) is int:laps.add((key,lap))
            if body and not duplicate and obs['vx_mps']>=15 and snapshot.get('in_pits') is False:
                angle=math.degrees(math.atan2(obs['vy_mps'],obs['vx_mps']))
                beta.append(angle)
                steer=snapshot.get('steering_ratio');yaw=obs['yaw_left_radps']
                direction='straight' if abs(yaw)<.03 else 'left' if yaw>0 else 'right'
                directions[direction]+=1
                if finite(steer) and abs(steer)>=.03 and abs(yaw)>=.05:
                    signs['steering_yaw_same_expected_turn' if steer*yaw<0 else 'steering_yaw_opposed_turn']+=1
    after=path.stat()
    if (after.st_size,after.st_mtime_ns)!=(before.st_size,before.st_mtime_ns):raise ValueError('검사 중 기록이 바뀌었습니다. 수집을 종료한 뒤 검사하세요.')
    if footer is None:raise ValueError('기록 종료가 확인되지 않습니다. 먼저 테스트 종료를 실행하세요.')
    if count==0:raise ValueError('주행 표본이 없습니다. 앱의 LMU 연결부터 확인하세요.')
    if len(sessions)>1:exclusions['SOURCE_SESSION_OR_PLAYER_CHANGED']+=1
    presence=body_present>0 and wheel_present>0
    return dict(format='lmu-slip-source-review',version=2,state='REVIEW_REQUIRED' if presence else 'SOURCE_MISSING',
        file=str(path),sha256=sha.hexdigest(),size=before.st_size,mtime_ns=before.st_mtime_ns,
        plan='Monza / BMW M4 LMGT3',source_frames=count,body_present_rows=body_present,wheel_present_rows=wheel_present,
        counts=dict(counters),exclusions=dict(exclusions),wheels={p:dict(v) for p,v in wheels.items()},
        capture_payload=header.get('capture_payload','full-frame-v1'),
        wheel_load_state_counts=dict(load_states),wheel_sliding_fraction_state_counts=dict(sliding_states),
        source_readiness=dict(body_observation='AVAILABLE' if beta else 'INSUFFICIENT_MOVING_SOURCE',
            wheel_contact='POSITIVE_LOAD_OBSERVED_UNVERIFIED' if load_states.get('POSITIVE_OBSERVED',0)==count else 'UNCONFIRMED',
            physical_validation='REQUIRED',live_coaching_enabled=False),
        source_dt_s=stats(deltas),receive_dt_s=stats(receive),scoring_age_s=stats(ages),
        observed_hz=1/median(deltas) if deltas and median(deltas)>0 else None,
        diagnostic_body_beta_deg=stats(beta),directions=dict(directions),steering_yaw_signs=dict(signs),
        source_sessions=len(sessions),lap_numbers_observed=len(laps),identities=[list(x) for x in sorted(identities,key=str)],
        end_reason=footer.get('reason_code'),physical_origin_verified=False,wheel_coordinates_verified=False,
        axis_verified=False,live_coaching_enabled=False,activation_eligible=False,
        note='Counts describe overlapping diagnostic reasons, not independent incidents or valid complete laps.')


def stop(*,api=request,folder=HOME):
    folder=Path(folder)
    active=json.loads((folder/'active.json').read_text(encoding='utf-8'))
    receipt_file=Path(active['receipt']);receipt=json.loads(receipt_file.read_text(encoding='utf-8'))
    current=api('/api/lmu/live/journal')
    if current.get('profile')!='slip-test' or current.get('path')!=receipt.get('path'):
        raise ValueError('현재 앱의 기록이 이 테스트 시작 기록과 다릅니다. 다른 기록을 중지하지 않았습니다.')
    ended=api('/api/lmu/live/journal/stop',{'expected_profile':'slip-test','expected_path':receipt['path']})
    if ended.get('recording') is not False:raise ValueError('기록 종료가 확인되지 않았습니다.')
    receipt.update(state='STOPPED',end_reason=ended.get('reason'))
    write_json(receipt_file,receipt)
    result=analyse(receipt['path'])
    result['preparation']=receipt.get('preparation')
    output=folder/'reports'/f'{Path(receipt["path"]).stem}-{uuid.uuid4().hex[:8]}.json'
    write_json(output,result,exclusive=True)
    return dict(state=result['state'],path=receipt['path'],report=str(output),source_frames=result['source_frames'],
                body_present_rows=result['body_present_rows'],wheel_present_rows=result['wheel_present_rows'],
                observed_hz=result['observed_hz'],live_coaching_enabled=False)


def main(argv=None):
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser(description='몬자 / BMW M4 LMGT3 슬립 테스트 준비·시작·종료·검사')
    parser.add_argument('action',choices=('prepare','start','status','stop','check'))
    parser.add_argument('--file',type=Path,help='종료된 슬립 전용 JSONL을 읽기 전용 검사')
    args=parser.parse_args(argv)
    try:
        if args.action=='prepare':result=prepare()
        elif args.action=='start':result=start()
        elif args.action=='status':result=request('/api/lmu/live/journal')
        elif args.action=='stop':result=stop()
        else:
            if args.file is None:parser.error('check에는 --file이 필요합니다.')
            result=analyse(args.file)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        if args.action=='start':
            print('테스트 기록을 시작했습니다. 피트 출발 뒤 정상 timed lap 3회를 주행하세요. 최대 15분입니다.')
            if result.get('warnings'):
                print('바퀴 하중/접촉값은 아직 확인되지 않았습니다. 원본 관측을 기록하며 타이어 물리 판정에는 사용하지 않습니다.')
            print('주행을 마치면 LMU 슬립 테스트 종료.bat을 실행하세요. 창을 닫아도 기록은 계속됩니다.')
        return 0 if result.get('state') not in ('FIELDS_MISSING','SOURCE_MISSING') else 1
    except (OSError,ValueError,KeyError,RuntimeError) as exc:
        print(f'LMU 슬립 테스트: {exc}')
        return 1


if __name__=='__main__':raise SystemExit(main())
