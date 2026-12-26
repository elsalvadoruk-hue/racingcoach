"""Replay the race fuel advice up to pit entry, then compare it with the fuel really burned."""
import json
from pathlib import Path
import shutil
import tempfile

import numpy as np

from . import telemetry

RESERVE_LAPS = .3
# One lap too many leaves a whole lap in the tank. Reserve and rounding alone never do.
SPARE_LAPS = 1.
# Every stop drives a pit lane. A shorter loss means a missing number was used as zero.
MIN_STOP_S = 8.
# Advice that vanished this long before pit entry could not be used any more.
FRESH_S = 10.


def _result(status, reason, t=None, **details):
    return dict(kind='fuel', t=t, status=status, reason=reason, details=details)


def last_stop(recording):
    """(entry row, exit row, finish row) of the last race refuel, or why it cannot be judged."""
    fuel, pit, lap, state = (recording[k] for k in ('FuelLevel', 'OnPitRoad', 'LapCompleted', 'SessionState'))
    lines = np.flatnonzero(np.diff(lap.astype(int)) == 1) + 1
    finish = next((int(i) for i in lines if state[i] >= 5), None)
    if finish is None:
        return None, '완주 기록이 없어 필요한 연료를 알 수 없습니다.'
    moves = np.diff(pit.astype(np.int8))
    enters, leaves = np.flatnonzero(moves == 1) + 1, np.flatnonzero(moves == -1) + 1
    stops = [(int(a), int(b)) for a in enters if (b := next((x for x in leaves if x > a), None)) is not None
             and b < finish and fuel[b] > fuel[a] + 3 and state[a] == 4]
    return ((*stops[-1], finish), None) if stops else (None, '본선 급유가 없어 추천을 비교할 수 없습니다.')


def burned(recording, start, end):
    change = np.diff(recording['FuelLevel'][start:end + 1].astype(float))
    return float(-change[change < 0].sum())


def visible(view):
    """Whether the strategy card names an amount. Held and provisional advice is not shown there."""
    amount = view.get('fuel_recommended_l')
    return (view.get('fuel_quantity_status') == 'CURRENT' and not view.get('finish_provisional')
            and type(amount) is int and amount >= 0
            and bool(view.get('fuel_l_per_lap')) and view.get('remaining_laps') is not None)


def verdict(row, need, per_lap, *, learned=True):
    """Judge only what the driver was shown on the way into the pits."""
    facts = dict(recommended_l=row.get('fuel_recommended_l'), needed_l=round(need, 1), stop_s=row.get('finish_leader_stop_s'),
                 own_stop_s=row.get('finish_own_stop_s'), rate=row.get('fuel_rate_source'), loss=row.get('finish_pit_loss_source'),
                 lap=row.get('finish_crossing_lap'), boundary=bool(row.get('finish_may_extend') or row.get('finish_may_shorten')),
                 provisional=bool(row.get('finish_provisional')))
    if (row.get('stops_needed') or 0) > 1:
        # This was the last refuel. The card names a full tank for it and a total: only the total can be compared.
        facts.update(stops=row['stops_needed'], recommended_l=row.get('fuel_to_add_l'))
        if facts['recommended_l'] is None:
            return 'unknown', '여러 번 급유를 권했고 총량이 없어 비교할 수 없습니다.', facts
    if facts['recommended_l'] is None:
        return 'review', '피트에 들어갈 때까지 급유 추천이 없었습니다.', facts
    spare = facts['recommended_l'] - need
    facts.update(spare_l=round(spare, 1), spare_laps=round(spare / per_lap, 2))
    if spare < 0:
        return 'review', '추천대로 넣으면 결승선 전에 연료가 떨어집니다.', facts
    if any(facts[k] is not None and facts[k] < MIN_STOP_S for k in ('stop_s', 'own_stop_s')):
        return 'review', '피트 시간을 모르는데 거의 0초로 계산했습니다.', facts
    if spare >= SPARE_LAPS * per_lap:
        # A finish on the edge or a missing pit record explains one lap, never two.
        if spare < (SPARE_LAPS + 1) * per_lap and facts['boundary']:
            return 'limited', '한 랩분 이상 남습니다. 화면에는 한 랩 달라질 수 있다고만 알렸습니다.', facts
        if spare < (SPARE_LAPS + 1) * per_lap and not learned:
            return 'limited', '피트 기록이 전혀 없는 첫 사용이라 한 랩분 이상 남습니다.', facts
        return 'review', '추천대로 넣으면 한 랩분 이상 남습니다.', facts
    return 'observed', '추천이 실제 필요량과 한 랩 안에서 맞습니다.', facts


