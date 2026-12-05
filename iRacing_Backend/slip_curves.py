"""Position-wise native curves from the already selected prior fast passes."""
from __future__ import annotations
import numpy as np
from slip_angle import continuous_runs, gap_limit, number, project_observed
from slip_history import digest

VERSION = 'slip_native_curve_band_v1'
MAX_POINTS = 128


def _identity(trace):
    p = trace.provenance
    shape = p.get('geometry') or {}
    return (p.get('source'), p.get('version'), p.get('coordinate_version'),
            p.get('methods', {}).get('rear_slip_deg'), shape.get('version'),
            shape.get('car_path'), shape.get('rear_offset_m'))


def _project(trace, grid, max_distance_gap):
    values = project_observed(trace.time_s, trace.distance_pct, trace.relative_deg, grid,
        nominal_hz=trace.nominal_hz, segments=trace.direction, max_distance_gap=max_distance_gap)
    labels = np.zeros(len(grid), dtype=int)
    serial = 0
    native = np.where(np.isfinite(trace.distance_pct), trace.relative_deg, np.nan)
    for start, end in continuous_runs(trace.time_s, native, max_gap=gap_limit(trace.nominal_hz), segments=trace.direction):
        delta = np.diff(trace.distance_pct[start:end])
        cuts = np.r_[start, start+1+np.flatnonzero((delta <= 0) | (delta > max_distance_gap)), end]
        for a, b in zip(cuts[:-1], cuts[1:]):
            if b-a < 2:continue
            serial += 1
            mask = (grid >= trace.distance_pct[a]) & (grid <= trace.distance_pct[b-1])
            labels[mask] = np.where(labels[mask] == 0, serial, -1)
    connected = np.r_[False, (labels[1:] > 0) & (labels[1:] == labels[:-1])]
    connected &= np.isfinite(values)
    connected[1:] &= np.isfinite(values[:-1])
    return values, connected


def curve_band(target, supports, *, start_pct, end_pct, track_length_m):
    """Supports are (physical pass ID, native trace); never LIVE summary rows.

    Only prior IDs selected by personal_band may be supplied by the caller.
    Each position and connecting interval needs three distinct native passes.
    """
    unavailable = dict(version=VERSION, status='unavailable', points=[],
                       reason_codes=['CURVE_REFERENCE_UNAVAILABLE'], coaching_eligible=False)
    start, end, length = map(number, (start_pct, end_pct, track_length_m))
    if (target is None or start is None or end is None or length is None
            or not 0 <= start < end <= 1 or length <= 0 or not 3 <= len(supports) <= 30):
        return unavailable
    key = _identity(target)
    if key[0] != 'IRACING_IBT' or key[3] != 'body_rear_v1' or number(key[-1]) is None:
        return unavailable
    ids = [identifier for identifier, _ in supports]
    if any(not isinstance(identifier, str) or not identifier for identifier in ids) or len(set(ids)) != len(ids):
        return unavailable
    if any(trace is None or _identity(trace) != key for _, trace in supports):
        return unavailable
    grid = np.linspace(start, end, MAX_POINTS)
    own, own_connected = _project(target, grid, 25./length)
    projected = [_project(trace, grid, 25./length) for _, trace in supports]
    values = np.asarray([v for v, _ in projected])
    edges = np.asarray([v for _, v in projected])
    points = []
    for i, pct in enumerate(grid):
        observed = values[:, i][np.isfinite(values[:, i])]
        low, high = np.percentile(observed, [25, 75]).tolist() if len(observed) >= 3 else (None, None)
        points.append(dict(pct=float(pct), low_deg=low, high_deg=high, sample_count=int(len(observed)),
            connected=bool(i > 0 and len(observed) >= 3 and np.count_nonzero(edges[:, i]) >= 3),
            target_deg=number(own[i]), target_connected=bool(own_connected[i])))
    ready = any(point['low_deg'] is not None for point in points)
    return dict(version=VERSION, status='observational' if ready else 'unavailable',
        source='IRACING_IBT', method='body_rear_v1', sign='corner_outward_positive',
        model_id=digest([VERSION, key, ids, points]), support_count=len(ids),
        points=points, reason_codes=[] if ready else ['CURVE_REFERENCE_UNAVAILABLE'], coaching_eligible=False)
