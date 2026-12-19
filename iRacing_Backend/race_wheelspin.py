"""Driver feedback after repeated measured power-on wheelspin at a named GT3 corner."""
from collections import defaultdict, deque

from corner_controls import CornerControls, impaired
from control_delivery import ControlAttempt, DRIVER_SECONDS, control_fits, selected_timing, tc_trial as trial
from control_maps import TC_MAPS as MAPS, positions as control_positions
from control_evidence import ExitEvidence, fresh, similar_exit
from live_controls import finite, pedal_ratio
from radio_policy import quiet_window
from temerario_controls import CAR as TEMERARIO, rule_available, session_allowed


TRIAL_LEVELS = range(2, 13)
KEY = 'control_tc_wheelspin'
SYMPTOM = '가속 때 뒷바퀴가 자꾸 헛돕니다.'


def voice_catalog():
    # Other confirmed corner names may have a corresponding custom recording.
    return ([f'{n}번 코너.' for n in range(1, 31)] + ['YOKOHAMA-S.', SYMPTOM]
            + [trial(n,crossed) for crossed in (False,True) for n in TRIAL_LEVELS])


class RaceWheelspin:
    def __init__(self):
        self.scope = None
        self.race = None
        self.observed = defaultdict(set)
        self.sent_laps = deque(maxlen=2)
        self.reset_stint()

    def reset_stint(self):
        self.passes = defaultdict(lambda: deque(maxlen=3))
        self.reported = set()
        self.offers = {}
        self.receipts = {}
        self.current = self.finished = self.last_t = self.quiet_since = None
        self.gear = self.map_value = self.map_since = self.gear_since = None
        self.incidents = self.dirty_lap = None
        self.practice = False

    @staticmethod
    def _fresh_wheels(s):
        speed = finite(s.get('speed_mps'))
        wheels = [finite(s.get(k+'_wheel_speed')) for k in ('LF','RF','LR','RR')]
        return (speed is not None and speed>15 and None not in wheels
                and min(wheels)>=.55*speed and max(wheels)<=1.6*speed)

    def _sample_pass(self, active, s, clean, signature, gap, counter=None):
        key = (active['id'], active['lap'])
        other = (s.get('abs_setting'), s.get('brake_bias'), s.get('tc_setting_2'))
        if self.current is None or self.current['key'] != key:
            self.current = dict(key=key, lap=active['lap'], call=active.get('call'), stamp=signature,
                                temp=finite(s.get('track_temp_c')), clean=True,
                                entry=finite(s.get('speed_mps')), fuel=finite(s.get('fuel_l')),
                                other=other, evidence=ExitEvidence(), measured=False, spin=False,
                                eligible=True, support=None)
        row = self.current
        temp = finite(s.get('track_temp_c'))
        row['clean'] &= (clean and not gap and row['stamp'] == signature and fresh(s)
                         and temp is not None and row['temp'] is not None and abs(temp-row['temp'])<=3)
        gas, brake = pedal_ratio(s.get('throttle')), pedal_ratio(s.get('brake'))
        if not row['clean'] or gas is None or brake is None:
            row['clean'] = False
            return
        power = s['distance_pct'] >= active['apex_pct']
        evidence = row['evidence']
        evidence.observe(s, power, gas, brake, counter, gear_since=self.gear_since)
        row['eligible'] &= (row['other'] == other and s.get('setup_fixed') is False
                            and finite(other[0]) is not None and finite(other[1]) is not None)
        if power and gas >= .65 and brake < .02 and evidence.wheel_missing:
            row['clean'] = False
        row['measured'], row['spin'] = evidence.measured, evidence.spin
        if not evidence.interrupted and row['eligible']:
            row['support'] = evidence.support
        else:
            row['support'] = None

    def _finish(self, obs, now, diagnostics):
        row = self.current
        self.current = None
        if not (obs and row and row['key'] == (obs['id'], obs['lap']) and row['clean'] and row['measured']
                and obs['clean'] and obs.get('call') == row['call']):
            return
        key, lap = row['key']
        history = self.passes[key]
        if history and history[-1]['key'][1] >= lap:
            return
        history.append(row)
        diagnostics.mark('tc', row['key'], 'measured_pass')
        if row['spin']:
            diagnostics.mark('tc', row['key'], 'wheelspin_pass')
        if key in self.reported or not row['spin']:
            return
        # The trial and the simple symptom have distinct evidence thresholds.
        # An intervening rejected lap supplies no evidence. A measured normal
        # exit, a setting change or a changed call cancels the old comparison.
        previous = history[-2] if len(history) >= 2 else None
        supported = bool(previous and previous['stamp'] == row['stamp'] and previous['call'] == row['call']
                         and similar_exit(previous, row, self.track_length))
        symptom = (len(history)==3 and [x['key'][1] for x in history] == [lap-2,lap-1,lap]
                   and sum(x['spin'] for x in history) >= (3 if self.practice else 2)
                   and all(x['stamp']==row['stamp'] and x['call']==row['call']
                           and abs(x['temp']-row['temp'])<=3 for x in history))
        if symptom or (self.practice and supported):
            self.offers[key] = dict(row=row, until=now+45, entry=obs['entry_pct'], queued=False, next_check=now,
                                    supported=supported, symptom=symptom)
        elif not supported:
            diagnostics.trace('tc',row['key'],'insufficient_support')

    def ingest(self, identity, corners, s, context, radio, now, ready, occupied=False, *, practice=False,
               counter=None, tire_set=None, trials=None, conflicting_trial=None):
        car = identity.get('car_path')
        race = (radio.run_id,car,s.get('session_num'))
        if race != self.race:
            self.race = race
            self.observed.clear()
            self.sent_laps.clear()
        eligible = (identity.get('game')=='iracing' and (car in MAPS or car == TEMERARIO)
                    and session_allowed(radio.metadata, practice)
                    and s.get('on_track') is True and s.get('is_replay') is False and s.get('on_pit_road') is False)
        authority = (radio.metadata.get('car_rule_set'), radio.metadata.get('car_rule_set_known'))
        scope = (race, corners.revision, car, s.get('tire_compound'),
                 radio.metadata.get('session_type'), practice, tire_set, s.get('setup_fixed'), authority) if eligible else None
        if scope != self.scope:
            self.reset_stint()
            self.scope = scope
        self.practice = practice
        self.track_length = finite(radio.metadata.get('track_length_m'))
        if not eligible:
            if car == TEMERARIO and not session_allowed(radio.metadata,practice):
                radio.control_trials.withhold('tc', ('session',radio.metadata.get('session_type')), 'session_excluded')
            return
        t, lap = s['session_time'], s.get('lap_number')
        gap = self.last_t is None or not 0 < t-self.last_t <= .2
        self.last_t = t
        incident = s.get('incidents')
        if self.dirty_lap!=lap and ((self.incidents is not None and incident != self.incidents) or s.get('track_surface') == 0):
            self.dirty_lap = lap
            for history in self.passes.values():
                if history and history[-1]['key'][1]==lap:
                    history.pop()
        self.incidents = incident
        gear, level, compound, wet, temp, speed = (finite(s.get(k)) for k in
            ('gear','tc_setting','tire_compound','track_wetness','track_temp_c','speed_mps'))
        if gear != self.gear or gap:
            self.gear, self.gear_since = gear, t
        pct = finite(s.get('distance_pct'))
        clean = (lap is not None and pct is not None and 0<=pct<1 and self.dirty_lap != lap
                 and incident is not None and s.get('car_left_right')==1
                 and s.get('session_state')==4 and s.get('track_surface')==3 and s.get('session_flags') is not None
                 and not int(s['session_flags']) & 0xC119 and not impaired(s)
                 and speed is not None and speed>15 and compound is not None and compound>=0
                 and wet is not None and wet>0 and temp is not None and level is not None and level>=0 and level.is_integer())
        positions = control_positions(car, radio.metadata, s, 'tc', previously_used=True)
        adjustable = radio.control_available('tc')
        if car == TEMERARIO:
            opportunity = ((corners.active or {}).get('id'), lap)
            if not self._fresh_wheels(s):
                radio.control_trials.withhold('tc', opportunity, 'channels_missing')
            if not rule_available(radio.metadata,'tc'):
                reason = ('rule_forbidden' if str(radio.metadata.get('car_rule_set')).strip().upper()
                          in ('NOTC','NOABSTC') else 'rule_unconfirmed')
                radio.control_trials.withhold('tc', opportunity, reason)
            if level not in positions:
                radio.control_trials.withhold('tc', opportunity, 'map_unconfirmed')
            clean = clean and self._fresh_wheels(s)
        verified = level if clean and adjustable and level in positions else None
        if gap or verified != self.map_value:
            self.map_value, self.map_since = verified, t
        if verified is not None and t-self.map_since>=1:
            self.observed[compound].add(verified)
        signature = (level, compound, wet, CornerControls._mechanical(s))
        # A car two seconds away need not invalidate direct wheel-speed evidence.
        # Use both measured gaps only with known traffic coverage; speaking still needs SOLO.
        ahead, behind = finite(s.get('car_ahead_m')), finite(s.get('car_behind_m'))
        measured_gaps = ahead is not None and behind is not None and min(ahead,behind)>=0
        separated = (context in ('SOLO','TRAFFIC_PRESENT') and min(ahead,behind)>max(15,.7*speed)
                     if measured_gaps and speed is not None else context=='SOLO')
        obs = corners.last_observation
        if obs is not self.finished:
            self.finished = obs
            if clean and not gap and separated:
                self._finish(obs, now, radio.control_trials)
            else:
                self.current = None
        if corners.active and corners.active.get('call'):
            self._sample_pass(corners.active, s, clean and separated, signature, gap, counter)
        else:
            self.current = None
        clear = clean and separated and context=='SOLO' and quiet_window(s)
        if not clear or gap:
            self.quiet_since = None
        elif self.quiet_since is None:
            self.quiet_since = t
        for key, offer in list(self.offers.items()):
            row = offer['row']
            n = row['key'][1]
            opportunity = row['key']
            log = radio.control_trials
            log.mark('tc', opportunity, 'evidence')
            if (not clean or gap or not fresh(s) or now>=offer['until'] or signature!=row['stamp'] or abs(temp-row['temp'])>3
                    or lap not in (n,n+1) or lap>n and pct>=offer['entry']
                    or not any(d['id']==key and d.get('call')==row['call'] for d in corners.definitions)):
                if not offer['queued']:
                    log.trace('tc',opportunity,'conditions_changed',s)
                del self.offers[key]
                continue
            attempt = offer.get('attempt')
            if attempt:
                if offer['target'] is not None and lap == n and (
                        int(s['session_flags']) & 2 or s.get('session_laps_remaining') in (0, 1)):
                    del self.offers[key]
                    continue
                attempt.observe(radio, s)
                if not attempt.ready(now):
                    continue
            if now<offer['next_check']:
                continue
            if occupied or not self._window(s, now, radio, ''):
                log.mark('tc', opportunity, 'occupied' if occupied else 'no_window')
                log.trace('tc',opportunity,'occupied' if occupied else 'no_window',s)
                continue
            offer['next_check'] = now+.25
            if not radio.allows(KEY):
                log.mark('tc', opportunity, 'disabled')
                log.trace('tc',opportunity,'disabled',s)
                continue
            if self.sent_laps and (lap-self.sent_laps[-1]<2 or sum(lap-x<10 for x in self.sent_laps)>=2):
                log.mark('tc', opportunity, 'cooldown')
                log.trace('tc',opportunity,'cooldown',s)
                continue
            crossed = lap>n
            has_next = crossed or not (int(s['session_flags']) & 2 or s.get('session_laps_remaining') in (0,1))
            target = int(verified) + positions.step if verified is not None and has_next else None
            available = control_positions(car, radio.metadata, s, 'tc', previously_used=not practice)
            if target not in TRIAL_LEVELS or target not in available or verified not in available:
                log.mark('tc', opportunity, 'map_unavailable')
                log.trace('tc',opportunity,'unverified_map',s)
                target = None
            elif not practice and target not in self.observed[compound]:
                log.mark('tc', opportunity, 'map_unobserved')
                log.trace('tc',opportunity,'map_unobserved',s)
                target = None
            if (not offer['supported'] or row['other'] !=
                    (s.get('abs_setting'),s.get('brake_bias'),s.get('tc_setting_2'))):
                log.trace('tc',opportunity,'insufficient_support',s)
                target = None
            if practice and target is not None and conflicting_trial and conflicting_trial(key,n):
                log.trace('tc',opportunity,'conflict',s)
                target = None
            # A recheck may only repeat the original action. A matching clip
            # hash alone does not prove that the proposed action is unchanged.
            if attempt and target != offer['target']:
                attempt.closed = True
                continue
            if trials is not None and (key,'tc') in trials and not attempt:
                continue
            if target is None and not offer['symptom']:
                continue
            log.mark('tc', opportunity, 'candidate')
            level_name = 'B' if target is not None else 'A'
            log.trace('tc',opportunity,'trial_evidence' if target is not None else 'observation',s,
                      level_name,initial=level,target=target)
            action = trial(target,crossed) if target is not None else SYMPTOM
            parts = [row['call']+'.', action]
            timing, pending = selected_timing(radio, parts)
            if pending:
                log.trace('tc',opportunity,'audio_pending',s,level_name)
                continue
            if target is not None and (not timing or not ready(action)):
                log.mark('tc', opportunity, 'audio_missing')
                log.trace('tc',opportunity,'audio_missing',s,level_name)
                if attempt or not offer['symptom']:
                    if attempt:
                        attempt.closed = True
                    continue
                parts[1], target = SYMPTOM, None
                level_name = 'A'
                log.trace('tc',opportunity,'observation',s,level_name)
                timing, pending = selected_timing(radio, parts)
            if pending:
                log.trace('tc',opportunity,'audio_pending',s,level_name)
                continue
            if not timing or not all(ready(part) for part in parts):
                log.mark('tc', opportunity, 'audio_missing')
                log.trace('tc',opportunity,'audio_missing',s,level_name)
                continue
            if attempt and not attempt.same_audio(timing):
                attempt.closed = True
                continue
            text = ' '.join(parts)
            # Finish the sentence inside the evidence lifetime. The driver
            # reserve is measured against the next brake/turn, not that TTL.
            if not control_fits(s, timing, preparing=True, until=offer['until']-now+DRIVER_SECONDS):
                log.mark('tc', opportunity, 'no_window')
                log.trace('tc',opportunity,'no_window',s,level_name)
                continue
            if any(e['group']=='control_advice' and radio.valid(e,now) for e in radio.pending):
                log.mark('tc', opportunity, 'occupied')
                log.trace('tc',opportunity,'occupied',s,level_name)
                continue
            token = (key,n,lap,target)
            event = radio.emit(KEY, now, text, role='coach', ttl=min(3,offer['until']-now), cooldown=0,
                               group='control_advice', condition=('wheelspin',token), speech_text=text,
                               speech_parts=parts, prepared_only=True)
            if event:
                log.mark('tc', event['id'], 'queued_trial' if target is not None else 'queued_symptom')
                event['control_level'] = level_name
                offer['target'] = target
                if target is not None and trials is not None:
                    trials.add((key,'tc'))
                if attempt is None:
                    attempt = offer['attempt'] = ControlAttempt(radio, s, 'tc', opportunity)
                attempt.register(radio, event, timing, target=target)
                offer['queued'] = True
                if len(self.receipts)>=48:
                    del self.receipts[next(iter(self.receipts))]
                self.receipts[event['id']] = (key,lap)
                break

    def completed_trial(self, attempt, radio, s, now):
        """Only a fully delivered, still applicable trial can start a recheck."""
        key, lap = attempt.opportunity
        offer = self.offers.get(key)
        if (not offer or offer.get('attempt') is not attempt or not offer.get('target')
                or not attempt.same_sample_context(radio, s) or now >= offer['until']
                or not radio.allows(KEY) or not fresh(s)
                or self.last_t != s.get('session_time') or not self.scope
                or s.get('lap_number') not in (lap, lap+1)
                or s['lap_number'] == lap+1 and s['distance_pct'] >= offer['entry']):
            return
        initial, target = s['tc_setting'], offer['target']
        return dict(id=f'exit/{key}/{lap}', opportunity=attempt.opportunity, control='tc',
                    corner=key, lap=lap+1, level='B', initial=initial, target=target,
                    entry=offer['entry'], expires_at=offer['until'], shown_at=now,
                    text=f"{offer['row']['call']} TC {target} 시험. 불안정하면 {initial:g}로 복귀.",
                    action='tc', return_if_worse=initial, delivery='screen', timing='corner')

    def _window(self,s,now,radio,text):
        # Length is checked against the selected clips at queue and playback.
        return (self.quiet_since is not None and s['session_time']-self.quiet_since>=1
                and finite(s.get('workload_in_s')) is not None and radio.control_window(s,'',now))

    def valid(self,token,s,now,radio,text):
        key,n,spoken_lap,target = token
        offer = self.offers.get(key)
        car = self.race[1] if self.race else None
        if (not offer or offer['row']['key'][1] != n or now >= offer['until']
                or not session_allowed(radio.metadata,self.practice) or self.last_t != s.get('session_time')
                or not self._fresh_wheels(s) or s.get('on_track') is not True or s.get('is_replay') is not False
                or s.get('on_pit_road') is not False or s.get('session_state') != 4
                or s.get('track_surface') != 3 or s.get('session_flags') is None or s.get('car_left_right') != 1
                or int(s['session_flags']) & 0xC119 or impaired(s)
                or not self.scope or self.scope[-1] !=
                (radio.metadata.get('car_rule_set'), radio.metadata.get('car_rule_set_known'))
                or offer['row']['stamp'] != (finite(s.get('tc_setting')), finite(s.get('tire_compound')),
                   finite(s.get('track_wetness')), CornerControls._mechanical(s))
                or s.get('lap_number') != spoken_lap or not self._window(s,now,radio,text)):
            return False
        if target is not None:
            positions = control_positions(car, radio.metadata, s, 'tc', previously_used=not self.practice)
            current = finite(s.get('tc_setting'))
            if (not offer['supported'] or not radio.control_available('tc') or current not in positions
                    or target != current + positions.step or target not in positions
                    or not self.practice and target not in self.observed[s.get('tire_compound')]
                    or spoken_lap <= n and (int(s['session_flags'])&2 or s.get('session_laps_remaining') in (0,1))):
                return False
        attempt = offer.get('attempt')
        return bool(attempt and control_fits(s, attempt.timing, until=offer['until']-now+DRIVER_SECONDS))

    def delivery(self,identifier,status):
        if status not in ('started','completed'):
            return
        receipt = self.receipts.pop(identifier,None)
        if receipt and receipt[0] not in self.reported:
            key,lap = receipt
            self.reported.add(key)
            self.sent_laps.append(lap)
