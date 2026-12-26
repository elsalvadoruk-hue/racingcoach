"""Practice-only Temerario exit observations. No wheelspin verdict or setup writes."""
from collections import deque
from copy import deepcopy
from statistics import median

from corner_controls import CornerControls, impaired
from live_controls import ControlAdvisor, finite
from live_corners import call_seconds
from radio_policy import prepared_speech_budget, quiet_window
from temerario_controls import CAR, rule_available, session_allowed, tc_conditions, tc_positions
from tc_exit_metrics import measure

KEY = 'control_tc_exit'
LIFT = '가속은 부드럽게.'
CORRECTION = '핸들 풀며 가속하세요.'
FIELDS = ('session_time', 'speed_mps', 'gear', 'rpm', 'clutch', 'throttle_raw', 'throttle',
          'brake', 'steering_rad', 'yaw_rate', 'vert_accel_mps2', 'distance_pct',
          'LF_wheel_speed', 'RF_wheel_speed', 'LR_wheel_speed', 'RR_wheel_speed')


def exit_audio_fits(timing):
    """Both clauses at 1x, including the transition. Keep the finish reserve separate."""
    budget = prepared_speech_budget(timing, 'coach')
    return (budget is not None and len(timing['part_seconds']) == 2
            and budget <= 4.0 + .5 and sum(timing['part_seconds']) + .05 <= 4.0)


def _boundary(a, b, pct):
    if b['distance_pct'] == pct:
        return b
    f = (pct-a['distance_pct']) / (b['distance_pct']-a['distance_pct'])
    result = {}
    for key in FIELDS:
        x, y = finite(a[key]), finite(b[key])
        if key == 'gear':
            result[key] = x if x == y else None
        else:
            result[key] = None if x is None or y is None else x + f*(y-x)
    result['distance_pct'] = pct
    return result


def _matched(a, b, *, fuel_limit=5):
    return (a['gear'] == b['gear'] and abs(a['entry_kph']-b['entry_kph']) <= 3
            and abs(a['temp']-b['temp']) <= 2 and abs(a['fuel']-b['fuel']) <= fuel_limit)


def _loss(rows):
    """Two independent neighbouring-lap comparisons, before attributing any cause."""
    if len(rows) < 4:
        return False
    a, b, c, d = rows[-4:]
    if d['lap']-a['lap'] != 3 or len({r['tc'] for r in (a,b,c,d)}) != 1:
        return False
    # Loss compares two laps apart. Permit normal burn only with consecutive measured steps.
    if any(y['lap'] != x['lap']+1 or not -5 <= y['fuel']-x['fuel'] <= 5
           for x,y in ((a,b),(b,c),(c,d))):
        return False
    for old, new in ((a,c),(b,d)):
        signal = new['measured_pct'] if new['measured_pct'] is not None else new['proxy_pct']
        if (not _matched(old,new,fuel_limit=10 if old['fuel']>=new['fuel'] else 5) or signal is None or signal <= 8
                or not (new['lift_pct'] >= 25 or new['correction'])
                or new['elapsed_s']-old['elapsed_s'] <= max(.1,abs(a['elapsed_s']-b['elapsed_s']))
                or old['exit_kph']-new['exit_kph'] <= max(2.,abs(a['exit_kph']-b['exit_kph']))):
            return False
    return True