def replay(recording, header, ticks, run, stop, knowledge, releases=None):
    entry, _, finish = stop
    driver = telemetry.strategist(run, recording.identity, knowledge, RESERVE_LAPS)
    if releases:
        driver.pit_knowledge.releases = releases
    clock, shown, due, learnt, gone = recording['SessionTime'], None, 0, False, None
    for i, sample, race in telemetry.frames(recording, header, ticks, run, telemetry.CHANNELS, 3):
        if i >= entry:
            break
        driver.ingest(sample, race)
        # The screen asks about once a second, and some of the advice remembers its last answer.
        if sample['session_time'] >= due or clock[entry] - sample['session_time'] < .1:
            due = sample['session_time'] + 1
            if sample['session_state'] == 4 and not sample['on_pit_road']:
                view = driver.view(sample)
                learnt = learnt or bool(view.get('fuel_l_per_lap'))
                if visible(view):
                    shown, gone = (i, view), None
                elif gone is None:
                    gone = i  # the first look without it
    if not shown:
        return _result('review', '급유 추천이 화면에 한 번도 나오지 않았습니다.' if learnt else
                       '연료 소모량을 배우지 못해 추천하지 못했습니다.')
    i, view = shown
    hidden = None if gone is None else max(.1, round(float(clock[entry] - clock[gone]), 1))
    if clock[entry] - clock[i] > FRESH_S:
        return _result('review', '피트에 들어가기 직전에는 급유 추천이 화면에 없었습니다.', round(float(clock[i]), 1),
                       missing_s=hidden)
    status, reason, facts = verdict(view, burned(recording, i, finish) - float(recording['FuelLevel'][i]),
                                    view['fuel_l_per_lap'], learned=bool(knowledge.get('tracks')))
    return _result(status, reason, round(float(clock[i]), 1), hidden_s=hidden, **facts)


def conditions(folder, identity):
    """How a season starts: new car, new track. Never let today's race teach its own replay.

    (name, knowledge, other ids of this circuit)"""
    from analysis_support import CornerDefinitionStore
    try:
        saved = json.loads((folder / 'pit-knowledge.json').read_bytes())
    except (OSError, ValueError):
        saved = {}
    car, track = str(identity['car_id']), str(identity['track_id'])
    cars, tracks = saved.get('cars') or {}, saved.get('tracks') or {}
    elsewhere = {k: v for k, v in tracks.items() if k.split('|')[0] != track}
    new = dict(tracks=elsewhere, cars={k: v for k, v in cars.items() if car != k.split('|')[0] and track not in k.split('|')[1:2]})
    yield '새 차·새 트랙', new, None
    corners = folder / 'corner-definitions.json'
    if corners.is_file():
        with tempfile.TemporaryDirectory(prefix='drive-check-') as private:
            store = CornerDefinitionStore(shutil.copy(corners, Path(private) / corners.name))
            store.prepare_live()
        if store.releases(track, identity['track_config']):
            yield '새 버전 트랙', dict(tracks=elsewhere, cars={k: v for k, v in cars.items() if track not in k.split('|')[1:2]}), store.releases
    yield '기록 전혀 없음', {}, None


def analyze(recording, header, ticks, run, folder):
    stop, why = last_stop(recording)
    if not stop:
        return [_result('unknown', why)]
    output = []
    for name, knowledge, releases in conditions(folder, recording.identity):
        row = replay(recording, header, ticks, run, stop, knowledge, releases)
        row['details']['condition'] = name
        output.append(row)
    return output
