"""Versioned research geometry. Unknown vehicles never receive a default."""
from __future__ import annotations

import math
import re
import yaml
from slip_angle import number

VERSION = 'research_geometry_v1'
# Supplied design values, NOT independently verified manufacturer dimensions.
WHEELBASE_M = dict(porsche992rgt3=2.507, mclaren720sgt3=2.67,
                  mercedesamgevogt3=2.63, bmwm4gt3=2.917, fordmustanggt3=2.72,
                  lamborghinievogt3=2.645, bmwm2g87=2.747)


class _UniqueLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise ValueError('duplicate YAML key')
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def front_weight_share(session_text):
    """Read named LF/RF/LR/RR CornerWeight, with units and duplicate checks."""
    if not isinstance(session_text, str) or len(session_text) > 4*1024*1024:
        return None, 'WEIGHTS_INVALID'
    try:
        root = yaml.load(session_text, Loader=_UniqueLoader)
    except (yaml.YAMLError, ValueError, TypeError, RecursionError):
        return None, 'WEIGHTS_INVALID'
    return _setup_weight_share(root.get('CarSetup', root) if isinstance(root, dict) else None)


_CORNERS = dict(LF='LF', RF='RF', LR='LR', RR='RR', LeftFront='LF', RightFront='RF',
                LeftRear='LR', RightRear='RR')


def _collect_weights(node, seen, found, corner=None, depth=0):
    if depth > 64 or len(seen) > 10000:
        raise ValueError('setup nesting exceeds supported limits')
    if isinstance(node, (dict, list)):
        if id(node) in seen:
            raise ValueError('aliased corner weights are ambiguous')
        seen.add(id(node))
    if isinstance(node, dict):
        for key, value in node.items():
            if key == 'CornerWeight' and corner:
                found.setdefault(corner, []).append(value)
            else:
                _collect_weights(value, seen, found, _CORNERS.get(key, corner), depth+1)
    elif isinstance(node, list):
        for value in node:
            _collect_weights(value, seen, found, corner, depth+1)


def _setup_weight_share(setup):
    """Apply the same corner, unit and alias checks to an already decoded setup."""
    found = {}
    try:
        _collect_weights(setup, set(), found)
    except (ValueError, RecursionError):
        return None, 'WEIGHTS_INVALID'
    weights, units = {}, set()
    for corner in ('LF', 'RF', 'LR', 'RR'):
        entries = found.get(corner, [])
        if len(entries) != 1 or not isinstance(entries[0], str):
            return None, 'WEIGHTS_INCOMPLETE'
        match = re.fullmatch(r'\s*([+]?(?:\d+(?:\.\d*)?|\.\d+))\s*(kg|N|lbs|lb)\s*', entries[0])
        if not match:
            return None, 'WEIGHTS_INVALID'
        weight = number(float(match[1]))
        if weight is None or weight <= 0:
            return None, 'WEIGHTS_INVALID'
        weights[corner] = weight
        units.add('lb' if match[2] == 'lbs' else match[2])
    total = sum(weights.values())
    if len(units) != 1 or not math.isfinite(total):
        return None, 'WEIGHTS_UNIT_MISMATCH'
    return (weights['LF']+weights['RF'])/total, None


def geometry(car_path, session_text, *, setup=None):
    wheelbase = WHEELBASE_M.get(str(car_path).strip().lower())
    if session_text is None and isinstance(setup, dict):
        share, reason = _setup_weight_share(setup)
    else:
        share, reason = front_weight_share(session_text)
    reasons = ['ORIGIN_UNVERIFIED', 'GEOMETRY_UNVERIFIED']
    if wheelbase is None:
        reasons.append('GEOMETRY_UNKNOWN')
    if reason:
        reasons.append(reason)
    return dict(version=VERSION, source='supplied_research_design', car_path=car_path,
                wheelbase_m=wheelbase, front_static_weight_share=share,
                rear_offset_m=wheelbase*share if wheelbase is not None and share is not None else None,
                quality='MODEL_ESTIMATE', coaching_eligible=False, reason_codes=reasons)
