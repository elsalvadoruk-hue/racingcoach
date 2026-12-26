"""Final refuelling approach on iRacing's Nürburgring Combined Short B.

The scoring clock decides the finish. The newer SDK sample is only used to
price fuel for a crossing. Never replace an existing order with a smaller one.
"""
from math import floor
from statistics import median
from typing import NamedTuple

from race_engineer import limit_value, numeric, positive


class Crossings(NamedTuple):
    completed: int
    first: float
    pace: float
    after_line: float = 0.

    def at(self, lap):
        more = lap - self.completed - 1
        return self.first if not more else self.first + self.after_line + more*self.pace

    def after(self, seconds):
        # A tie with zero can still mean another lap. A service behind the
        # first line delays every subsequent crossing exactly once.
        if self.first > seconds + 1e-9:
            return self.completed + 1
        more = floor((seconds - self.first - self.after_line + 1e-9)/self.pace)
        return self.completed + 2 + max(0, more)


class Contender(NamedTuple):
    idx: int
    clock: Crossings
    fast: Crossings
    late: Crossings


def _field(wall, base, left, rival):
    race, timing = wall.race, wall.field_timing
    own = race['player_idx']
    leader = base['finish_leader_idx']
    # Include the currently scored leader as well as the moving front.
    # A faster class or a recent pass may change the winner during service.
    front = {c['idx'] for _, c, _, _ in timing.front(race, wall.paces, wall.race_at)}
    cars = race['cars']
    lead_distance = max((c['lap_completed'] + c['distance_pct'] for c in cars
                         if c['idx'] in (leader, own) and numeric(c.get('lap_completed')) is not None
                         and numeric(c.get('distance_pct')) is not None), default=0.)
    for car in cars:
        idx = car['idx']
        if idx == own or car.get('is_pace_car') or not positive(car.get('position')):
            continue
        lap, pct = numeric(car.get('lap_completed')), numeric(car.get('distance_pct'))
        rates = wall.paces.get(idx)
        if (not rates or not 20 < min(rates) <= max(rates) < 1800 or lap is None or lap < 0
                or not lap.is_integer() or pct is None or not 0 <= pct < 1
                or car.get('track_surface') not in (1, 2, 3)):
            continue
        if idx not in front and idx != leader and car['position'] != 1:
            # On a restart there may be no calibrated EstTime yet. Do not
            # discard a moving challenger with current scoring and a pace.
            if (len(rates) < 3 or lap+pct < lead_distance-.6 or car.get('on_pit_road') is not False
                    or car.get('track_surface') != 3 or not wall.stints.get(idx, {}).get('observed_from_start')):
                continue
        pace = median(rates)
        phase = timing.elapsed_fraction(idx, wall.race_at, lap, pace)
        remaining = 1 - (pct if phase is None else phase)
        first = remaining * pace
        stop = (base.get('finish_leader_stop_s') or 0.) if idx == leader else 0.
        stint = wall.stints.get(idx, {})
        visit = stint.get('visit') or {}
        boxed = car.get('on_pit_road') is True
        # Never transfer our own stall position, pump or fresh service price
        # to a rival. Its existing stop estimate may fall either side of zero.
        delay = stop + ((visit.get('spread') or 0.) if boxed else 0.)
        if rival and (boxed or stop or stint.get('observed_from_start') and stint.get('stops') == 0):
            # Sensitivity only. A known lane and the full service range
            # bound a pending visit. No stop is still possible, as is a
            # service on the far side of the line.
            delay = max(delay, rival.upper - (visit.get('lost') or 0.))
        drift = max(6., wall.FINISH_DRIFT * left)
        clock = Crossings(int(lap), first+stop, pace)
        fast = Crossings(int(lap), max(.001, remaining*min(rates)-drift), min(rates))
        late = Crossings(int(lap), remaining*max(rates)+delay+drift, max(rates))
        yield Contender(idx, clock, fast, late)


