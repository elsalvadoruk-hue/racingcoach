"""LMU-only bounded observation producer and worker analysis; no SDK or file I/O."""
from __future__ import annotations
from bisect import bisect_right
from collections import deque
from dataclasses import dataclass
import json
import re
from statistics import median

import numpy as np
from corner_events import RawLap, corner_events
from driving_observations import windows
from slip_analysis import corner_summary
from slip_angle import body_angles, gap_limit, stable_direction
from slip_history import CHECKS, NUMERIC, clean_pass, digest, finite
from slip_inputs import SlipTrace
from slip_lmu_inputs import POSITIONS
from slip_live_passes import LiveSlipAttempt, VERSION as SHARED_VERSION, corner_key
from slip_pass_adapter import _window
from slip_measurements import VERSION as MEASUREMENT_VERSION, measure_inputs

VERSION='slip_lmu_observation_v2'
MAX_SAMPLES=4096
MAX_SCORING_AGE_S=.25
MAX_LOCAL_GAP_S=.25
SOURCE_BASIS='lmu_sdk_body_beta_v1'


@dataclass(frozen=True)
class LmuSlipWindow:
    run_id: str
    session: str
    lap: int
    frames: tuple
    corner: dict
    window: dict
    identity: dict
    method: str
    nominal_hz: float | None
    track_length_m: float
    reason_codes: tuple
    kind: str='outcome'
    exit_at: float | None=None
    generation: int=0
    finished_at: float | None=None
    practical_stint_id: str | None=None
    final_corner: dict | None=None


def wheel_reasons(obs):
    reasons=[]
    rows=obs.get('wheels')
    if not isinstance(rows,(tuple,list)) or len(rows)!=4:return ['WHEEL_FIELDS_MISSING']
    for name,row in zip(POSITIONS,rows):
        if not isinstance(row,dict) or row.get('position')!=name:return ['WHEEL_FIELDS_MISSING']
        if any(finite(row.get(k)) is None for k in ('longitudinal_ground_mps','lateral_ground_mps','load_n')):
            reasons.append('WHEEL_FIELDS_MISSING')
        elif row['load_n']<0:reasons.append('WHEEL_LOAD_INVALID')
        elif row['load_n']==0:reasons.append('WHEEL_LOAD_ZERO_UNCONFIRMED')
        if row.get('flat') is not False:reasons.append('WHEEL_FLAT_OR_UNKNOWN')
        if row.get('detached') is not False:reasons.append('WHEEL_DETACHED_OR_UNKNOWN')
        if finite(row.get('timestamp_s'))!=finite(obs.get('timestamp_s')):reasons.append('WHEEL_MIXED_CLOCK')
    if obs.get('wheel_coordinates_verified') is not True:reasons.append('WHEEL_COORDINATES_UNVERIFIED')
    return sorted(set(reasons))


