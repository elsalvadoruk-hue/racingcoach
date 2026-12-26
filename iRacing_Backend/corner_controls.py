"""Cockpit advice attributed to the setting used in each corner phase."""
from collections import defaultdict, deque
from control_support import permitted
from control_maps import adjacent, authorized, trial_target
from control_followup import ControlFollowup, FIELDS, LABELS
from control_evidence import (BrakeEvidence, ExitEvidence, common_braking, comparable_input,
                              fresh, mechanical_settings, similar_exit)
from control_delivery import ControlAttempt, control_fits, control_required, selected_timing, tc_trial
from temerario_controls import CAR as TEMERARIO, PRACTICE_SESSIONS

from driving_learning import evaluate, paired, repeated_setting_order
from live_controls import MIN_RUN_S, finite, pedal_ratio
from live_corners import CALL_ACCELERATING, CALL_EARLY_S, CALL_LEAD_S, call_seconds
from setup_advisor import matches
from race_braking import BIAS_KEY, BIAS_STEP, BrakingSamples, bias_phrase, bias_target


# These keys select the driver's existing per-control alert preferences only.
ALERTS = {'brake_bias': 'control_bias_forward', 'tc': 'control_tc_more', 'abs': 'control_abs_more'}
PHASES = {'brake_bias': 'brake', 'abs': 'brake', 'tc': 'power'}
TRIALS = {'forward': 'BB 앞', 'rearward': 'BB 뒤', 'tc': 'TC 강화', 'abs': 'ABS 강화'}


def conditions(s):
    fuel, temp, compound, wet = (finite(s.get(k)) for k in ('fuel_l','track_temp_c','tire_compound','track_wetness'))
    return (fuel if fuel is not None and fuel >= 0 else None, temp,
            compound if compound is not None and compound >= 0 else None,
            wet if wet is not None and wet > 0 else None)


def impaired(s):
    return (bool(int(s.get('engine_warnings') or 0) & ~0x20) or bool(s.get('pit_repair_left_s'))
            or bool(s.get('tow_time_s')) or s.get('lmu_parts_detached') is True or s.get('lmu_overheating') is True)


def setting(sample, control):
    value = finite(sample.get(FIELDS[control]))
    if value is None or value < 0 or (control == 'brake_bias' and not 0 < value < 100):
        return None
    return value


