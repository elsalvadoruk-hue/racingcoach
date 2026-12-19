"""Read-only live snapshots for HUD, voice context and pit-wall reports."""
from __future__ import annotations
from bisect import bisect_left
import logging
import math
from typing import NamedTuple
from overlay_session import session_panel
from live_pit import COLD_TYRE_S, stall_estimate, tyre_advice
from live_wheels import wheel_view
from control_support import describe
from race_engineer import numeric
logger=logging.getLogger('iRacingLive')


class _OverlayWindow(NamedTuple):
    tail: dict
    cutoff: float
    stamps: tuple
    points: tuple


def _overlay_window(samples, now, previous):
    """Reuse only the contiguous, immutable suffix still in the sample buffer."""
    cutoff = now - 16
    stamps, points = [], []
    ordered = True
    upper = now
    for sample in reversed(samples):
        stamp = sample['wall_time']
        if (stamp < cutoff or sample.get('on_track') is not True
                or sample.get('is_replay') is not False):
            break
        ordered = ordered and stamp <= upper
        upper = stamp
        if (ordered and previous is not None and sample is previous.tail
                and cutoff >= previous.cutoff):
            # A full deque can also evict points less than 16 seconds old.
            first = max(bisect_left(previous.stamps, cutoff),
                        len(previous.stamps) + len(stamps) - len(samples))
            window = _OverlayWindow(samples[-1], cutoff,
                                    previous.stamps[first:] + tuple(reversed(stamps)),
                                    previous.points[first:] + tuple(reversed(points)))
            return window, list(window.points)
        stamps.append(stamp)
        points.append({key: sample.get(key) for key in ('session_time', 'brake', 'throttle',
                       'distance_pct', 'lap_number', 'on_pit_road', 'steering_rad')})
    points.reverse()
    # Rebuild after a wall-clock correction. A binary search would not be
    # valid for an unordered sequence, and a rollback can widen the window.
    if not ordered or not points:
        return None, points
    return _OverlayWindow(samples[-1], cutoff, tuple(reversed(stamps)), tuple(points)), points


