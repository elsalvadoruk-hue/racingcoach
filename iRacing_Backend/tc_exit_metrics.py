"""Pure, bounded metrics for an already clipped apex-to-exit iRacing pass.

The caller owns vehicle/version calibration, session and pass eligibility.
RPM estimates are diagnostics, never TC activation or a replacement for wheels.
Windows use time-weighted linear interpolation; no samples are extrapolated.
"""
from math import isfinite


MAX_POINTS = 4096
WINDOW_S = .30
MAX_GAP_S = .12
MAX_NEUTRAL_S = .12
PEDAL_EPSILON = 2 ** -23
CALIBRATION = {1: 254.32529, 2: 194.50021}
_EPS = 1e-9
_CORE = ('session_time', 'speed_mps', 'gear', 'steering_rad', 'yaw_rate', 'distance_pct')


def _number(value):
    if type(value) not in (int, float):
        return None
    try:
        value = float(value)
    except (OverflowError, ValueError):
        return None
    return value if isfinite(value) else None


def _pedal(value):
    value = _number(value)
    if value is None or not -PEDAL_EPSILON <= value <= 1 + PEDAL_EPSILON:
        return None
    return min(1., max(0., value))


def _prepare(points):
    if not isinstance(points, (list, tuple)) or not 2 <= len(points) <= MAX_POINTS:
        return None
    result = []
    neutral_since = None
    for point in points:
        if not isinstance(point, dict):
            return None
        row = {key: _number(point.get(key)) for key in _CORE}
        for key in ('throttle_raw', 'throttle', 'brake'):
            row[key] = _pedal(point.get(key))
        if any(value is None for value in row.values()):
            return None
        if (row['session_time'] < 0 or not 0 <= row['speed_mps'] <= 150
                or not 0 <= row['gear'] <= 8 or not row['gear'].is_integer()
                or not 0 <= row['distance_pct'] <= 1
                or any(not 0 <= row[key] <= 1 for key in ('throttle_raw', 'throttle', 'brake'))):
            return None
        if result:
            previous = result[-1]
            dt = row['session_time'] - previous['session_time']
            if not 0 < dt <= MAX_GAP_S + _EPS or row['distance_pct'] <= previous['distance_pct']:
                return None
            if row['gear'] == 0 and neutral_since is None:
                neutral_since = previous['session_time']
            if neutral_since is not None:
                if row['session_time'] - neutral_since > MAX_NEUTRAL_S + _EPS:
                    return None
                if row['gear'] > 0:
                    neutral_since = None
        elif row['gear'] == 0:
            return None
        row.update({key: _number(point.get(key)) for key in
                    ('rpm', 'clutch', 'vert_accel_mps2', 'LF_wheel_speed',
                     'RF_wheel_speed', 'LR_wheel_speed', 'RR_wheel_speed')})
        row['clutch'] = _pedal(point.get('clutch'))
        result.append(row)
    return result if result[-1]['gear'] > 0 else None


def _power(row):
    # Clutch=1 means engaged in this iRacing stream. Vertical acceleration is m/s².
    return (row['gear'] > 0 and row['speed_mps'] > 15
            and min(row['throttle_raw'], row['throttle']) >= .65
            and row['brake'] < .02 and row['clutch'] is not None
            and .99 < row['clutch'] <= 1 and row['vert_accel_mps2'] is not None
            and abs(row['vert_accel_mps2']) < 20)


def _sources(rows):
    proxy, measured = [], []
    since = rows[0]['session_time']
    for i, row in enumerate(rows):
        previous = rows[i-1] if i else row
        if row['gear'] != previous['gear']:
            since = row['session_time']
        # A sharp pedal release cannot be evidence of power-on wheelspin.
        release = any(previous[key] - row[key] >= .03 - _EPS
                      for key in ('throttle_raw', 'throttle'))
        eligible = (_power(row) and not release
                    and row['session_time'] - since > WINDOW_S + _EPS)
        estimate = direct = None
        if eligible:
            rpm, k = row['rpm'], CALIBRATION.get(row['gear'])
            if k is not None and rpm is not None and 0 < rpm <= 30000:
                estimate = 100 * (rpm / row['speed_mps'] / k - 1)
            wheels = [row[key + '_wheel_speed'] for key in ('LF', 'RF', 'LR', 'RR')]
            if all(value is not None for value in wheels):
                lf, rf, lr, rr = wheels
                speed = row['speed_mps']
                if (min(wheels) >= .55 * speed and max(wheels) <= 1.6 * speed
                        and abs((lf + rf) / (2 * speed) - 1) < .035):
                    direct = 100 * ((lr + rr) / 2 - (lf + rf) / 2) / speed
        proxy.append(estimate)
        measured.append(direct)
    return proxy, measured


