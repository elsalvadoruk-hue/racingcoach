"""Replay production decisions on the session clock, without a live runtime."""
import math
from types import SimpleNamespace


def _result(kind, t, status, reason, **details):
    return dict(kind=kind, t=t, status=status, reason=reason, details=details)


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _ordered(rows):
    previous = -math.inf
    for row in rows:
        t = row.get('t') if isinstance(row, dict) else None
        if not _finite(t) or t <= previous:
            return False
        previous = t
    return True


def _frames(game, timing, traffic, output):
    # Handle malformed logs here. Let backend exceptions reach the audit runner.
    try:
        yield from _paired_frames(game, timing, traffic, output)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        output[:] = [_result('simulation', None, 'unknown', '기록 형식이나 값이 맞지 않아 재현이 불가능합니다.')]


def _paired_frames(game, timing, traffic, output):
    header, ticks = timing
    road, rows = traffic
    identity = header.get('identity') or {}
    pace = {e['idx'] for e in header.get('entries') or [] if e.get('is_pace_car')}
    classes = header.get('classes') or {}
    session = identity.get('session_type') or road.get('session_type')
    pos = skipped = stale = 0
    tick = None
    own = {}
    for row in rows:
        t = float(row['t'])
        metadata = None
        # A scoring refresh reaches the backend on the next available traffic frame.
        while pos < len(ticks) and ticks[pos]['t'] <= t:
            tick = ticks[pos]
            pos += 1
            cars = [dict(zip(header['fields'], values, strict=True)) for values in tick['c']]
            for car in cars:
                car['is_pace_car'] = car['idx'] in pace
                car['on_pit_road'] = {0: False, 1: True}.get(car.get('on_pit_road'))
                cid = car.get('class_id')
                if _finite(cid):
                    car['class_est_lap_s'] = classes.get(str(int(cid)), {}).get('est_lap_s')
            own = next((c for c in cars if c['idx'] == tick['own']), {})
            metadata = dict(game=game, session_type=session, player_idx=tick['own'], cars=cars,
                            sample_time=tick['t'], track_length_m=header.get('track_length_m'),
                            total_laps=header.get('total_laps'), session_duration_s=header.get('session_duration_s'))
            for key in ('position_source', 'scoring_sample_time', 'position_age_s'):
                if tick.get(key) is not None:
                    metadata[key] = tick[key]
        if (tick is None or tick.get('own') is None or not own
                or tick['own'] != road.get('player_idx', tick['own'])):
            skipped += 1
            continue
        # Keep the traffic stream continuous. The original scoring timestamp
        # lets RaceRadio reject stale positions without dropping side samples.
        stale += t - tick['t'] > 2
        sample = dict(zip(road['own_fields'], row['own'], strict=True))
        lap = sample.get('lap_completed')
        # TrafficLog only records on-track, non-replay frames. Do not infer missing controls.
        sample.update(game=game, session_type=session, session_time=t, session_state=tick.get('state'),
                      session_flags=tick.get('flags'), session_time_remaining_s=tick.get('remain_s'),
                      on_track=True, is_replay=False, on_pit_road={0: False, 1: True}.get(sample.get('on_pit_road')),
                      lap_number=lap + 1 if _finite(lap) else None, lap_last_s=own.get('last_lap_s'),
                      track_surface=own.get('track_surface'), class_position=own.get('class_position'))
        yield t, sample, metadata, own
    if skipped == len(rows):
        output.append(_result('simulation', None, 'unknown', '같은 차량의 채점과 교통을 연결할 수 없습니다.'))
    elif skipped:
        output.append(_result('simulation', None, 'unknown', '같은 시각 또는 이전의 채점 자료가 없습니다.', rows=skipped))
    if stale:
        output.append(_result('simulation', None, 'unknown', '마지막 채점 후 2초가 지난 교통 표본이 있습니다.', rows=stale))


def _missing_lap_inputs(sample):
    missing = [field for field in ('speed_mps', 'brake', 'throttle', 'car_left_right',
                                   'session_state', 'session_flags') if not _finite(sample.get(field))]
    if sample.get('on_pit_road') is None:
        missing.append('on_pit_road')
    if not any(_finite(sample.get(field)) for field in ('steering_rad', 'steering_lock_ratio')):
        missing.append('steering_rad')
    return missing


