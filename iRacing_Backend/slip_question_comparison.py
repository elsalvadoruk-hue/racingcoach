"""Private manual-question comparison receipts, never action/live-HUD grants.

Current completed provisional observations stay provisional. Only previous
VALID independent passes enter the reference. Physical validation stays None;
the source owner can separately publish descriptive practical observations.
"""
from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
import secrets
import weakref

from slip_events import _eligible, _observation
from slip_history import CHECKS, MAX_ROWS, _HASH, clean_pass, digest, finite, group_key
from slip_learning import VERSION, personal_band

_RECEIPTS = OrderedDict()
_PHASES = ('entry','mid','exit')
_OUTCOMES = ('time_s','time_error_s','end_speed','corrections','relifts','settling_s')


@dataclass(frozen=True)
class LiveSlipQuestionValidation:
    run_id: str
    generation: int
    session: str
    scope: str
    setup: str
    setup_fingerprint: str
    method: str
    geometry: str
    calibration: str
    source_report: str
    origin_report: str
    geometry_report: str
    reference_report: str

    def valid(self):
        return (isinstance(self.run_id,str) and 0 < len(self.run_id) <= 256
                and type(self.generation) is int and self.generation >= 0
                and self.method in ('body_rear_v1','body_beta_v1')
                and isinstance(self.setup_fingerprint,str) and len(self.setup_fingerprint) in (24,64)
                and all(c in '0123456789abcdef' for c in self.setup_fingerprint)
                and all(isinstance(getattr(self,k),str) and _HASH.fullmatch(getattr(self,k)) for k in
                        ('session','scope','setup','geometry','calibration','source_report','origin_report',
                         'geometry_report','reference_report')))


def _packet_digest(packet):
    return digest({key:value for key,value in packet.items() if key != 'comparison_token'})


def resolve(packet, context):
    """JSON flags cannot create a receipt; target and numeric content are bound."""
    if not isinstance(packet,dict):
        return None
    token = packet.get('comparison_token')
    if not isinstance(token,str):
        return None
    ref = _RECEIPTS.get(token)
    owner = ref() if ref else None
    receipt = owner.receipt if owner is not None else None
    if receipt is None or receipt['token'] != token:
        return None
    return owner.resolve(packet,context,receipt=receipt)