def _means(rows, values):
    """O(n) sliding trapezoidal means, with independent source continuity."""
    means = [None] * len(rows)
    area = [0.] * len(rows)
    start = left = 0
    for i, value in enumerate(values):
        if value is None:
            start = left = i + 1
            continue
        if i == start:
            continue
        t = rows[i]['session_time']
        dt = t - rows[i-1]['session_time']
        area[i] = area[i-1] + dt * (values[i-1] + value) / 2
        boundary = t - WINDOW_S
        if boundary < rows[start]['session_time'] - _EPS:
            continue
        boundary = max(boundary, rows[start]['session_time'])
        while left + 1 < i and rows[left+1]['session_time'] <= boundary:
            left += 1
        delta = boundary - rows[left]['session_time']
        span = rows[left+1]['session_time'] - rows[left]['session_time']
        at_boundary = values[left] + (values[left+1] - values[left]) * delta / span
        partial = delta * (values[left] + at_boundary) / 2
        means[i] = (area[i] - area[left] - partial) / WINDOW_S
    return means


def _windows(rows):
    proxy, measured = (_means(rows, source) for source in _sources(rows))
    return [dict(start_s=row['session_time'] - WINDOW_S, end_s=row['session_time'],
                 proxy_pct=proxy[i], measured_pct=measured[i])
            for i, row in enumerate(rows) if proxy[i] is not None or measured[i] is not None]


def windows(points):
    """Return eligible 0.30s windows ending at sample times, independently by source.

    The first observed gear must remain stable for strictly more than 0.30s
    before a window can start. Missing/invalid RPM or wheel values break only
    their own source. Clutch/vertical evidence is mandatory for both sources.
    A >=3 percentage point one-step release or |vertical acceleration| >=20
    rejects that sample, so no window spans it. These conservative guards are
    eligibility heuristics, not calibrated classifiers of TC or curb contact.
    Invalid core data, nonforward distance/time, gaps >0.12s or >4096 points
    reject the whole pass rather than joining across an unknown interval.
    Interior neutral transitions may span at most 0.12s between positive gears;
    they break both sources and restart gear stability on re-engagement.
    Pedals accept/clamp one float32 full-scale epsilon (2**-23) at 0 and 1.
    """
    rows = _prepare(points)
    return _windows(rows) if rows is not None else []


def measure(points):
    """Return pass facts and independent maximum window means, or None.

    Endpoint speeds/times are the caller's exact clipped/interpolated bounds.
    Lift is the largest peak-to-later-raw-pedal drop after >=65% power onset.
    Correction requires >=0.20s of opposite steering/yaw signs under power,
    with |steering| >=0.08rad and |yaw| >=0.15rad/s (iRacing sign convention).
    Missing core channels reject the pass; unavailable source metrics are None.
    Signed estimates are retained, not clamped to imply observed wheelspin.
    """
    rows = _prepare(points)
    if rows is None:
        return None
    peak = None
    lift = counter_s = 0.
    correction = was_counter = False
    for i, row in enumerate(rows):
        raw = row['throttle_raw']
        if (peak is None and row['gear'] > 0 and min(raw, row['throttle']) >= .65
                and row['brake'] < .02):
            peak = raw
        if peak is not None:
            peak = max(peak, raw)
            lift = max(lift, 100 * (peak - raw))
        counter = (_power(row) and abs(row['steering_rad']) >= .08
                   and abs(row['yaw_rate']) >= .15 and row['steering_rad'] * row['yaw_rate'] < 0)
        if counter and was_counter:
            counter_s += row['session_time'] - rows[i-1]['session_time']
        else:
            counter_s = 0.
        correction |= counter_s >= .20 - _EPS
        was_counter = counter
    observed = _windows(rows)
    return dict(entry_kph=rows[0]['speed_mps'] * 3.6,
                exit_kph=rows[-1]['speed_mps'] * 3.6,
                elapsed_s=rows[-1]['session_time'] - rows[0]['session_time'],
                gear=int(rows[0]['gear']), lift_pct=lift, correction=bool(correction),
                proxy_pct=max((row['proxy_pct'] for row in observed
                               if row['proxy_pct'] is not None), default=None),
                measured_pct=max((row['measured_pct'] for row in observed
                                  if row['measured_pct'] is not None), default=None))