def _check_lap(result, radio, spotter, t):
    """Keep checking an initially blocked event until its actual start deadline."""
    if not any(e.get('immediate') for e in radio.pending):
        return result
    road = radio.view(t)
    window = road['lap_window']
    for event in road['events']:
        if not event.get('immediate') or not event.get('lap_delivery_key'):
            continue
        occupied = spotter.view(t)['occupied']
        result['details'].update(official_s=radio.latest['lap_last_s'], traffic=window['traffic'],
                                 occupied=int(occupied), hazard=int(bool(road['hazards'])))
        missing = _missing_lap_inputs(radio.latest)
        if 'steering_rad' in missing:
            result['details']['steering_missing'] = 1
        if missing or window['traffic'] == 'UNKNOWN':
            result['details']['inputs_missing'] = missing or ['position']
            result.update(reason='주행 입력이나 현재 위치가 없어 즉시 안내 가능 여부를 판단할 수 없습니다.')
            continue
        if window.get('immediate_safe') and window.get('immediate_id') == event['id'] and not occupied:
            result['details'].pop('inputs_missing', None)
            result['details'].pop('steering_missing', None)
            race = radio.metadata
            if radio.source_game == 'lmu' and (
                    race.get('position_source') not in ('OBSERVED', 'EXTRAPOLATED')
                    or not all(_finite(race.get(k)) for k in ('scoring_sample_time', 'position_age_s'))):
                result.update(status='conditional', t=t, reason='LMU 채점 위치의 출처와 신선도가 확인돼야 하는 후보입니다.')
            else:
                result.update(status='candidate', t=t, reason='공식 랩타임 단독 안내를 즉시 시작할 수 있습니다.')
            return None
        if not result['details'].get('inputs_missing'):
            result.update(reason='즉시 시작 기한까지의 주행 기록을 확인하지 못했습니다.')
    return result


def _new_calls(live, before, t, output, latest_lap):
    radio = live.radio
    for event in tuple(radio.pending):
        if event['serial'] <= before:
            continue
        if event.get('lap_delivery_key'):
            # A deferred-only enqueue can confirm a late publication but never
            # grants permission to start the immediate call retroactively.
            if (event.get('deferred_lap') and not event.get('original_event_id')
                    and latest_lap and latest_lap['status'] == 'unknown'
                    and not latest_lap['details'].get('baseline_missing')
                    and event['completed_lap'] == latest_lap['details']['lap']):
                latest_lap.update(status='blocked', reason='즉시 시작 기한이 지나 지연 안내만 등록됐습니다.')
            continue
        key = event['key']
        if key == 'formation_brief':
            output.append(_result('formation', t, 'candidate', '포메이션 안내가 대기열에 들어갔습니다.',
                                  order=getattr(live.formation, 'queued', live.formation.said)))
        elif radio.valid(event, t):
            kind = 'fcy' if key == 'caution' else key
            output.append(_result(kind, t, 'candidate', '무전 대기열의 유효한 후보입니다.',
                                  priority=event['priority']))
        # Model a free channel for the next formation topic. No playback evidence.
        if radio.latest['session_state'] in (1, 2, 3):
            radio.ack(event['id'], t)


