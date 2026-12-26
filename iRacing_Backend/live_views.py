"""Read-only live snapshots for HUD, voice context and pit-wall reports."""
from __future__ import annotations
from bisect import bisect_left
import logging
import math
from typing import NamedTuple
from overlay_session import session_panel
from field_timing import RivalVisit
from live_pit import (COLD_TYRE_S, FASTEST_FUEL_LPS, RELEASE_S, SPRINT_S, clear_entry_flags,
                      stall_estimate, tyre_advice)
from live_wheels import wheel_view
from control_support import describe
from race_engineer import limit_value, numeric, positive, wheel_order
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
            # HUD cards use neighbours and fuel only. The full class table
            # stays available to the timing screen and spoken answers.
            race = None
            if detail and str(kind or '').lower() == 'race':
                race = self._pit_view(latest, max(self.fuel_history) if self.fuel_history else None,
                                      len(self.fuel_history), include_class_cars=False, **self.race_options)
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
                                     'fuel_finish_shortfall_l', 'fuel_next_stop_l', 'fuel_recommended_l',
                                     'fuel_next_stop_full', 'fuel_remaining_lap_l', 'fuel_l_per_lap', 'fuel_quantity_status',
                                     'finish_may_extend', 'finish_may_shorten', 'finish_provisional',
                                     'pit_entry_passed', 'ahead')} if race else None),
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
        wall = getattr(self, 'pit_wall', None)
        if (latest and latest.get('session_time') is not None
                and getattr(wall, 'fuel_recheck_at', None) == latest['session_time']):
            latest['fuel_recheck'] = True
            latest['fuel_revision'] = wall.fuel_revision
            latest['fuel_approach_revision'] = wall.fuel_approach_revision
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

    def report_context(self):
        """The automatic selector reads only the current frame and measured laps."""
        with self.lock:
            now, latest = self._current_snapshot()
            return {'connected': latest is not None, 'snapshot': latest, 'captured_at': now,
                    'game': self.game, 'fuel_feedback': tuple(self.fuel_feedback)}

    def context(self, *, include_recent=True, include_class_cars=True):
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
                    'pit_wall': {**self._pit_view(latest, max(self.fuel_history) if self.fuel_history else None,
                                                  len(self.fuel_history), include_class_cars=include_class_cars,
                                                  **self.race_options),
                                 'fuel_last_lap': dict(self.fuel_feedback[-1]) if self.fuel_feedback else None}}

    def _with_service(self, calculate, view, facts, snapshot, price=lambda view, facts: facts.get('pit_loss_auto_s'),
                      *, require_price=False):
        """Follow the order -> service time -> crossing calculation to a fixed point."""
        trials = {}
        loss = None
        # No wait or I/O. Bound the extra work even for an implausible
        # combination of tank size, flow and track length.
        for _ in range(6):
            trials[loss] = view, facts
            loss = price(view, facts)
            # Losing a usable estimate is not evidence of a service cycle.
            if require_price and loss is None:
                return trials[None]
            if loss in trials:
                break
            previous = view
            view = calculate(loss)
            if all(view.get(k) == previous.get(k) for k in
                   ('fuel_next_stop_l', 'fuel_next_stop_full', 'fuel_recommended_l',
                    'remaining_laps', 'fuel_finish_shortfall_l')):
                return view, facts
            facts = self._pit_facts(view, snapshot)
            if price(view, facts) == loss:
                return view, facts
        else:
            # No convergence within the budget. Retain the larger order
            # and withhold last-minute reductions as for a genuine cycle.
            trials[loss] = view, facts
            loss = None

        # Ignore the transient path into a cycle. Keep one actionable
        # quantity, and show the service time for that very order.
        cycle = list(trials.values())[list(trials).index(loss):]
        cycle.sort(key=lambda pair: pair[0].get('fuel_to_add_l') or 0)
        (shorter, short_facts), (view, facts) = cycle[0], cycle[-1]
        # Quantify a genuine two-order reversal only. A trial that never
        # converged, a no-stop alternative or an unknown time has no delta.
        if loss is not None and len(cycle) == 2 and positive(shorter.get('fuel_recommended_l')):
            small, large = positive(price(shorter, short_facts)), positive(price(view, facts))
            if small and large and large > small:
                view = dict(view, finish_service_delta_s=round(large - small, 1))
        view = dict(view, finish_may_shorten=True, finish_service_boundary=True,
                    fuel_recommended_shorter_l=shorter.get('fuel_recommended_l'),
                    fuel_next_stop_shorter_l=shorter.get('fuel_next_stop_l'),
                    fuel_shorter_full=shorter.get('fuel_next_stop_full'),
                    finish_assumed_pit_loss_s=view.get('pit_loss_s'),
                    pit_loss_s=facts.get('pit_loss_auto_s'))
        return view, facts

    def _entry_order(self, calculate, board, view, facts, snapshot, previous):
        """Try a one-litre reduction only after solving the ordinary two-order cycle."""
        wall = self.pit_wall
        gate, pct = wall._pit_entry(), numeric(snapshot.get('distance_pct'))
        eta = positive(view.get('pit_entry_in_s'))
        order = positive(view.get('fuel_recommended_l'))
        transit = facts.get('pit_transit_source')
        if (not view.get('finish_service_boundary') or not positive(view.get('finish_service_delta_s'))
                or not order or order <= 1 or view.get('fuel_quantity_status') != 'CURRENT'
                or view.get('stops_needed') != 1 or view.get('fuel_next_stop_full') or view.get('fuel_spare_l')
                or view.get('finish_method') != 'TIMED_ESTIMATE' or view.get('finish_provisional')
                or view.get('finish_may_extend') or view.get('finish_assumes_rival_stop')
                or view.get('finish_leader_stop_s') or view.get('finish_leader_in_pit')
                or not positive(view.get('finish_own_stop_s')) or view.get('finish_leader_idx') is None
                or view.get('fuel_plan_basis') != 'RECENT_MAX' or view.get('pit_entry_passed')
                or not positive(view.get('fuel_configured_l')) or not positive(view.get('reserve_laps'))
                or not gate or pct is None or not 0 < pct < gate or not eta or eta > 60
                or not 0 < (view.get('fuel_laps') or 0) < 1 or facts.get('pit_tyres_ordered') is not False
                or facts.get('fuel_rate_source') != 'HISTORY' or not positive(facts.get('pit_loss_auto_s'))
                or not (transit == 'HISTORY' or transit == 'FIELD_TIMING' and facts.get('pit_transit_samples', 0) >= 3)
                or (facts.get('fuel_wait_samples') or 0) < 3 or not (numeric(snapshot.get('speed_mps')) or 0) > 10
                or not clear_entry_flags(snapshot, wall.race) or snapshot.get('declared_wet') is not False
                or snapshot.get('track_wetness') != 1 or snapshot.get('pit_repair_left_s') != 0
                or snapshot.get('pit_optional_repair_left_s') != 0 or snapshot.get('tow_time_s') != 0):
            return
        evidence = self.pit_knowledge.entry_fuel(self.identity, wall.race, getattr(self, 'race_profile_key', None))
        if not evidence or abs(gate-evidence['gate'])*wall.race['track_length_m'] > 20:
            return
        saving = wall.fuel_profile.pit_entry_saving(pct, max(gate, evidence['gate']),
                                                   view['fuel_l_per_lap'], evidence['litres'])
        if not saving or not 0 < saving < 1 or view['fuel_to_add_l'] - saving > order-1:
            return
        # Run the same rate / release / leader calculation again. Do not edit
        # the integer on an old quote or use a second lap reduction as evidence.
        board['entry_saving_l'] = saving
        try:
            first = calculate(None)
            trial, priced = self._with_service(calculate, first, self._pit_facts(first, snapshot), snapshot,
                                               require_price=True)
        finally:
            board.pop('entry_saving_l', None)
        if (not trial.get('finish_service_boundary') or not positive(trial.get('finish_service_delta_s'))
                or trial.get('fuel_recommended_l') != order-1 or trial.get('finish_may_extend')
                or trial.get('finish_provisional') or trial.get('fuel_next_stop_full')
                or trial.get('finish_leader_stop_s') or not positive(trial.get('finish_own_stop_s'))
                or trial.get('fuel_spare_l') or priced.get('fuel_rate_source') != 'HISTORY'
                or any(trial.get(k) != view.get(k) for k in ('finish_crossing_lap', 'finish_leader_idx',
                    'fuel_quantity_status', 'stops_needed', 'fuel_plan_basis', 'fuel_reserve_l'))):
            return
        # Repeated screen polls are not additional scoring samples. No fresh
        # reduction inside ten seconds, and no hold if any safety check fails.
        approach = (wall.run_id, wall.fuel_plan_stop, snapshot['lap_completed'])
        key = (approach, self.race_profile_key, view['finish_crossing_lap'], view['finish_leader_idx'],
               order, view['reserve_laps'])
        at = wall.race_at
        first_at, active = at, False
        if previous and previous[0] == key and 0 <= at-previous[2] <= 2.1:
            first_at, active = previous[1], previous[3]
        # A dropout or changed order can withdraw a reduction immediately.
        # Do not ask for it again on the same approach.
        if not active and wall.discounted_approach == approach:
            return
        active = active or (eta >= 10 and at-first_at >= 3)
        wall.entry_order = (key, first_at, at, active)
        if active:
            wall.discounted_approach = approach
            return dict(trial, pit_entry_fuel_samples=evidence['races']), priced

    def _rival_visit(self, view, facts, transit):
        # Use the unadjusted demand as a proxy for the other driver's first
        # fuel service. Neither our tyre choice nor the resulting lap change
        # is evidence of a matching service on the other car.
        prior = [(transit, 'LEADER_TRANSIT'), (transit + RELEASE_S, 'LEADER_RELEASE')]
        last = getattr(self.pit_stop, 'last_fill', None) or {}
        flow, wait = positive(last.get('flow_s')), numeric(last.get('wait_s'))
        if view.get('own_stops') == 1 and flow and wait is not None and 0 <= wait <= 3.5:
            prior.insert(0, (transit + flow + wait, 'PREVIOUS_STOP'))
        upper = max(t for t, _ in prior)
        seconds = positive(facts.get('fuel_seconds_per_litre'))
        fuel_only = None
        if seconds:
            # A full fill at this event's rate is a sensitivity bound only.
            # It is never priced into our recommendation or a rejoin.
            tank = positive(view.get('tank_capacity_l'))
            if tank:
                upper = max(upper, transit + RELEASE_S + tank * seconds)
            fill = positive(facts.get('pit_fuel_flow_s'))
            if fill:
                fuel_only = transit + fill + RELEASE_S
        return RivalVisit(transit, upper, fuel_only, tuple(prior))

    def _first_sprint_service(self, view, facts, snapshot):
        """Time a necessary partial fill without creating pump, tyre or rejoin evidence."""
        wall = self.pit_wall
        race = wall.race
        duration = positive(race.get('session_duration_s'))
        own = wall.stints.get(race.get('player_idx'), {})
        if (self.game != 'iracing' or race.get('game') != 'iracing' or not duration or not 1800 < duration < SPRINT_S
                or limit_value(race.get('total_laps')) or view.get('finish_method') != 'TIMED_ESTIMATE'
                or view.get('fuel_quantity_status') != 'CURRENT' or not view.get('fuel_recommended_l')
                or view.get('fuel_next_stop_full') or not positive(view.get('tank_capacity_l'))
                or (view.get('fuel_observed_laps') or 0) < 3 or (view.get('pace_samples') or 0) < 3
                or not positive(view.get('pace_s')) or not positive(view.get('finish_crossing_lap'))
                or not own.get('observed_from_start') or view.get('own_stops') is None
                or facts.get('pit_tyres_ordered') is not False or facts.get('fuel_rate_lps')
                or self.pit_stop.last_fill or self.pit_stop.rates
                or (int(snapshot.get('session_flags') or 0) | int(race.get('flags') or 0)) & 0xC109
                or not self.pit_knowledge.first_gt3_fill(self.identity)):
            return False
        lane = positive(facts.get('pit_transit_loss_s'))
        if not lane and view['fuel_recommended_l'] / FASTEST_FUEL_LPS <= wall.TYPICAL_LANE_S:
            return False
        # A short starting fill is not evidence that a rival has to stop.
        # A faster class chasing a temporary GT3 leader can take the flag.
        idx, leader = race.get('player_idx'), view.get('finish_leader_idx')
        cars = {c['idx']: c for c in race['cars'] if not c.get('is_pace_car')}
        category = cars.get(idx, {}).get('class_id')
        if category is None or cars.get(leader, {}).get('class_id') is None:
            return False
        if cars[leader]['class_id'] == category:
            if any(c.get('class_id') != category for c in cars.values()):
                return False
            if not lane and leader != idx:
                return False
            # Even the fastest likely pump is an unsafe discount if the
            # other cars can cover this sprint on a single tank.
            laps = min(math.floor(duration / view['pace_s']) + 1, view['finish_crossing_lap'])
            return laps * view['fuel_l_per_lap'] * (1 - wall.SAVE_LIMIT_PCT / 100) > view['tank_capacity_l']
        # With a known lane, keep the transit-only forecast until the
        # faster front group has pitted. Without one, a stop is only a
        # hypothesis in the second half, with the extra lap still open.
        if not lane and (view['own_stops'] or (positive(view.get('time_remaining_s')) or duration) > duration / 2):
            return False
        front = wall.field_timing.front(race, wall.paces, wall.race_at)
        group = {car['idx'] for _, car, pace, _ in front
                 if car.get('class_id') == cars[leader]['class_id'] and pace < view['pace_s']
                 and wall.stints.get(car['idx'], {}).get('observed_from_start')
                 and (not lane or wall.stint(car)[1])}
        return leader in group and len(group) >= 2

    def _pit_view(self, snapshot, fuel_use=None, fuel_laps=0, reserve_laps=.5, pit_loss_s=None, fuel_save_mode='finish',
                  *, include_class_cars=True):
        """The pit-wall view with what the stops driven so far add: the pit loss when the driver
        entered none, and the tyre plan for the coming stop."""
        snapshot = {**snapshot, 'fuel_consumption_samples': list(self.fuel_history)}
        if self.game == 'iracing':
            snapshot['timing_pit_exit'] = self.pit_loss.timing_exit(snapshot.get('session_time'))
        pit_loss_s = positive(pit_loss_s)
        rival = None
        # Drop all trial data when this request returns, even on a held clock.
        board = {'asked': ('INPUT' if pit_loss_s else 'AUTO', pit_loss_s, positive(fuel_use) is None, reserve_laps)}
        def calculate(loss, transit_only=None, rejoin_only=None, typical=False, sprint=False, endpoint=None):
            return self.pit_wall.view(snapshot, fuel_use, fuel_laps, reserve_laps, loss, fuel_save_mode,
                                      include_class_cars=include_class_cars, transit_only_s=transit_only,
                                      rejoin_only_s=rejoin_only, rival_visit=rival, transit_typical=typical,
                                      sprint_estimate=sprint, _board=board, fuel_endpoint=endpoint)

        # Start from the current inputs even when the previous poll used
        # another reserve, fuel level or tyre rule. A different fill time can
        # move the finish by a lap and change the fill itself.
        self.pit_wall.auto_pit_loss_s = None
        previous_entry = getattr(self.pit_wall, 'entry_order', None)
        self.pit_wall.entry_order = None
        view = calculate(pit_loss_s)
        try:
            facts = self._pit_facts(view, snapshot)
            transit = positive(facts.get('pit_transit_loss_s'))
            if (pit_loss_s is None and self.game == 'iracing' and transit
                    and view.get('finish_method') == 'TIMED_ESTIMATE'):
                rival = self._rival_visit(view, facts, transit)
            # A race with another stop to come loses that time too, whatever number this stop is.
            again = bool(view.get('fuel_recommended_l') and
                         (view.get('fuel_finish_shortfall_l') or 0) > (view.get('fuel_l_per_lap') or math.inf))
            estimate = None
            if (pit_loss_s is None and not facts.get('pit_loss_auto_s') and again
                    and self._first_sprint_service(view, facts, snapshot)):
                # Recompute the time for the shorter order too. If that puts
                # us ahead of the flag, _with_service keeps the larger order.
                def sprint_price(order, found):
                    litres = positive(order.get('fuel_recommended_l'))
                    if (litres and not order.get('fuel_next_stop_full')
                            and (transit or litres / FASTEST_FUEL_LPS > self.pit_wall.TYPICAL_LANE_S)):
                        return round((transit or 0.) + RELEASE_S + litres / FASTEST_FUEL_LPS, 1)
                trial, priced = self._with_service(
                    lambda loss: calculate(None, loss, typical=not transit, sprint=True),
                    view, facts, snapshot, sprint_price, require_price=True)
                # If the guessed stop moves the leader past our crossing,
                # it cannot, by itself, justify adding a lap. Keep the
                # ordinary forecast, including its transit and warnings.
                if ((trial.get('finish_crossing_lap') or math.inf) <= view['finish_crossing_lap']
                        and (transit or not trial['finish_provisional'] or view['finish_provisional'])):
                    if (not transit and trial['finish_crossing_lap'] < view['finish_crossing_lap']
                            or view['finish_may_extend'] and trial['finish_crossing_lap'] == view['finish_crossing_lap']):
                        trial['finish_may_extend'] = True
                    estimate = trial, priced
                    if (trial.get('finish_pit_loss_source') == 'GT3_ESTIMATE'
                            and trial.get('finish_leader_stop_s') and not trial.get('finish_leader_in_pit')
                            and trial.get('finish_leader_idx') != self.pit_wall.race.get('player_idx')):
                        trial['finish_assumes_rival_stop'] = True
            if estimate:
                view, facts = estimate
            elif rival and view.get('own_stops') and not again:
                view = calculate(None)
                facts = self._pit_facts(view, snapshot)
                if facts.get('pit_loss_auto_s'):
                    view = calculate(None, rejoin_only=facts['pit_loss_auto_s'])
            elif pit_loss_s is None and facts.get('pit_loss_auto_s'):
                view, facts = self._with_service(calculate, view, facts, snapshot)
                if self.game == 'iracing' and str(self.identity.get('track_id')) == '268' and view.get('finish_service_boundary'):
                    try:
                        adjusted = self._entry_order(calculate, board, view, facts, snapshot, previous_entry)
                        if adjusted:
                            view, facts = adjusted
                    except Exception:
                        # A bad optional route must not discard the priced long order.
                        if not self._briefed.get('pit_entry_failed'):
                            self._briefed['pit_entry_failed'] = True
                            logger.exception('Pit entry unavailable; retaining the original order')
            elif rival:
                # The shortest stop this order allows is still a lower bound when the
                # service is unknown. Never pass this partial value to the rejoin model.
                def shortest(order, found):
                    if not found.get('pit_fill_planned'):
                        return None
                    return (found.get('pit_loss_range_s') or (transit,))[0]
                view = calculate(None)
                facts = self._pit_facts(view, snapshot)
                if view.get('fuel_recommended_l'):
                    view, facts = self._with_service(lambda loss: calculate(None, loss), view, facts, snapshot, shortest)
                if facts.get('pit_loss_range_s') and view.get('finish_pit_loss_source') == 'TRANSIT_ONLY':
                    view['finish_pit_loss_source'] = 'SHORTEST_STOP'
            elif (pit_loss_s is None and self.game == 'iracing' and not transit and (again or not view.get('own_stops'))
                    and view.get('finish_method') == 'TIMED_ESTIMATE' and view.get('fuel_recommended_l')
                    and (lane := self.pit_knowledge.typical_transit())):
                # Nobody has been through this lane yet. A stop that has to come still takes its time
                # off the race; its rough length marks both finishes as open instead of hiding one.
                # The shorter order it leads to is served sooner: settle both together, like a known lane.
                def price(order, found):
                    # An unknown tyre rule or pump leaves the shortest known part. It is never nothing.
                    stall = found.get('pit_stall_estimate_s') or (found.get('pit_stall_range_s') or (0.,))[0]
                    cold = COLD_TYRE_S if found.get('pit_tyres_ordered') is True else 0.
                    return round(lane + stall + cold, 1) if found.get('pit_fill_planned') else None
                view, facts = self._with_service(lambda loss: calculate(None, loss, typical=loss is not None),
                                                 view, facts, snapshot, price)
        except Exception:
            facts = {}
            rival = None
            view = calculate(pit_loss_s)
            if not self._briefed.get('pit_facts_failed'):
                self._briefed['pit_facts_failed'] = True
                logger.exception('Pit facts failed; continuing without them')
        if self.game == 'iracing' and facts and str((self.identity or {}).get('track_id')) == '262':
            from nurb_finish import protect, recheck

            def quote(endpoint):
                order = calculate(pit_loss_s, endpoint=endpoint)
                priced = self._pit_facts(order, snapshot)
                loss = priced.get('pit_loss_auto_s')
                if pit_loss_s is None and loss:
                    order = calculate(None, rejoin_only=loss, endpoint=endpoint)
                return order, priced

            try:
                # A manual loss describes our own service. Preserve the
                # independent bounds on a rival's unfinished stop.
                bounds = rival or self._rival_visit(view, facts, transit or 0.)
                view, facts = protect(self.pit_wall, snapshot, view, facts, pit_loss_s, quote,
                                      lambda order: self._pit_facts(order, snapshot), bounds)
            except Exception:
                if view.get('fuel_quantity_status') == 'CURRENT' and not view.get('finish_provisional'):
                    view = recheck(view)
                if not self._briefed.get('nurb_finish_failed'):
                    self._briefed['nurb_finish_failed'] = True
                    logger.exception('Nürburgring finish unavailable; waiting for fresh scoring')
        self.pit_wall.auto_pit_loss_s = facts.get('pit_loss_auto_s')
        if (view.get('fuel_recommended_l') is not None and view.get('finish_method') == 'TIMED_ESTIMATE'
                and view.get('finish_crossing_lap')):
            self.pit_wall.note_finish(board['asked'], view['finish_crossing_lap'])
        energy = self.energy.view(view, now=snapshot.get('session_time')) if self.game == 'lmu' else {}
        options = self.plan_options if self.plan_options.get('run') == self.run_id else {}
        target = options.get('pit_lap')
        mandatory = max(options.get('mandatory') or 0, numeric(self.pit_wall.race.get('mandatory_pit_stops')) or 0)
        planned_distance = self.race_plan.distance_to_planned_stop(target, snapshot.get('lap_number'),
                                                                   snapshot.get('distance_pct'), view.get('remaining_laps'))
        source = 'INPUT' if pit_loss_s else 'AUTO' if facts.get('pit_loss_auto_s') else None
        fill = getattr(self.pit_stop, 'last_fill', None)
        result = {**view, **facts, **energy, 'game': self.game,
                'last_fill': dict(fill) if fill and self.game == 'iracing' and snapshot.get('on_pit_road') is False else None,
                'mandatory_stops_remaining': max(0, mandatory - self.race_plan.confirmed_stops),
                'planned_stop_before_finish': planned_distance is not None,
                'race_plan': {**self.race_plan.view, 'run_id': self.run_id},
                'pit_loss_source': source,
                'finish_pit_loss_source': view.get('finish_pit_loss_source') or source}
        call = self.pit_wall.fuel_call(result, snapshot, self.fuel_feedback)
        result.update(fuel_call=call.reason, fuel_call_save_pct=call.save_pct,
                      fuel_notices=self.pit_wall.fuel_notices(result, call))
        return result

    def _pit_facts(self, view, snapshot):
        race = self.pit_wall.race
        race_s = race.get('session_duration_s')
        if type(race_s) not in (int, float) or not 0 < race_s <= 86400:
            total, pace = race.get('total_laps'), numeric(view.get('pace_s'))
            race_s = (total * pace if type(total) in (int, float) and 0 < total < 32767
                      and int(total) == total and pace and pace > 0 else None)
        known_track = self.pit_knowledge.track(self.identity)
        known_car = self.pit_knowledge.car(self.identity, race_s=race_s if self.game == 'iracing' else None)
        fuel_rate = self.pit_stop.fuel_rate()
        rate_source = 'SESSION' if fuel_rate else None
        rate_samples = (len(self.pit_stop.rates) or None) if fuel_rate else None
        # When neither a clock nor a fixed-lap estimate is available, do
        # not blend measured sprint and endurance service times. A pump
        # already measured in this session remains independently usable.
        mixed = (self.game == 'iracing' and race_s is None and
                 len({t['race_duration_s'] < SPRINT_S for t in known_car.get('fuel_timing_samples', ())
                      if 'race_duration_s' in t}) > 1)
        history = None if mixed else numeric(known_car.get('fuel_rate_lps'))
        if not fuel_rate and history is not None and .2 <= history <= 6.:
            fuel_rate = history
            rate_source = 'HISTORY'
            rate_samples = len(known_car.get('fuel_rate_lps_samples') or []) or None
        # A consistent pump in other series can be several times faster
        # than an endurance event's flow limit. Don't substitute that price
        # for a first visit unless the race is known to be a sprint.
        if not fuel_rate and self.game == 'iracing' and race_s is not None and 0 < race_s < SPRINT_S:
            other = self.pit_knowledge.other_course_rate(self.identity)
            if other:
                fuel_rate, rate_samples = other
                rate_source = 'SAME_CAR'
            elif typical := self.pit_knowledge.typical_rate(self.identity):
                fuel_rate, rate_samples = typical
                rate_source = 'TYPICAL'
        per_litre = numeric(known_car.get('fuel_seconds_per_litre')) if rate_source == 'HISTORY' else None
        if per_litre is None or not .166666 <= per_litre <= 5.:
            per_litre = round(1 / fuel_rate, 6) if fuel_rate else None
        flow_rate = 1 / per_litre if per_litre else None
        wait = numeric(known_car.get('fuel_wait_s')) if not mixed and rate_source in ('SESSION', 'HISTORY') else None
        wear = self.tyres.rate or known_car.get('wear_pct_per_lap')
        transit, fill = known_track.get('transit_loss_s'), view.get('fuel_next_stop_l')
        if fill == 0 and view.get('fuel_next_stop_full'):
            # The tank is full now. A later maximum fill is not a known
            # zero-litre tyre change and cannot yet be timed.
            fill = None
        elif fill is not None and not view.get('fuel_next_stop_full') and view.get('fuel_recommended_l'):
            fill = view['fuel_recommended_l']
        field = getattr(self.pit_wall, 'field_timing', None)
        samples = len(known_track.get('transit_loss_s_samples') or [])
        live_transit = field.transit if self.game == 'iracing' and field is not None else None
        from_field = bool(live_transit and (not transit or samples < 3 and field.count >= 5
                                           and abs(live_transit-transit) > 3))
        if from_field:
            transit = live_transit
        # The driver's setting first; otherwise the rule a past drive file of this series showed (pit_service).
        remembered = None if self.pit_rule else self.pit_knowledge.series_rule(self.identity.get('series_id'))
        rule = self.pit_rule or remembered
        wheels = wheel_order(snapshot)
        ticked = wheels == 0xF if wheels in (0, 0xF) else None
        decision, parts = None, []
        available, remaining, use = view.get('fuel_laps'), view.get('remaining_laps'), view.get('fuel_l_per_lap')
        on_set = self.tyres.laps_on_set(snapshot.get('lap_number'))
        if view.get('active') and available is not None and (view.get('fuel_finish_shortfall_l') or 0) > .1:
            capacity = view.get('tank_capacity_l')
            reach = capacity / use if capacity and use else None
            after = max(0., remaining - available) if remaining is not None else None
            next_stint = min(after, reach) if after is not None and reach else after
            # Whole laps, so that the plan does not change wording from one poll to the next.
            decision, parts = tyre_advice(race_s, rule, fill, flow_rate, wear,
                                          on_set + math.floor(available) if on_set is not None else None,
                                          math.ceil(next_stint) if next_stint is not None else None, ticked, bool(snapshot.get('declared_wet')),
                                          self.tyres.stints, view.get('pace_s'), wait_s=wait)
        # A recommendation does not change the driver's actual tyre order.
        change = ticked is True
        unknown = ticked is None
        planned = fill is not None
        stall = stall_estimate(fill, flow_rate, change, rule, wait) if planned else None
        stalls = ([stall_estimate(fill, flow_rate, True, r) for r in ('CONCURRENT', 'SEQUENTIAL')]
                  if planned and (change and rule is None or unknown and flow_rate) else [])
        if planned and unknown:
            stalls.append(stall_estimate(fill, flow_rate, False, rule, wait))
            stall = None
        # These service constants were measured in iRacing. LMU pit_state alone
        # supplies neither service completion nor a comparable release time.
        if self.game == 'lmu':
            stall, stalls = None, []
        stalls = [v for v in stalls if v is not None]
        # A zero-litre service still has a known duration if one is requested.
        # Do not infer a pending stop from a release allowance by itself.
        auto = None
        cold = COLD_TYRE_S if change else 0.
        if transit and stall is not None and (fill or change):
            auto = transit + stall + cold
        return {'pit_fill_planned': bool(fill or change), 'pit_transit_loss_s': transit, 'pit_stall_estimate_s': round(stall, 1) if stall is not None else None,
                'pit_stall_range_s': [round(min(stalls), 1), round(max(stalls), 1)] if stalls else None,
                'pit_loss_range_s': ([round(transit + min(stalls) + cold, 1), round(transit + max(stalls) + COLD_TYRE_S, 1)]
                                     if transit and stalls else None),
                'pit_transit_samples': field.count if from_field else samples,
                'pit_transit_source': 'FIELD_TIMING' if from_field else 'HISTORY' if transit else None,
                'pit_field_transit_loss_s': live_transit,
                'pit_field_transit_samples': field.count if live_transit else 0,
                'pit_transit_evidence': known_track.get('transit_evidence') or [],
                'pit_learning_rejected_reason': self.pit_loss.rejected_reason,
                'pit_service_supported': self.game != 'lmu',
                'pit_service_unknown_reason': ('LMU 피트 상태만으로 작업 완료·수리시간·출발 가능 여부를 확인할 수 없습니다.' if self.game == 'lmu' else None),
                'pit_loss_auto_s': round(auto, 1) if auto is not None else None, 'fuel_rate_lps': fuel_rate,
                'fuel_rate_source': rate_source, 'fuel_rate_samples': rate_samples,
                'fuel_seconds_per_litre': round(per_litre, 6) if per_litre else None,
                'pit_fuel_flow_s': round(fill * per_litre, 1) if fill is not None and per_litre else None,
                'pit_fuel_wait_s': (wait if wait is not None else RELEASE_S) if stall is not None and not change else None,
                'fuel_wait_samples': known_car.get('fuel_wait_samples', 0) if wait is not None else 0,
                'pit_tyres_ordered': ticked,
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