def _finish(own, rivals, left, earliest):
    # Rank by completed distance at the flag, then by crossing time. A
    # contender who finishes behind us on the same lap cannot add a lap.
    forecast = own.after(left)
    winner = (forecast, -own.at(forecast))
    leader = None
    upper = earliest.after(left)
    # A trailing car cannot delay the flag past another car guaranteed
    # to finish on a higher lap, or earlier on the same lap.
    certain = [(c.late.after(left), c.late) for c in rivals]
    guaranteed = max((lap for lap, _ in certain), default=0)
    cutoff = min((c.at(lap) for lap, c in certain if lap == guaranteed), default=None)
    for car in rivals:
        lap = car.clock.after(left)
        arrival = car.clock.at(lap)
        if (lap, -arrival) > winner:
            winner = lap, -arrival
            leader = car.idx
        # The fastest route bounds the lap number. Price that same lap
        # with the full delay: a car crossing just before zero can still
        # spend its service time on the far side of the line.
        last = car.fast.after(left)
        if last < guaranteed:
            continue
        latest = car.late.at(last)
        if last == guaranteed:
            latest = min(latest, cutoff)
        upper = max(upper, min(last, earliest.after(latest)))
    if leader is not None:
        forecast = min(winner[0], own.after(-winner[1] - 1e-7))
    return forecast, max(upper, forecast), leader


def recheck(view):
    """A failed clock must not briefly revive a shorter live order."""
    # An uncertain finish cannot justify a no-stop savings target or a
    # fuel setting. Keep the low-fuel BOX call and its existing priority.
    return dict(view, fuel_quantity_status='RECHECK', fuel_save_pct=None,
                fuel_goal_save_pct=None, fuel_save_target_l_per_lap=None,
                fuel_recommended_l=None, fuel_recommended_longer_l=None, fuel_recommended_shorter_l=None)


