"""Per-corner lap comparison from live samples. Measured differences only; no LLM.

Corner segments come from the definitions saved by file analysis, so segment
numbers match the comparison screen. Each clean pass is compared with the
driver's own fastest clean pass of that segment in this app run. Passes with
a car alongside, a yellow, an incident or a sample gap are never a reference
and never produce advice.
"""
from collections import deque, defaultdict
import math
import statistics

BRAKE_ON, THROTTLE_ON, THROTTLE_FULL = .08, .20, .95
MIN_LOSS_S = .10
SPEED_NOTE_KPH, DISTANCE_NOTE_M = 3., 8.
# Conservative observation filter, not an over/understeer threshold or an
# inference about intent: the 2026-10-22 race has a 6.27s wait below 2m/s.
PAUSE_SPEED_MPS, PAUSE_SECONDS = 2., 2.

def finite(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def corner_number(identifier):
    digits = ''.join(ch for ch in str(identifier) if ch.isdigit())
    return int(digits) if digits else None


def compare(current, best, track_length_m):
    """Measured differences of one pass against the reference pass."""
    item = {'id': current['id'], 'number': corner_number(current['id']), 'call': current.get('call'), 'position_pct': current['apex_pct'],
            'delta_s': round(current['duration_s'] - best['duration_s'], 3),
            'min_speed_delta_kph': round((current['min_speed_mps'] - best['min_speed_mps']) * 3.6, 1),
            'brake_delta_m': None, 'throttle_delta_m': None, 'findings': [], 'cause': 'time'}
    if track_length_m:
        for key, source in (('brake_delta_m', 'brake_pct'), ('throttle_delta_m', 'throttle_pct')):
            if current.get(source) is not None and best.get(source) is not None:
                item[key] = round(((current[source] - best[source] + .5) % 1 - .5) * track_length_m, 1)
    # Order follows the corner: the earliest measured difference is the one to try first.
    notes = []
    if item['brake_delta_m'] is not None and item['brake_delta_m'] <= -DISTANCE_NOTE_M:
        notes.append(('brake_early', f"제동을 약 {abs(item['brake_delta_m']):.0f}미터 일찍 시작했습니다"))
    if item['min_speed_delta_kph'] <= -SPEED_NOTE_KPH:
        notes.append(('min_speed', f"최저속도가 {abs(item['min_speed_delta_kph']):.0f}킬로미터 낮았습니다"))
    if item['throttle_delta_m'] is not None and item['throttle_delta_m'] >= DISTANCE_NOTE_M:
        notes.append(('throttle_late', f"가속 시작이 약 {item['throttle_delta_m']:.0f}미터 늦었습니다"))
    if notes:
        item['cause'], item['findings'] = notes[0][0], [text for _, text in notes]
    return item


def describe(item):
    # A confirmed official number or name; otherwise the automatic segment number of the screen.
    label = item.get('call') or (f"{item['number']}번 구간" if item.get('number') else '해당 구간')
    text = f"{label}에서 구간 최고보다 {abs(item['delta_s']):.2f}초 {'느렸습니다' if item['delta_s'] > 0 else '빨랐습니다'}."
    if item['delta_s'] > 0 and item['findings']:
        text += ' ' + ' '.join(finding + '.' for finding in item['findings'])
    return text


# Timing of the call before a corner, in seconds before the braking point of the reference pass.
CALL_DEFAULT_S = 4.5       # the length assumed when the caller does not say how long the sentence is
CALL_LEAD_S = 1.5          # room for fetching the clip and the driver's own hold before braking
CALL_EARLY_S = 8.          # not earlier than this before the sentence would have to start
CALL_END_S = .5            # the sentence ends at least this long before the braking point, or it is not started
CALL_ACCELERATING = .9


class LiveCornerCoach:
    def __init__(self, lookup=None):
        self.lookup = lookup  # identity -> saved corner definitions, or None
        self.checked_version = 0
        self.best = {}        # (car, track, layout) -> {corner id: reference pass}
        self.key = None
        self.geometry = {}    # same ids may refer to different physical segments after file analysis
        self.revision = 0
        self.reset()

    def reset(self):
        """A new run cannot reuse earlier condition or tyre observations."""
        self.revision += 1
        self.best.clear()
        self.references = defaultdict(lambda: deque(maxlen=24))
        self.comparison_key = None
        self.comparison_generation = 0
        self.comparison_retraction = 0
        self.previous = None
        self.active = None
        self.lap = {}
        self.brake_onset = None
        self.review = None
        # A bounded per-lap history serves questions and recurring-loss selection.
        # Keep all comparable deltas: omission from the top-three review does
        # not mean a corner had no loss. No new per-frame work or disk writes.
        self.question_history = deque(maxlen=5)
        self.last_pass = None
        self.last_measurement = None
        self.last_observation = None
        self.focus = None
        self.pause_since = None
        self.paused_lap = None

    @staticmethod
    def _conditions(sample):
        values=tuple(finite(sample.get(k)) for k in ('fuel_l','track_temp_c','tire_compound','track_wetness'))
        return values if None not in values and values[0]>=0 and values[2]>=0 and values[3]>0 else None

    @property
    def speech_revision(self):
        # Retraction counts describe all corners; an emitted reminder belongs
        # only to its focus's current/reference pair. Keep its immutable token
        # while unrelated evidence changes. Clearing/replacing that focus or
        # changing the global geometry/run/condition generation revokes it.
        focus = self.focus
        owner = ((focus['id'], tuple((p['run_id'], p['lap'], p['id'], p['entry_at'], p['exit_at'])
                                    for p in focus.get('source_passes', ()))) if focus else None)
        return (self.revision, self.comparison_generation, owner)

    def _comparison_scope(self, sample, identity):
        conditions=self._conditions(sample)
        stint=finite(sample.get('tire_set_id'))
        if (not sample.get('run_id') or stint is None or stint<0 or conditions is None
                or sample.get('comparison_traffic_context') in (None,'UNKNOWN')
                or not (identity.get('car_id') or identity.get('car_path'))
                or not (identity.get('track_id') or identity.get('track_path'))
                or identity.get('track_config') is None):
            return None
        mechanical=tuple(sample.get(k) for k in ('setup_fingerprint','brake_bias','tc_setting','abs_setting',
                                                'front_arb_raw','rear_arb_raw','rear_wing'))
        return (sample['run_id'],self.key,self.geometry.get(self.key),stint,*conditions[2:],mechanical)

    @staticmethod
    def _lmu_evidence(sample):
        from lmu_frame import comparison_evidence
        return comparison_evidence(sample)

    def _comparison_sample_known(self, sample):
        known = finite(sample.get('incidents')) is not None and sample['incidents'] >= 0
        if self.key[0] == 'lmu' and sample.get('incidents') is None:
            known = self._lmu_evidence(sample)
        return (known and sample.get('track_surface')==3
                and sample.get('session_state')==4 and sample.get('car_left_right')==1
                and finite(sample.get('session_flags')) is not None and not int(sample['session_flags']) & 0xC119
                and finite(sample.get('brake')) is not None and finite(sample.get('throttle')) is not None
                and sample.get('lmu_lap_invalidated') is not True and sample.get('lmu_count_lap_flag') not in (0,1)
                and sample.get('comparison_traffic_context') in ('CLEAR','REAR_ONLY'))

    def _clear_comparison(self):
        # Comparison discontinuity must not reset strict corner-control learning.
        self.comparison_generation += 1
        self.best.clear()
        self.references.clear()
        self.lap = {}
        self.review = self.focus = self.last_pass = None
        self.question_history.clear()
        if self.active:
            self.active['comparison_clean']=False

    def _reference(self, row):
        from setup_advisor import matches
        conditions=row.get('comparison_conditions')
        entry=finite(row.get('entry_speed_mps'))
        if not conditions or entry is None or not self._comparison_eligible(row):
            return None
        candidates=[p for p in self.references.get(row['id'],())
                    if p['lap'] != row['lap'] and p.get('comparison_key')==row.get('comparison_key')
                    and p.get('comparison_generation')==row.get('comparison_generation')
                    and matches(conditions,p.get('comparison_conditions') or ())
                    and finite(p.get('entry_speed_mps')) is not None
                    and abs(entry-p['entry_speed_mps'])*3.6<=3.]
        return min(candidates,key=lambda p:p['duration_s']) if candidates else None

    @staticmethod
    def _comparison_eligible(row):
        return (row.get('comparison_clean') is True and row.get('comparison_key') is not None
                and row.get('comparison_traffic_context') in ('CLEAR','REAR_ONLY'))

    @staticmethod
    def _compare(current, reference, length):
        item=compare(current,reference,length)
        # Matched fuel/temperature/entry and a tyre stint do not establish equal
        # wear or a causal benefit from a different driver input.
        item['cause']='time'
        item['comparison_eligible']=True
        item['comparison_traffic_context']=current['comparison_traffic_context']
        item['source_passes'] = [LiveCornerCoach._source(p) for p in (current, reference)]
        # Proximity is observed, driving intent and a setting effect are not.
        if 'REAR_ONLY' in (current['comparison_traffic_context'],reference['comparison_traffic_context']):
            item.update(cause='time',findings=[], findings_withheld='rear_only')
        return item

    @staticmethod
    def _source(p):
        """Bounded source identity in session-time seconds, including both pair members."""
        return dict(run_id=p.get('run_id'), lap=p['lap'], id=p['id'],
                    entry_at=p.get('entry_at', p['exit_at']-p['duration_s']), exit_at=p['exit_at'])

    def _retract(self, affected):
        """Withdraw exactly the observations and derived views using an invalid source."""
        retracted = False
        for key, p in tuple(self.lap.items()):
            if affected(self._source(p)):
                del self.lap[key]
                retracted = True
        for key, rows in self.references.items():
            retained = [p for p in rows if not affected(self._source(p))]
            retracted |= len(retained) != len(rows)
            self.references[key] = deque(retained, maxlen=24)
        if self.last_measurement and affected(self._source(self.last_measurement)):
            self.last_measurement = None
            retracted = True
        if self.last_observation and affected(self._source(self.last_observation)):
            retracted |= not self.last_observation.get('retracted', False)
            # Preserve object identity: CornerControls may already be collecting
            # the next active pass and must not mistake this for a new completion.
            self.last_observation.update(clean=False, comparison_clean=False, retracted=True)
        def depends(item):
            return item and any(affected(p) for p in item.get('source_passes', ()))
        if depends(self.last_pass):
            self.last_pass = None
            retracted = True
        if depends(self.focus):
            self.focus = None
            retracted = True
        if self.review and any(affected(p) for p in self.review.get('source_passes', ())):
            self.review = None
            retracted = True
        if retracted:
            self.comparison_retraction += 1
            self.best[self.key] = {key:min(rows,key=lambda p:p['duration_s'])
                                   for key,rows in self.references.items() if rows}
            self.question_history.clear()
        return retracted

    def _definitions(self, identity, now):
        key = (identity.get('game') or 'iracing', identity.get('car_id') or identity.get('car_path'), identity.get('track_id') or identity.get('track_path'),
               identity.get('track_config') or '')
        if key != self.key:
            self.key, self.definitions, self.checked_at = key, [], -math.inf
            self.reset()
        # File analysis may save definitions, and the driver may confirm turn numbers, while the car is on track.
        version = getattr(self.lookup, 'version', int)()  # changes when the driver settles turn numbers
        if self.lookup and (version != self.checked_version
                            or now - self.checked_at >= (5 if not self.definitions else 30)):
            self.checked_at, self.checked_version = now, version
            found = self.lookup(identity) or self.definitions
            definitions = sorted((dict(d) for d in found if all(finite(d.get(k)) is not None for k in ('entry_pct', 'apex_pct', 'exit_pct'))
                                  and d['entry_pct'] < d['apex_pct'] < d['exit_pct']), key=lambda d: d['entry_pct'])
            geometry = tuple((d['id'], d['entry_pct'], d['apex_pct'], d['exit_pct']) for d in definitions)
            if key in self.geometry and geometry != self.geometry[key]:
                # A corner number alone is not a reference identity. Drop all shifted ids,
                # including the partial lap and advice based on the former geometry.
                self.best.pop(key, None)
                self.reset()
            self.geometry[key] = geometry
            self.definitions = definitions
        return self.definitions

    def ingest(self, sample, identity, now, track_length_m=None):
        definitions = self._definitions(identity, now)
        if self.previous and sample.get('run_id') != self.previous.get('run_id'):
            self.reset()
        comparison_key=self._comparison_scope(sample,identity)
        if comparison_key != self.comparison_key:
            self.comparison_key=comparison_key
            self._clear_comparison()
        pct, at, speed = (finite(sample.get(k)) for k in ('distance_pct', 'session_time', 'speed_mps'))
        lap = sample.get('lap_number')
        valid = (definitions and pct is not None and 0 <= pct < 1 and at is not None and speed is not None
                 and type(lap) in (int, float) and sample.get('on_track') is True
                 and sample.get('is_replay') is False and sample.get('on_pit_road') is False)
        previous, self.previous = self.previous, ({**sample, 'distance_pct': pct, 'session_time': at, 'speed_mps': speed} if valid else None)
        if valid and self.paused_lap is not None and lap != self.paused_lap:
            self.paused_lap = None
        if not valid or previous is None:
            if not valid and (self.references or self.lap or self.focus):
                self._clear_comparison()
            self.pause_since = at if valid and 0 <= speed < PAUSE_SPEED_MPS else None
            self.active, self.brake_onset = None, None
            self.last_measurement = None
            return
        dt = at - previous['session_time']
        rollover = lap == previous['lap_number'] + 1 and previous['distance_pct'] > .9 and pct < .1
        step = pct - previous['distance_pct'] + (1 if rollover else 0)
        if not 0 < dt <= .5 or not 0 <= step < .05 or (lap != previous['lap_number'] and not rollover):
            self._clear_comparison()
            self.pause_since = at if 0 <= speed < PAUSE_SPEED_MPS else None
            self.active, self.brake_onset = None, None
            self.last_measurement = None
            return
        if 0 <= speed < PAUSE_SPEED_MPS:
            if self.pause_since is None:
                self.pause_since = at
            if at - self.pause_since >= PAUSE_SECONDS and self.paused_lap != lap:
                # Discard this lap, including passes before the wait. Recovery
                # from a stop is not a comparable corner-driving exercise.
                # Retain earlier references; revoke already queued coaching.
                self.revision += 1
                self.paused_lap = lap
                self.active, self.brake_onset = None, None
                self.lap = {}
                self.review = self.last_pass = self.last_measurement = self.focus = None
        else:
            self.pause_since = None
        if self.paused_lap == lap:
            return
        start, end = previous['distance_pct'], previous['distance_pct'] + step  # end may pass 1.0 at the line

        def crossing(boundary):
            for value in (boundary, boundary + 1):
                if start < value <= end:
                    return previous['session_time'] + (value - start) / step * dt if step else at
            return None

        brake, old_brake = finite(sample.get('brake')), finite(previous.get('brake'))
        throttle = finite(sample.get('throttle'))
        if brake is not None and old_brake is not None and old_brake <= BRAKE_ON < brake:
            self.brake_onset = pct
        dirty = (sample.get('incidents') != previous.get('incidents') or int(sample.get('session_flags') or 0) & 0xC108
                 or sample.get('car_left_right') in (2, 3, 4, 5, 6) or brake is None or throttle is None)
        impact = finite(sample.get('lmu_last_impact_et'))
        if impact is not None and impact != previous.get('lmu_last_impact_et'):
            self._retract(lambda p: p['run_id'] == sample.get('run_id')
                          and p['entry_at'] <= impact <= p['exit_at'])
        if impact is not None:
            if self.active:
                end_at = crossing(self.active['exit_pct'])
                if self.active['entry_at'] <= impact <= (end_at if end_at is not None else at):
                    if self.active['clean'] or self.active['comparison_clean']:
                        self.comparison_retraction += 1
                    self.active.update(clean=False, comparison_clean=False)
            else:
                dirty = dirty or previous['session_time'] < impact <= at
        verdict = {'invalidated': sample.get('lmu_lap_invalidated'), 'count_lap_flag': sample.get('lmu_count_lap_flag'),
                   'track_limits_steps': sample.get('lmu_track_limits_steps')}
        dirty = dirty or (verdict['invalidated'] is True and previous.get('lmu_lap_invalidated') is False)
        dirty = dirty or (verdict['count_lap_flag'] in (0, 1) and previous.get('lmu_count_lap_flag') == 2)
        context = sample.get('traffic_context', 'UNKNOWN')
        comparison_context=sample.get('comparison_traffic_context','UNKNOWN')
        # Keep the physical clean flag unchanged for strict consumers. The extra
        # comparison gate rejects unknown safety/conditions rather than filling them.
        comparison_clean=not dirty and comparison_key is not None and self._comparison_sample_known(sample)
        if sample.get('lmu_lap_invalidated') is True or sample.get('lmu_count_lap_flag') in (0,1):
            self._retract(lambda p: p['run_id'] == sample.get('run_id') and p['lap'] == lap)
            # A persistent unlocated lap verdict also applies to a newly opened
            # active pass, not just the frame on which the flag first changed.
            dirty = True
            comparison_clean = False
        active = self.active
        if active:
            active['min_speed_mps'] = min(active['min_speed_mps'], speed)
            active['clean'] = active['clean'] and not dirty
            active['comparison_clean'] &= comparison_clean
            if comparison_context not in ('CLEAR','REAR_ONLY'):
                active['comparison_traffic_context']=comparison_context
            elif comparison_context=='REAR_ONLY' and active['comparison_traffic_context']=='CLEAR':
                active['comparison_traffic_context']='REAR_ONLY'
            from setup_advisor import matches
            active['comparison_clean'] &= matches(active.get('comparison_conditions') or (),self._conditions(sample) or ())
            if context != 'SOLO':
                active['traffic_context'] = ('TRAFFIC_PRESENT' if context == 'TRAFFIC_PRESENT'
                                             or active['traffic_context'] == 'TRAFFIC_PRESENT' else 'UNKNOWN')
            active['lap_verdict'] = verdict
            if active['brake_pct'] is None and brake is not None and brake > BRAKE_ON and pct <= active['apex_pct']:
                active['brake_pct'] = pct
                active['brake_observed'] = self.brake_onset == pct
            if pct >= active['apex_pct'] and throttle is not None:
                if active['throttle_pct'] is None and throttle > THROTTLE_ON:
                    active['throttle_pct'] = pct
            exit_at = crossing(active['exit_pct'])
            if exit_at is not None:
                active['duration_s'] = exit_at - active['entry_at']
                active['exit_at'] = exit_at
                self.last_measurement = None
                self.active = None
                if active['duration_s'] > 0:
                    self._finished(active, track_length_m)
        if rollover:
            self._lap_finished(int(previous['lap_number']), track_length_m)
        if self.active is None:
            for definition in definitions:
                entry_at = crossing(definition['entry_pct'])
                if entry_at is None:
                    continue
                # Braking that began shortly before the segment still belongs to this corner.
                onset = self.brake_onset if brake is not None and brake > BRAKE_ON else None
                reach = 150 / track_length_m if track_length_m else .03
                if onset is not None and not 0 <= (definition['entry_pct'] - onset) % 1 <= reach:
                    onset = None
                entry_dirty = dirty or (impact is not None and entry_at <= impact <= at)
                self.active = {'id': definition['id'], 'call': definition.get('call'), 'apex_pct': definition['apex_pct'], 'exit_pct': definition['exit_pct'],
                               'entry_pct': definition['entry_pct'], 'entry_at': entry_at, 'lap': int(lap),
                               'run_id': sample.get('run_id'),
                               'min_speed_mps': min(speed, previous['speed_mps']), 'brake_pct': onset,
                               'brake_observed': onset is not None,
                               'throttle_pct': None, 'clean': not entry_dirty, 'traffic_context': context,
                               'comparison_clean': (not entry_dirty and comparison_clean and self._comparison_scope(previous,identity)==comparison_key
                                   and self._comparison_sample_known(previous)),
                               'comparison_traffic_context':comparison_context,
                               'comparison_key':comparison_key, 'comparison_generation':self.comparison_generation,
                               'comparison_conditions':self._conditions(sample),
                               'entry_speed_mps':previous['speed_mps']+(speed-previous['speed_mps'])*(entry_at-previous['session_time'])/dt,
                               'lap_verdict': verdict}
                break

    def _finished(self, corner_pass, track_length_m):
        self.last_observation = dict(corner_pass)
        self.last_measurement = dict(corner_pass) if self._eligible(corner_pass) else None
        best = self.best.setdefault(self.key, {})
        reference = self._reference(corner_pass)
        self.lap[corner_pass['id']] = corner_pass
        if not self._comparison_eligible(corner_pass):
            self.last_pass = {'id': corner_pass['id'], 'lap': corner_pass['lap'], 'delta_s': None,
                              'traffic_context': corner_pass.get('traffic_context', 'UNKNOWN'),
                              'comparison_eligible': False, 'number': corner_number(corner_pass['id'])}
            return
        self.last_pass = ({**self._compare(corner_pass, reference, track_length_m), 'lap': corner_pass['lap']} if reference
                          else {'id': corner_pass['id'], 'number': corner_number(corner_pass['id']), 'call': corner_pass.get('call'),
                                'lap': corner_pass['lap'], 'delta_s': None,'comparison_eligible':True,
                                'source_passes': [self._source(corner_pass)],
                                'comparison_unavailable_reason':'no_matching_reference'})

    def _lap_finished(self, lap_number, track_length_m):
        best = self.best.setdefault(self.key, {})
        passes, self.lap = self.lap, {}
        # Each retained pass belongs to the current uninterrupted comparison scope.
        passes = {key: p for key, p in passes.items() if self._comparison_eligible(p)}
        references={key:self._reference(p) for key,p in passes.items()}
        compared = [self._compare(p,references[key],track_length_m) for key,p in passes.items() if references[key]]
        self.question_history.append({'lap': lap_number,
                                      'corners': [{'id': c['id'], 'delta_s': c['delta_s']} for c in compared]})
        for corner_pass in passes.values():
            rows=self.references[corner_pass['id']]
            if not any(p['lap']==corner_pass['lap'] for p in rows):
                rows.append(corner_pass)
            if corner_pass['id'] not in best or corner_pass['duration_s'] < best[corner_pass['id']]['duration_s']:
                best[corner_pass['id']] = corner_pass
        self.focus = None
        if not compared:
            return  # the first clean pass of a segment only supplies its reference
        losses = sorted((c for c in compared if c['delta_s'] >= MIN_LOSS_S), key=lambda c: -c['delta_s'])
        gains = sorted((c for c in compared if c['delta_s'] < 0), key=lambda c: c['delta_s'])
        self.review = {'lap': lap_number, 'compared': len(compared), 'losses': losses[:3], 'loss_count': len(losses),
                       'source_passes': [p for c in compared for p in c['source_passes']],
                       'best_gain': gains[0] if gains else None,
                       'total_loss_s': round(sum(c['delta_s'] for c in losses), 2)}
        if losses:
            # Prefer a persistent loss over a single unusually slow pass. All
            # three consecutive laps need a clean solo observation of this corner.
            recent = list(self.question_history)[-3:]
            recurring = []
            if len(recent) == 3 and [r['lap'] for r in recent] == list(range(lap_number-2,lap_number+1)):
                for item in losses:
                    deltas = [next((c['delta_s'] for c in row['corners'] if c['id']==item['id']),None) for row in recent]
                    if all(delta is not None and delta >= MIN_LOSS_S for delta in deltas):
                        recurring.append((statistics.median(deltas),item))
            worst = max(recurring,key=lambda pair:pair[0])[1] if recurring else losses[0]
            source = passes[worst['id']]
            reference = references[worst['id']]
            until = reference.get('brake_pct') if reference.get('brake_pct') is not None else source['entry_pct']
            self.focus = {'id': worst['id'], 'number': worst['number'], 'call': worst.get('call'), 'cause': worst['cause'], 'until_pct': until, 'loss_s': worst['delta_s'],
                          'source_passes': worst['source_passes'],
                          'text': ('최근 3랩 연속 손실이 관측된 구간입니다. ' if recurring else '') + f'{lap_number}랩 ' + describe(worst),
                          'recurring_laps': 3 if recurring else 1, 'announced': False}

    @staticmethod
    def _eligible(item):
        return item.get('clean') is True and item.get('traffic_context') == 'SOLO'

    def reminder(self, sample, lap_seconds, track_length_m=None, speech_s=(CALL_DEFAULT_S,)):
        """The one corner to mention, once, early enough for the whole sentence to end before its braking point.

        speech_s lists how long each wording takes, longest first; 'fits' is the first one there is room for.
        The time to the braking point comes from the speed now (a straight is driven much faster than the lap average).
        """
        focus, pct, pace = self.focus, finite(sample.get('distance_pct')), finite(lap_seconds)
        if not focus or focus['announced'] or pct is None or pace is None or not 20 < pace < 1800:
            return None
        speed, length = finite(sample.get('speed_mps')), finite(track_length_m)
        # Still accelerating down the straight: the car arrives a little sooner than this speed says.
        per_s = speed / length / CALL_ACCELERATING if length and speed is not None and speed > 10 else 1 / pace
        seconds = ((focus['until_pct'] - pct) % 1) / per_s
        for index, needed in enumerate(speech_s):
            if needed + CALL_LEAD_S <= seconds <= needed + CALL_EARLY_S:
                focus['announced'] = True
                return {**focus, 'fits': index, 'margin_pct': (needed + CALL_END_S) * per_s}
        return None

    def view(self):
        best = self.best.get(self.key, {}) if self.key else {}
        definitions = getattr(self, 'definitions', [])
        return {'available': bool(definitions),
                'reason': None if definitions else '이 차량·트랙의 구간 정의가 없습니다. 주행 파일을 한 번 분석하면 다음 주행부터 구간별로 비교합니다.',
                'corner_count': len(definitions), 'reference_corners': len(best),
                'reference_basis': '같은 실행·레이아웃·타이어 스틴트·컴파운드·노면에서 연료·온도·진입 속도가 비교 가능한 통과',
                'comparison_skipped_reason': ('이번 랩은 트랙 위 저속 정차가 관측돼 코너 비교와 개선 안내에서 제외합니다. 다음 랩부터 다시 비교합니다.'
                                              if self.paused_lap is not None else
                                              'LMU 랩 유효성 또는 충돌 정보를 확인할 수 없어 비교를 보류합니다.'
                                              if self.key and self.key[0] == 'lmu' and self.previous
                                              and self.previous.get('incidents') is None and not self._lmu_evidence(self.previous)
                                              else None),
                'last_lap': self.review, 'last_corner': self.last_pass,
                'focus': {k: v for k, v in self.focus.items() if k != 'announced'} if self.focus else None}


def call_seconds(text):
    """Budget at 1.0x; the original estimate was measured with clips played at 1.15x."""
    return (len(''.join((text or '').split())) / 5.5 + 1.) * 1.15


def lap_answer(view):
    if not view or not view.get('available'):
        return None
    if view.get('comparison_skipped_reason'):
        return view['comparison_skipped_reason']
    review = view.get('last_lap')
    if not review:
        return '아직 구간별로 비교할 완료 랩이 없습니다. 깨끗하게 통과한 기록이 구간마다 한 번 쌓인 뒤 다음 랩부터 비교합니다.'
    if not review['losses']:
        text = f"{review['lap']}랩은 비교한 {review['compared']}개 구간 모두 구간 최고와 0.1초 이내였습니다."
    else:
        parts = [f"{review['lap']}랩은 비교한 {review['compared']}개 구간 중 " + describe(review['losses'][0])]
        if len(review['losses']) > 1:
            parts.append('다음은 ' + ', '.join(f"{c.get('call') or str(c['number']) + '번 구간'} {c['delta_s']:.2f}초" for c in review['losses'][1:]) + ' 손실입니다.')
        parts.append(f"0.1초 이상 잃은 구간의 합은 {review['total_loss_s']:.2f}초입니다.")
        text = ' '.join(parts)
    gain = review.get('best_gain')
    if gain:
        text += f" {gain.get('call') or str(gain['number']) + '번 구간'}은 구간 최고를 {abs(gain['delta_s']):.2f}초 줄였습니다."
    return text + ' 구간 번호는 코너 비교 화면의 자동 구간 번호입니다.'


def corner_answer(view):
    if not view or not view.get('available'):
        return None
    if view.get('comparison_skipped_reason'):
        return view['comparison_skipped_reason']
    last = view.get('last_corner')
    if not last:
        return '아직 깨끗하게 통과한 구간 기록이 없습니다.'
    if last.get('comparison_eligible') is False:
        return '방금 구간은 교통 또는 관측 조건이 달라 단독 주행 기준과 비교하지 않았습니다.'
    if last.get('delta_s') is None:
        return f"방금 {last.get('call') or str(last['number']) + '번 구간'}은 같은 조건으로 비교할 통과 기록이 아직 없습니다."
    text = '방금 ' + describe(last)
    if last.get('findings_withheld'):
        text += ' 뒤차가 관측된 통과가 포함돼 제동·속도·가속의 세부 해석은 보류했습니다.'
    elif last['delta_s'] > 0 and not last['findings']:
        text += ' 제동 시작·최저속도·가속 시작 위치는 구간 최고와 큰 차이가 없었습니다.'
    return text