class CornerControls:
    def __init__(self):
        self.authority = None
        self.reset()

    def bind_authority(self, vehicle, metadata, sample, tire_set, log=None):
        # Preserve completed A/B passes across a single control change only.
        scope = (vehicle.get('game'), vehicle.get('car_path'), vehicle.get('car_id'), vehicle.get('car_version'), sample.get('session_num'),
                 metadata.get('session_type'), metadata.get('car_rule_set_known') is True,
                 metadata.get('car_rule_set'), sample.get('setup_fixed') is False,
                 tire_set, sample.get('tire_compound'), sample.get('track_wetness'),
                 tuple(metadata.get('wet_compounds') or ()), sample.get('setup_fingerprint'))
        if scope != self.authority:
            if log is not None and self.followup.current:
                self.followup.cancel(sample,sample['session_time'],log)
            self.authority = scope
            self.rows.clear()
            self.cached.clear()
            self.changed_from.clear()
            self.card = None
            self.followup = ControlFollowup()
            self.feedback = self.completed_row = None
            if self.pass_data:
                self.pass_data['valid'] = False

    def reset(self):
        self.revision = None
        self.pass_data = self.finished = self.card = None
        self.previous = None
        self._next_check = 0.
        self.rows = defaultdict(lambda: deque(maxlen=24))
        self.shown = {}
        self.tried = set()
        self.changed_from = {}
        self.cached = {}
        self.braking = BrakingSamples()
        self.bias_car = self.track_length = None
        self.bias_heard = set()
        self.bias_receipts = {}
        self._verdict_signature = None
        self.followup = ControlFollowup()
        self.feedback = self.completed_row = None

    def completed_trial(self, card, sample):
        """Bridge a TC radio trial to the same physical comparison as a card."""
        key, lap = card['opportunity']
        reference = next((r for r in reversed(self.rows.get(key, ())) if r['lap'] == lap), None)
        self.tried.add((key, 'tc'))
        self.followup.begin(card, sample, reference)

    def ingest(self, corners, s, context, counter, bias_car=None, length=None, diagnostics=None,
               brake_profile=None):
        driving = s.get('on_track') is True and s.get('is_replay') is False and s.get('on_pit_road') is False
        if corners.revision != self.revision or not driving:
            if (self.revision != corners.revision or self.rows or self.pass_data or self.card or self.braking.samples
                    or self.followup.current or self.followup.notice):
                if diagnostics is not None:
                    self.followup.cancel(s,s['session_time'],diagnostics)
                self.reset()
            self.revision = corners.revision
        if not driving:
            return
        self.revoke_scoring(s)
        self.bias_car, self.track_length = bias_car, finite(length)
        if bias_car in BIAS_STEP and getattr(corners, 'definitions', ()):
            self.braking.ingest(s, context=='SOLO' and not impaired(s), self._mechanical(s))
        previous, self.previous = self.previous, (s['session_time'], finite(s.get('speed_mps')))
        completed = corners.last_observation
        if completed is not self.finished:
            self.finished = completed
            if completed and self.pass_data and self.pass_data['key'] == (completed['id'], completed['lap']):
                self._sample(self.pass_data, s, context, counter)
                row = self._finish(completed, self._speed_at(previous, s, completed['exit_at']))
                if row and brake_profile and 'abs' in row['engaged']:
                    row['profile'] = brake_profile(row['lap'],row['window'])
                self.completed_row = row
                if diagnostics is not None:
                    for control in FIELDS:
                        opportunity = (completed['id'],completed['lap'])
                        if row and control in row['engaged']:
                            diagnostics.trace(control,opportunity,'engaged')
                            stage = 'measured' if control in row['measured'] else 'missing_signals'
                        else:
                            stage = 'rejected'
                        diagnostics.trace(control,opportunity,stage)
                if diagnostics is not None and row and row.get('braking'):
                    diagnostics.mark('brake_bias', (completed['id'],completed['lap']), 'measured_pass')
            self.pass_data = None
        active = corners.active
        if not active or not active.get('call') and bias_car not in BIAS_STEP:
            self.pass_data = None
            return
        key = (active['id'], active['lap'])
        if self.pass_data is None or key != self.pass_data['key']:
            self.pass_data = dict(key=key, apex=active['apex_pct'], exit=active['exit_pct'],
                entry_speed=self._speed_at(previous, s, active['entry_at']),
                valid=True, settings={}, initial={k:setting(s,k) for k in FIELDS},
                condition=conditions(s), mechanical=self._mechanical(s),
                start=active['entry_at'], last=s['session_time'], held={}, signals=set(), time_error=.05, corrections=0,
                acceleration=ExitEvidence(), braking=BrakeEvidence(), unchanged=True,
                was_counter=False, steering_known=True, abs_known=True, abs_time=0.,
                phase_time={'brake': 0., 'power': 0.})
        # Late impact verdicts belong to the entire active corner, even when
        # their timestamp is older than this collector's previous frame.
        self.pass_data['valid'] &= active['clean']
        self._sample(self.pass_data, s, context, counter)

    def revoke_scoring(self, s):
        invalid_lap = s.get('lmu_lap_invalidated') is True or s.get('lmu_count_lap_flag') in (0,1)
        impact = finite(s.get('lmu_last_impact_et'))
        verdict = (s.get('lap_number'),invalid_lap,impact)
        if verdict == self._verdict_signature:
            return
        self._verdict_signature = verdict
        if not invalid_lap and impact is None:
            return
        active = self.pass_data
        if active and ((invalid_lap and active['key'][1]==s.get('lap_number'))
                       or impact is not None and active['start'] <= impact <= s['session_time']):
            active['valid'] = False
        for key,rows in self.rows.items():
            retained=[r for r in rows if not (invalid_lap and r['lap']==s.get('lap_number'))
                      and not (impact is not None and r.get('observed_start',float('inf'))<=impact<=r.get('observed_end',-float('inf')))]
            if len(retained)!=len(rows):
                self.rows[key]=deque(retained,maxlen=24)
                self.cached.pop(key,None)
                if self.card and self.card.get('corner') == key:
                    self.card=None

    @staticmethod
    def _speed_at(previous, current, at):
        if previous:
            t, v = previous
            end, w = current['session_time'], finite(current.get('speed_mps'))
            if t <= at <= end and 0 < end-t <= .2 and v is not None and w is not None:
                return v + (w-v) * (at-t) / (end-t)
        return None

    _mechanical = staticmethod(mechanical_settings)

    def _sample(self, p, s, context, counter):
        dt = s['session_time'] - p['last']
        p['last'] = s['session_time']
        brake, throttle = pedal_ratio(s.get('brake')), pedal_ratio(s.get('throttle'))
        if (brake is None or throttle is None or not 0 <= dt <= .12+1e-9 or not fresh(s) or context != 'SOLO'
                or s.get('car_left_right') != 1 or s.get('track_surface') != 3 or s.get('session_state') != 4
                or s.get('session_flags') is None or int(s['session_flags']) & 0xC119
                or s.get('lmu_lap_invalidated') or s.get('lmu_count_lap_flag') in (0, 1)
                or impaired(s) or self._mechanical(s) != p['mechanical']
                or conditions(s)[2:] != p['condition'][2:]):
            p['valid'] = False
            return
        p['time_error'] = max(p['time_error'], dt * 2)
        if s['distance_pct'] > p['exit']:
            return
        speed = s['speed_mps']
        braking = s['distance_pct'] <= p['apex'] and brake > .2 and speed > 22
        power = s['distance_pct'] >= p['apex'] and throttle > .5 and brake < .05 and speed > 15
        if power and self.track_length and 'power_input' not in p:
            p['power_input'] = (s['distance_pct']*self.track_length, speed, finite(s.get('gear')), throttle)
        p['braking'].observe(s, braking, brake, counter)
        p['acceleration'].observe(s, s['distance_pct']>=p['apex'], throttle, brake, counter)
        p['unchanged'] &= all(setting(s, k)==v for k,v in p['initial'].items())
        p['steering_known'] &= counter is not None
        p['corrections'] += int(counter is True and not p['was_counter'])
        p['was_counter'] = counter is True
        for phase, engaged in (('brake', braking), ('power', power)):
            if engaged:
                p['phase_time'][phase] += dt
        # A change after releasing the brake is irrelevant to that braking event.
        # If the driver brakes again at the new value before exit, discard the mixed pass.
        for control in FIELDS:
            engaged = brake > .05 if PHASES[control] == 'brake' else throttle > .5 and brake < .05
            if engaged:
                p['settings'].setdefault(control, set()).add(setting(s,control))
        # Retain steering alone as an observation, never a trial direction.
        for signal, seen in (('brake_correction', braking and counter is True),
                             ('power_correction', power and counter is True)):
            p['held'][signal] = p['held'].get(signal, 0.) + dt if seen else 0.
            if p['held'][signal] >= MIN_RUN_S:
                p['signals'].add(signal)

    def _finish(self, corner, exit_speed):
        p = self.pass_data
        if not (p['valid'] and corner['clean'] and corner['traffic_context'] == 'SOLO'):
            return
        settings = {k:v for k,v in p['initial'].items() if v is not None}
        engaged = set()
        for control, values in p['settings'].items():
            if len(values) > 1:
                return  # the setting changed while it mattered
            value = next(iter(values))
            if value is None:
                settings.pop(control, None)
            else:
                settings[control] = value
                if p['phase_time'][PHASES[control]] >= MIN_RUN_S:
                    engaged.add(control)
        if not engaged or not p['steering_known'] or p['entry_speed'] is None or exit_speed is None:
            return
        key, lap = p['key']
        brake, exit_run = p['braking'], p['acceleration']
        trial = brake.action()
        if trial:
            p['signals'].add(trial)
        if exit_run.spin:
            p['signals'].add('spin')
        if exit_run.support and not exit_run.interrupted and not exit_run.wheel_missing:
            p['signals'].add('tc')
        measured = set()
        if exit_run.measured and not exit_run.interrupted and not exit_run.wheel_missing:
            measured.add('tc')
        if brake.ready and brake.duration >= MIN_RUN_S:
            measured.update(('abs','brake_bias'))
        row = dict(id=f'{key}/{lap}', scope='stint', window=key, kind='corner', source='LIVE',
                   observed_start=corner['exit_at']-corner['duration_s'],observed_end=corner['exit_at'],
                   run='stint', lap=lap, ordinal=lap, traffic='SOLO', controls=settings, engaged=engaged,
                   condition=p['condition'], conditions=dict(zip(('fuel','temp','compound','wet'), p['condition'])),
                   mechanical=p['mechanical'], signals=p['signals'],
                   unchanged=p['unchanged'], measured=measured, support=exit_run.support, entry=p['entry_speed'],
                   fuel=p['condition'][0], temp=p['condition'][1],
                   other=(settings.get('abs'),settings.get('brake_bias')),
                   brake_onset=brake.onset, brake_speed=getattr(brake,'speed',None),
                   power_input=p.get('power_input'),
                   brake_input=((brake.onset*self.track_length,brake.speed,brake.onset_gear,brake.peak)
                                if self.track_length and brake.start is not None else None),
                   brake_peak=brake.peak, brake_gear=getattr(brake,'onset_gear',None),
                   brake_travel=brake.travel, brake_trail=brake.trail,
                   brake_pct=corner['brake_pct'] if corner['brake_observed'] else None,
                   metrics=dict(time_s=corner['duration_s'], time_error_s=p['time_error'],
                                entry_speed=p['entry_speed']*3.6, end_speed=exit_speed*3.6,
                                corrections=p['corrections'], spin_s=exit_run.longest, lock_s=brake.longest,
                                lift=exit_run.lift))
        if self.rows[key] and self.rows[key][-1]['lap'] >= lap:
            return
        if self.bias_car in BIAS_STEP:
            row['braking'] = self.braking.measure(corner,self.track_length,self.bias_car)
            if row['braking']:
                measured.add('brake_bias')
        self.rows[key].append(row)
        self.cached.pop(key, None)
        return row

    @staticmethod
    def _benefit(pairs, control):
        # Paired times are only one outcome. Require a separate benefit on
        # later passes and reject compensating losses in the same corner.
        metric = 'spin_s' if control == 'tc' else 'lock_s'
        for old, new in pairs:
            a,b = old['metrics'], new['metrics']
            measured = control in old['measured']
            if measured != (control in new['measured']) or not comparable_input(old,new,control):
                return False
            if control == 'abs':
                comparison = common_braking(old,new)
                if not comparison:
                    return False
                first, last = comparison
                if (last[0] > first[0] + max(3., first[0]*.05)
                        or max(first[1],last[1]) < .05 and max(a['lock_s'],b['lock_s']) < .15):
                    return False
            if (b['corrections'] > a['corrections'] or b['lift'] > a['lift']+.05
                    or measured and b[metric] > a[metric]+.05 or b['end_speed'] < a['end_speed']-.5):
                return False
            if not (b['end_speed'] >= a['end_speed']+1 or b['corrections']<a['corrections']
                    or measured and b[metric] <= a[metric]-.15):
                return False
        return True

    def conflicting_trial(self, key, lap):
        """A separate exit producer must not skip a repeated braking symptom."""
        rows = self.rows.get(key)
        if not rows or len(rows)<2 or rows[-1]['lap'] != lap:
            return False
        first, last = rows[-2], rows[-1]
        return (0 < lap-first['lap'] <= 3 and first['controls']==last['controls']
                and first['mechanical']==last['mechanical']
                and bool(first['signals'] & last['signals'] & {'abs','forward','rearward'}))

    def _recommend(self, definition, s, practice, allows, permit, car, meta):
        key = definition['id']
        rows = self.rows.get(key)
        if not rows:
            return
        settings = {k:setting(s,k) for k in FIELDS}
        current = conditions(s)
        mechanical = self._mechanical(s)
        eligible = [r for r in rows if r['mechanical'] == mechanical and r.get('unchanged')
                    and set(r['controls'])==set(FIELDS)]
        # Match current fuel to the latest lap. paired() checks fuel within each independent trial.
        comparable = [r for r in eligible if matches(current, r['condition'], fuel_limit=float('inf'))]
        # Bias has a separate physical comparison. Failure there must not fall
        # through to a faster elapsed time or a larger, unrelated BB change.
        for control in ('tc','abs'):
            value = settings[control]
            if not allows(ALERTS[control]) or value is None:
                continue
            subset = [r for r in comparable if control in r['engaged']
                      and all(settings[k] == v for k, v in r['controls'].items() if k != control)]
            old = [r for r in subset if r['controls'][control] == value]
            if len(old) < 4:
                continue
            for target in sorted({r['controls'][control] for r in subset} - {value}, key=lambda v: abs(v-value)):
                if not permit(control, target):
                    continue
                other = [r for r in subset if r['controls'][control] == target]
                if len(other) < 4:
                    continue
                cache_key = (control, value, target, tuple(r['lap'] for r in old), tuple(r['lap'] for r in other))
                cache = self.cached.setdefault(key, {})
                if cache_key not in cache:
                    pairs = paired(old, other, control=control)
                    if len(pairs) < 4:
                        # Nearest-fuel matching from the later setting can strand the first lap.
                        reverse = paired(other, old, control=control)
                        if len(reverse) > len(pairs):
                            pairs = [(a,b) for b,a in reverse]
                    outcome = evaluate(pairs) if repeated_setting_order(pairs) else None
                    if len(cache) >= 32:
                        cache.clear()
                    cache[cache_key] = (max(pairs[-1], key=lambda r:r['ordinal'])['condition']
                                        if outcome and not outcome['preferred_low'] and self._benefit(pairs, control) else None)
                if cache[cache_key] and matches(current, cache[cache_key], fuel_limit=6):
                    return control, target, None
        if not practice or len(rows)<2 or s.get('setup_fixed') is True:
            return
        last = list(rows)[-2:]
        if (not 0 <= s['lap_number']-last[-1]['lap'] <= 1 or not 0 < last[1]['lap']-last[0]['lap'] <= 3
                or not all(r in eligible and r['controls']==settings for r in last)):
            return
        a,b = last
        if (None in current or any(None in r['condition'] or r['condition'][2:]!=current[2:]
                or abs(r['temp']-current[1])>3 or abs(r['fuel']-current[0])>10 for r in last)
                or abs(a['fuel']-b['fuel'])>5 or abs(a['entry']-b['entry'])>2):
            return
        signals = a['signals'] & b['signals']
        if 'tc' in signals and self.conflicting_trial(key, b['lap']):
            return
        actions = []
        for action in ('rearward','forward','tc','abs'):
            control = 'brake_bias' if action in ('forward','rearward') else action
            if (action not in signals or not allows(ALERTS[control]) or (key,control) in self.tried
                    or any(control not in row['engaged'] for row in last)):
                continue
            if action == 'tc':
                if not similar_exit(a,b,self.track_length):
                    continue
            elif (not self.track_length or abs(a['brake_onset']-b['brake_onset'])*self.track_length>12
                  or abs(a['brake_peak']-b['brake_peak'])>.1 or a['brake_gear']!=b['brake_gear']
                  or abs(a['brake_speed']-b['brake_speed'])>1.5):
                continue
            target = trial_target(car, meta, s, action)
            if target is not None and permit(control, target):
                actions.append((control,target,action))
        if len(actions)==1:
            return actions[0]
        if len(rows)>=3 and not {'power_correction','brake_correction'}<=signals:
            third = rows[-3]
            for symptom,control in (('power_correction','tc'),('brake_correction','brake_bias')):
                if (symptom in signals and symptom in third['signals'] and third in comparable
                        and third['controls']==settings and allows(ALERTS[control])):
                    return control, None, 'observe'

    def update_card(self, corners, s, now, length, session, context, radio, occupied, ledger=None, vehicle=None):
        """Display only on the immediate approach, withdrawing a card as soon as it goes stale."""
        definitions = getattr(corners, 'definitions', ())
        pct, speed, length = (finite(v) for v in (s.get('distance_pct'), s.get('speed_mps'), length))
        lap = s.get('lap_number')
        session = str(session or '').strip().lower()
        practice = session in PRACTICE_SESSIONS
        if not practice and session != 'race':
            self.card = None
            self.feedback = None
            self.followup.cancel(s,now,radio.control_trials)
            return
        car = (vehicle or {}).get('car_path') if (vehicle or {}).get('game')=='iracing' else None
        def permit(control, target, source=s):
            if car == TEMERARIO:
                return permitted(vehicle, radio.metadata, source, control, target)
            return adjacent(car,radio.metadata,source,control,target,previously_used=True)
        if self.card and self.card['target'] is not None:
            control = self.card['control']
            source = {**s, FIELDS[control]: self.card['initial']}
            if not permit(control, self.card['target'], source):
                self.card = None
                self.followup.cancel(s,now,radio.control_trials)
        active = self.followup.current
        if active and not radio.allows(ALERTS[active['control']]):
            self.followup.cancel(s,now,radio.control_trials)
        for control, (_, applied, _) in tuple(self.changed_from.items()):
            value = finite(s.get(FIELDS[control]))
            if value is None or abs(value-applied)>.00002:
                del self.changed_from[control]
        change = self.followup.observe(s,now,radio.control_trials)
        if change:
            self.changed_from[change[0]] = change[1]
        if self.completed_row is not None:
            self.followup.passage(self.completed_row,s,now,radio.control_trials)
            self.completed_row = None
        notice = self.followup.notice
        limit = finite(s.get('control_workload_in_s', s.get('workload_in_s')))
        self.feedback = (notice if notice and not occupied and context=='SOLO' and not corners.active
                         and fresh(s) and not impaired(s) and s.get('track_surface') == 3
                         and s.get('car_left_right')==1 and radio.control_window(s,'',now)
                         and radio.allows(ALERTS[notice['control']]) and authorized(radio.metadata,s,notice['control'])
                         and permit(notice['control'],notice['target'])
                         and limit is not None and limit >= 6 else None)
        if self.feedback:
            radio.control_trials.trace(notice['control'],notice.get('opportunity',notice['id']),
                                       'displayed',s,notice['level'])
        if self.card and s.get(FIELDS[self.card['control']]) != self.card['initial']:
            self.card = None
        if (not self.rows or not definitions or pct is None or speed is None or speed <= 15 or not length or lap is None
                or self.feedback or not fresh(s)
                or context != 'SOLO' or s.get('car_left_right') != 1 or occupied
                or s.get('track_surface') != 3 or s.get('lmu_lap_invalidated') or s.get('lmu_count_lap_flag') in (0,1)
                or impaired(s)
                or not radio.control_window(s, '', now) or corners.active
                or any(d['entry_pct'] <= pct <= d['exit_pct'] for d in definitions)):
            self.card = None
            return
        next_corner = min(definitions, key=lambda d:(d['entry_pct'] - pct) % 1)
        name, key = next_corner.get('call'), next_corner['id']
        target_lap = lap + int(next_corner['entry_pct'] < pct)
        entry = next_corner['entry_pct']
        onsets = [r['braking'].get('brake_onset_m',r['braking']['onset_m'])/length if r.get('braking') else r['brake_pct']
                  for r in self.rows.get(key, ())]
        brake_lead = max(((entry-p) % 1 for p in onsets if p is not None
                          and (entry-p) % 1 <= 150/length), default=0.)
        end = ((entry-pct) % 1 - brake_lead) * length / speed * CALL_ACCELERATING
        if (not name and self.bias_car not in BIAS_STEP) or end < CALL_LEAD_S or end > 20:
            self.card = None
            return
        if self.card:
            if (self.card['corner'] == key and self.card['call'] == name and self.card['lap'] == target_lap
                    and now < self.card['expires_at'] and radio.allows(ALERTS[self.card['control']])
                    and (self.card['level']=='A' or limit is not None and limit >= CALL_LEAD_S)
                    and self.card['settings'] == self._signature(s)):
                # Acceleration can move the entry closer than projected at
                # selection. New frames may shorten, never extend, this offer.
                self.card['expires_at'] = min(self.card['expires_at'],now+end-CALL_LEAD_S)
                return
            self.card = None
        if self.followup.current or self.shown.get(key) == target_lap or now < getattr(self, '_next_check', 0):
            return
        self._next_check = now + .25
        target_ticks = None
        if (session=='race' and car==self.bias_car and car in BIAS_STEP and radio.allows(BIAS_KEY)
                and authorized(radio.metadata,s,'brake_bias')):
            radio.control_trials.mark('brake_bias', (key,target_lap), 'evaluated')
            target_ticks=bias_target(self.rows.get(key,()),car,s,conditions(s),self._mechanical(s))
            if target_ticks is not None and permit('brake_bias',target_ticks/100):
                radio.control_trials.mark('brake_bias', (key,target_lap), 'evidence')
            else:
                target_ticks = None
        choice = (('brake_bias',target_ticks/100,None) if target_ticks is not None else
                  self._recommend(next_corner, s, practice, radio.allows, permit, car, radio.metadata) if name else None)
        if not choice:
            return
        control, target, action = choice
        level = 'A' if action=='observe' else 'B' if action else 'C'
        log = radio.control_trials
        opportunity = f'corner/{key}/{target_lap}'
        log.trace(control,opportunity,'observation' if level=='A' else 'trial_evidence',s,level,
                  initial=s.get(FIELDS[control]),target=target)
        if (key,control) in self.followup.blocked or self.feedback:
            log.trace(control,opportunity,'conflict',s,level)
            return
        if action == 'observe' and not radio.control_available(control):
            log.trace(control,opportunity,'disabled',s,level)
            return
        voice_action = target_ticks is not None or action in ('tc','abs','forward')
        if ledger is not None and not ledger.available(control, now, screen_only=not voice_action):
            log.trace(control,opportunity,'cooldown',s,level)
            return
        parts = None
        returning = self.changed_from.get(control)
        restore = False
        if target_ticks is not None:
            head = f'다음 {name}.' if name and not name.startswith('다음 ') else (name or '다음 코너')+'.'
            parts = [head,bias_phrase(target_ticks)]
            text = ' '.join(parts)
            reason = '한 클릭 다른 두 쌍 이상에서 축 미끄러짐이 줄고 같은 속도까지의 감속 거리가 짧아졌습니다.'
        elif action=='observe':
            phase = '탈출' if control=='tc' else '제동'
            text = f'{name} {phase} 때 반대 조향이 반복됐습니다.'
            reason = '설정 영향은 확인되지 않았습니다.'
        elif action:
            # This is the one line rendered by the HUD. The voice parts stay
            # independent so a caption never selects an unrecorded phrase.
            phase = ' 탈출' if control == 'tc' else ''
            unit = '%' if control == 'brake_bias' else ''
            initial = s[FIELDS[control]]
            text = (f'{name}{phase} {TRIALS[action]} {initial:g}→{target:g}{unit} 시험'
                    f' · 악화 시 {initial:g}{unit} 복귀')
            reason = {'tc': '두 뒷바퀴의 슬립과 가속 회복 지연 또는 조향·페달 보정이 반복됐습니다.',
                      'forward': '제동 초반 뒤축의 미끄러짐과 반대 조향이 반복됐습니다.',
                      'rearward': '제동 초반 앞축의 미끄러짐과 약한 감속이 반복됐습니다.',
                      'abs': '두 차축이 함께 미끄러졌고 감속이 약했으며 관측된 ABS 개입이 적었습니다.'}[action]
            if voice_action:
                from radio_phrases import PHRASES
                head = f'다음 {name}.' if not name.startswith('다음 ') else name+'.'
                if control == 'tc':
                    parts = [head, tc_trial(int(target),crossed_line=target_lap==lap)]
                else:
                    parts = [head, PHRASES[ALERTS[control]][1][1 if control=='abs' else 0]]
        else:
            value = f'{target:g}' + ('퍼센트' if control == 'brake_bias' else '')
            restore = returning and returning[:2] == (target, s[FIELDS[control]]) and returning[2] != key
            text = f'다음 {name}, {LABELS[control]} {value}.'
            if restore:
                text = (f'다음 {name}, 앞 바이어스 {value}로 복귀하세요.' if control == 'brake_bias'
                        else f'다음 {name}, 이전 {LABELS[control]} 맵으로 복귀하세요. {value}입니다.')
            reason = '한 설정만 다른 비교에서 구간 시간이 반복해서 줄었고 탈출 속도와 조향 안정성을 확인했습니다.'
        needed = call_seconds(text)
        earliest = needed + CALL_EARLY_S
        if parts and end > earliest:
            # A short HUD label may stand for a much longer recording. Use
            # the same width of approach window for the measured sentence.
            timing, _ = selected_timing(radio, parts)
            if control_fits(s,timing,preparing=True,until=end):
                earliest = max(earliest, control_required(timing,preparing=True) + CALL_EARLY_S - CALL_LEAD_S)
        if (not needed + CALL_LEAD_S <= end <= earliest or not radio.control_window(s, text, now)
                or level != 'A' and (limit is None or limit < needed + CALL_LEAD_S)):
            log.trace(control,opportunity,'no_window',s,level)
            if target_ticks is not None:
                radio.control_trials.mark('brake_bias', (key,target_lap), 'no_window')
            return
        self.card = dict(id=opportunity, corner=key, lap=target_lap, call=name,
                         text=text, reason=reason, control=control, initial=s[FIELDS[control]], target=target,
                         action=action, settings=self._signature(s), shown_at=now, expires_at=now+end-CALL_LEAD_S,
                         delivery='screen', timing='corner')
        self.shown[key] = target_lap
        if ledger is not None:
            ledger.observation_shown_at[control]=now
        self.card['level']=level
        if restore:
            self.card['restore'] = True
        log.trace(control,opportunity,'displayed',s,level,initial=self.card['initial'],target=target)
        if parts:
            self.card['bias_parts']=parts
            self.card['voice_key']=BIAS_KEY if target_ticks is not None else ALERTS[control]
            log.mark(control,(key,target_lap),'candidate')
        else:
            log.trace(control,opportunity,'screen_only',s,level)
        if target is not None:
            self.card['return_if_worse'] = self.card['initial']
            self.card['reason'] += f" 불안정해지거나 탈출이 느려지면 원래 값({self.card['initial']:g})으로 복귀하세요."
            reference = next((r for r in reversed(self.rows[key]) if r['unchanged']
                              and r['controls'].get(control)==self.card['initial']
                              and r['mechanical']==self._mechanical(s)), None)
            self.followup.begin(dict(self.card,entry=entry),s,reference)
        if level=='B':
            self.tried.add((key, control))

    def view(self):
        if self.feedback:
            return {k:v for k,v in self.feedback.items() if k not in ('opportunity','other','entry')}
        if self.card:
            return {k:v for k,v in self.card.items() if k not in ('settings','bias_parts','queued','attempt','next_audio_check')}

    def bias_valid(self,token,s,radio,now):
        c=self.card
        if not c or 'bias_parts' not in c or (c['id'],c['initial'],c['target'],self.revision)!=token:
            return False
        attempt=c.get('attempt')
        return (self._signature(s)==c['settings'] and now<c['expires_at'] and radio.control_window(s,'',now)
                and (not attempt or control_fits(s,attempt.timing,until=c['expires_at']-now+CALL_LEAD_S)))

    def speak_bias(self,s,radio,now,ready,occupied):
        """The legacy bias slot is shared by all immediate corner trials."""
        c=self.card
        if not c or 'bias_parts' not in c:
            return
        attempt = c.get('attempt')
        if attempt:
            attempt.observe(radio, s)
            if not attempt.ready(now):
                return
        if now < c.get('next_audio_check', 0):
            return
        opportunity = (c['corner'], c['lap'])
        log = radio.control_trials
        token=(c['id'],c['initial'],c['target'],self.revision)
        control, key = c['control'], c['voice_key']
        case=(c['corner'],control,c['initial'],c['target'])
        if case in self.bias_heard or not radio.allows(key):
            log.trace(control,c['id'],'cooldown' if case in self.bias_heard else 'disabled',s,c['level'])
            return
        if occupied or any(e['group']=='control_advice' and radio.valid(e,now) for e in radio.pending):
            log.mark(control, opportunity, 'occupied')
            log.trace(control,c['id'],'occupied',s,c['level'])
            return
        if not self.bias_valid(token,s,radio,now):
            log.mark(control, opportunity, 'no_window')
            log.trace(control,c['id'],'no_window',s,c['level'])
            return
        parts=list(c['bias_parts'])
        c['next_audio_check'] = now + .5
        if not ready(parts[0]):
            parts[0]='다음 코너.'
        timing, pending = selected_timing(radio, parts)
        if pending:
            log.trace(control,c['id'],'audio_pending',s,c['level'])
            return
        if not timing or not all(ready(p) for p in parts):
            log.mark(control, opportunity, 'audio_missing')
            log.trace(control,c['id'],'audio_missing',s,c['level'])
            return
        if not control_fits(s,timing,preparing=True,until=c['expires_at']-now+CALL_LEAD_S):
            log.mark(control, opportunity, 'no_window')
            log.trace(control,c['id'],'no_window',s,c['level'])
            return
        if attempt and not attempt.same_audio(timing):
            attempt.closed = True
            return
        text=' '.join(parts)
        event=radio.emit(key,now,c['text'],role='coach',ttl=min(3,c['expires_at']-now),
                         cooldown=0,group='control_advice',condition=('corner_bias',token),
                         speech_text=text,speech_parts=parts,prepared_only=True)
        if event:
            log.mark(control, event['id'], 'queued')
            event['control_level']=c['level']
            c['queued']=True
            if not attempt:
                attempt = c['attempt'] = ControlAttempt(radio, s, control, c['id'])
            attempt.register(radio, event, timing, target=c['target'])
            if len(self.bias_receipts)>=48:
                del self.bias_receipts[next(iter(self.bias_receipts))]
            self.bias_receipts[event['id']]=case

    def bias_delivery(self,identifier,status):
        if status in ('started','completed'):
            case=self.bias_receipts.pop(identifier,None)
            if case:
                self.bias_heard.add(case)

    @staticmethod
    def _signature(s):
        return tuple(s.get(field) for field in FIELDS.values()) + (s.get('track_wetness'),s.get('tire_compound')) + CornerControls._mechanical(s)