def protect(wall, sample, view, facts, manual, quote, price, rival):
    """Run only after the ordinary service solver has settled for this frame."""
    race = wall.race
    if (race.get('game') != 'iracing' or race.get('state') != 4 or sample.get('session_state') != 4
            or limit_value(race.get('total_laps')) or view.get('finish_method') != 'TIMED_ESTIMATE'
            or view.get('fuel_quantity_status') != 'CURRENT' or view.get('finish_provisional')
            or view.get('finish_state_pending') or view.get('pit_entry_passed')
            or view.get('stops_needed') not in (0, 1) or not view.get('finish_crossing_lap')
            or view.get('finish_leader_idx') is None or not positive(view.get('pace_s'))
            or sample.get('fuel_recheck') or not positive(race.get('track_length_m'))):
        return view, facts
    own = next(c for c in race['cars'] if c['idx'] == race['player_idx'])
    lap, pct, pace = int(own['lap_completed']), own['distance_pct'], view['pace_s']
    if not .8 <= pct < 1:
        return view, facts
    left = numeric(race.get('time_remaining_s'))
    now = numeric(sample.get('session_time_remaining_s'))
    # A running timed race can report a clock below zero until the flag.
    if left is not None and -86400 < left < 0:
        left = 0.
    if now is not None and -86400 < now < 0:
        now = 0.
    if (sample.get('lap_completed') != lap or left is None or not 0 <= left < 86400 or now is None or now < 0
            or abs(max(0., left-(sample['session_time']-wall.race_at))-now) > .5):
        return recheck(view), facts
    rivals = tuple(_field(wall, view, left, rival))
    if view['finish_leader_idx'] != own['idx'] and not any(c.idx == view['finish_leader_idx'] for c in rivals):
        return recheck(view), facts
    route = wall.nurb_route and wall.nurb_route.estimate(pct, sample.get('track_wetness'))
    route = route or {}
    phase = wall.fuel_profile.elapsed_fraction(pct)
    road = route.get('road_s') or (1-(pct if phase is None else phase))*pace
    pit = route.get('pit_s')
    # Before the entry both routes remain live, even with fuel ticked.
    # The shortest observation alone is not a lower bound.
    early = min(road, (1-pct)*pace, route.get('fast_road_s') or road, route.get('fast_pit_s') or road)
    margin = max(8., 1.5*wall.FINISH_DRIFT*left)
    original = view['finish_crossing_lap']
    floor_lap = original + int(view['finish_may_extend'])
    trials = {original: (view, facts)}

    def trial(endpoint):
        if endpoint not in trials:
            trials[endpoint] = quote(endpoint)
        return trials[endpoint]

    def service(priced):
        # A partial time affects the finish only. Never use it for rejoin
        # position or advertise it as a measured total.
        loss = manual or priced.get('pit_loss_auto_s')
        if loss:
            return loss, None
        if priced.get('pit_loss_range_s'):
            return priced['pit_loss_range_s'][0], 'SHORTEST_STOP'
        if priced.get('pit_transit_loss_s'):
            return priced['pit_transit_loss_s'], 'TRANSIT_ONLY'
        return None, None

    def project(order, priced):
        stopping = order['fuel_recommended_l'] or priced.get('pit_tyres_ordered')
        loss, _ = service(priced)
        first = pit if stopping and pit else road
        # Use measured approach instead of adding it a second time to the
        # total time lost. With no route evidence, keep the road alternative.
        total = (loss or 0.) if stopping else 0.
        after = max(0., road+total-first)
        clock = Crossings(lap, first, pace, after)
        fast = Crossings(lap, max(.001, early-margin), pace, max(0., total-max(0., first-road)))
        return _finish(clock, rivals, left, fast)

    # Re-evaluate each candidate's service, including the shorter alternative
    # on the way into an existing service cycle. Never subtract a lap's litres
    # from a rounded quote. The new endpoint can change rate, full tank and stops.
    forecast, upper, leader = project(view, facts)
    target = max(floor_lap, upper)
    if view['fuel_recommended_l'] == 0:
        # A possible extra lap alone cannot turn a no-stop finish into a
        # BOX instruction. Keep the current fuel decision and the warning.
        if target <= original or (view['finish_may_extend'] and target == original+1):
            return view, facts
        longer, _ = trial(target)
        if longer.get('fuel_quantity_status') != 'CURRENT' or longer.get('finish_provisional'):
            return view, facts
        risk = ('SHORT' if longer['fuel_finish_shortfall_l'] else
                'RESERVE' if longer['fuel_to_add_l'] else None)
        return dict(view, finish_may_extend=True, fuel_extension_risk=risk,
                    fuel_recommended_longer_l=longer['fuel_recommended_l'],
                    fuel_next_stop_longer_l=longer['fuel_next_stop_l'],
                    fuel_longer_full=longer['fuel_next_stop_full']), facts

    configured = view.get('fuel_configured_l')
    room = view.get('fuel_entry_room_l')
    configured_lap = None
    if configured and room:
        # A selected fill can change while approaching. Use it for a
        # separate timing scenario only, never as evidence of a stop.
        litres = min(configured, room)
        selected = dict(view, fuel_recommended_l=litres, fuel_next_stop_l=litres,
                        fuel_next_stop_full=litres >= room)
        configured_lap, configured_upper, _ = project(selected, price(selected))
        target = max(target, configured_upper)
    shorter = min(forecast, original)
    if view.get('finish_service_boundary') or view.get('finish_may_shorten'):
        shorter = max(lap+1, min(shorter, original-1))
    if shorter < original:
        small, small_price = trial(shorter)
        if small.get('fuel_quantity_status') == 'CURRENT' and not small.get('finish_provisional'):
            short_forecast, short_upper, _ = project(small, small_price)
            target = max(target, short_upper)
        else:
            short_forecast = None
    else:
        short_forecast = forecast
    for _ in range(4):
        order, priced = trial(target)
        if (order.get('fuel_quantity_status') != 'CURRENT' or order.get('finish_provisional')
                or order.get('finish_crossing_lap') != target
                or order['fuel_recommended_l'] < max(view['fuel_recommended_l'], view.get('fuel_recommended_longer_l') or 0)
                or (view.get('fuel_next_stop_full') or view.get('fuel_longer_full')) and not order.get('fuel_next_stop_full')
                or order['fuel_to_add_l'] < view['fuel_to_add_l']):
            return view, facts
        forecast, upper, leader = project(order, priced)
        if upper <= target:
            break
        target = upper
    else:
        return view, facts

    reversal = bool(short_forecast and short_forecast > forecast and target > shorter
                    and 0 < trials[shorter][0]['fuel_recommended_l'] < order['fuel_recommended_l'])
    if configured_lap and configured_lap > forecast and litres < order['fuel_recommended_l']:
        reversal = True
    loss, source = service(priced)
    leader_stop = view['finish_leader_stop_s'] if view['finish_leader_idx'] != own['idx'] else None
    if leader_stop and view.get('finish_pit_loss_source') in (
            'LEADER_FUEL', 'LEADER_TRANSIT', 'LEADER_RELEASE', 'PREVIOUS_STOP'):
        source = view['finish_pit_loss_source']
    return dict(order, finish_forecast_lap=forecast, finish_protected_lap=target,
                finish_configured_lap=configured_lap, finish_boundary=None, finish_boundary_s=None,
                finish_own_stop_s=loss, finish_pit_loss_source=source,
                finish_leader_stop_s=leader_stop, finish_leader_in_pit=view['finish_leader_in_pit'],
                finish_forecast_leader_idx=own['idx'] if leader is None else leader,
                finish_route_samples=route.get('visits', 0), finish_order_reversal=reversal,
                finish_road_to_line_s=round(road, 2), finish_pit_to_line_s=round(pit, 2) if pit else None), priced