class LiveViews:
    VOICE_HISTORY_SECONDS = 20

    def _slip_safety_context(self, run_id, game, *, now=None):
        """Combine frontend observation with current server queues under live.lock."""
        now = self.clock() if now is None else now
        result = self.slip_safety.context(run_id, game, now=now)
        reasons = list(result.get('unknown_reasons', ()))
        try:
            radio = self.radio
            if radio.run_id != run_id or radio.last_sample is None or not 0 <= now-radio.last_sample < .5:
                raise ValueError('radio observation unavailable')
            pending = tuple(radio.pending)
            if len(pending) > 64:
                raise ValueError('radio queue observation limit')
            valid_pending = [event for event in pending if radio.valid(event, now)]
            radio_idle = not valid_pending
            # A driving cue must not cancel itself while waiting for its
            # prepared clip. Keep this separate from HUD's no-radio veto.
            condition = valid_pending[0].get('condition') if len(valid_pending) == 1 else None
            for kind,key in (('driving_learning','sole_driving_token'),
                             ('driving_result','sole_driving_result_token')):
                result[key] = (condition[1] if isinstance(condition,(tuple,list))
                    and len(condition) == 2 and condition[0] == kind
                    and isinstance(condition[1],str) and 0 < len(condition[1]) <= 96 else None)
            if not radio_idle: reasons.append('SERVER_RADIO_PENDING')
        except Exception:
            radio_idle = False
            result['sole_driving_token'] = None
            result['sole_driving_result_token'] = None
            reasons.append('SERVER_RADIO_UNKNOWN')
        try:
            server = self.slip_server_idle(run_id, game)
            if not isinstance(server, dict): raise ValueError('server observation unavailable')
        except Exception:
            server = {}
        for key in ('no_question','no_radio','no_urgent'):
            observed = server.get(key)
            practical_idle = (observed is True
                and not result.get('practical_frontend_'+key+'_busy', False))
            result['practical_'+key] = practical_idle and (key == 'no_question' or radio_idle)
            if key in ('no_radio','no_urgent'):
                result['practical_'+key+'_without_pending'] = practical_idle
            if observed is not True:
                reasons.append('SERVER_' + key.upper() + ('_BUSY' if observed is False else '_UNKNOWN'))
            idle_without_pending = result.get(key) is True and observed is True
            if key in ('no_radio','no_urgent'):
                result[key+'_without_pending'] = idle_without_pending
            result[key] = idle_without_pending and (key == 'no_question' or radio_idle)
            if not result[key] and key.upper() not in reasons: reasons.append(key.upper())
        result['unknown_reasons'] = list(dict.fromkeys(reasons))
        result['reason_codes'] = list(result['unknown_reasons'])
        return result

    def _controls_view(self, latest=None):
        view = self.controls.view()
        facts = describe(self.identity, latest)
        if facts:
            view['control_status'] = {k: v for k, v in facts.items() if self.radio.control_available(k)}
        view['advice'] = [a for a in view['advice'] if self.radio.control_available(a.get('control'))]
        if facts and 'tc' in view.get('control_status', {}) and self.radio.allows('control_tc_exit'):
            exit_view = self.tc_exit.view(latest, self.radio.metadata, self.clock())
            if exit_view:
                view['tc_exit'] = exit_view
                view['ready'] = True
                view['advice'] = [a for a in view['advice'] if a.get('control') != 'tc']
                view['advice'].append(dict(control='tc', action='observe', call=None, screen_only=True,
                                           text=exit_view['text'], answer_text=exit_view['answer_text']))
        if facts and view.get('ready'):
            by_control = {a['control']: a for a in view['advice']}
            for control, status in view['control_status'].items():
                if control in by_control:
                    item = by_control[control]
                    by_control[control] = dict(item, text=status + ' ' + item['text'],
                                               answer_text=item.get('answer_text', item['text']))
                else:
                    by_control[control] = dict(control=control, action='status', screen_only=True,
                                               call=None, text=status)
            view['advice'] = list(by_control.values())
        return view

    def prepare_overlay(self, identity, sample, length):
        """Session metadata only; garage/spectator pedals never enter driving buffers."""
        with self.lock:
            self.overlay_preparation = None
            if sample.get('is_replay') is not False or sample.get('on_track') is not False:
                return
            snapshot = {key: sample.get(key) for key in ('session_state', 'session_time',
                        'track_temp_c', 'air_temp_c', 'track_wetness')}
            snapshot.update(on_track=False, is_replay=False)
            key = tuple(str(identity.get(name) or '') for name in
                        ('session_id', 'subsession_id', 'car_id', 'track_id'))
            self.overlay_preparation = {
                'wall_time': self.clock(),
                'view': {'connected': True, 'run_id': repr((key, sample.get('session_num'))),
                         'identity': dict(identity), 'snapshot': snapshot, 'points': [],
                         'practice': None, 'corner_pass': None, 'track_length_m': length}}
            same=all(str(identity.get(k) or '')==str(self.identity.get(k) or '')
                     for k in ('session_id','subsession_id','car_id','track_id','game'))
            if same and sample.get('session_num')==self.identity.get('session_num'):
                self.overlay_preparation['view']['race_result']=self.race_result.view()
                self.overlay_preparation['view']['run_id']=self.run_id

    def overlay_state(self, *, detail=True, graph=True):
        """Read-only HUD view using existing timing/engineer measurements; no audio or store access."""
        with self.lock:
            now = self.clock()
            latest = self.samples[-1] if self.samples else None
            fresh = (latest is not None and self.state == 'CONNECTED'
                     and 0 <= now-latest['wall_time'] < 1)
            if not fresh:
                self._overlay_points = None
                preparation = self.overlay_preparation
                if (self.state == 'WAITING' and preparation
                        and 0 <= now-preparation['wall_time'] < 1):
                    value = preparation['view']
                    return {**value, 'identity': dict(value['identity']), 'snapshot': dict(value['snapshot'])}
                return {'connected': False, 'snapshot': None, 'points': []}
            keys = ('session_time', 'brake', 'throttle', 'on_track', 'is_replay', 'session_state',
                    'distance_pct', 'lap_number', 'on_pit_road', 'lap_best_s',
                    'track_temp_c', 'air_temp_c', 'fuel_l', 'track_wetness', 'tire_compound', 'steering_rad', 'gear',
                    'speed_mps', 'session_flags', 'car_left_right', 'session_time_remaining_s',
                    'workload_in_s', 'corner_in_s',
                    'pit_sv_fuel', 'pit_sv_flags', 'incidents',
                    'lmu_parts_detached', 'lmu_overheating', 'lmu_warning_sample_time')
            kind = self.radio.metadata.get('session_type') or latest.get('session_type')
            race = self.pit_wall.view(latest, max(self.fuel_history) if self.fuel_history else None,
                                      len(self.fuel_history), **self.race_options) if detail and str(kind or '').lower() == 'race' else None
            panel = session_panel(kind, latest, self.lap_sectors.delta(), race)
            practice = self.practice.view(latest, self.drill, self.run_id) if panel['kind'] in ('PRACTICE', 'LIVE') else None
            zones = getattr(self.corners, 'definitions', [])
            summary = {'connected': True, 'run_id': self.run_id, 'identity': dict(self.identity),
                       '_observed_at': latest['wall_time'],
                       '_slip_safety': self._slip_safety_context(self.run_id,self.game,now=now),
                       '_slip_generation': self.driving_learning.slip_shadow.generation,
                       '_slip_publication': self.driving_learning.slip_shadow.publication,
                       '_slip_invalidated': self.driving_learning.slip_shadow.invalidation_context(),
                       'race_result': self.race_result.view(), 'practice': practice, 'session': panel,
                       '_corner_count': len(zones), 'track_length_m': self.radio.metadata.get('track_length_m'),
                       'snapshot': {key: latest.get(key) for key in keys}}
            if not detail or not graph:
                return summary
            self._overlay_points, points = _overlay_window(self.samples, now, getattr(self, '_overlay_points', None))
            return {**summary,
                    'formation': self._formation_view(latest),
                    'wheel_observation': wheel_view(latest, self.game),
                    'damage_observation': self.damage.overlay_view(latest),
                    'control_recommendation': self.corner_controls.view() or self.control_recommendations.view(),
                    # Samples are immutable after append. Keep the bounded history in
                    # this process so slow laps can fill a distance-aligned graph.
                    # Only the selected graph window goes over the native pipe.
                    '_history': tuple(self.samples),
                    'session_events': self.overlay_laps.view(latest),
                    'session_race': ({key: race.get(key) for key in ('active', 'fuel_laps', 'remaining_laps',
                                     'fuel_finish_shortfall_l', 'fuel_next_stop_l', 'ahead')} if race else None),
                    'corner_zones': [{'entry_pct': row['entry_pct'], 'exit_pct': row['exit_pct']}
                                     for row in zones],
                    'corner_pass': dict(self.corners.last_measurement) if self.corners.last_measurement else None,
                    'corner_observation': dict(self.corners.last_observation) if self.corners.last_observation else None,
                    'points': points}

    def _formation_view(self, sample):
        from formation_text import build_formation
        if sample.get('session_state') not in (1, 2, 3):
            return {'active': False, 'cards': {}}
        archive = self.formation_archive.view(self.identity)
        return build_formation(sample, self.radio.metadata, self.identity, self.formation_context.data, archive,
                               self.energy.view({}, now=sample.get('session_time')) if self.game == 'lmu' else {})

    def _current_snapshot(self):
        """Call under the live lock; every consumer uses the same freshness rule."""
        now = self.clock()
        latest = dict(self.samples[-1]) if self.samples else None
        stamp = latest.get('wall_time') if latest is not None else None
        fresh = (type(now) in (int, float) and math.isfinite(now)
                 and type(stamp) in (int, float) and math.isfinite(stamp)
                 and 0 <= now - stamp < 2 and self.state == 'CONNECTED')
        return now, latest if fresh else None

    def _recent_samples(self, now, latest):
        # Five samples/sec for twenty seconds anchor a voice comment. Status
        # and pit-wall polling need neither this walk nor its sample copies.
        window = []
        for point in reversed(self.samples):
            # A backwards wall-clock correction must not restore a HUD-only
            # row to the raw question context.
            if point['wall_time'] < now - self.VOICE_HISTORY_SECONDS or point.get('_overlay_only'):
                break
            window.append(point)
        recent, last_time = [], -math.inf
        for point in reversed(window):
            if point['session_time'] - last_time >= .19:
                recent.append(dict(point))
                last_time = point['session_time']
        if not recent or recent[-1]['session_time'] != latest['session_time']:
            recent.append(latest)
        return recent

    def context(self, *, include_recent=True):
        with self.lock:
            now, latest = self._current_snapshot()
            if latest is None:
                return {'connected': False, 'game': self.game if self.state == 'CONNECTED' else None,
                        'identity': {}, 'snapshot': None, 'recent': [], 'captured_at': now}
            recent = self._recent_samples(now, latest) if include_recent else []
            return {'connected': True, 'game': self.game if self.state == 'CONNECTED' else None,
                    'identity': dict(self.identity), 'snapshot': latest,
                    'recent': recent, 'captured_at': now,
                    'pit_tire_compounds': [dict(t) for t in self.radio.metadata.get('tire_compounds', [])],
                    'fuel_l_per_lap': max(self.fuel_history) if self.fuel_history else None,
                    'fuel_avg_l_per_lap': sum(self.fuel_history) / len(self.fuel_history) if self.fuel_history else None,
                    'fuel_observed_laps': len(self.fuel_history),
                    'fuel_feedback': list(self.fuel_feedback),
                    'wheel_observation': wheel_view(latest, self.game),
                    'corner_coach': self.corners.view(),
                    'driving_learning': self.driving_learning.view(),
                    'slip_shadow': self.driving_learning.slip_shadow.view(),
                    **self.driving_learning.slip_shadow.question_context(),
                    'controls': self._controls_view(latest),
                    'control_recommendation': self.corner_controls.view() or self.control_recommendations.view(),
                    'setup_controls': self.setup_advisor.view(latest),
                    'radio': {'briefing': self.radio.briefing(), 'capabilities': self.radio.capabilities(),
                              'pit_speed_limit_kph': self.radio.metadata.get('pit_speed_limit_kph'),
                              'recent_laps': list(self.radio.laps),
                              'history': list(self.radio.history)},
                    'pit_wall': {**self._pit_view(latest, max(self.fuel_history) if self.fuel_history else None, len(self.fuel_history), **self.race_options),
                                 'fuel_last_lap': dict(self.fuel_feedback[-1]) if self.fuel_feedback else None}}

    def _pit_view(self, snapshot, fuel_use=None, fuel_laps=0, reserve_laps=.5, pit_loss_s=None, fuel_save_mode='finish'):
        """The pit-wall view with what the stops driven so far add: the pit loss when the driver
        entered none, and the tyre plan for the coming stop."""
        snapshot = {**snapshot, 'fuel_consumption_samples': list(self.fuel_history)}
        view = self.pit_wall.view(snapshot, fuel_use, fuel_laps, reserve_laps, pit_loss_s, fuel_save_mode)
        try:
            facts = self._pit_facts(view, snapshot)
        except Exception:
            facts = {}
            if not self._briefed.get('pit_facts_failed'):
                self._briefed['pit_facts_failed'] = True
                logger.exception('Pit facts failed; continuing without them')
        self.pit_wall.auto_pit_loss_s = facts.get('pit_loss_auto_s')
        if pit_loss_s is None and facts.get('pit_loss_auto_s'):
            view = self.pit_wall.view(snapshot, fuel_use, fuel_laps, reserve_laps, facts['pit_loss_auto_s'], fuel_save_mode)
        energy = self.energy.view(view, now=snapshot.get('session_time')) if self.game == 'lmu' else {}
        options = self.plan_options if self.plan_options.get('run') == self.run_id else {}
        target = options.get('pit_lap')
        mandatory = max(options.get('mandatory') or 0, numeric(self.pit_wall.race.get('mandatory_pit_stops')) or 0)
        planned_distance = self.race_plan.distance_to_planned_stop(target, snapshot.get('lap_number'),
                                                                   snapshot.get('distance_pct'), view.get('remaining_laps'))
        return {**view, **facts, **energy, 'game': self.game,
                'mandatory_stops_remaining': max(0, mandatory - self.race_plan.confirmed_stops),
                'planned_stop_before_finish': planned_distance is not None,
                'race_plan': {**self.race_plan.view, 'run_id': self.run_id},
                'pit_loss_source': 'INPUT' if pit_loss_s else 'AUTO' if facts.get('pit_loss_auto_s') else None}

    def _pit_facts(self, view, snapshot):
        known_track, known_car = self.pit_knowledge.track(self.identity), self.pit_knowledge.car(self.identity)
        fuel_rate = self.pit_stop.fuel_rate() or known_car.get('fuel_rate_lps')
        wear = self.tyres.rate or known_car.get('wear_pct_per_lap')
        transit, fill = known_track.get('transit_loss_s'), view.get('fuel_next_stop_l')
        # The driver's setting first; otherwise the rule a past drive file of this series showed (pit_service).
        remembered = None if self.pit_rule else self.pit_knowledge.series_rule(self.identity.get('series_id'))
        rule = self.pit_rule or remembered
        race = self.pit_wall.race
        race_s = race.get('session_duration_s')
        if type(race_s) not in (int, float) or not 0 < race_s < 86400:
            total, pace = race.get('total_laps'), view.get('pace_s')
            race_s = total * pace if type(total) in (int, float) and 0 < total < 32767 and pace else None
        flags = snapshot.get('pit_sv_flags')
        ticked = None if type(flags) not in (int, float) else True if int(flags) & 0xF == 0xF else False if int(flags) & 0xF == 0 else None
        decision, parts = None, []
        available, remaining, use = view.get('fuel_laps'), view.get('remaining_laps'), view.get('fuel_l_per_lap')
        on_set = self.tyres.laps_on_set(snapshot.get('lap_number'))
        if view.get('active') and available is not None and (view.get('fuel_finish_shortfall_l') or 0) > .1:
            capacity = view.get('tank_capacity_l')
            reach = capacity / use if capacity and use else None
            after = max(0., remaining - available) if remaining is not None else None
            next_stint = min(after, reach) if after is not None and reach else after
            # Whole laps, so that the plan does not change wording from one poll to the next.
            decision, parts = tyre_advice(race_s, rule, fill, fuel_rate, wear,
                                          on_set + math.floor(available) if on_set is not None else None,
                                          math.ceil(next_stint) if next_stint is not None else None, ticked, bool(snapshot.get('declared_wet')),
                                          self.tyres.stints, view.get('pace_s'))
        change = decision == 'change' or (decision != 'keep' and ticked is True)
        stall = stall_estimate(fill, fuel_rate, change, rule) if fill is not None else None
        stalls = ([stall_estimate(fill, fuel_rate, True, r) for r in ('CONCURRENT', 'SEQUENTIAL')]
                  if fill is not None and fuel_rate and (change and rule is None or decision is None and ticked is None) else [])
        if fill is not None and decision is None and ticked is None:
            stalls.append(stall_estimate(fill, fuel_rate, False, rule))
            stall = None
        # These service constants were measured in iRacing. LMU pit_state alone
        # supplies neither service completion nor a comparable release time.
        if self.game == 'lmu':
            stall, stalls = None, []
        stalls = [v for v in stalls if v is not None]
        auto = transit + stall + (COLD_TYRE_S if change else 0.) if transit and stall is not None else None
        return {'pit_transit_loss_s': transit, 'pit_stall_estimate_s': round(stall, 1) if stall is not None else None,
                'pit_stall_range_s': [round(min(stalls), 1), round(max(stalls), 1)] if stalls else None,
                'pit_loss_range_s': ([round(transit + min(stalls), 1), round(transit + max(stalls) + COLD_TYRE_S, 1)]
                                     if transit and stalls else None),
                'pit_transit_samples': len(known_track.get('transit_loss_s_samples') or []),
                'pit_transit_evidence': known_track.get('transit_evidence') or [],
                'pit_learning_rejected_reason': self.pit_loss.rejected_reason,
                'pit_service_supported': self.game != 'lmu',
                'pit_service_unknown_reason': ('LMU 피트 상태만으로 작업 완료·수리시간·출발 가능 여부를 확인할 수 없습니다.' if self.game == 'lmu' else None),
                'pit_loss_auto_s': round(auto, 1) if auto is not None else None, 'fuel_rate_lps': fuel_rate,
                'tyre_wear_pct_per_lap': wear, 'tyre_laps_on_set': on_set, 'tyre_stints_on_set': self.tyres.stints, 'tyre_decision': decision,
                'tyre_parts': [[key, values] for key, values in parts], 'pit_rule': rule,
                'pit_rule_source': 'DRIVER' if self.pit_rule else 'RECORD' if remembered else None}

    def race_view(self, reserve_laps=.5, pit_loss_s=None, fuel_save_mode='finish'):
        with self.lock:
            _, latest = self._current_snapshot()
            if latest is None:
                return None
            return {**self._pit_view(latest, max(self.fuel_history) if self.fuel_history else None,
                                     len(self.fuel_history), reserve_laps, pit_loss_s, fuel_save_mode),
                    'fuel_last_lap': dict(self.fuel_feedback[-1]) if self.fuel_feedback else None}