class SlipQuestionComparison:
    def __init__(self, validation=None, *, practical=False):
        self.validation = validation if type(validation) is LiveSlipQuestionValidation and validation.valid() else None
        self.practical = practical is True
        self.receipt = None

    def reset(self):
        receipt = self.receipt
        if receipt:
            _RECEIPTS.pop(receipt['token'],None)
        self.receipt = None

    def invalidate(self, invalidated):
        receipt = self.receipt
        if receipt and set(invalidated).intersection(receipt['laps']):
            self.reset()

    def build(self, packet, rows, history, window, *, invalidated=()):
        """Run band calculations on the worker; never edits current validity."""
        if self.practical and self.validation is None:
            return self._build_practical(packet, rows, history, window, invalidated=invalidated)
        v = self.validation
        if (v is None or not isinstance(packet,dict) or packet['run_id'] != v.run_id
                or packet['generation'] != v.generation or getattr(window,'kind',None) != 'outcome'
                or getattr(window,'boundaries_verified',None) is not True
                or getattr(window,'session',None) != v.session or getattr(window,'lap',None) != packet['lap']
                or set(getattr(window,'reason_codes',())) - {'LAP_NOT_COMPLETED'}
                or not isinstance(history,(list,tuple)) or len(history) > MAX_ROWS):
            return None
        frames = getattr(window,'frames',())
        if (not isinstance(frames,tuple) or not 2 <= len(frames) <= 4096
                or any(not isinstance(f,dict) or f.get('on_track') is not True or f.get('on_pit_road') is not False
                       or f.get('is_replay') is not False or finite(f.get('incidents')) is None for f in frames)
                or len({f['incidents'] for f in frames}) != 1):
            return None
        try:
            current = [clean_pass(row) for row in rows]
            previous = [r for raw in history if (r := clean_pass(raw)) is not None]
        except (TypeError,ValueError,OverflowError,RecursionError):
            return None
        invalid = set(invalidated) | {(r['session'],r['lap']) for r in previous if r['validity']=='INVALID'}
        if (not 1 <= len(current) <= 3 or any(r is None for r in current)
                or len({r['phase'] for r in current}) != len(current)):
            return None
        outcomes, laps = [], set()
        for row in current:
            if (row['game'] != 'iracing' or row['source'] != 'IRACING_LIVE'
                    or row['validity'] not in ('VALID','PROVISIONAL')
                    or any(row[k] != getattr(v,k) for k in ('session','scope','setup','method','geometry','calibration'))
                    or not all(row['checks'][k] for k in CHECKS)
                    or any(value is None for values in ('conditions','controls') for value in row[values].values())
                    or any(row['metrics'][k] is None for k in (*_OUTCOMES,'entry_speed','peak_deg'))
                    or (row['session'],row['lap']) in invalid):
                return None
            unique, conflicts = {}, set()
            for prior in previous:
                if (group_key(prior) != group_key(row) or prior['session'] != row['session']
                        or prior['setup'] != row['setup'] or prior['lap'] >= row['lap']
                        or prior['end_s'] >= row['start_s'] or (prior['session'],prior['lap']) in invalid):
                    continue
                key = prior['physical_id']
                if key in unique and unique[key] != prior:
                    conflicts.add(key)
                else:
                    unique[key] = prior
            references = sorted((r for key,r in unique.items() if key not in conflicts and _eligible(r)
                                 and all(r['metrics'][k] is not None for k in _OUTCOMES)),
                                key=lambda r:(r['end_s'],r['id']))[-120:]
            band = personal_band(_observation(row,row['start_s']),[_observation(r,r['end_s']) for r in references])
            if band['status'] == 'unavailable':
                continue
            support = [r for r in references if r['physical_id'] in set(band['support_ids'])]
            model = digest([VERSION,group_key(row),row['session'],row['setup'],support])
            review = band['status'] != 'within' and band['delta_s'] < 0
            outcomes.append(dict(phase=row['phase'],method=row['method'],model_id=model,
                status='review' if review else band['status'],comparison=band['status'],
                peak_deg=row['metrics']['peak_deg'],low_deg=band['low_deg'],high_deg=band['high_deg'],
                tolerance_deg=band['tolerance_deg'],delta_s=band['delta_s'],
                reference_time_s=band['reference_time_s'],sample_count=band['sample_count'],fast_count=band['fast_count']))
            # All admitted references can affect matching/selection, so later
            # invalidation of any such lap conservatively revokes this receipt.
            laps.update((r['session'],r['lap']) for r in references)
            laps.add((row['session'],row['lap']))
        if not outcomes:
            return None
        return dict(packet_digest=_packet_digest(packet),outcomes=outcomes,laps=frozenset(laps),validation=v,
                    conditions=deepcopy(current[0]['conditions']),controls=deepcopy(current[0]['controls']))

    def publish(self, packet, proposed):
        """The source owner calls this only after its generation/lifecycle check."""
        self.reset()
        practical = proposed is not None and proposed.get('capability') == 'estimated_observation'
        if proposed is None or proposed['packet_digest'] != _packet_digest(packet):
            return packet
        if practical and (not self.practical or self.validation is not None):
            return packet
        if not practical and (self.validation is None or self.validation is not proposed['validation']):
            return packet
        token = secrets.token_hex(24)
        self.receipt = dict(proposed,token=token)
        _RECEIPTS[token] = weakref.ref(self)
        while len(_RECEIPTS) > 32:
            _RECEIPTS.popitem(last=False)
        return dict(packet,comparison_token=token)

    def resolve(self, packet, context, *, receipt=None):
        v = self.validation
        receipt = self.receipt if receipt is None else receipt
        if receipt is not None and receipt.get('capability') == 'estimated_observation':
            return self._resolve_practical(packet, context, receipt)
        if (v is None or receipt is None or receipt['validation'] is not v
                or receipt['token'] != packet.get('comparison_token')
                or receipt['packet_digest'] != _packet_digest(packet)):
            return None
        if packet['run_id'] != v.run_id or packet['generation'] != v.generation:
            return None
        identity = context.get('identity') or {}
        clean_identity = {key:value if isinstance(value,str) and len(value)<=256 else str(value) if type(value) is int else None
            for key,value in ((key,identity.get(key)) for key in ('game','car_path','car_id','track_path','track_id','track_config'))}
        snapshot = context.get('snapshot') or {}
        if digest(clean_identity) != v.scope or snapshot.get('setup_fingerprint') != v.setup_fingerprint:
            return None
        for key,field,tolerance in (('fuel','fuel_l',6),('temp','track_temp_c',3),('compound','tire_compound',0),('wet','track_wetness',0)):
            value = finite(snapshot.get(field))
            if value is None or abs(value-receipt['conditions'][key]) > tolerance:
                return None
        for key,field in (('bb','brake_bias'),('abs','abs_setting'),('tc','tc_setting')):
            value = finite(snapshot.get(field))
            if value is None or abs(value-receipt['controls'][key]) > 1e-5:
                return None
        outcomes = deepcopy(receipt['outcomes'])
        states = {row['status'] for row in outcomes}
        whole = next(iter(states)) if len(outcomes)==3 and {row['phase'] for row in outcomes}==set(_PHASES) and len(states)==1 else None
        voice = ('slip_reference_review' if whole=='review' else 'slip_recent_'+whole) if whole and v.method=='body_rear_v1' else 'slip_recent_observation'
        # The worker may reset/revoke while the bounded result is copied.
        # Resolve the one captured receipt, then check that it is still owned.
        ref = _RECEIPTS.get(receipt['token'])
        if self.receipt is not receipt or self.validation is not v or ref is None or ref() is not self:
            return None
        return dict(phases=outcomes,whole_corner_status=whole,voice_key=voice,
                    comparison_eligible=True,learning_eligible=False,recommendation=None,
                    current_lap_validated=packet['validity']=='VALID',basis='previous_valid_passes_current_completed_observation')

    def _build_practical(self, packet, rows, history, window, *, invalidated):
        from slip_live_passes import LiveSlipWindow
        from slip_lmu_passes import LmuSlipWindow
        from slip_practical import build_practical_feedback
        if (type(window) not in (LiveSlipWindow, LmuSlipWindow) or window.kind != 'outcome'
                or not isinstance(packet, dict) or window.run_id != packet.get('run_id')
                or window.lap != packet.get('lap') or not isinstance(rows, (list, tuple))
                or not 1 <= len(rows) <= 3 or not isinstance(history, (list, tuple)) or len(history) > MAX_ROWS
                or not window.frames or (window.session, window.lap) in set(invalidated)):
            return None
        observed = {item.get('phase'):item.get('peak_deg') for item in packet.get('observations', ())
                    if isinstance(item, dict)}
        invalid = set(invalidated)
        previous = [row for row in history if isinstance(row, dict)
                    and (row.get('session'),row.get('lap')) not in invalid]
        outcomes, laps, metas = [], set(), []
        for row in rows:
            meta = row.get('practical') if isinstance(row, dict) else None
            if (not isinstance(meta, dict) or row.get('session') != window.session
                    or row.get('lap') != window.lap or meta.get('producer_generation') != window.generation
                    or meta.get('stint_id') != window.practical_stint_id
                    or observed.get(row.get('phase')) != (row.get('metrics') or {}).get('peak_deg')):
                return None
            built = build_practical_feedback(row,previous,epoch=packet['generation'],
                exit_at=window.exit_at,run_id=window.run_id,corner_label=packet['corner_label'],trusted_live=True)
            if built.get('presentation') is None:
                continue
            outcomes.append(built['presentation'])
            metas.append(meta)
            laps.update(tuple(pair) for pair in built['support_laps'])
            laps.add(tuple(built['current_lap']))
        if not outcomes:
            return None
        last = window.frames[-1]
        # Preserve raw setting equality separately from unit-qualified metrics.
        # An unqualified brake-bias value is never presented as a percentage.
        fields = ('setup_fingerprint','tire_compound','track_wetness','brake_bias',
                  'abs_setting','tc_setting','incidents','fuel_l','track_temp_c')
        current = rows[0]
        return dict(capability='estimated_observation',packet_digest=_packet_digest(packet),outcomes=outcomes,
            laps=frozenset(laps),run_id=window.run_id,generation=packet['generation'],
            producer_generation=window.generation,stint_id=window.practical_stint_id,scope=current['scope'],
            snapshot={key:last.get(key) for key in fields},validation=None)

    def _resolve_practical(self, packet, context, receipt):
        if (not self.practical or self.validation is not None or receipt['token'] != packet.get('comparison_token')
                or receipt['packet_digest'] != _packet_digest(packet)
                or packet.get('run_id') != receipt['run_id'] or packet.get('generation') != receipt['generation']):
            return None
        scope = context.get('slip_question_scope') or {}
        if (scope.get('producer_generation') != receipt['producer_generation']
                or scope.get('practical_stint_id') != receipt['stint_id']):
            return None
        identity = context.get('identity') or {}
        clean_identity = {key:value if isinstance(value,str) and len(value)<=256 else str(value) if type(value) is int else None
            for key,value in ((key,identity.get(key)) for key in ('game','car_path','car_id','track_path','track_id','track_config'))}
        if digest(clean_identity) != receipt['scope']:
            return None
        snapshot = context.get('snapshot') or {}
        for key,expected in receipt['snapshot'].items():
            actual = snapshot.get(key)
            if key == 'setup_fingerprint':
                if actual != expected:
                    return None
                continue
            actual,expected = finite(actual),finite(expected)
            tolerance = 6. if key == 'fuel_l' else 3. if key == 'track_temp_c' else 1e-5
            if (actual is None) != (expected is None) or actual is not None and abs(actual-expected) > tolerance:
                return None
        outcomes = deepcopy(receipt['outcomes'])
        ref = _RECEIPTS.get(receipt['token'])
        if self.receipt is not receipt or ref is None or ref() is not self:
            return None
        return dict(capability='estimated_observation',phases=outcomes,whole_corner_status=None,
            voice_key='slip_recent_observation',comparison_eligible=any(row['prior_count'] > 0 for row in outcomes),
            learning_eligible=False,recommendation=None,physical_validation=False,
            current_lap_validated=packet['validity']=='VALID',basis='recent_observed_passes_conditions_not_controlled')