class SlipLmuPassProducer:
    def __init__(self):
        self.generation=0;self.reset()

    def reset(self):
        self.generation+=1;self.run_id=None;self.session=None;self.key=None
        self.frames=deque(maxlen=MAX_SAMPLES);self.previous=None;self.last_lap=None
        self.anchors={};self.invalidated=set();self.blocked=False;self.paused=False
        self.cadence=[];self.nominal_hz=None;self.cursor=0;self.exit_times={}
        self.emitted=self.dropped=self.duplicates=0;self.last_reasons=[]
        self.identity={};self.source_key=None;self.player_id=None;self.length=None
        self.last_source=None
        self.setup=None;self.lap_started=False;self.lap_clean=False;self.lap_reasons=set()
        self.practical_stint_id=None;self.practical_stint_serial=0;self.pending_attempts=[]
        self.last_impact=None;self.impact_lap=None
        self.gap_counts=dict(total=0,local=0,lap=0);self.gap_recent=deque(maxlen=8);self.gap_max_s=0.
        self.config_reasons=['SOURCE_NOT_CONFIGURED'];self.method='body_beta_v1'

    def configure(self,identity,run_id,corners,length,*,setup=None,source_key=None,player_id=None,
                  preferred_method='body_beta_v1'):
        self.reset()
        valid_identity=isinstance(identity,dict) and len(identity)<=32 and all(
            isinstance(k,str) and len(k)<=96 and (v is None or type(v) is bool or finite(v) is not None
            or isinstance(v,str) and len(v)<=256) for k,v in identity.items())
        # Match the existing comparison identity. The live session also carries
        # names, class and session_num; those are not model identity fields.
        identity={key:value if isinstance(value,str) and len(value)<=256 else
                  str(value) if type(value) is int else None for key,value in
                  ((key,identity.get(key)) for key in
                   ('game','car_path','car_id','track_path','track_id','track_config'))} if valid_identity else {}
        self.run_id=run_id if isinstance(run_id,str) and 0<len(run_id)<=128 else None
        self.identity=identity
        self.source_key=source_key;self.player_id=player_id;self.length=finite(length)
        self.session=digest([VERSION,self.run_id,str(source_key)[:64],str(player_id)[:16],identity])
        self.key=self.session;self.method=preferred_method if preferred_method=='wheel_pair_mean_v1' else 'body_beta_v1'
        self.corners={};self.config_reasons=[]
        if self.run_id is None:self.config_reasons.append('RUN_ID_INVALID')
        if not valid_identity:self.config_reasons.append('IDENTITY_INVALID')
        if identity.get('game')!='lmu':self.config_reasons.append('SOURCE_UNSUPPORTED')
        if not isinstance(source_key,str) or len(source_key)!=64:self.config_reasons.append('SOURCE_SESSION_UNVERIFIED')
        if type(player_id) is not int or not 0<=player_id<=65535:self.config_reasons.append('PLAYER_ID_UNVERIFIED')
        if self.length is None or not 0<self.length<=100000:self.config_reasons.append('TRACK_LENGTH_MISSING')
        conflicts=set()
        for row in corners if isinstance(corners,(list,tuple)) and len(corners)<=128 else ():
            if not isinstance(row,dict):continue
            values=[finite(row.get(k)) for k in ('entry_pct','apex_pct','exit_pct')]
            name=row.get('id')
            if not isinstance(name,(str,int)) or isinstance(name,bool) or not 0<len(str(name))<=96:continue
            if any(v is None for v in values) or not 0<=values[0]<values[1]<values[2]<=1:continue
            clean=dict(id=str(name),entry_pct=values[0],apex_pct=values[1],exit_pct=values[2])
            if str(name) in self.corners and self.corners[str(name)]!=clean:conflicts.add(str(name))
            self.corners[str(name)]=clean
        self.corners={k:v for k,v in self.corners.items() if k not in conflicts}
        self.windows=windows(list(self.corners.values()),self.length) if self.length and 0<self.length<=100000 else []
        self.definitions=self.windows
        self.events=sorted((end,i,kind) for i,w in enumerate(self.windows)
                           for end,kind in (((self.corners[w['members'][0]]['exit_pct'],'exit'),(w['end_pct'],'outcome'))
                                           if w['kind']=='corner' else ((w['end_pct'],'outcome'),)))
        self.ends=[e[0] for e in self.events]
        if not self.windows:self.config_reasons.append('CORNER_DEFINITIONS_MISSING')
        try:
            text=json.dumps(setup,allow_nan=False) if isinstance(setup,dict) and setup else None
            self.setup=json.loads(text) if text and len(text)<=256000 else None
        except (TypeError,ValueError,OverflowError,RecursionError):self.setup=None
        self._split_practical_stint()
        self.last_reasons=list(self.config_reasons)

    def _split_practical_stint(self):
        self.practical_stint_serial+=1
        self.practical_stint_id=digest(['lmu_observed_continuity_v1',self.key,self.generation,self.practical_stint_serial])

    def _local_gap(self,previous,frame):
        """Observed-state continuity only; unknown full setup stays unknown.

        This LMU practical profile does not attest unchanged unobserved setup.
        An actually supplied fingerprint must remain identical, including loss.
        The hole remains invalid inside every intersecting measurement window.
        """
        rejected=set();dt=frame['session_time']-previous['session_time']
        receipt=frame['received_at']-previous['received_at'] if frame['received_at'] is not None and previous['received_at'] is not None else None
        if not 0<dt<=MAX_LOCAL_GAP_S+1e-9 or receipt is None or not 0<receipt<=MAX_LOCAL_GAP_S+1e-9:
            rejected.add('GAP_DURATION_OR_RECEIPT_LIMIT')
        if frame['lap_number']!=previous['lap_number']:rejected.add('GAP_LAP_BOUNDARY')
        if (set(frame['practical_reasons'])-{'SOURCE_SAMPLE_GAP','LOW_SPEED'}
                or set(previous['practical_reasons'])-{'LOW_SPEED'}):rejected.add('GAP_SOURCE_STATE_UNVERIFIED_OR_CHANGED')
        if frame['setup_fingerprint']!=previous['setup_fingerprint']:rejected.add('GAP_SETUP_UNVERIFIED_OR_CHANGED')
        if (frame['compound'] is None or frame['compound']!=previous['compound']
                or any(frame[k] is None or previous[k] is None or frame[k]!=previous[k]
                       for k in ('brake_bias','abs_setting','tc_setting'))):
            rejected.add('GAP_TIRE_OR_CONTROLS_CHANGED_OR_UNKNOWN')
        return not rejected,sorted(rejected)

    def _finish_windows(self,frame,lap,reasons,*,limit=8):
        jobs=[]
        while self.cursor<len(self.events) and self.events[self.cursor][0]<=frame['distance_pct']:
            _,index,kind=self.events[self.cursor];self.cursor+=1
            window=self.windows[index];corner=self.corners[window['members'][0]]
            final=self.corners[window['members'][-1]]
            if kind=='exit':self.exit_times[corner['id']]=frame['occurred_at']
            if kind=='outcome':self.pending_attempts.append(LiveSlipAttempt(self.run_id,self.generation,
                self.session,lap,corner_key(corner,window),digest([SHARED_VERSION,window]),
                self.practical_stint_id,frame['session_time']))
            if len(jobs)>=limit:self.dropped+=1;continue
            selected=[f for f in self.frames if window['start_pct']<=f['distance_pct']<=frame['distance_pct']]
            bracket=next((f for f in reversed(self.frames) if f['distance_pct']<window['start_pct']),None)
            if bracket is not None:selected.insert(0,bracket)
            why=set(self.lap_reasons)|(set(reasons)-{'SOURCE_SAMPLE_GAP'})|{'LAP_NOT_COMPLETED'}
            if not self.lap_started:why.add('LAP_PARTIAL')
            if len({f['method'] for f in selected})>1:why.add('METHOD_CHANGED_DURING_PASS')
            if len(selected)<2 or selected[0]['distance_pct']>window['start_pct']:why.add('WINDOW_PARTIAL')
            jobs.append(LmuSlipWindow(self.run_id,self.session,lap,tuple(selected),corner,window,
                self.identity,selected[0]['method'] if selected else self.method,self.nominal_hz,self.length,
                tuple(sorted(why)),kind,self.exit_times.get(final['id']),self.generation,
                frame['occurred_at'],self.practical_stint_id,final))
        return jobs

    def pause(self,reason):
        if self.paused or self.key is None:return None
        self.paused=True;self.previous=None;self.frames.clear();self.exit_times.clear()
        self._split_practical_stint();self.lap_started=self.lap_clean=False;self.lap_reasons.add('SOURCE_PAUSED')
        invalid=((self.session,self.last_lap),) if self.last_lap is not None else ()
        self.last_reasons=['SOURCE_PAUSED']
        return dict(jobs=(),invalidate_laps=invalid,completed_laps=())

    def _invalidations(self,obs):
        """Use native lap-start anchors; ambiguous boundary flags revoke both candidates."""
        laps=set()
        if obs.get('lap_invalidated') is True:
            for key in ('telemetry_lap_start_s','scoring_lap_start_s'):
                anchor=finite(obs.get(key))
                if anchor in self.anchors:laps.add(self.anchors[anchor])
            if not laps and self.last_lap is not None:laps.add(self.last_lap)
        if type(obs.get('count_lap_flag')) is int and obs.get('count_lap_flag') in (0,1):
            anchor=finite(obs.get('scoring_lap_start_s'))
            if anchor in self.anchors:laps.add(self.anchors[anchor])
        self.invalidated.update(laps);self.invalidated=set(sorted(self.invalidated)[-256:])
        return tuple((self.session,lap) for lap in sorted(laps))

    def ingest(self,sample,*,now,occurred_at=None):
        result=dict(jobs=(),invalidate_laps=(),completed_laps=(),attempts=())
        self.pending_attempts=[]
        obs=sample.get('slip_observation') if isinstance(sample,dict) else None
        self.last_source=obs.get('source') if isinstance(obs,dict) and obs.get('source') in (
            'LMU_PYTHON','LMU_NATIVE','LMU_REPLAY','LMU_DUCKDB') else 'UNKNOWN'
        if not isinstance(obs,dict) or obs.get('source')!='LMU_PYTHON':
            paused=self.pause('NATIVE_SLIP_UNAVAILABLE')
            self.last_reasons=['RECORDED_SOURCE_NOT_LIVE' if self.last_source in ('LMU_REPLAY','LMU_DUCKDB') else 'NATIVE_SLIP_UNAVAILABLE']
            return paused or result
        if (obs.get('source_session_key')!=self.source_key or obs.get('player_id')!=self.player_id
                or obs.get('session_epoch')!=self.run_id):
            paused=self.pause('SOURCE_SESSION_OR_PLAYER_CHANGED')
            self.last_reasons=['SOURCE_SESSION_OR_PLAYER_CHANGED'];self.blocked=True;return paused or result
        result['invalidate_laps']=self._invalidations(obs)
        if self.config_reasons or self.blocked:
            self.last_reasons=list(self.config_reasons or ['SOURCE_RESET']);return result
        stamp,pct,received,wall=(finite(v) for v in (sample.get('session_time'),sample.get('distance_pct'),
                                                   obs.get('received_monotonic_s'),occurred_at))
        lap=sample.get('lap_number');previous=self.previous
        if stamp is None or stamp<0 or pct is None or not 0<=pct<=1 or type(lap) is not int or not 0<=lap<=100000:
            if previous is not None:
                result['invalidate_laps']=tuple(set(result['invalidate_laps'])|{(self.session,previous['lap_number'])})
            self.frames.clear();self.previous=None;self.exit_times.clear()
            self.lap_started=self.lap_clean=False;self.lap_reasons.add('SOURCE_POSITION_INVALID')
            self._split_practical_stint();self.last_reasons=['SOURCE_POSITION_INVALID'];return result
        changed_duplicate=bool(previous and stamp==previous['session_time'] and any(
            finite(obs.get(key))!=previous[key] for key in ('vx_mps','vy_mps','yaw_left_radps')))
        receipt_rewind=bool(previous and received is not None and previous['received_at'] is not None
                            and received<previous['received_at'])
        if changed_duplicate or receipt_rewind:
            self._split_practical_stint()
            self.blocked=True;self.last_reasons=['SOURCE_RESET'];self.frames.clear()
            result['invalidate_laps']=tuple(set(result['invalidate_laps'])|{(self.session,previous['lap_number'])})
            return result
        # Scoring-only updates retain the exact telemetry time but still revoke.
        if previous and stamp==previous['session_time']:
            clocks=obs.get('channel_timestamps_s');clocks=clocks if isinstance(clocks,dict) else {}
            scoring=finite(clocks.get('scoring'));impact=finite(obs.get('last_impact_et_raw'))
            if (obs.get('realtime') is not True or obs.get('paused') is not False or type(obs.get('control_code')) is not int
                    or obs.get('control_code')!=0 or sample.get('on_track') is not True
                    or sample.get('on_pit_road') is not False or sample.get('is_replay') is not False
                    or obs.get('overheating') is not False or obs.get('parts_detached') is not False
                    or scoring is None or not 0<=stamp-scoring<=MAX_SCORING_AGE_S
                    or impact is None or impact<0 or impact>stamp or impact!=self.last_impact):
                paused=self.pause('UNKNOWN')
                if paused is not None:
                    paused['invalidate_laps']=tuple(sorted(set(paused['invalidate_laps'])|set(result['invalidate_laps'])))
                    return paused
            self.duplicates+=1;return result
        if previous and (stamp<previous['session_time'] or lap<previous['lap_number']):
            self._split_practical_stint()
            self.blocked=True;self.last_reasons=['SOURCE_RESET'];self.frames.clear()
            result['invalidate_laps']=tuple(set(result['invalidate_laps'])|{(self.session,previous['lap_number'])});return result
        reasons=[]
        clocks=obs.get('channel_timestamps_s')
        clocks=clocks if isinstance(clocks,dict) else {}
        if (type(obs.get('source_contract_version')) is not int or obs.get('source_contract_version')!=1 or obs.get('coordinate_version')!='lmu_forward_left_v1'
                or finite(obs.get('timestamp_s'))!=stamp or finite(clocks.get('telemetry'))!=stamp):reasons.append('MIXED_CLOCK')
        if received is None or finite(now) is None or not 0<=now-received<1:reasons.append('SOURCE_RECEIPT_UNVERIFIED')
        scoring=finite(clocks.get('scoring'))
        if scoring is None or not 0<=stamp-scoring<=MAX_SCORING_AGE_S:reasons.append('SCORING_STALE_OR_UNKNOWN')
        if finite(clocks.get('warning'))!=stamp:reasons.append('WARNING_STALE_OR_UNKNOWN')
        if obs.get('realtime') is not True or obs.get('paused') is not False or type(obs.get('control_code')) is not int or obs.get('control_code')!=0:
            reasons.append('NOT_CURRENT_TRACK_DRIVING')
        if sample.get('on_track') is not True or sample.get('on_pit_road') is not False or sample.get('is_replay') is not False:
            reasons.append('NOT_CURRENT_TRACK_DRIVING')
        vx,vy,yaw=(finite(obs.get(k)) for k in ('vx_mps','vy_mps','yaw_left_radps'))
        if vx is None or vy is None or yaw is None:reasons.append('NONFINITE_INPUT')
        elif vx<15:reasons.append('REVERSE' if vx<0 else 'LOW_SPEED')
        damage=[]
        if obs.get('overheating') is not False or obs.get('parts_detached') is not False:damage.append('DAMAGE_OR_WARNING_UNVERIFIED')
        impact=finite(obs.get('last_impact_et_raw'))
        if impact is None or impact<0:damage.append('IMPACT_STATE_UNVERIFIED')
        elif impact>0:damage.append('RECORDED_IMPACT_UNVERIFIED')
        if obs.get('lap_invalidated') is not False or type(obs.get('count_lap_flag')) is not int or obs.get('count_lap_flag')!=2:damage.append('LAP_VERDICT_UNVERIFIED')
        wheel=wheel_reasons(obs)
        if finite(clocks.get('wheel'))!=stamp:wheel.append('WHEEL_MIXED_CLOCK')
        method=self.method
        if method=='wheel_pair_mean_v1' and wheel:
            reasons.append('METHOD_CHANGED_DURING_PASS');self.method='body_beta_v1'
        rollover=bool(previous and lap==previous['lap_number']+1 and previous['distance_pct']>.9 and pct<.1)
        if previous and lap!=previous['lap_number']:
            if not rollover:
                reasons.append('LAP_TRANSITION_INVALID')
                result['invalidate_laps']=tuple(set(result['invalidate_laps'])|{
                    (self.session,previous['lap_number']),(self.session,lap)})
                self.cursor=bisect_right(self.ends,pct)
        elif previous and pct<previous['distance_pct']:
            reasons.append('DISTANCE_RESET');self.frames.clear();self.exit_times.clear()
            result['invalidate_laps']=tuple(set(result['invalidate_laps'])|{(self.session,lap)})
        if previous:
            dt=stamp-previous['session_time']
            if self.nominal_hz is None and 0<dt<=.1:
                self.cadence.append(dt)
                if len(self.cadence)==16:self.nominal_hz=1/median(self.cadence)
            limit=gap_limit(self.nominal_hz) if self.nominal_hz and 10<=self.nominal_hz<=1000 else .1
            if dt>limit+1e-8:reasons.append('SOURCE_SAMPLE_GAP')
            if (pct-previous['distance_pct']+(1 if rollover else 0))*self.length>25.+1e-8:reasons.append('SOURCE_DISTANCE_GAP')
            if received is not None and previous['received_at'] is not None and received-previous['received_at']>MAX_LOCAL_GAP_S+1e-9:
                reasons.append('SOURCE_RECEIPT_GAP')
        compounds=(obs.get('front_compound'),obs.get('rear_compound'))
        compound=compounds[0] if all(type(v) is int for v in compounds) and compounds[0]==compounds[1] else None
        if compound is None:damage.append('COMPOUND_AXLES_MISMATCH_OR_UNKNOWN')
        frame={key:finite(sample.get(key)) for key in ('speed_mps','brake','throttle','steering_rad','fuel_l','track_temp_c','track_wetness','brake_bias','abs_setting','tc_setting')}
        ages=obs.get('channel_ages_s')
        ages=ages if isinstance(ages,dict) else {}
        frame.update(session_time=stamp,distance_pct=pct,lap_number=lap,occurred_at=wall,received_at=received,vx_mps=vx,vy_mps=vy,
                     yaw_left_radps=yaw,compound=compound,method=method,reason_codes=tuple(sorted(set(reasons+damage))),
                     measurement_valid=not reasons,wheel_reason_codes=tuple(sorted(set(wheel))),
                     native_conditions=dict(front_compound=compounds[0],rear_compound=compounds[1],
                         overheating=obs.get('overheating'),parts_detached=obs.get('parts_detached'),last_impact_et_raw=impact),
                     source_times={k:finite(clocks.get(k)) for k in ('telemetry','scoring','warning','wheel')},
                     source_ages={k:finite(ages.get(k)) for k in ('telemetry','scoring','warning','wheel')})
        fingerprint=sample.get('setup_fingerprint')
        frame['setup_fingerprint']=(fingerprint if isinstance(fingerprint,str) and re.fullmatch('[0-9a-f]{24}|[0-9a-f]{64}',fingerprint)
                                    else digest(self.setup) if self.setup is not None else None)
        frame['traffic_context']=sample.get('traffic_context') if sample.get('traffic_context') in ('SOLO','TRAFFIC_PRESENT') else 'UNKNOWN'
        practical_damage=[r for r in damage if r not in ('RECORDED_IMPACT_UNVERIFIED','COMPOUND_AXLES_MISMATCH_OR_UNKNOWN')]
        practical_damage.extend(r for r in wheel if r in ('WHEEL_FLAT_OR_UNKNOWN','WHEEL_DETACHED_OR_UNKNOWN'))
        impact_changed=False
        if impact is None or impact<0 or impact>stamp:
            if 'IMPACT_STATE_UNVERIFIED' not in practical_damage:practical_damage.append('IMPACT_STATE_UNVERIFIED')
        else:
            if self.last_impact is None:
                self.impact_lap=lap if impact>0 else None
            elif impact!=self.last_impact:
                impact_changed=True;self.impact_lap=lap
                practical_damage.append('IMPACT_EVENT' if impact>self.last_impact else 'IMPACT_COUNTER_RESET')
            if impact>0 and (self.impact_lap is None or lap<=self.impact_lap):
                practical_damage.append('IMPACT_LAP_UNVERIFIED')
            self.last_impact=impact
        frame['practical_reasons']=tuple(sorted(set(reasons+practical_damage)))
        local_gap=False
        if previous is not None:
            if 'SOURCE_SAMPLE_GAP' in reasons:
                local_gap,rejected=self._local_gap(previous,frame)
                self.gap_counts['total']+=1;self.gap_counts['local' if local_gap else 'lap']+=1
                self.gap_max_s=max(self.gap_max_s,stamp-previous['session_time'])
                self.gap_recent.append(dict(scope='window' if local_gap else 'lap',dt_s=stamp-previous['session_time'],
                    receipt_dt_s=received-previous['received_at'] if received is not None and previous['received_at'] is not None else None,
                    previous_lap=previous['lap_number'],lap=lap,reason_codes=rejected))
            if (sample.get('on_pit_road')!=previous.get('on_pit_road')
                    or frame['setup_fingerprint']!=previous['setup_fingerprint']
                    or frame['compound']!=previous['compound']
                    or any(frame[k]!=previous[k] for k in ('brake_bias','abs_setting','tc_setting'))
                    or impact_changed or 'SOURCE_SAMPLE_GAP' in reasons and not local_gap
                    or any(r in reasons for r in ('DISTANCE_RESET','SOURCE_DISTANCE_GAP','SOURCE_RECEIPT_GAP','LAP_TRANSITION_INVALID'))):
                self._split_practical_stint()
        frame['on_pit_road']=sample.get('on_pit_road') if type(sample.get('on_pit_road')) is bool else None
        frame['practical_stint_id']=self.practical_stint_id
        traversal=[r for r in frame['practical_reasons'] if r!='LOW_SPEED' and not (r=='SOURCE_SAMPLE_GAP' and local_gap)]
        invalid=set(result['invalidate_laps'])
        if traversal:
            self.lap_clean=False;invalid.add((self.session,lap))
            if previous is not None:invalid.add((self.session,previous['lap_number']))
        prior_jobs=[]
        if rollover:
            crossing=dict(frame,distance_pct=1+pct,source_distance_pct=pct,source_lap=lap)
            self.frames.append(crossing)
            prior_jobs=self._finish_windows(crossing,previous['lap_number'],traversal)
            if self.lap_started and self.lap_clean and not traversal and previous['lap_number'] not in self.invalidated:
                result['completed_laps']=((self.session,previous['lap_number']),)
            self.frames.clear();self.exit_times.clear();self.cursor=0
            self.lap_started=self.lap_clean=not traversal;self.lap_reasons=set(traversal)
        elif previous is None:
            self.lap_started=self.lap_clean=False;self.lap_reasons={'LAP_PARTIAL'}
        self.lap_reasons.update(traversal)
        anchor=finite(obs.get('telemetry_lap_start_s'))
        if anchor is not None:self.anchors[anchor]=lap
        if len(self.anchors)>256:self.anchors=dict(sorted(self.anchors.items())[-256:])
        self.last_lap=lap;self.paused=False
        if previous is None:self.cursor=bisect_right(self.ends,pct)
        if len(self.frames)==MAX_SAMPLES:self.dropped+=1
        self.frames.append(frame);self.previous=frame
        native_invalid=self._invalidations(obs)
        result['invalidate_laps']=tuple(sorted(invalid|set(native_invalid)|set(
            (self.session,n) for n in self.invalidated if n==lap)))
        # Invalidation is source-owned and survives any worker queue drop.
        if traversal:
            result['invalidate_laps']=tuple(sorted(set(result['invalidate_laps'])|{(self.session,lap)}))
        jobs=prior_jobs+self._finish_windows(frame,lap,traversal,limit=max(0,8-len(prior_jobs)))
        self.emitted+=len(jobs)
        self.last_reasons=sorted(set(reasons+damage+wheel))
        result['jobs']=tuple(jobs);result['attempts']=tuple(self.pending_attempts);return result

    def status(self):
        return dict(mode='LMU_SHADOW',source=self.last_source,generation=self.generation,buffered=len(self.frames),
                    emitted=self.emitted,dropped=self.dropped,duplicates=self.duplicates,blocked=self.blocked,
                    paused=self.paused,method=self.method if self.key else None,reason_codes=self.last_reasons,
                    source_game='lmu',source_basis=SOURCE_BASIS,practical_stint_id=self.practical_stint_id,
                    source_gaps=dict(schema_version=1,**self.gap_counts,max_dt_s=self.gap_max_s,recent=list(self.gap_recent)),
                    learning_eligible=False,live_enabled=False,question_position=self.question_position())

    def question_position(self):
        frame=self.previous
        if (frame is None or self.blocked or self.paused or frame.get('practical_reasons')
                or frame.get('occurred_at') is None):return None
        ordered=sorted(self.corners.values(),key=lambda c:(c['entry_pct'],c['id']))
        eligible=[c for c in ordered if c['entry_pct']<=frame['distance_pct']]
        if not eligible:return None
        corner=eligible[-1];index=ordered.index(corner)
        if index and ordered[index-1]['entry_pct']==corner['entry_pct']:return None
        return dict(lap=frame['lap_number'],corner_id=corner['id'],inside_corner=frame['distance_pct']<=corner['exit_pct'],
                    observed_at=frame['occurred_at'],distance_pct=frame['distance_pct'],
                    next_corner_pct=ordered[index+1]['entry_pct'] if index+1<len(ordered) else 1.)


