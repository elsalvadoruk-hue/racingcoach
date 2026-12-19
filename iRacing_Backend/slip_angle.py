"""Pure slip measurements in forward/left/left-yaw coordinates (SI input).

These are kinematic observations, never a tyre-force or spare-grip model.
Arrays retain invalid samples so disconnected observations cannot be joined.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import numpy as np

VERSION = 'slip_kinematic_v1'
MIN_VX_MPS = 15.0


def number(value):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.number)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except (OverflowError, ValueError, TypeError):
        return None


def vector(values):
    """Reject scalar, boolean and text channels instead of silently coercing them."""
    if isinstance(values, (list, tuple)) and any(isinstance(value, (bool, np.bool_)) for value in values):
        raise ValueError('boolean is not a measurement')
    array = np.asarray(values)
    if array.ndim != 1 or array.dtype.kind not in 'fiu':
        raise ValueError('expected a one-dimensional numeric channel')
    return array.astype(float, copy=False)


def aligned(*channels):
    arrays = tuple(vector(channel) for channel in channels)
    if len({len(array) for array in arrays}) != 1:
        raise ValueError('channel lengths differ')
    return arrays


def body_angles(vx, vy, yaw, rear_offset_m=None):
    vx, vy, yaw = aligned(vx, vy, yaw)
    valid = np.isfinite(vx) & np.isfinite(vy) & (vx >= MIN_VX_MPS)
    beta = np.full(len(vx), np.nan)
    beta[valid] = np.degrees(np.arctan2(vy[valid], vx[valid]))
    rear = np.full(len(vx), np.nan)
    offset = number(rear_offset_m)
    if offset is not None and 0 < offset < 10:
        mask = valid & np.isfinite(yaw)
        rear[mask] = -np.degrees(np.arctan2(vy[mask] - offset*yaw[mask], vx[mask]))
    return beta, rear


def rear_offset_sensitivity(vx, vy, yaw, rear_offset_m):
    """Absolute derivative deg/m; not a total/statistical error bound."""
    vx, vy, yaw = aligned(vx, vy, yaw)
    result = np.full(len(vx), np.nan)
    b = number(rear_offset_m)
    if b is None or not 0 < b < 10:
        return result
    mask = np.isfinite(vx) & np.isfinite(vy) & np.isfinite(yaw) & (vx >= MIN_VX_MPS)
    result[mask] = np.degrees(np.abs((yaw[mask]/vx[mask])/(1+((vy[mask]-b*yaw[mask])/vx[mask])**2)))
    return result


def wheel_pair_angle(left_forward, left_lateral, right_forward, right_lateral,
                     *, coordinates_verified=False, left_valid=None, right_valid=None):
    lf, ll, rf, rl = aligned(left_forward, left_lateral, right_forward, right_lateral)
    result = np.full(len(lf), np.nan)
    if coordinates_verified is not True:
        return result
    mask = np.isfinite(lf) & np.isfinite(ll) & np.isfinite(rf) & np.isfinite(rl)
    mask &= (lf >= MIN_VX_MPS) & (rf >= MIN_VX_MPS)
    for valid in (left_valid, right_valid):
        if valid is None or np.asarray(valid).shape != lf.shape:
            return result
        mask &= np.asarray(valid) == True
    result[mask] = -.5*np.degrees(np.arctan2(ll[mask], lf[mask]) + np.arctan2(rl[mask], rf[mask]))
    return result


def gap_limit(nominal_hz):
    hz = number(nominal_hz)
    if hz is None or hz < 10 or hz > 1000:
        raise ValueError('unsupported native sample rate')
    return min(.1, 1.5/hz)


def continuous_runs(time, values, *, max_gap, segments=None):
    time, values = aligned(time, values)
    segments = np.zeros(len(time), dtype=int) if segments is None else np.asarray(segments)
    if segments.ndim != 1 or len(segments) != len(time):
        raise ValueError('segment length differs')
    start = None
    for i in range(len(time)):
        valid = np.isfinite(time[i]) and np.isfinite(values[i])
        connects = (start is not None and valid and 0 < time[i]-time[i-1] <= max_gap + 1e-9
                    and segments[i] == segments[i-1])
        if start is not None and not connects:
            yield start, i
            start = None
        if valid and start is None:
            start = i
    if start is not None:
        yield start, len(time)


def stable_direction(time, yaw, *, nominal_hz, threshold=.05, duration_s=.2):
    time, yaw = aligned(time, yaw)
    directions = np.zeros(len(time), dtype=int)
    signs = np.where(np.isfinite(yaw) & (np.abs(yaw) >= threshold), np.sign(yaw), 0)
    for start, end in continuous_runs(time, yaw, max_gap=gap_limit(nominal_hz), segments=signs):
        if not signs[start]:
            continue
        # Causal: no direction is assigned to the confirmation interval itself.
        confirmed = time[start:end] - time[start] >= duration_s - 1e-9
        directions[start:end][confirmed] = int(signs[start])
    return directions


@dataclass(frozen=True)
class SustainedPeak:
    value_deg: float
    start_s: float
    end_s: float
    minimum_at_s: float

    def as_dict(self):
        return dict(value_deg=self.value_deg, start_s=self.start_s, end_s=self.end_s,
                    minimum_at_s=self.minimum_at_s, duration_s=self.end_s-self.start_s)


def sustained_peak(time, values, *, nominal_hz, segments=None, duration_s=.3):
    """Exact max of the minimum over duration-long piecewise-linear windows.

    Window endpoints can lie between samples. Between breakpoints, only the
    two affine endpoints or a constant interior minimum can limit the value.
    Their intersection must be tested too (e.g. a triangular peak).
    """
    time, values = aligned(time, values)
    duration = number(duration_s)
    if duration is None or duration <= 0:
        raise ValueError('invalid window duration')
    best = None
    for begin, end in continuous_runs(time, values, max_gap=gap_limit(nominal_hz), segments=segments):
        ts, vs = time[begin:end], values[begin:end]
        if len(ts) < 2 or ts[-1]-ts[0] < duration - 1e-9:
            continue
        last = max(ts[0], ts[-1]-duration)
        breaks = np.unique(np.clip(np.concatenate((ts, ts-duration)), ts[0], last))
        for starts in _candidate_windows(ts, vs, breaks, duration):
            finishes = starts + duration
            first = np.interp(starts, ts, vs)
            final = np.interp(finishes, ts, vs)
            left = ts.searchsorted(starts, side='right')
            right = ts.searchsorted(finishes, side='right')
            for i, start in enumerate(starts):
                # The endpoints bound the minimum. Preserve the first sample
                # on ties and the earliest window within the original tolerance.
                value, at = first[i], start
                if best is not None and min(value, final[i]) <= best.value_deg + 1e-10:
                    continue
                lo, hi = left[i], right[i]
                if lo < hi:
                    index = lo + vs[lo:hi].argmin()
                    if vs[index] < value:
                        value, at = vs[index], ts[index]
                if final[i] < value:
                    value, at = final[i], finishes[i]
                if best is None or value > best.value_deg + 1e-10:
                    best = SustainedPeak(float(value), float(start), float(finishes[i]), float(at))
    return best


def _candidate_windows(ts, vs, breaks, duration):
    """Yield ordered starts including crossings between adjacent breakpoints."""
    batch_size = 64
    for offset in range(0, len(breaks), batch_size):
        # Include one extra point when looking for crossings at a batch edge.
        points = breaks[offset:offset+batch_size+1]
        diff = np.interp(points, ts, vs) - np.interp(points+duration, ts, vs)
        changes = np.flatnonzero(diff[:-1]*diff[1:] < 0)
        starts = points[:batch_size]
        if changes.size:
            a, b = points[changes], points[changes+1]
            da, db = diff[changes], diff[changes+1]
            crossings = a + (b-a)*da/(da-db)
            starts = np.sort(np.concatenate((starts, crossings)))
        yield starts


def project_observed(time, distance, values, grid, *, nominal_hz, segments=None, max_distance_gap=None):
    """Project in original order, without sorting away resets or bridging holes."""
    time, distance, values = aligned(time, distance, values)
    grid = vector(grid)
    result = np.full(len(grid), np.nan)
    seen = np.zeros(len(grid), dtype=bool)
    values = np.where(np.isfinite(distance), values, np.nan)
    for start, end in continuous_runs(time, values, max_gap=gap_limit(nominal_hz), segments=segments):
        delta = np.diff(distance[start:end])
        discontinuity = delta <= 0
        if max_distance_gap is not None:
            discontinuity |= delta > max_distance_gap
        cuts = np.r_[start, np.flatnonzero(discontinuity)+start+1, end]
        for lo, hi in zip(cuts[:-1], cuts[1:]):
            if hi-lo < 2:
                continue
            mask = (grid >= distance[lo]) & (grid <= distance[hi-1])
            projected = np.interp(grid[mask], distance[lo:hi], values[lo:hi])
            # Overlapping distance after rewind is ambiguous, not a second chance.
            projected[seen[mask]] = np.nan
            result[mask] = projected
            seen[mask] = True
    return result
