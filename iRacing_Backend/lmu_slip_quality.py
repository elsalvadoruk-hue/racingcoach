"""Observation quality of LMU wheel fields, without physical or live approval.

The SDK declares these fields but a present zero alone cannot establish that
the game populated the channel. Keep original numbers and classify evidence.
"""
from __future__ import annotations
import math

POSITIONS = ('LF', 'RF', 'LR', 'RR')


def _finite(value):
    if type(value) not in (int, float):return False
    try:return math.isfinite(value)
    except (OverflowError, ValueError):return False


def wheel_quality(rows):
    ordered = (isinstance(rows, (list, tuple)) and len(rows) == 4 and all(
        isinstance(row, dict) and row.get('position') == pos for pos, row in zip(POSITIONS, rows)))
    rows = rows if ordered else ({},) * 4
    loads = [row.get('load_n') for row in rows]
    sliding = [row.get('sliding_patch_fraction') for row in rows]
    if not all(_finite(value) for value in loads):
        load = 'MISSING'
    elif any(value < 0 for value in loads):
        load = 'INVALID'
    elif all(value == 0 for value in loads):
        load = 'ALL_ZERO_UNCONFIRMED'
    elif any(value == 0 for value in loads):
        load = 'PARTIAL_ZERO_UNCONFIRMED'
    else:
        load = 'POSITIVE_OBSERVED'
    if not all(_finite(value) for value in sliding):
        grip = 'MISSING'
    elif any(not 0 <= value <= 1 for value in sliding):
        grip = 'INVALID'
    elif all(value == 0 for value in sliding):
        grip = 'ALL_ZERO_UNCONFIRMED'
    else:
        grip = 'NUMERIC_OBSERVED'
    return dict(load_state=load, sliding_fraction_state=grip,
                positive_load_observed=load == 'POSITIVE_OBSERVED', physics_verified=False)