def _replay(game, timing, traffic, output):
    from live_formation import FormationBrief
    from live_reporting import LiveReporting
    from race_radio import LAP_CALL_START_S, RaceRadio
    from radio_policy import HOLD_DEFAULT_S, TrackSpeechWindows
    from spotter import Spotter

    run = timing[0]['run_id']
    radio, spotter, windows = RaceRadio(), Spotter(), TrackSpeechWindows()
    spotter.configure_track({**(timing[0].get('identity') or {}), **traffic[0]})
    # Substitute empty history providers only. Use the actual scheduler and enqueue path.
    live = SimpleNamespace(run_id=run, radio=radio, formation=FormationBrief(), identity={}, _briefed={},
                           pit_wall=SimpleNamespace(race={}), formation_context=SimpleNamespace(data={}),
                           pit_knowledge=SimpleNamespace(track=lambda _: {}),
                           formation_archive=SimpleNamespace(view=lambda _: {}))
    latest_lap = pending = None
    for t, sample, metadata, own in _frames(game, timing, traffic, output):
        lap = sample.get('lap_completed')
        previous = radio.latest.get('lap_completed')
        crossed = (_finite(previous) and _finite(lap) and lap == previous + 1
                   and lap > 0 and lap == int(lap))
        # RaceRadio resets across a gap over half a second. A later frame
        # cannot complete the missing portion of the original start window.
        if pending and (lap != pending['details']['lap'] or t - radio.last_sample > .5):
            pending = None
        if pending and t >= pending['details']['line_s'] + LAP_CALL_START_S:
            details = pending['details']
            if 'official_s' in details and not details.get('inputs_missing'):
                pending.update(status='blocked', reason='공식 랩타임 즉시 시작 조건을 충족하지 못했습니다.')
            pending = None
        if crossed:
            latest_lap = pending = _result('lap_time', t, 'unknown', '즉시 안내할 공식 기록을 확인하지 못했습니다.',
                                           lap=int(lap), line_s=t)
            output.append(pending)
            # Before the first lap there is no previous official time to repeat.
            baseline = radio.latest.get('lap_last_s')
            if lap > 1 and not (_finite(baseline) and 0 < baseline < 3600):
                pending['details']['baseline_missing'] = 1
                pending.update(reason='이전 공식 시간이 없어 새 기록 발표 여부를 확인할 수 없습니다.')
                pending = None

        windows.ingest(sample)
        # Learn every frame. Only lap calls and alongside reminders need forecasts here.
        if pending or radio.pending_lap or sample.get('car_left_right') in (2, 3, 4, 5, 6):
            sample.update(windows.view(sample))
        sample.update(speech_hold_s=HOLD_DEFAULT_S, lap_workload_in_s=None)
        if pending:
            sample.update(lap_workload_in_s=windows.lap_budget(sample),
                          lap_preparation_ready=windows.lap_ready(sample, preparation=True))
        before, side_before = radio.serial, spotter.serial
        spotter.ingest(sample, run, t)
        radio.ingest(sample, run, t, metadata, game=game)
        if metadata:
            live.pit_wall.race = metadata
        if not live.formation.completed:
            LiveReporting._brief_formation(live, sample, t)
        if spotter.serial != side_before:
            for e in spotter.view(t, after=side_before)['events']:
                if spotter.profile != 'ASPHALT_OVAL' and not all(
                        _finite(sample.get(k)) for k in ('side_closing_mps', 'side_relative_mps')):
                    output.append(_result(e['key'], t, 'conditional', '접근·상대 속도를 확인해야 하는 좌우 안내 후보입니다.',
                                          state=e['state']))
                else:
                    output.append(_result(e['key'], t, 'candidate', '좌우 안내 후보입니다.', state=e['state']))
        if radio.serial != before:
            _new_calls(live, before, t, output, latest_lap)

        if pending and own.get('lap_completed') == lap:
            pending = _check_lap(pending, radio, spotter, t)
    if live._briefed.get('formation_failed'):
        output.append(_result('formation', None, 'unknown', '포메이션 계산을 마치지 못했습니다.'))


def analyze(game, timing, traffic, events, health):
    """Simulation only. Historical feedback and health must not influence candidates."""
    if not all(isinstance(pair, (list, tuple)) and len(pair) == 2 and isinstance(pair[0], dict)
               and isinstance(pair[1], (list, tuple)) and pair[1] for pair in (timing, traffic)):
        return [_result('simulation', None, 'unknown', '채점과 교통 기록이 모두 필요합니다.')]
    head, ticks = timing
    road, rows = traffic
    identity = head.get('identity') or {}
    if (not isinstance(identity, dict) or not head.get('run_id') or head['run_id'] != road.get('run_id')
            or game not in ('iracing', 'lmu') or identity.get('game', game) != game
            or road.get('game', game) != game or not _ordered(ticks) or not _ordered(rows)):
        return [_result('simulation', None, 'unknown', '실행 식별자와 게임 또는 시간 순서를 확인할 수 없습니다.')]
    output = []
    _replay(game, timing, traffic, output)
    return output