def _comparison(rows):
    """Adjacent lap pairs, both orders, at least three independent pairs."""
    if len(rows) != 6 or rows[-1]['lap']-rows[0]['lap'] != 5:
        return None
    levels = sorted({r['tc'] for r in rows})
    if len(levels) != 2 or levels[1]-levels[0] != 1:
        return None
    pairs = []
    for a, b in zip(rows[::2], rows[1::2]):
        if b['lap'] != a['lap']+1 or a['tc'] == b['tc'] or not _matched(a,b):
            return None
        pairs.append((a,b) if a['tc'] < b['tc'] else (b,a))
    if len({a['lap'] < b['lap'] for a,b in pairs}) != 2:
        return None
    delta = [b['elapsed_s']-a['elapsed_s'] for a,b in pairs]
    speed = [b['exit_kph']-a['exit_kph'] for a,b in pairs]
    def spread(key):
        return max(max(column)-min(column) for column in
                   ([a[key] for a,b in pairs], [b[key] for a,b in pairs]))
    time_floor = max(.10,spread('elapsed_s'))
    speed_floor = max(2.,spread('exit_kph'))
    preferred = None
    for sign, level in zip((1,-1), levels):
        if (all(sign*t >= time_floor and sign*v <= -speed_floor for t,v in zip(delta,speed))
                and all(r['correction'] is not None for r in rows)
                and all(sign*(b['lift_pct']-a['lift_pct']) >= -5 and
                        sign*(int(b['correction'])-int(a['correction'])) >= 0 for a,b in pairs)):
            preferred = level
    return dict(levels=levels, time_delta_s=round(median(delta),3),
                speed_delta_kph=round(median(speed),1), faster=preferred)