def analyze_lmu_pass(job):
    result=dict(version=VERSION,rows=[],exit_rows=[],observations=[],reason_codes=[],learning_eligible=False,live_enabled=False)
    if not isinstance(job,LmuSlipWindow):
        result['reason_codes']=['WINDOW_INVALID'];return result
    reasons=set(job.reason_codes)|{'AXIS_UNVERIFIED','ORIGIN_UNVERIFIED','GEOMETRY_UNVERIFIED','SHADOW_ONLY','LAP_NOT_COMPLETED'}
    if not 2<=len(job.frames)<=MAX_SAMPLES:
        result['reason_codes']=sorted(reasons|{'WINDOW_PARTIAL'});return result
    frames=job.frames;stamp=np.array([f['session_time'] for f in frames]);distance=np.array([f['distance_pct'] for f in frames])
    hz=job.nominal_hz
    if hz is None or not 10<=hz<=1000 or np.any(np.diff(stamp)<=0):
        result['reason_codes']=sorted(reasons|{'SOURCE_CADENCE_UNVERIFIED'});return result
    for f in frames:
        reasons.update(f['reason_codes']);reasons.update(f['wheel_reason_codes'])
    if len({f['method'] for f in frames})>1:reasons.add('METHOD_CHANGED_DURING_PASS')
    vx,vy,yaw=(np.array([f[k] if f[k] is not None else np.nan for f in frames]) for k in ('vx_mps','vy_mps','yaw_left_radps'))
    beta,rear=body_angles(vx,vy,yaw)
    invalid=np.array([not f['measurement_valid'] for f in frames])
    if job.method!='body_beta_v1' or 'METHOD_CHANGED_DURING_PASS' in reasons:
        invalid[:]=True;reasons.add('WHEEL_COORDINATES_UNVERIFIED')
    beta[invalid]=np.nan;direction=stable_direction(stamp,np.where(~invalid,yaw,np.nan),nominal_hz=hz)
    relative=np.where(direction!=0,-beta*direction,np.nan)
    provenance=dict(source='LMU_PYTHON',method=job.method,coordinate_version='lmu_forward_left_v1',
                    axis_verified=False,origin_verified=False,wheel_coordinates_verified=False,coaching_eligible=False)
    trace=SlipTrace(stamp,distance,beta,rear,relative,direction,np.where(invalid,'INVALID',''),hz,provenance)
    channels={name:np.array([f[key] if f[key] is not None else np.nan for f in frames]) for key,name in
              (('brake','Brake'),('throttle','Throttle'),('steering_rad','SteeringWheelAngle'),('speed_mps','Speed'))}
    channels['YawRate']=yaw
    raw=RawLap(stamp,distance,channels,1/hz,job.track_length_m,'LMU_PYTHON')
    corner=job.corner;events=corner_events(raw,corner['entry_pct'],corner['apex_pct'],corner['exit_pct'])
    summary=corner_summary(trace,corner['entry_pct'],corner['apex_pct'],corner['exit_pct'],raw=raw,events=events)
    summary['comparison_eligible']=False;summary['coaching_eligible']=False
    reasons.update(summary['reason_codes']);checks=dict.fromkeys(CHECKS,False)
    def observed(key,constant=False):
        values=[f.get(key) for f in frames]
        if not all(v is not None for v in values):return None
        if constant and len(set(values))!=1:
            reasons.add('CONDITION_CHANGED_DURING_PASS');return None
        return values[0] if constant else median(values)
    conditions=dict(fuel=observed('fuel_l'),temp=observed('track_temp_c'),compound=observed('compound',True),wet=observed('track_wetness',True))
    controls={key:observed(field,True) for key,field in (('bb','brake_bias'),('abs','abs_setting'),('tc','tc_setting'))}
    valid_wall=all(f['occurred_at'] is not None for f in frames) and all(b['occurred_at']>a['occurred_at'] for a,b in zip(frames,frames[1:]))
    if valid_wall:valid_wall=abs((frames[-1]['occurred_at']-frames[0]['occurred_at'])-(stamp[-1]-stamp[0]))<=1.
    if not valid_wall:reasons.add('OCCURRENCE_ANCHOR_MISSING')
    entry_frame=next((f for f in frames if f['distance_pct']>=corner['entry_pct']),None)
    target_end=corner['exit_pct'] if job.kind=='exit' else job.window['end_pct']
    bracket,failures=_window(raw,corner['entry_pct'] if job.kind=='exit' else job.window['start_pct'],target_end)
    reasons.update(failures)
    if stamp[-1]-stamp[0]>180:reasons.add('OUTCOME_WINDOW_TOO_LONG')
    full=bracket is not None and not failures
    practical_invalid={'SOURCE_SAMPLE_GAP','SOURCE_DISTANCE_GAP','DISTANCE_RESET','LAP_TRANSITION_INVALID',
        'WINDOW_PARTIAL','DAMAGE_OR_WARNING_UNVERIFIED','LAP_VERDICT_UNVERIFIED','IMPACT_STATE_UNVERIFIED',
        'IMPACT_EVENT','IMPACT_COUNTER_RESET','SOURCE_RECEIPT_GAP','SOURCE_RECEIPT_UNVERIFIED',
        'SCORING_STALE_OR_UNKNOWN','WARNING_STALE_OR_UNKNOWN','MIXED_CLOCK','NONFINITE_INPUT',
        'LOW_SPEED','REVERSE','NOT_CURRENT_TRACK_DRIVING','METHOD_CHANGED_DURING_PASS','OUTCOME_WINDOW_TOO_LONG',
        'IMPACT_LAP_UNVERIFIED','WHEEL_FLAT_OR_UNKNOWN','WHEEL_DETACHED_OR_UNKNOWN'}
    same_stint=bool(job.practical_stint_id and all(f.get('practical_stint_id')==job.practical_stint_id for f in frames))
    factual=bool(full and same_stint and not reasons.intersection(practical_invalid) and job.method=='body_beta_v1')
    selected=frames[bracket[0]:bracket[1]+1] if bracket else frames
    traffic=[f.get('traffic_context') for f in selected]
    traffic_clear=False if 'TRAFFIC_PRESENT' in traffic else True if traffic and all(t=='SOLO' for t in traffic) else None
    fingerprints={f.get('setup_fingerprint') for f in selected}
    setup=next(iter(fingerprints)) if len(fingerprints)==1 else None
    if setup is None:reasons.add('SETUP_UNKNOWN')
    if len(fingerprints)>1:reasons.add('SETUP_CHANGED')
    measured=dict.fromkeys(NUMERIC['metrics'])
    input_measurements=measure_inputs(raw,corner,job.window) if full and job.kind=='outcome' else None
    if input_measurements is not None:
        # The processed SDK pedals are the observed inputs. Raw pedal, steering
        # calibration and angular-recovery LMU extensions remain unavailable.
        measured.update({key:input_measurements['metrics'][key] for key in
            ('brake_at_turnin','brake_release_m','brake_release_rate_per_s','throttle_start_m','throttle_ramp_per_s','relifts')})
        reasons.update(input_measurements['reason_codes'])
    measured['entry_speed']=entry_frame['speed_mps'] if entry_frame is not None else None
    if full and job.kind=='outcome':
        left,right=bracket
        measured.update(time_s=float(stamp[right]-stamp[left]),
                        time_error_s=float(stamp[left+1]-stamp[left]+stamp[right]-stamp[right-1]),
                        end_speed=frames[right]['speed_mps'])
    final=job.final_corner if isinstance(job.final_corner,dict) else corner
    exit_bracket,exit_failures=_window(raw,final['entry_pct'],final['exit_pct'])
    exit_speed=frames[exit_bracket[1]]['speed_mps'] if exit_bracket is not None and not exit_failures else None
    if job.kind=='exit':reasons.add('OUTCOME_NOT_COMPLETED')
    for phase,peak in summary['phases'].items():
        if not peak or not valid_wall or entry_frame is None:continue
        metrics=dict(measured,peak_deg=peak['value_deg'])
        row=clean_pass(dict(game='lmu',source='LMU_PYTHON',method=job.method,phase=phase,
            validity='INVALID' if reasons.intersection(practical_invalid) else 'PROVISIONAL',
            lap=job.lap,start_s=entry_frame['occurred_at'],end_s=frames[-1]['occurred_at'],session=job.session,
            scope=digest(job.identity),corner=corner_key(corner,job.window),window=digest([SHARED_VERSION,job.window]),
            geometry=digest(['UNKNOWN_LMU_GEOMETRY']),calibration=digest([VERSION,MEASUREMENT_VERSION,
                (input_measurements or {}).get('measurement_basis'),'AXIS_UNVERIFIED']),
            tyre_epoch=digest([job.session,job.lap,'UNKNOWN_TYRE_EPOCH']),setup=setup,
            checks=checks,conditions=conditions,controls=controls,metrics=metrics,
            practical=dict(schema_version=1,run_hash=digest(job.run_id),producer_generation=job.generation,
                stint_id=job.practical_stint_id,source_basis=SOURCE_BASIS,window_complete=factual,
                phase_complete=summary.get('phase_quality',{}).get(phase,{}).get('complete') is True,
                phase_method=summary.get('phase_method'),traffic_clear=traffic_clear,
                **({'measurement_basis':input_measurements['measurement_basis'],
                    'settling_state':input_measurements['body_motion']['angular_state']}
                   if input_measurements and input_measurements.get('measurement_basis') else {}),
                exit_speed_mps=exit_speed,window_kind=job.window.get('kind'),members=job.window.get('members'))))
        if row is not None:
            if job.kind=='exit':result['exit_rows'].append(dict(row,observation_kind='exit',outcome_ready=False,
                corner_complete=factual,
                phase_complete=summary.get('phase_quality',{}).get(phase,{}).get('complete') is True,
                lap_valid_so_far=factual and not (set(job.reason_codes)-{'LAP_NOT_COMPLETED'})))
            else:result['rows'].append(row)
    result['observations']=[dict(lap=job.lap,kind=job.kind,method=job.method,summary=summary,
        corner_id=corner['id'],corner_definition=corner,window_definition=job.window,
        exit_at=job.exit_at,finished_at=job.finished_at,validity='INVALID' if reasons.intersection(practical_invalid) else 'PROVISIONAL',
        source_basis=SOURCE_BASIS,observed_hz=hz,
        input_measurements=input_measurements,
        source_times=frames[-1]['source_times'],source_ages=frames[-1]['source_ages'],reason_codes=sorted(reasons),
        native_conditions=frames[-1]['native_conditions'],
        learning_eligible=False,live_enabled=False)]
    result['reason_codes']=sorted(reasons);return result
