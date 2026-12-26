"""Source-owned ordinary-driving trials in the existing one-cue coaching slot.

These are suggestions supported by observed time/input/slip differences, not
physical calibration, causal learning or a claim that an angle is optimal.
Only the existing live producer/shadow can publish candidates. Stored reports,
HTTP preferences and prepared audio cannot authorize source observations.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from statistics import median

from slip_coaching import SlipCoaching, ACTION_FEATURES, _identity
from slip_history import digest, finite
from slip_live_passes import SlipLivePassProducer, VERSION as SOURCE_VERSION, corner_key
from slip_lmu_passes import SlipLmuPassProducer
from slip_practical import _clean, _group, _same_settings, _conditions, practical_source_allowed
from slip_shadow import SlipShadow
from coaching_evidence import current_evidence_usable


VERSION = 'slip_observational_trial_v2'
CONTRAST = {'brake_at_turnin': .05, 'entry_speed': 2.,
            'brake_release_m': 5., 'throttle_start_m': 5.}
# Direction is the preferred change from the latest pass to the earlier one.
# These timings remain independent of pedal rates; no new smoothness recording
# is implied by an existing earlier/later recording.
ACTION_SPECS = {
    **{action:(feature,-1,'entry','corner') for action,feature in ACTION_FEATURES.items()},
    'release_earlier': ('brake_release_m',-1,'mid','corner'),
    'release_later': ('brake_release_m',1,'mid','corner'),
    'throttle_earlier': ('throttle_start_m',-1,'exit','corner'),
    'throttle_later': ('throttle_start_m',1,'exit','corner'),
    'chain_entry_slower': ('entry_speed',-1,'entry','chain'),
}
OPPOSITES = {'release_earlier':'release_later', 'release_later':'release_earlier',
             'throttle_earlier':'throttle_later', 'throttle_later':'throttle_earlier'}
MEASURE_UNITS = {'time_s':'s','peak_deg':'deg','entry_speed':'m/s','end_speed':'m/s',
    'brake_at_turnin':'fraction','brake_release_m':'m from entry',
    'brake_release_rate_per_s':'fraction/s','throttle_start_m':'m from apex',
    'throttle_ramp_per_s':'fraction/s','relifts':'count'}
MAX_AGE_S = 1800.
MAX_LAP_AGE = 3
TIME_MARGIN_S = .04
SLIP_CONTRAST_DEG = .25
# Research cutoffs describe unspoken hypotheses only. They are not calibrated
# grip limits or additions to ACTION_SPECS/the prepared speech catalog.
SHADOW_POLICY = 'slip_candidate_hypothesis_v1'
SHADOW_SPECS = {
    'entry_speed_higher': ('entry_speed',1,'entry'),
    'throttle_gentler': ('throttle_ramp_per_s',-1,'exit'),
}
SHADOW_OPPOSITES = {'entry_speed_higher':'slip_entry_speed_lower',
                    'throttle_gentler':None}
MAX_READINESS = 64


def _failed_stage(failures):
    if any(code.startswith(('LATEST_','SOURCE_','TRAFFIC_')) for code in failures):return 'SOURCE'
    if any(code.startswith(('REFERENCE_','PRIOR_','CONDITIONS_','CONTROLS_','WET_','INPUT_OR_BODY_')) for code in failures):return 'COMPARISON'
    if 'TIME_LOSS_WITHIN_ERROR' in failures:return 'TIME_LOSS'
    if any(code.startswith(('INPUT_','SLIP_','THROTTLE_','ENTRY_','RELIFT_')) for code in failures):return 'INPUT_DIFFERENCE'
    return 'STABILITY_OR_MEASUREMENT'


def _comparison_measurements(latest, reference, feature):
    value=dict(time_loss_s=None,time_margin_s=None,input_delta=None,slip_delta_deg=None,
        input_field=feature,input_unit=MEASURE_UNITS.get(feature),input_delta_basis='latest_minus_reference')
    if reference is None:return value
    a,b=latest['metrics'],reference['metrics']
    def difference(key):
        x,y=finite(a.get(key)),finite(b.get(key))
        return x-y if x is not None and y is not None else None
    error=[finite(row['metrics'].get('time_error_s')) for row in (latest,reference)]
    return dict(value,time_loss_s=difference('time_s'),
        time_margin_s=sum(error)+TIME_MARGIN_S if all(value is not None for value in error) else None,
        input_delta=difference(feature),slip_delta_deg=difference('peak_deg'))


def _select_with_readiness(rows, now, *, kind='corner'):
    """Keep checks local to one group and one observation time."""
    ordered=sorted(rows,key=lambda row:(row['end_s'],row['id']))[-8:]
    if not ordered:return [],None
    latest=ordered[-1]
    evaluated={}
    selected=_select(ordered,now,kind=kind,evaluated=evaluated)
    result=dict(pass_id=latest['id'],session=latest['session'],lap=latest['lap'],
        corner=latest['corner'],window=latest['window'],phase=latest['phase'],kind=kind,
        stint_id=latest['practical']['stint_id'],end_s=latest['end_s'],
        game=latest['game'],source=latest['source'],run_hash=latest['practical']['run_hash'],
        stage='COMPARISON',coaching_eligible=False,actions=[])
    for action,(feature,direction,phase,window_kind) in ACTION_SPECS.items():
        if latest['phase']!=phase or kind!=window_kind:continue
        pairs=evaluated.get(action)
        if pairs is None:
            # Selection can veto a whole traversal or a missing input early.
            # Still report every failed check for those cases.
            pairs=[(earlier,_pair_checks(latest,earlier,now,feature,direction)) for earlier in ordered[:-1]]
        chosen=next((model for model in selected if model['action']==action),None)
        reference=next((row for row,checks in reversed(pairs) if all(checks.values())),None)
        if reference is None and pairs:reference=pairs[-1][0]
        checks=next((checks for row,checks in pairs if row is reference),{})
        failures=[name for name,value in checks.items() if not value] if pairs else ['PRIOR_COMPARISON_REQUIRED']
        result['actions'].append(dict(action=action,reference_id=reference['id'] if reference else None,
            comparison_count=len(pairs),failed_checks=failures,selected=chosen is not None,
            stage='SELECTED' if chosen else _failed_stage(failures),shadow_only=False,
            observed=_comparison_measurements(latest,reference,feature)))
    if any(item['selected'] for item in result['actions']):result['stage']='SELECTED'
    elif latest['validity'] not in ('VALID','PROVISIONAL'):result['stage']='SOURCE_INVALID'
    elif not result['actions']:result['stage']='NO_ACTION_FOR_PHASE'
    else:result['stage']=result['actions'][0]['stage']
    return selected,result


def _pair_checks(latest, earlier, now, feature, direction):
    """One source for the production comparison and its diagnostic failure codes."""
    a,b=latest['metrics'],earlier['metrics']
    known=lambda row,keys:all(finite(row.get(key)) is not None for key in keys)
    core=('time_s','time_error_s','peak_deg','end_speed')
    metrics=known(a,(*core,feature)) and known(b,('time_s','time_error_s','peak_deg',feature))
    input_known=finite(a.get(feature)) is not None and finite(b.get(feature)) is not None
    slip_known=finite(a.get('peak_deg')) is not None and finite(b.get('peak_deg')) is not None
    time_known=known(a,('time_s','time_error_s')) and known(b,('time_s','time_error_s'))
    old_exit,new_exit=(finite(row['practical'].get('exit_speed_mps')) for row in (earlier,latest))
    return dict(
        LATEST_INVALID=latest['validity'] in ('VALID','PROVISIONAL'),
        LATEST_TRAFFIC_UNCONFIRMED=latest['practical'].get('traffic_clear') is True,
        LATEST_STALE=0<=now-latest['end_s']<=MAX_AGE_S,
        REFERENCE_INCOMPLETE=earlier['validity']=='VALID',
        REFERENCE_NOT_PRIOR=earlier['lap']<latest['lap'] and earlier['end_s']<latest['start_s'],
        REFERENCE_STALE=0<=now-earlier['end_s']<=MAX_AGE_S,
        REFERENCE_TRAFFIC_UNCONFIRMED=earlier['practical'].get('traffic_clear') is True,
        CONDITIONS_OR_INPUT_BASIS_CHANGED=_comparable(earlier,latest),
        METRICS_UNAVAILABLE=metrics,
        INPUT_NOT_COMPARABLE=_input_comparable(a,b,feature),
        EXIT_SPEED_UNCONFIRMED=(feature!='throttle_start_m' or
            old_exit is not None and new_exit is not None and old_exit>=new_exit-.5),
        INPUT_CONTRAST_TOO_SMALL=input_known and (b[feature]-a[feature])*direction>=CONTRAST[feature]-1e-10,
        SLIP_CONTRAST_TOO_SMALL=slip_known and abs(a['peak_deg'])-abs(b['peak_deg'])>=SLIP_CONTRAST_DEG,
        TIME_LOSS_WITHIN_ERROR=time_known and a['time_s']-b['time_s']>a['time_error_s']+b['time_error_s']+TIME_MARGIN_S,
        STABILITY_NOT_CONFIRMED=_stable(earlier,latest))


def _shadow_checks(latest, earlier, now, action):
    """Stricter evidence for an unspoken research candidate, never a live action."""
    a,b=latest['metrics'],earlier['metrics']
    feature,direction,_=SHADOW_SPECS[action]
    condition_known=all(finite(row['conditions'].get(key)) is not None
        for row in (latest,earlier) for key in ('fuel','temp','compound','wet'))
    measured=all(finite(row['metrics'].get(key)) is not None for row in (latest,earlier)
        for key in ('time_s','time_error_s','peak_deg','entry_speed','end_speed','corrections','relifts','settling_s',feature))
    basis=all(isinstance(row['practical'].get('measurement_basis'),str)
              and row['practical'].get('settling_state')=='settled' for row in (latest,earlier))
    time_known=all(finite(row['metrics'].get(key)) is not None for row in (latest,earlier)
                   for key in ('time_s','time_error_s'))
    input_known=finite(a.get(feature)) is not None and finite(b.get(feature)) is not None
    slip_known=finite(a.get('peak_deg')) is not None and finite(b.get('peak_deg')) is not None
    checks=dict(
        LATEST_INVALID=latest['validity'] in ('VALID','PROVISIONAL'),
        SOURCE_NOT_LIVE=practical_source_allowed(latest) and practical_source_allowed(earlier),
        REFERENCE_INCOMPLETE=earlier['validity']=='VALID',
        REFERENCE_NOT_PRIOR=earlier['lap']<latest['lap'] and earlier['end_s']<latest['start_s'],
        SOURCE_STALE=all(0<=now-row['end_s']<=MAX_AGE_S for row in (latest,earlier)),
        TRAFFIC_UNCONFIRMED=all(row['practical'].get('traffic_clear') is True for row in (latest,earlier)),
        CONDITIONS_OR_INPUT_BASIS_CHANGED=_comparable(earlier,latest),
        CONDITIONS_UNKNOWN=condition_known,
        CONTROLS_UNKNOWN=all(finite(row['controls'].get(key)) is not None
            for row in (latest,earlier) for key in ('bb','abs','tc')),
        WET_OR_UNKNOWN=all(row['conditions'].get('wet')==0 for row in (latest,earlier)),
        INPUT_OR_BODY_BASIS_UNCONFIRMED=basis,
        METRICS_UNAVAILABLE=measured,
        TIME_LOSS_WITHIN_ERROR=time_known and a['time_s']-b['time_s']>a['time_error_s']+b['time_error_s']+TIME_MARGIN_S,
        STABILITY_NOT_CONFIRMED=measured and _stable(earlier,latest))
    if action=='entry_speed_higher':
        checks.update(INPUT_CONTRAST_TOO_SMALL=input_known and b[feature]-a[feature]>=CONTRAST['entry_speed'],
            SLIP_CONTRAST_TOO_SMALL=slip_known and abs(b['peak_deg'])-abs(a['peak_deg'])>=SLIP_CONTRAST_DEG)
    else:
        start_known=all(finite(row['metrics'].get('throttle_start_m')) is not None for row in (latest,earlier))
        entry_known=finite(a.get('entry_speed')) is not None and finite(b.get('entry_speed')) is not None
        old_exit,new_exit=(finite(row['practical'].get('exit_speed_mps')) for row in (earlier,latest))
        checks.update(INPUT_CONTRAST_TOO_SMALL=input_known and b[feature]>0 and a[feature]>=b[feature]*1.3,
            THROTTLE_START_CHANGED=start_known and abs(a['throttle_start_m']-b['throttle_start_m'])<=CONTRAST['throttle_start_m'],
            ENTRY_SPEED_CHANGED=entry_known and abs(a['entry_speed']-b['entry_speed'])<=3.,
            RELIFT_OR_UNKNOWN=a.get('relifts')==0 and b.get('relifts')==0,
            EXIT_SPEED_UNCONFIRMED=old_exit is not None and new_exit is not None and old_exit>new_exit,
            SLIP_CONTRAST_TOO_SMALL=slip_known and abs(a['peak_deg'])-abs(b['peak_deg'])>=SLIP_CONTRAST_DEG)
    return checks


def _shadow_select(rows, now, *, kind='corner'):
    ordered=sorted(rows,key=lambda row:(row['end_s'],row['id']))[-8:]
    if not ordered or kind!='corner':return [],[]
    latest=ordered[-1]
    models,audits=[],[]
    for action,(feature,direction,phase) in SHADOW_SPECS.items():
        if latest['phase']!=phase:continue
        pairs=[(row,_shadow_checks(latest,row,now,action)) for row in ordered[:-1]]
        reference=next((row for row,checks in reversed(pairs) if all(checks.values())),None)
        explained=reference or (pairs[-1][0] if pairs else None)
        checks=next((checks for row,checks in pairs if row is explained),{})
        failures=[name for name,value in checks.items() if not value] if pairs else ['PRIOR_COMPARISON_REQUIRED']
        audit=dict(action=action,reference_id=explained['id'] if explained else None,
            comparison_count=len(pairs),failed_checks=failures,selected=reference is not None,
            stage='RESEARCH_REVIEW_REQUIRED' if reference else _failed_stage(failures),shadow_only=True,
            observed=_comparison_measurements(latest,explained,feature))
        audits.append(audit)
        if reference is None:continue
        a,b=latest['metrics'],reference['metrics']
        models.append(dict(action=action,feature=feature,direction=direction,phase=phase,
            state='SHADOW_HYPOTHESIS',stage='RESEARCH_REVIEW_REQUIRED',shadow_only=True,
            policy_version=SHADOW_POLICY,opposite_action=SHADOW_OPPOSITES[action],
            gain_s=a['time_s']-b['time_s'],margin_s=a['time_error_s']+b['time_error_s']+TIME_MARGIN_S,
            comparison_evidence=_evidence(a,b),evidence_ids=[reference['id'],latest['id']],
            support=[reference,latest],evaluation_scope='corner',coaching_eligible=False,
            causal=False,learning_eligible=False,tyre_warmth='UNVERIFIED',
            _slip_practical=True,_trial_baseline=latest,_trial_reference=reference,
            _slip_trial=digest([SHADOW_POLICY,reference['id'],latest['id'],action]),
            _latest_lap=latest['lap'],_latest_end=latest['end_s']))
    return models,audits


def _comparable(a, b, *, fuel_limit=6.):
    if _group(a) != _group(b) or not _same_settings(a,b):
        return False
    for key, limit in (('fuel',fuel_limit),('temp',3.),('wet',0.)):
        x,y=a['conditions'][key],b['conditions'][key]
        if x is not None and y is not None and abs(x-y)>limit:
            return False
    return True


def _stable(good, baseline):
    if not all(_body_evidence_usable(row) for row in (good,baseline)):
        return False
    a,b=good['metrics'],baseline['metrics']
    if a['end_speed'] is None or b['end_speed'] is None or a['end_speed']<b['end_speed']-.5:
        return False
    for key,tolerance in (('corrections',1.),('relifts',1.),('settling_s',.3)):
        if b[key] is not None and (a[key] is None or a[key]>b[key]+tolerance):
            return False
    return True


def _body_evidence_usable(row):
    """A missing legacy channel does not certify a newly observed unsettled body."""
    state=(row.get('practical') or {}).get('settling_state')
    return (state not in ('unavailable','unsettled') and
            (state!='settled' or finite((row.get('metrics') or {}).get('settling_s')) is not None))


def _rate_comparable(a, b, field):
    left,right=finite(a.get(field)),finite(b.get(field))
    return (left is not None and right is not None and left>0 and right>0
            and abs(left-right)<=max(.25,.35*max(left,right)))


def _input_comparable(a, b, feature):
    if feature in ('brake_at_turnin','brake_release_m','throttle_start_m'):
        if (a.get('entry_speed') is None or b.get('entry_speed') is None
                or abs(a['entry_speed']-b['entry_speed'])>3.):return False
    if feature=='brake_release_m':
        return _rate_comparable(a,b,'brake_release_rate_per_s')
    if feature=='throttle_start_m':
        return (_rate_comparable(a,b,'throttle_ramp_per_s')
                and a.get('relifts') is not None and b.get('relifts') is not None
                and b['relifts']<=a['relifts'])
    return True


def _evidence(latest, reference):
    return [dict(field=field,unit=unit,latest=latest.get(field),reference=reference.get(field),
                 delta=latest[field]-reference[field] if latest.get(field) is not None
                    and reference.get(field) is not None else None)
            for field,unit in MEASURE_UNITS.items()]


def _select(rows, now, *, kind='corner', evaluated=None):
    """Compare the latest complete traversal with earlier normal traversals.

    The latest traversal must actually be worse. Once ordinary driving already
    improves it, stale historical contrasts no longer request the same change.
    """
    ordered=sorted(rows,key=lambda row:(row['end_s'],row['id']))[-8:]
    if len(ordered)<2:
        return []
    latest=ordered[-1]
    a=latest['metrics']
    if (latest['validity'] not in ('VALID','PROVISIONAL')
            or latest['practical'].get('traffic_clear') is not True
            or not 0<=now-latest['end_s']<=MAX_AGE_S
            or any(a[key] is None for key in ('time_s','time_error_s','peak_deg','end_speed'))):
        return []
    found=[]
    for action,(feature,direction,phase,window_kind) in ACTION_SPECS.items():
        if latest['phase']!=phase or kind!=window_kind:continue
        if a.get(feature) is None:
            continue
        pairs=[]
        if evaluated is not None:
            evaluated[action]=pairs
        earlier=None
        for prior in ordered[:-1]:
            checks=_pair_checks(latest,prior,now,feature,direction)
            pairs.append((prior,checks))
            if all(checks.values()) and (earlier is None or
                    (prior['end_s'],prior['id'])>(earlier['end_s'],earlier['id'])):
                earlier=prior
        if earlier is None:
            continue
        # Prefer the nearest earlier comparable observation, not the fastest
        # historical outlier or a threshold fitted to future outcomes.
        gain=a['time_s']-earlier['metrics']['time_s']
        error=a['time_error_s']+earlier['metrics']['time_error_s']
        notes,_=_conditions(latest,[earlier])
        found.append(dict(state='OBSERVATIONAL_TRIAL',action=action,feature=feature,
            text=('최근 같은 연속 코너에서 첫 진입 속도와 추정 슬립이 낮을 때 전체 구간 시간이 더 짧았습니다.'
                  if kind=='chain' else
                  '최근 같은 코너에서 해당 조작과 더 낮은 추정 슬립, 더 짧은 구간 시간이 함께 관측됐습니다.'),
            gain_s=gain,margin_s=error+TIME_MARGIN_S,validation_pairs=0,
            phase=phase,direction=direction,evaluation_scope='connected_section' if kind=='chain' else 'corner',
            comparison_evidence=_evidence(a,earlier['metrics']),
            evidence_ids=[earlier['id'],latest['id']],support=[earlier,latest],
            observed_range=[earlier['metrics'][feature],earlier['metrics'][feature]],
            condition_notes=notes,causal=False,learning_eligible=False,
            _slip=True,_slip_practical=True,_slip_group=_group(latest),
            _slip_trial=digest([VERSION,earlier,latest,action]),
            _trial_baseline=latest,_trial_reference=earlier,
            _slip_slot=(latest['corner'],latest['window'],latest['phase'],action),
            _latest_lap=latest['lap'],_latest_end=latest['end_s']))
    # Two earlier traversals can support opposite timing changes. Use the
    # nearest qualifying comparison once for each feature, not two messages.
    preferred={}
    for model in found:
        old=preferred.get(model['feature'])
        if old is None or model['_trial_reference']['end_s']>old['_trial_reference']['end_s']:
            preferred[model['feature']]=model
    return list(preferred.values())


def _rate_diagnostic(rows, now, *, kind):
    """Keep a measured rate change visible without calling it a timing task."""
    if kind!='corner':return None
    ordered=sorted(rows,key=lambda row:(row['end_s'],row['id']))[-8:]
    if len(ordered)<2:return None
    latest=ordered[-1]
    family,field=('brake','brake_release_rate_per_s') if latest['phase']=='mid' else (
        ('throttle','throttle_ramp_per_s') if latest['phase']=='exit' else (None,None))
    if (family is None or latest['validity'] not in ('VALID','PROVISIONAL')
            or latest['practical'].get('traffic_clear') is not True
            or not 0<=now-latest['end_s']<=MAX_AGE_S):return None
    for earlier in reversed(ordered[:-1]):
        if (earlier['validity']!='VALID' or earlier['lap']>=latest['lap']
                or earlier['end_s']>=latest['start_s']
                or earlier['practical'].get('traffic_clear') is not True
                or not 0<=now-earlier['end_s']<=MAX_AGE_S or not _comparable(earlier,latest)):continue
        a,b=latest['metrics'],earlier['metrics']
        if (finite(a.get(field)) is None or finite(b.get(field)) is None
                or _rate_comparable(a,b,field)):continue
        return dict(family=family,reason='RATE_CHANGED',actionable=False,phase=latest['phase'],
            text='페달을 움직인 속도도 달라졌습니다. 시점만의 차이로 안내하지 않습니다.',
            evaluation_scope='corner',comparison_evidence=_evidence(a,b),
            support=[earlier,latest],_trial_baseline=latest,_trial_reference=earlier,
            _slip_practical=True,_latest_lap=latest['lap'],_latest_end=latest['end_s'])
    return None


def _attach_chain(model, grouped, bindings, attempts=None):
    """Use actual encompassing outcomes on the exact two laps, never a sum."""
    if model['kind']!='corner':return None
    baseline,reference=model['_trial_baseline'],model['_trial_reference']
    # A completed source attempt with no usable chain rows is evidence of an
    # unavailable section, not permission to fall back to its quicker member.
    connected=[(key,window) for key,(_,window) in bindings.items()
               if window['kind']=='chain' and set(model['members']).issubset(window['members'])]
    model['_connected_windows']=tuple(key for key,_ in connected)
    for (corner_id,window_key),window in connected:
        attempted=(attempts or {}).get((baseline['session'],corner_id,window_key,
                                       baseline['practical']['stint_id']))
        samples=[next(iter(rows.values())) for rows in grouped.values() if rows]
        matching=[row for row in samples if (row['corner'],row['window'])==(corner_id,window_key)]
        if not any(row['phase']=='entry' for row in matching) and (
                matching or attempted and attempted['lap']>=baseline['lap']):
            return 'CONNECTED_SECTION_UNAVAILABLE'
    for group,rows in grouped.items():
        sample=next(iter(rows.values()),None)
        if sample is None or sample['phase']!='entry':continue
        _,window=bindings[(sample['corner'],sample['window'])]
        if window['kind']!='chain' or not set(model['members']).issubset(window['members']):continue
        latest,earlier=rows.get(baseline['lap']),rows.get(reference['lap'])
        if (latest is None or earlier is None or latest['validity'] not in ('VALID','PROVISIONAL')
                or earlier['validity']!='VALID' or not _comparable(latest,earlier)
                or latest['practical'].get('traffic_clear') is not True
                or earlier['practical'].get('traffic_clear') is not True
                or any(row['metrics'].get(key) is None for row in (latest,earlier)
                       for key in ('time_s','time_error_s','end_speed'))):
            return 'CONNECTED_SECTION_UNAVAILABLE'
        model['support']=model['support']+[earlier,latest]
        model['evidence_ids']=model['evidence_ids']+[earlier['id'],latest['id']]
        model['_chain_context']=dict(group=group,baseline=latest,reference=earlier,
                                     window=window['id'],members=list(window['members']))
        model['_slip_trial']=digest([VERSION,model['_slip_trial'],earlier,latest,window['id']])
        gain=latest['metrics']['time_s']-earlier['metrics']['time_s']
        margin=latest['metrics']['time_error_s']+earlier['metrics']['time_error_s']+TIME_MARGIN_S
        model.update(evaluation_scope='connected_section',gain_s=gain,margin_s=margin,
                     evaluation_members=list(window['members']))
        # Input/slip remain the member measurement; outcome time/speed belong
        # to the whole section and are explicitly labelled as such.
        for evidence in model['comparison_evidence']:
            if evidence['field'] in ('time_s','end_speed'):
                field=evidence['field'];a,b=latest['metrics'][field],earlier['metrics'][field]
                evidence.update(latest=a,reference=b,delta=a-b,scope='connected_section')
        if gain<=margin or not _stable(earlier,latest):
            return 'CONNECTED_SECTION_NOT_FASTER'
        return None
    return None


class PracticalSlipCoaching(SlipCoaching):
    """Use real observational trials while preserving strict adapter semantics."""
    def reset(self):
        super().reset()
        self._cooldown={}
        self._owner=None
        self._delivery_diagnostics={}
        self._delivery_gate={}
        self._last_failed_checks=[]
        self.reason='NORMAL_PASSES_REQUIRED'

    def approved_texts(self, action):
        if action in SHADOW_SPECS:return ()
        if action in ACTION_SPECS and action not in ACTION_FEATURES:
            from driving_phrases import VARIANTS
            return tuple(VARIANTS.get(action,()))
        return super().approved_texts(action)

    @staticmethod
    def _lifecycle(shadow):
        source=shadow.producer
        return (shadow.run_id,shadow.generation,source.get('generation'),source.get('practical_stint_id'))

    def observe(self, shadow, safety):
        if type(shadow) is not SlipShadow:
            self._observed=None
            self.reason='LIVE_SOURCE_REQUIRED'
            return
        if self._owner is not None and self._owner is not shadow:
            self.reset()
        with shadow.lock:
            value=dict(key=self._lifecycle(shadow),run_id=shadow.run_id,generation=shadow.generation,
                invalidated=frozenset(shadow.invalidated),safety=deepcopy(safety),
                attempts=getattr(shadow,'attempts',{}),
                available=shadow.producer.get('blocked') is False and shadow.producer.get('paused') is False)
        self._owner=shadow
        self._observed=value

    def process(self, shadow, producer, definitions, *, now):
        if (type(shadow) is not SlipShadow or type(producer) not in (SlipLivePassProducer, SlipLmuPassProducer)
                or self._owner is not shadow or finite(now) is None):
            self.reason='LIVE_SOURCE_REQUIRED';return
        serial=self.serial
        with shadow.lock:
            key=self._lifecycle(shadow)
            state=(shadow.processed,frozenset(shadow.invalidated),frozenset(shadow.completed),
                   getattr(shadow,'attempt_revision',0))
            raw_rows=tuple(shadow.rows.values())[-1800:]
            attempts=getattr(shadow,'attempts',{})
        source_key=(producer.run_id,key[1],producer.generation,producer.practical_stint_id)
        source_game = 'lmu' if type(producer) is SlipLmuPassProducer else 'iracing'
        if (key!=source_key or producer.identity.get('game')!=source_game or producer.blocked or producer.paused):
            self.reason='SOURCE_GENERATION_CHANGED';return
        scope=digest(producer.identity)
        run_hash=digest(producer.run_id)
        source_setup=(producer.previous or {}).get('setup_fingerprint')
        active={item['id']:item for item in definitions if item.get('kind') in ('corner','chain')}
        bindings={}
        for window in producer.definitions:
            corner=producer.corners.get(window['members'][0])
            if corner and active.get(window['id'])==window:
                bindings[(corner_key(corner,window),digest([SOURCE_VERSION,window]))]=(corner,window)
        grouped=defaultdict(dict)
        source_rejections=defaultdict(int)
        conflicts=set()
        for raw in raw_rows:
            row=_clean(raw,retain_incomplete=True)
            if row is None:
                reason=('RECORDED_OR_UNTRUSTED_SOURCE' if isinstance(raw,dict)
                    and (raw.get('source') not in ('IRACING_LIVE','LMU_PYTHON')
                         or raw.get('sample') is True or raw.get('replay_only') is True)
                    else 'SOURCE_VALIDITY_OR_TRAVERSAL_UNCONFIRMED')
                source_rejections[reason]+=1
                continue
            if row['end_s']>now or row['game']!=source_game:
                source_rejections['SOURCE_CLOCK_OR_GAME_MISMATCH']+=1
                continue
            meta=row['practical']
            if (row['session']!=producer.session or row['scope']!=scope
                    or meta['run_hash']!=run_hash or meta['producer_generation']!=producer.generation
                    or meta['stint_id']!=producer.practical_stint_id or (row['corner'],row['window']) not in bindings):
                source_rejections['SOURCE_CONTEXT_MISMATCH']+=1
                continue
            if (row['session'],row['lap']) in state[1]:
                row=dict(row,validity='INVALID')
            group=_group(row)
            identity=(group,row['session'],row['lap'])
            old=grouped[group].get(row['lap'])
            if old is not None and old!=row:
                conflicts.add(identity)
            grouped[group][row['lap']]=row
        # Three phases per corner/chain, bounded independently of model count.
        grouped={group:{lap:row for lap,row in lookup.items()
                        if (group,row['session'],lap) not in conflicts}
                 for group,lookup in list(grouped.items())[-192:]}
        if conflicts:source_rejections['CONFLICTING_PASS']=len(conflicts)
        models,retained,diagnostics,readiness,shadow_models=[],[],[],[],[]
        for group,lookup in grouped.items():
            rows=[row for row in lookup.values() if (group,row['session'],row['lap']) not in conflicts]
            retained.extend(rows)
            if not rows:continue
            first=rows[0]
            attempted=attempts.get((first['session'],first['corner'],first['window'],first['practical']['stint_id']))
            if attempted and attempted['lap']>max(row['lap'] for row in rows):
                source_rejections['LATEST_ATTEMPT_UNAVAILABLE']+=1
                continue  # A newer unavailable traversal cannot revive an old cue.
            corner,window=bindings[(rows[0]['corner'],rows[0]['window'])]
            selected,audit=_select_with_readiness(rows,now,kind=window['kind'])
            shadow_selected,shadow_audits=_shadow_select(rows,now,kind=window['kind'])
            if audit is not None:
                audit['actions'].extend(shadow_audits)
                readiness.append(audit)
            diagnostic=_rate_diagnostic(rows,now,kind=window['kind'])
            for candidate in selected+shadow_selected+([diagnostic] if diagnostic else []):
                candidate.update(kind=window['kind'],window=window['id'],members=list(window['members']),
                    entry_pct=corner['entry_pct'],_slip_serial=serial,_slip_generation=key[1],
                    _source_key=key,_source_scope=scope,_source_setup=source_setup,
                    _source_session=producer.session)
                (diagnostics if candidate is diagnostic else shadow_models if candidate.get('shadow_only') else models).append(candidate)
        vetoes=[]
        rejected_shadow=set()
        for model in models+shadow_models:
            reason=_attach_chain(model,grouped,bindings,attempts)
            for audit in readiness:
                if audit['pass_id']==model['_trial_baseline']['id']:
                    for item in audit['actions']:
                        if item['action']==model['action'] and model.get('_chain_context'):
                            item.update(evaluation_scope='connected_section',
                                connected_time_loss_s=model['gain_s'],connected_time_margin_s=model['margin_s'])
            if reason:
                if model.get('shadow_only'):rejected_shadow.add(model['_slip_trial'])
                else:vetoes.append(dict(model,conflict_reason=reason))
                for audit in readiness:
                    if audit['pass_id']==model['_trial_baseline']['id']:
                        for item in audit['actions']:
                            if item['action']==model['action']:
                                item.update(selected=False,stage='CONNECTED_SECTION_WITHHELD')
                                item['failed_checks'].append(reason)
        rejected={model['_slip_trial'] for model in vetoes}
        models=sorted((model for model in models if model['_slip_trial'] not in rejected),
                      key=lambda model:(-(model['gain_s']-model['margin_s']),model['_slip_trial']))
        publication=dict(key=key,state=state,serial=serial,rows=tuple(retained[-1800:]),
            models=tuple(models[:64]),vetoes=tuple(vetoes[:64]),diagnostics=tuple(diagnostics[:24]),
            readiness=tuple(readiness[-MAX_READINESS:]),source_rejections=dict(source_rejections),
            shadow_models=tuple(model for model in shadow_models if model['_slip_trial'] not in rejected_shadow)[:32],
            scope=scope,setup_fingerprint=source_setup,session=producer.session)
        with shadow.lock:
            if (serial!=self.serial or self._owner is not shadow or key!=self._lifecycle(shadow)
                    or state!=(shadow.processed,frozenset(shadow.invalidated),frozenset(shadow.completed),
                               getattr(shadow,'attempt_revision',0))
                    or source_key!=(producer.run_id,key[1],producer.generation,producer.practical_stint_id)
                    or producer.blocked or producer.paused
                    or source_setup!=(producer.previous or {}).get('setup_fingerprint')):
                return
            self._published=publication
            self.reason='CANDIDATE_READY' if models else 'NO_ACTIONABLE_COMPARISON'

    def _source_current(self, current):
        observed,published=self._observed,self._published
        if current is None or not observed or not published or not observed['available']:
            self.reason='LIVE_EVIDENCE_UNAVAILABLE';return False
        identity,frame,run=current
        if (observed['key']!=published['key'] or run!=published['key'][0]
                or published['serial']!=self.serial or digest(_identity(identity))!=published['scope']
                or frame.get('setup_fingerprint')!=published['setup_fingerprint']
                or type(frame.get('lap_number')) is not int
                or frame.get('on_track') is not True or frame.get('on_pit_road') is not False
                or frame.get('is_replay') is not False or frame.get('traffic_context')!='SOLO'
                or (published['session'],frame['lap_number']) in observed['invalidated']):
            self.reason='SOURCE_GENERATION_CHANGED';return False
        return True

    def _current(self, current, now, *, token=None, result=False, required_s=2.5):
        self._last_failed_checks=[]
        if not self._source_current(current):
            self._last_failed_checks=['source_context'];return False
        safety=dict(self._observed['safety'])
        pending_key='sole_driving_result_token' if result else 'sole_driving_token'
        if (isinstance(token,str) and safety.get(pending_key)==token
                and safety.get('practical_no_radio_without_pending') is True
                and safety.get('practical_no_urgent_without_pending') is True):
            safety['practical_no_radio']=safety['practical_no_urgent']=True
        stamp=finite(safety.get('practical_observed_at'))
        quiet,clear=finite(safety.get('quiet_s')),finite(safety.get('practical_clear_s'))
        flags=('source_fresh','on_track','not_replay','solo','practical_no_flags','no_warning',
               'outside_corner','quiet_inputs','practical_no_overlap','practical_no_question',
               'practical_no_radio','practical_no_urgent')
        self._last_failed_checks=[key for key in flags if safety.get(key) is not True]
        if finite(now) is None or stamp is None or not 0<=now-stamp<1.:
            self._last_failed_checks.append('safety_timestamp')
        if quiet is None or quiet<.5:self._last_failed_checks.append('quiet_duration')
        if (clear is None or stamp is None or finite(now) is None
                or finite(required_s) is None or required_s<0
                or clear-(now-stamp)<max(2.5,required_s)):
            self._last_failed_checks.append('remaining_clear_duration')
        if self._last_failed_checks:
            self.reason='SAFETY_UNCONFIRMED';return False
        return True

    def _model_source(self, model, current, *, require_candidate):
        if not self._source_current(current):return False
        baseline_basis=(model.get('_trial_baseline',{}).get('practical') or {}).get('measurement_basis')
        if (not current_evidence_usable(current[1])
                or baseline_basis is not None and baseline_basis!=current[1].get('measurement_basis')):
            return False
        published,observed=self._published,self._observed
        if (model.get('_slip_practical') is not True or model.get('_slip_serial')!=self.serial
                or model.get('_source_key')!=published['key']
                or model.get('_source_scope')!=published['scope']
                or model.get('_source_setup')!=published['setup_fingerprint']
                or not model.get('support')
                or any((row['session'],row['lap']) in observed['invalidated'] for row in model['support'])):
            return False
        if require_candidate and not any(row['_slip_trial']==model.get('_slip_trial')
                and row['action']==model.get('action') for row in published['models']):
            return False
        if require_candidate or model.get('shadow_only'):
            # Updated before worker queue submission, including dropped jobs.
            # Check only this cue's evidence; unrelated corners stay usable.
            for row in model['support']:
                attempted=observed.get('attempts',{}).get((row['session'],row['corner'],row['window'],
                                                          row['practical']['stint_id']))
                if attempted and attempted['lap']>model['_latest_lap']:
                    return False
            supported={(row['corner'],row['window']) for row in model['support']}
            baseline=model['_trial_baseline']
            for corner,window in model.get('_connected_windows',()):
                attempted=observed.get('attempts',{}).get((baseline['session'],corner,window,
                                                          baseline['practical']['stint_id']))
                if (attempted and attempted['lap']>=model['_latest_lap']
                        and (corner,window) not in supported):
                    return False
        return True

    def _conditions_current(self, model, frame):
        baseline=model['_trial_baseline']
        for category,key,field,limit in (
                ('conditions','fuel','fuel_l',6.),('conditions','temp','track_temp_c',3.),
                ('conditions','compound','tire_compound',0.),('conditions','wet','track_wetness',0.),
                ('controls','bb','brake_bias',1e-5),('controls','abs','abs_setting',1e-5),
                ('controls','tc','tc_setting',1e-5)):
            old,new=baseline[category][key],finite(frame.get(field))
            if old is not None and new is not None and abs(old-new)>limit:return False
        return True

    def applicable(self, model, current, now):
        duration=finite(model.get('_prepared_seconds'))
        if not self._current(current,now,token=model.get('_slip_token'),
                              required_s=duration+.5 if duration is not None else 2.5):
            return False
        if not self._model_source(model,current,require_candidate=True):
            self.reason='SOURCE_EVIDENCE_CHANGED';self._last_failed_checks=['source_evidence']
            return False
        frame=current[1];lap=frame['lap_number']
        if (not 0<lap-model['_latest_lap']<=MAX_LAP_AGE
                or not 0<=now-model['_latest_end']<=MAX_AGE_S):
            self.reason='CANDIDATE_STALE';self._last_failed_checks=['candidate_age_or_lap']
            return False
        if not self._conditions_current(model,frame):
            self.reason='CURRENT_CONDITIONS_CHANGED';self._last_failed_checks=['current_conditions']
            return False
        previous=self._cooldown.get((model['_source_key'],model['_slip_slot']))
        allowed=model.get('_slip_cue_claimed') is True or previous is None or lap-previous>=2
        if not allowed:self.reason='CUE_COOLDOWN';self._last_failed_checks=['cue_cooldown']
        return allowed

    def candidates(self, current, definitions, now, audio_ready, audio_seconds=None):
        # The exact prepared clip duration is known only after the inherited
        # catalog/readiness check. Recheck the real remaining clear interval.
        result=[model for model in super().candidates(current,definitions,now,audio_ready,audio_seconds)
                if self.applicable(model,current,now)]
        self._delivery_gate=dict(stage='READY' if result else self.reason,
            failed_checks=list(self._last_failed_checks),at=finite(now),candidate_count=len(result),
            coaching_eligible=False,_source_key=(self._published or {}).get('key'))
        return result

    def record_delivery(self, identifier, status, model, *, current, now, dropped_parts=0):
        """Observe existing receipts only; cannot claim a slot or authorize speech."""
        if (not isinstance(identifier,str) or not 0<len(identifier)<=256
                or status not in ('queued','started','completed','failed','cancelled','expired','interrupted','muted')
                or finite(now) is None or type(dropped_parts) is not int or not 0<=dropped_parts<=256
                or not isinstance(model,dict) or current is None
                or model.get('_run')!=current[2]
                or not self._model_source(model,current,require_candidate=False)):
            return
        stage='completed_partial' if status=='completed' and dropped_parts else status
        old=self._delivery_diagnostics.get(identifier)
        if old and old.get('delivered'):return
        transitions=list(old.get('transitions',())) if old else []
        if not transitions or transitions[-1]['stage']!=stage:
            transitions.append(dict(stage=stage,at=float(now)))
        self._delivery_diagnostics[identifier]=dict(event_id=identifier,action=model['action'],
            window=model['window'],phase=model['phase'],lap=model.get('_lap'),
            evidence_ids=list(model['evidence_ids'])[:4],stage=stage,delivered=stage=='completed',
            dropped_parts=dropped_parts,transitions=transitions[-6:],
            _source_key=model['_source_key'])
        while len(self._delivery_diagnostics)>32:self._delivery_diagnostics.pop(next(iter(self._delivery_diagnostics)))

    def _evidence_current(self, model, current, now):
        if finite(now) is None or not self._model_source(model,current,require_candidate=False):return False
        stamp=finite(self._observed['safety'].get('practical_observed_at'))
        return (stamp is not None and 0<=now-stamp<1.
                and 0<current[1]['lap_number']-model['_latest_lap']<=MAX_LAP_AGE
                and 0<=now-model['_latest_end']<=MAX_AGE_S
                and self._conditions_current(model,current[1]))

    def conflicts(self, model, current, now):
        """A fresh measured contradiction may veto a cue, never invent one.

        This is independent of available recordings and cue cooldown: missing
        audio cannot turn contrary source evidence into a valid instruction.
        Missing, stale or invalidated slip evidence simply has no vote.
        """
        published=self._published
        if not published:return False
        action,window=model.get('action'),model.get('window')
        for evidence in published.get('vetoes',()):
            if (window==evidence['window'] and action==evidence['action']
                    and self._evidence_current(evidence,current,now)):return True
        opposite=OPPOSITES.get(action)
        if opposite:
            for evidence in published['models']:
                if (window==evidence['window'] and evidence['action']==opposite
                        and self._evidence_current(evidence,current,now)):return True
        return False

    def reconcile(self, models, current, now):
        return [model for model in models if not self.conflicts(model,current,now)]

    def receipt_current(self, model, current):
        return (self._model_source(model,current,require_candidate=True)
                and model.get('_run')==current[2] and model.get('_lap')==current[1].get('lap_number')
                and self._conditions_current(model,current[1]))

    def claim_cue(self, model):
        lap=model.get('_lap');key=(model.get('_source_key'),model.get('_slip_slot'))
        if type(lap) is not int:return False
        old=self._cooldown.get(key)
        if old is not None and lap-old<2:
            return model.get('_slip_cue_claimed') is True
        self._cooldown[key]=lap
        while len(self._cooldown)>128:self._cooldown.pop(next(iter(self._cooldown)))
        model['_slip_cue_claimed']=True
        return True

    def assess(self, assessment):
        if not assessment or not assessment['_model'].get('_slip_practical'):return
        model=assessment['_model'];observed,published=self._observed,self._published
        invalid=observed['invalidated'] if observed else frozenset()
        if (not observed or not published or not observed['available']
                or observed['key']!=published['key'] or model.get('_source_key')!=published['key']
                or model.get('_slip_serial')!=self.serial
                or any((row['session'],row['lap']) in invalid for row in model['support'])
                or any(lap in invalid for lap in assessment.get('_slip_compared_laps',()))):
            assessment.pop('_result',None);assessment['state']='CONDITIONS_CHANGED';return
        if assessment['state']!='OBSERVING':return
        baseline=model['_trial_baseline'];feature=model['feature']
        chain=model.get('_chain_context')
        outcome_baseline=chain['baseline'] if chain else baseline
        chain_rows={row['lap']:row for row in published['rows'] if chain and _group(row)==chain['group']}
        for row in sorted(published['rows'],key=lambda row:(row['end_s'],row['id'])):
            if (_group(row)!=model['_slip_group'] or row['start_s']<model['_delivered_at']
                    or row['lap']<model['_lap'] or row['physical_id'] in assessment['_seen']
                    or row['validity']=='PROVISIONAL'):
                continue
            outcome=chain_rows.get(row['lap']) if chain else row
            if outcome is None or outcome['validity']=='PROVISIONAL':
                # A member arrives before its later chain outcome. Do not
                # consume its physical id before the complete result exists.
                continue
            assessment['_seen'].add(row['physical_id'])
            metrics=row['metrics']
            # Follow driver inputs through consecutive burn, without declaring a fuel-biased time gain.
            previous=assessment.get('_last_input_pass',baseline)
            fuel,old=row['conditions']['fuel'],previous['conditions']['fuel']
            continuous=(row['lap']==previous['lap']+1 and None not in (old,fuel) and 0<=old-fuel<=6)
            limit=float('inf') if continuous else 6.
            if (row['validity']!='VALID' or (row['session'],row['lap']) in invalid
                    or not _comparable(row,baseline,fuel_limit=limit)
                    or row['practical'].get('traffic_clear') is not True
                    or any(metrics.get(key) is None for key in ('time_s','time_error_s',feature))
                    or outcome['validity']!='VALID' or not _comparable(outcome,outcome_baseline,fuel_limit=limit)
                    or outcome['practical'].get('traffic_clear') is not True
                    or not all(_body_evidence_usable(value) for value in
                               (row,baseline,outcome,outcome_baseline))
                    or any(outcome['metrics'].get(key) is None for key in ('time_s','time_error_s'))):
                assessment['excluded_passes']+=1;continue
            assessment['_last_input_pass']=row
            if not _comparable(row,baseline) or not _comparable(outcome,outcome_baseline):
                assessment['_fuel_changed']=True
            assessment['_deltas'].append(outcome['metrics']['time_s']-outcome_baseline['metrics']['time_s'])
            direction=model.get('direction',-1)
            assessment['_followed'].append((metrics[feature]-baseline['metrics'][feature])*direction>=CONTRAST[feature]/2)
            assessment['_safe'].append(_stable(row,baseline) and _stable(outcome,outcome_baseline)
                and _input_comparable(baseline['metrics'],metrics,feature))
            assessment['_errors'].append(outcome['metrics']['time_error_s']+outcome_baseline['metrics']['time_error_s'])
            # The approved success recording specifically says that corner
            # exit speed was retained. A later outcome-window endpoint cannot
            # stand in for that separately observed corner boundary.
            old_exit=finite(outcome_baseline['practical'].get('exit_speed_mps'))
            new_exit=finite(outcome['practical'].get('exit_speed_mps'))
            exit_known=old_exit is not None and new_exit is not None
            assessment.setdefault('_slip_exit_supported',[]).append(exit_known)
            assessment.setdefault('_slip_exit_safe',[]).append(exit_known and new_exit>=old_exit-.5)
            assessment.setdefault('_slip_compared_laps',[]).append((row['session'],row['lap']))
            assessment['compared_passes']=len(assessment['_deltas'])
            if assessment['compared_passes']>=3:
                if assessment.get('_fuel_changed'):
                    assessment['state']='INSUFFICIENT_COMPARISONS'
                    assessment['missing_reasons']=['FUEL_CHANGED']
                    return
                measured=median(assessment['_deltas'])
                assessment['delta_s']=round(measured,3)
                if not all(assessment['_slip_exit_supported']):
                    assessment['state']='INSUFFICIENT_COMPARISONS'
                    assessment['missing_reasons']=['CORNER_EXIT_SPEED_MISSING']
                    return
                assessment['state']=('IMPROVED' if measured<-(TIME_MARGIN_S+median(assessment['_errors']))
                    and all(assessment['_followed']) and all(assessment['_safe'])
                    and all(assessment['_slip_exit_safe']) else 'NO_CLEAR_CHANGE')
                return
        if assessment['excluded_passes']>=3:assessment['state']='CONDITIONS_CHANGED'

    def result_safe(self, model, current, now, token=None, required_s=2.5):
        return (self._model_source(model,current,require_candidate=False)
                and self._current(current,now,token=token,result=True,required_s=required_s)
                and self._conditions_current(model,current[1]))

    def status(self, current=None, now=None):
        def summaries(key):
            fields=('action','family','reason','actionable','text','members','kind','phase','gain_s','margin_s',
                    'evaluation_scope','evaluation_members','comparison_evidence','stage','shadow_only',
                    'policy_version','opposite_action','coaching_eligible','causal','tyre_warmth','evidence_ids')
            return [{field:deepcopy(model[field]) for field in fields if field in model}
                    for model in (self._published or {}).get(key,())
                    if self._evidence_current(model,current,now)][:8]
        current_source=current is not None and finite(now) is not None and self._source_current(current)
        publication=self._published or {}
        readiness=deepcopy(list(publication.get('readiness',()))[-16:]) if current_source else []
        # Invalidation and attempts are published before the worker runs. A
        # diagnostic must not advertise an old pair as selected during that gap.
        by_id={row['id']:row for row in publication.get('rows',())}
        for audit in readiness:
            observed=self._observed or {}
            invalidated=observed.get('invalidated',())
            attempted=observed.get('attempts',{}).get((audit['session'],audit['corner'],audit['window'],audit['stint_id']))
            latest_invalid=(audit['session'],audit['lap']) in invalidated
            superseded=attempted and attempted['lap']>audit['lap']
            for item in audit['actions']:
                reference=by_id.get(item.get('reference_id'))
                reason=('LATEST_INVALIDATED' if latest_invalid else 'LATEST_ATTEMPT_UNAVAILABLE' if superseded else
                        'REFERENCE_INVALIDATED' if reference is not None
                            and (reference['session'],reference['lap']) in invalidated else None)
                if reason:
                    item.update(selected=False,stage='SOURCE')
                    item['failed_checks']=list(dict.fromkeys([*item['failed_checks'],reason]))
            if any(item['selected'] for item in audit['actions']):
                audit['stage']='SELECTED' if any(item['selected'] and not item['shadow_only'] for item in audit['actions']) else 'RESEARCH_REVIEW_REQUIRED'
            elif latest_invalid or superseded:audit['stage']='SOURCE_INVALID'
        deliveries=[{key:deepcopy(value) for key,value in row.items() if not key.startswith('_')}
            for row in self._delivery_diagnostics.values()
            if current_source and row['_source_key']==publication.get('key')][-16:]
        return dict(mode='OBSERVATIONAL_TRIAL',version=VERSION,automatic_enabled=True,
            live_validated=False,physical_validation=False,learning_eligible=False,causal=False,
            reason=self.reason,candidate_count=len(self._published['models']) if self._published else 0,
            observed_candidates=summaries('models'),measured_comparisons=summaries('diagnostics'),
            candidate_readiness=readiness,source_rejections=deepcopy(publication.get('source_rejections',{}))
                if current_source else {},
            shadow_policy=SHADOW_POLICY,
            shadow_thresholds=dict(status='RESEARCH_HYPOTHESIS',slip_contrast_deg=SLIP_CONTRAST_DEG,
                entry_speed_difference_mps=CONTRAST['entry_speed'],throttle_ramp_ratio=1.3,
                throttle_start_difference_m=CONTRAST['throttle_start_m'],time_margin_s=TIME_MARGIN_S),
            shadow_candidates=summaries('shadow_models'),
            delivery_gate={key:deepcopy(value) for key,value in self._delivery_gate.items() if not key.startswith('_')}
                if current_source and self._delivery_gate.get('_source_key')==publication.get('key') else {},
            delivery_history=deliveries)