class ExitCoach:
    def __init__(self):
        self.serial = 0
        self.reset()

    def reset(self):
        self.history = {}
        self.scope = self.previous = self.trace = self.result = self.quiet = None
        self.sent = False

    @staticmethod
    def _scope(identity, s, meta, length):
        if (identity.get('game') != 'iracing' or identity.get('car_path') != CAR
                or identity.get('car_version') != '2026.12.07.03'
                or identity.get('car_id') not in ('220',220) or not identity.get('track_id')
                or not s.get('run_id') or not session_allowed(meta, True) or not rule_available(meta,'tc')
                or s.get('setup_fixed') is not False or not s.get('setup_fingerprint')
                or s.get('tire_compound') != 0 or not tc_conditions(s, meta)
                or finite(s.get('tc_setting')) not in tc_positions(0)
                or finite(length) is None or not 100 <= length <= 30000
                or s.get('control_geometry') is None
                or any(finite(s.get(k)) is None for k in ('abs_setting','brake_bias','session_num',
                                                         'incidents','tire_set_id'))):
            return None
        return (s.get('run_id'), identity.get('track_id'), identity.get('track_config'),
                s['session_num'], meta['session_type'], meta['car_rule_set'], length,
                s['control_geometry'], s['tire_set_id'], s['incidents'], s['abs_setting'],
                s['brake_bias'], CornerControls._mechanical(s))

    def ingest(self, identity, s, meta, now):
        length = meta.get('track_length_m')
        scope = self._scope(identity, s, meta, length)
        if scope is None or scope != self.scope:
            self.reset()
            if scope is None:
                return
            self.scope = scope
        lap, at, pct, v, fuel, temp = (finite(s.get(k)) for k in
            ('lap_number','session_time','distance_pct','speed_mps','fuel_l','track_temp_c'))
        if (None in (lap,at,pct,v,fuel,temp) or lap < 1 or not lap.is_integer() or fuel < 0
                or not 0 <= pct < 1 or v < 2 or not ControlAdvisor._pass_known(s) or impaired(s)
                or s.get('input_fresh') is not True or any(s.get(k) for k in
                    ('input_stale','input_after_gap','input_held','input_retransmitted','input_rewound'))):
            if s.get('on_pit_road') is not False or s.get('on_track') is not True or s.get('is_replay') is not False:
                self.history.clear()
            self.previous = self.trace = self.result = self.quiet = None
            return
        point = {k:s.get(k) for k in FIELDS}
        old = self.previous
        tc = int(s['tc_setting'])
        self.previous = (point,lap,tc)
        if not old:
            return
        prev, old_lap, old_tc = old
        dt = at-prev['session_time']
        step = (pct-prev['distance_pct']+lap-old_lap)*length
        expected = (v+prev['speed_mps'])*dt/2
        if (not 0 < dt <= .12 or not 0 < step or abs(step-expected) > max(1.,expected*.35)
                or lap != old_lap or tc != old_tc):
            self.trace = self.result = self.quiet = None
            if dt <= 0 or lap < old_lap or lap > old_lap+1:
                self.history.clear()
            return
        if self.result and (now >= self.result['until'] or at-self.result['at'] > 30):
            self.result = None
        if not quiet_window(s):
            self.quiet = None
        elif self.quiet is None:
            self.quiet = at
        seg = s.get('control_segment')
        if seg and self.result and self.result['site'][0] != seg['id']:
            self.result = None
        if self.trace:
            key, apex, end, call, points = self.trace
            if pct >= end:
                self.trace = None
                points.append(_boundary(prev,point,end))
                row = measure(points) if self._eligible(points) else None
                if row:
                    if not s.get('tc_steer_calibrated'):
                        row['correction'] = None
                    self._finish((key,apex,end,call),dict(row,lap=int(lap),tc=tc,temp=temp,fuel=fuel),at,now)
            elif (not seg or seg.get('id') != key or len(points) >= 240):
                self.trace = None
            else:
                points.append(point)
        if seg and prev['distance_pct'] < seg['apex_pct'] <= pct < seg['exit_pct']:
            self.result = None
            points = [_boundary(prev,point,seg['apex_pct'])]
            if pct > seg['apex_pct']:
                points.append(point)
            self.trace = (seg['id'],seg['apex_pct'],seg['exit_pct'],seg.get('call'),points)

    @staticmethod
    def _eligible(points):
        # A lift after braking is ambiguous. Only describe powered exits.
        power = 0.
        for a,b in zip(points,points[1:]):
            if (finite(b['brake']) is None or b['brake'] >= .02 or finite(b['throttle_raw']) is None
                    or finite(b['gear']) is None or finite(b['clutch']) is None
                    or finite(b['vert_accel_mps2']) is None or abs(b['vert_accel_mps2']) >= 20):
                return False
            if b['gear'] > 0 and b['throttle_raw'] >= .65 and b['clutch'] > .99:
                power += b['session_time']-a['session_time']
        return power >= .30

    def _finish(self, site, row, at, now):
        if site not in self.history and len(self.history) >= 64:
            del self.history[next(iter(self.history))]
        rows = self.history.setdefault(site, deque(maxlen=6))
        if rows and rows[-1]['lap'] >= row['lap']:
            return
        rows.append(row)
        recent = list(rows)[-3:]
        repeated = (len(recent)==3 and recent[0]['lap']==row['lap']-2
                    and all(r['tc']==row['tc'] and r['gear']==row['gear']
                            and abs(r['temp']-row['temp'])<=2 for r in recent))
        symptom = None
        if repeated and all(r['lift_pct'] >= 25 for r in recent):
            symptom = LIFT
        elif repeated and all(r['correction'] for r in recent):
            symptom = CORRECTION
        pair = _comparison(list(rows))
        loss = _loss(list(rows))
        name = site[3] or '방금 코너'
        text = (f"{row['lap']}랩 {name} 정점부터 출구까지 {row['elapsed_s']:.2f}초, "
                f"{row['entry_kph']:.1f} → {row['exit_kph']:.1f}km/h. "
                f"가속 페달 최대 감소 폭 {row['lift_pct']:.0f}%p.")
        answer = f"{name} 탈출 속도는 시속 {row['exit_kph']:.0f}킬로미터입니다."
        if pair:
            low, high = pair['levels']
            text += (f" TC {low} 대비 {high}의 세 쌍 중앙값 차이는 "
                     f"{pair['time_delta_s']:+.2f}초, {pair['speed_delta_kph']:+.1f}km/h입니다.")
            best = pair['faster']
            answer = (f"{name}에서 비교한 세 쌍 모두 티씨 {best}일 때 더 빠르고 탈출 속도가 높았습니다."
                      if best else f"{name}에서 두 티씨 설정의 일관된 이득을 확인하지 못했습니다.")
            text += ' ' + answer + ' 주행선과 타이어 상태의 영향은 분리하지 못했습니다.'
        elif loss:
            answer = f'{name}에서 두 랩 연속 탈출 시간이 늘고 속도가 낮아졌습니다. 연습에서 티씨만 바꿔 비교해 보세요.'
            text += ' ' + answer
        elif symptom:
            observed = ('세 랩 연속 가속 페달을 다시 줄였습니다.' if symptom == LIFT
                        else '세 랩 연속 가속 중 반대 조향 신호가 관측됐습니다.')
            text += ' ' + observed
            answer = f'{name}. {observed}'
        if row['measured_pct'] is None and row['proxy_pct'] is not None:
            text += f" 저단 회전수로 추정한 앞뒤 바퀴 속도 차이는 차속의 {row['proxy_pct']:.1f}%입니다. TC 개입률은 알 수 없습니다."
        self.serial += 1
        self.sent = False
        self.result = dict(site=site, row=row, at=at, until=now+30, text=text, answer=answer,
                           symptom=symptom, comparison=pair, repeated_loss=loss)

    def view(self, s, meta, now):
        if not self._current(s,meta,now):
            return None
        r = self.result
        return dict(text=r['text'],answer_text=r['answer'],metrics=dict(r['row']),
                    comparison=deepcopy(r['comparison']),repeated_loss=r['repeated_loss'])

    def _current(self, s, meta, now):
        r = self.result
        return bool(s and r and self.previous and now < r['until'] and
                    meta.get('session_type') == self.scope[4] and meta.get('car_rule_set') == self.scope[5]
                    and meta.get('track_length_m') == self.scope[6] and s.get('session_num') == self.scope[3]
                    and s.get('input_fresh') is True and not any(s.get(k) for k in
                        ('input_stale','input_after_gap','input_held','input_retransmitted','input_rewound'))
                    and s.get('on_pit_road') is False and s.get('is_replay') is False
                    and s.get('track_surface') == 3 and s.get('car_left_right') == 1
                    and s.get('session_state') == 4 and finite(s.get('session_flags')) is not None
                    and not int(s['session_flags']) & 0xC119 and
                    s.get('session_time') == self.previous[0]['session_time']
                    and s.get('tc_setting') == r['row']['tc'] and s.get('lap_number') == r['row']['lap']
                    and session_allowed(meta,True) and rule_available(meta,'tc')
                    and tc_conditions(s,meta) and s.get('tire_compound') == 0
                    and s.get('setup_fixed') is False and CornerControls._mechanical(s) == self.scope[-1]
                    and s.get('abs_setting') == self.scope[-3] and s.get('brake_bias') == self.scope[-2]
                    and s.get('incidents') == self.scope[-4] and s.get('on_track') is True
                    and not impaired(s))

    def valid(self, token, s, radio, now, text):
        return (token == self.serial and self._current(s,radio.metadata,now)
                and self.result['repeated_loss'] and self.result['symptom'] is not None
                and radio.allows(KEY) and self.quiet is not None and s['session_time']-self.quiet >= 1
                and (finite(s.get('workload_in_s')) or 0) >= call_seconds(text)+3.5
                and radio.control_window(s,text,now))

    def speak(self, s, radio, now, ready):
        r = self.result
        if self.sent or not r or not r['repeated_loss'] or not r['symptom'] or not r['site'][3]:
            return
        parts = [r['site'][3]+'.',r['symptom']]
        text = ' '.join(parts)
        if (not self.valid(self.serial,s,radio,now,text)
                or any(e['group']=='control_advice' and radio.valid(e,now) for e in radio.pending)
                or not all(ready(p) for p in parts)):
            return
        measure_audio = getattr(radio, 'brief_audio_timing', None)
        if not measure_audio or not exit_audio_fits(measure_audio('coach', parts)):
            return
        event = radio.emit(KEY,now,text,role='coach',group='control_advice',ttl=3,cooldown=60,
                           speech_text=text,speech_parts=parts,prepared_only=True,
                           condition=('tc_exit',self.serial))
        if event:
            self.sent = True
            radio.control_trials.mark('tc',event['id'],'queued_exit')
