"""Corner/drill/control coaching and measured sector tracking."""
from __future__ import annotations
import logging
import statistics
from control_support import supported
from temerario_controls import CAR as TEMERARIO, PRACTICE_SESSIONS
from live_corners import CALL_EARLY_S, call_seconds
from live_pit import COLD_TYRE_S, finite
from live_drill import VOICE_KINDS as DRILL_VOICE
from radio_audio import CALLS as FIXED_CALLS
from live_damage import damage_parts, repair_parts, repair_uncertainty, repair_verdict
from precision_audio import wording as precision_wording
logger=logging.getLogger('iRacingLive')


class LiveCoaching:
    def _pit_trial_due(self, sample):
        if str(self.radio.metadata.get('session_type') or '').lower() != 'race':
            return True
        target = self.plan_options.get('pit_lap') if self.plan_options.get('run') == self.run_id else None
        lap = sample.get('lap_number')
        if target is None or (lap is not None and target < lap):
            return not int(sample.get('session_flags') or 0) & 0x2  # white flag
        distance = self.race_plan.distance_to_planned_stop(target, lap, sample.get('distance_pct'), None)
        return distance is not None and distance <= 2

    def drill_allowed(self, sample=None):
        """Either source can announce a transition before the other catches up."""
        for source in (self.radio.metadata, self.radio.latest if sample is None else sample):
            kind = str((source or {}).get('session_type') or '').strip().lower()
            if kind == 'race' or 'qual' in kind:
                return False
        return True

    def clear_drill_advice(self):
        """Called under the live lock. Keep all unrelated calls and priorities."""
        for event in tuple(self.radio.pending):
            if event['key'].startswith('drill_'):
                self.radio.pending.remove(event)
        self._drill_spoken = self.drill.serial

    def stop_drill(self, reason='STOPPED'):
        result = self.drill.stop(reason)
        self.clear_drill_advice()
        return result

    def _speak_drill(self, now):
        """The drill's warm-up and finish are said by the coach; its beeps go on the fast path (spotter_status)."""
        for event in self.drill.events:
            if event['serial'] <= self._drill_spoken or event['kind'] not in DRILL_VOICE:
                continue
            key = 'drill_' + event['kind']
            self.radio.emit(key, now, FIXED_CALLS[key][1], role='coach', priority=2, ttl=40, cooldown=0, speech_key=key)
        self._drill_spoken = self.drill.serial

    def _coach_corners(self, identity, sample, now):
        # Coaching is optional; a fault here must never reset the spotter.
        try:
            from spotter_context import traffic_context, comparison_traffic_context
            context = traffic_context(self.radio.metadata, sample.get('session_time'))
            comparison_context=comparison_traffic_context(self.radio.metadata,sample.get('session_time'),sample.get('car_left_right'))
            self.corners.ingest({**sample, 'traffic_context': context, 'comparison_traffic_context':comparison_context,
                                 'run_id':self.run_id, 'tire_set_id':self.tyres.fitted_lap},
                                identity, now, self.radio.metadata.get('track_length_m'))
            superseded = self._coach_driving(identity,sample,context,now)
            self.radio.corner_revision = self.corners.speech_revision
            pending = self.corners.focus
            if pending and (superseded is True or self.driving_learning.corner_conflicts(pending.get('id'),pending.get('cause'),now)):
                pending['announced'] = True
            if pending is None:
                self._corner_call = (None, None)
            if pending and not pending['announced']:
                if self._corner_call[0] is not pending:
                    # The whole call, and the same without its last sentence for a straight too short for all of it.
                    kind, values = ('corner_call_', {'turn': pending['call']}) if pending.get('call') else ('corner_focus_', {})
                    texts = [self.radio.wording(kind + cause, loss=pending['loss_s'], **values) for cause in dict.fromkeys((pending['cause'], 'time'))]
                    self._corner_call = (pending, texts)
                texts = self._corner_call[1]
                focus = self.corners.reminder(sample, sample.get('lap_last_s'), self.radio.metadata.get('track_length_m'),
                                              [call_seconds(text) for text in texts])
                if focus:
                    self.radio.emit('corner_focus', now, focus['text'], role='coach', ttl=CALL_EARLY_S, cooldown=20, group='corner_focus',
                                    condition=('corner_ahead', (focus['until_pct'], focus['margin_pct'], self.corners.speech_revision,
                                                               pending.get('id'),pending.get('cause'))), speech_text=texts[focus['fits']])
            segment = next((d for d in self.corners.definitions
                            if d['entry_pct'] <= (sample.get('distance_pct') or -1) < d['exit_pct']), None)
            control_sample = dict(sample, traffic_context=context, run_id=self.run_id,
                                  tire_set_id=self.tyres.fitted_lap,
                                  control_geometry=self.corners.revision, control_segment=segment)
            self.controls.ingest(control_sample, identity=identity,
                                 track_length_m=self.radio.metadata.get('track_length_m'))
            corner_controls = self.corner_controls
            car = identity.get('car_path') if identity.get('game')=='iracing' else None
            model = car == TEMERARIO
            if model and not supported(identity):
                car = None
                for control in ('tc', 'abs', 'brake_bias'):
                    self.radio.control_trials.withhold(control, 'vehicle', 'vehicle_mismatch')
            session = str(self.radio.metadata.get('session_type') or '').strip().lower()
            racing = session == 'race'
            practice = (car is not None and session in PRACTICE_SESSIONS
                        and self.radio.metadata.get('car_rule_set_known') is True)
            corner_controls.bind_authority(identity, self.radio.metadata, sample, self.tyres.fitted_lap,
                                           self.radio.control_trials)
            corner_controls.ingest(self.corners, sample, context, getattr(self.controls, 'countersteer', None),
                                   car if racing else None,self.radio.metadata.get('track_length_m'),self.radio.control_trials,
                                   brake_profile=getattr(self.controls,'brake_profile',None))
            self.setup_advisor.ingest(identity,sample)
            self.radio.setup_advice_allowed=len(self.setup_advisor.laps)>=3 and sample.get('setup_fixed') is False
            controls_view=self.controls.view()
            self.radio.control_advice_allowed=controls_view['ready']
            dispatch = self.control_recommendations
            if dispatch.active and not self.radio.control_available(dispatch.active.get('control')):
                dispatch.active = None
            capabilities = {} if model else dispatch.capabilities(sample)
            dispatch.observe(sample, now, {e['id'] for e in self.radio.pending
                                          if e['expires_at'] > now and e['run_id'] == self.run_id})
            dispatch.reconcile(self.radio,now)
            # Retraction applies to a displayed observation as well as queued audio.
            if dispatch.active and dispatch.active.get('screen_only'):
                old=dispatch.active
                alert={'tc':'control_tc_more','abs':'control_abs_more','brake_bias':'control_bias_forward'}[old['control']]
                if (context!='SOLO' or not self.radio.allows(alert) or not self.radio.control_window(sample,'',now)
                    or not any(a.get('control')==old['control'] and a.get('evidence_ids')==old.get('evidence_ids')
                               and a.get('abs_efficiency')==old.get('abs_efficiency')
                               for a in controls_view['advice'])):
                    dispatch.active=None
            corner_controls.update_card(self.corners, sample, now, self.radio.metadata.get('track_length_m'),
                                        self.radio.metadata.get('session_type'), context, self.radio,
                                        dispatch.blocks_action(owner=(corner_controls.card or {}).get('id')), ledger=dispatch,
                                        vehicle=identity)
            trial_active = bool(corner_controls.card and corner_controls.card.get('level')!='A'
                                or corner_controls.feedback or corner_controls.followup.current)
            self.wet_abs.ingest(car,sample,context,self.radio,now,self.driving_audio_ready,
                               dispatch.blocks_action() or trial_active or not dispatch.available('abs',now),
                               practice=practice)
            dispatch.reconcile(self.radio,now)
            corner_controls.speak_bias(sample,self.radio,now,self.driving_audio_ready,
                                       dispatch.blocks_action(owner=(corner_controls.card or {}).get('id')))
            dispatch.reconcile(self.radio,now)
            self.wheelspin.ingest(identity if car else {}, self.corners, sample, context, self.radio, now, self.driving_audio_ready,
                                  occupied=dispatch.blocks_action() or trial_active or not dispatch.available('tc',now),
                                  practice=practice, counter=getattr(self.controls, 'countersteer', None),
                                  tire_set=self.tyres.fitted_lap, trials=corner_controls.tried,
                                  conflicting_trial=corner_controls.conflicting_trial)
            dispatch.reconcile(self.radio,now)
            if dispatch.external and (corner_controls.card or {}).get('level')=='A':
                corner_controls.card=None
            if dispatch.active and dispatch.active.get('action')=='observe' and (corner_controls.card or trial_active or dispatch.external):
                dispatch.active=None
            if model and practice:
                try:
                    opposite, same = self.controls.agree
                    control_sample['tc_steer_calibrated'] = same+opposite > 20 and same > 4*opposite
                    self.tc_exit.ingest(identity, control_sample, self.radio.metadata, now)
                    if (not dispatch.occupied() and not trial_active and dispatch.available('tc', now)
                            and not superseded and not pending):
                        self.tc_exit.speak(sample, self.radio, now, self.driving_audio_ready)
                        dispatch.reconcile(self.radio, now)
                except Exception:
                    self.tc_exit.reset()
                    if not self._corner_failure:
                        self._corner_failure = True
                        logger.exception('TC exit observation unavailable')
            elif self.tc_exit.scope is not None:
                self.tc_exit.reset()
            # Reconsider deferred candidates; enqueue only one and charge its cooldown
            # when the browser confirms that playback really began.
            completed_lap = self.controls.laps[-1]['lap'] if self.controls.laps else None
            if completed_lap != self._control_lap or now-getattr(self, '_control_checked_at', -1e9)>=1:
                self._control_lap = completed_lap
                self._control_checked_at=now
                setup_view=self.setup_advisor.view(sample)
                general = controls_view['advice']
                choices = [a for a in general + setup_view['advice']
                           if (not a.get('call') or self.radio.allows(a['call']))
                           and (not a.get('screen_only') or self.radio.control_available(a['control']))
                           and (not a.get('screen_only') or self.radio.allows(
                               {'tc':'control_tc_more','abs':'control_abs_more','brake_bias':'control_bias_forward'}[a['control']]))
                           and (a.get('timing') != 'pit' or self._pit_trial_due(sample))]
                # A new clean lap may disprove an old direction without changing
                # the current setting. Withdraw that exact event before selection.
                for event in tuple(self.radio.pending):
                    if event['group'] != 'control_advice' or 'control_recommendation' not in event:
                        continue
                    old = event['control_recommendation']
                    if not any(a.get('call') == old['call'] and a.get('control')==old.get('control') and
                               a.get('evidence_ids')==old.get('evidence_ids') and
                               (not old.get('setup') or a.get('target') == old.get('target'))
                               for a in choices):
                        self.radio.pending.remove(event)
                        dispatch.pending.pop(event['id'], None)
                special_queued = any(e['group']=='control_advice' and 'control_recommendation' not in e
                                     and self.radio.valid(e,now) for e in self.radio.pending)
                item=dispatch.choose(choices,sample,capabilities,now) if not trial_active and not corner_controls.card and not special_queued else None
                if item:
                    if item.get('screen_only'):
                        if context=='SOLO' and self.radio.control_window(sample,'',now):
                            dispatch.present(item,now)
                            self.radio.control_trials.trace(item['control'], ('general',now), 'displayed',sample,'A')
                        return
                    if item.get('setup') and not self.setup_audio_ready(item['text']):
                        if self.radio.control_window(sample, item['text'], now):
                            dispatch.present(item,now)
                        return
                    before=self.radio.serial
                    field=item.get('field')
                    condition=('control_setting',(item['control'],item.get('initial',item['current']),field))
                    if item.get('setup'):
                        self.radio.emit(item['call'],now,item['text'],role='coach',ttl=30,cooldown=0,
                                        group='control_advice',condition=condition,speech_text=item['text'])
                    else:
                        self.radio.say(item['call'], now, role='coach', ttl=30, cooldown=0, group='control_advice',
                                       condition=condition)
                    event=next((e for e in self.radio.pending if e['serial']>before and e['group']=='control_advice'),None)
                    if event:
                        if not item.get('setup'):item['initial']=item['current']
                        event['control_recommendation']=dict(item)
                        dispatch.queued(event,item)
            return context
        except Exception:
            if not self._corner_failure:
                self._corner_failure = True
                logger.exception('Live corner comparison failed; continuing without it')

    def _coach_driving(self, identity, sample, context, now):
        try:
            service = self.driving_learning
            service.ingest(identity,{**sample,'traffic_context':context},self.run_id,
                           self.corners.definitions,self.radio.metadata.get('track_length_m'),now)
            from driving_phrases import VARIANTS
            if now-getattr(self,'_driving_check_at',-1e9) >= 1:
                self._driving_check_at = now
                result = service.result_call(now)
                if result:
                    key = result['key']
                    if self.radio.allows(key) and self.driving_audio_ready(result['text']):
                        event = self.radio.emit(key, now, result['text'], role='coach', ttl=12, cooldown=0,
                            group='driving_result', condition=('driving_result', result['token']),
                            speech_text=result['text'], prepared_only=True)
                        if event:
                            event['speech_required_s'] = result['required_s']
                            service.result_queued(event, result['token'], now)
                    return True
                phrases = {action: choices[int(sample.get('lap_number') or 0)%3] for action,choices in VARIANTS.items()}
                suggestion = service.choose(now,phrases,audio_ready=self.driving_audio_ready,
                    audio_seconds=lambda text:getattr(self.radio,'prepared_seconds',lambda *_:None)('coach',text,text))
                if suggestion:
                    category = 'chain' if suggestion['kind']=='chain' else 'impact' if suggestion['action']=='impact_less' else 'technique'
                    key = 'learned_'+category
                    from radio_policy import quiet_window
                    if self.radio.allows(key) and quiet_window(sample) and self.driving_audio_ready(suggestion['speech']):
                        before = self.radio.serial
                        self.radio.emit(key,now,suggestion['text'],role='coach',ttl=3,cooldown=0,group='corner_focus',
                            condition=('driving_learning',suggestion['token']),speech_text=suggestion['speech'])
                        event = next((e for e in self.radio.pending if e['serial']>before and e['key']==key),None)
                        if event:
                            event['prepared_only']=True
                            if suggestion.get('_slip_practical'):
                                event['speech_required_s']=suggestion['_prepared_seconds']+.5
                            service.queued(event, suggestion['token'])
            # Once a confirmed task is selected, wait for its corner instead of
            # issuing a second, unrelated old-style focus earlier in the lap.
            return bool(self.corners.focus and service.focus is not None)
        except Exception:
            if not getattr(self,'_driving_failure',False):
                self._driving_failure = True
                logger.exception('Personal driving coach unavailable; existing coaching continues')
            return False

    def _track_sectors(self, identity, sample, race, session_time):
        """Own sectors at 30Hz, every car's at the 1Hz race data, and the laps of the stint in progress."""
        self.lap_sectors.ingest(sample, identity)
        self.damage.ingest(sample)
        # What this session's own stops show is kept for the next ones, here and in later sessions.
        previous_set = getattr(self.tyres, 'fitted_lap', None)
        wear = self.tyres.ingest(sample)
        if wear:
            self.pit_knowledge.learn(identity, wear_pct_per_lap=wear)
        laps = [item['time'] for item in self.formation_records.records]
        fitted = getattr(self.tyres, 'fitted_lap', None)
        # Initialising the starting set is not a tyre change. Bind the event
        # to this particular stop even if an earlier visit was rejected.
        changed = fitted is not None and fitted > 0 and fitted != previous_set
        game = identity.get('game') or getattr(self, 'game', None)
        profile = self.pit_wall.fuel_profile if game == 'iracing' else None
        transit = self.pit_loss.ingest(sample, statistics.median(laps) if len(laps) >= 3 else None,
                                       changed, profile, game)
        if transit:
            changed = self.pit_loss.last_measurement.get('tyres_changed')
            self.pit_knowledge.learn(identity, transit_loss_s=transit - (COLD_TYRE_S if changed else 0.),
                                     transit_context=self.pit_loss.last_measurement)
        # Stopped in the stall with a repair on offer: say what it costs while the driver can still skip it.
        stop = self.pit_stop.ingest(sample, self.pit_wall.race.get('tank_capacity_l'), self.pit_wall)
        rate = getattr(self.pit_stop, 'new_rate', None)
        if rate is not None:
            timing = getattr(self.pit_stop, 'new_timing', None)
            # Scoring is slower than telemetry. Most pit exits fall between
            # updates, so use the current session's last scoring data then.
            info = race if race is not None else self.pit_wall.race
            duration = finite(info.get('session_duration_s'))
            if (timing and identity.get('game') == info.get('game') == 'iracing'
                    and str(info.get('session_type') or '').strip().lower() == 'race'
                    and duration is not None and 0 < duration <= 86400):
                timing = dict(timing, race_duration_s=duration)
                if 'entry_segment' in timing:
                    timing['entry_profile'] = getattr(self, 'race_profile_key', None)
            self.pit_knowledge.learn(identity, fuel_rate_lps=rate, fuel_timing=timing)
        if stop:
            # Laps still to drive after this stop decide whether a repair pays back.
            to_go = self.pit_wall.view(sample).get('finish_laps_to_go')
            parts = [self.radio.wording(key, **values) for key, values in repair_parts(stop, self.damage.result, to_go)]
            reason = repair_uncertainty(stop, self.damage.result)
            if reason or (stop['kind'] == 'optional' and repair_verdict(stop, self.damage.result, to_go) is None):
                parts.append(precision_wording('repair_uncertain')[1])
            self.radio.emit('repair_check', self.clock(), ' '.join(parts + ([reason] if reason else [])), role='race', priority=2, ttl=20, cooldown=0,
                            group='repair_check', speech_text=' '.join(parts), speech_parts=parts)
        if race is not None:
            self.rival_sectors.ingest(race.get('cars'), session_time)
        newest = self.radio.laps[-1] if self.radio.laps else None
        if newest and newest['lap'] != self._stint.get('lap'):
            self._stint['lap'] = newest['lap']
            self._stint.setdefault('times', []).append(newest['time'])
            # The first clean lap after a contact: say what it shows against the laps before.
            found = self.damage.lap_done(newest['time'])
            if found:
                measures = damage_parts(found)
                parts = [self.radio.wording(key, **values) for key, values in measures]
                event = self.radio.emit('damage_check', self.clock(), ' '.join(parts), role='race', ttl=60, cooldown=0,
                                        group='damage_check', speech_text=' '.join(parts), speech_parts=parts)
                if event:
                    event['damage_part_keys'] = [key for key, _ in measures]
        pit = sample.get('on_pit_road')
        if pit is True and self._stint.get('pit') is False:
            times = self._stint.get('times') or []
            # The stint that just ended is summed up once the car is back on track.
            self._stint['average'] = sum(times) / len(times) if len(times) >= 3 else None
            self._stint['times'] = []
        if pit is False and self._stint.get('pit') is True:
            self.damage.result = None   # whatever the stop repaired, the old comparison is over
        if pit in (True, False):
            self._stint['pit'] = pit
