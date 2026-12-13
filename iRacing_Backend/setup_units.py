"""Explicit physical setup dimensions shared by extraction and causal evidence."""
import math
import re

VERSION = 'declared-setup-units-v1'
SCHEMA = {
    'front_ride_height': 'mm', 'rear_ride_height': 'mm',
    'front_ride_height_mm': 'mm', 'rear_ride_height_mm': 'mm',
    'front_rh_at_speed_mm': 'mm', 'rear_rh_at_speed_mm': 'mm',
    'front_toe_mm': 'mm', 'rear_toe_mm': 'mm',
    'starting_pressure_kpa': 'kPa', 'front_spring_n_per_mm': 'N/mm', 'rear_spring_n_per_mm': 'N/mm',
    'rear_wing_angle_deg': 'deg', 'front_camber_deg': 'deg', 'rear_camber_deg': 'deg',
    'diff_preload_nm': 'Nm', 'brake_bias_pct': '%', 'front_downforce_pct': '%',
    'front_arb_blades': 'click', 'rear_arb_blades': 'click', 'abs_setting': 'click',
    'tc_setting': 'click', 'front_high_speed_compression': 'click', 'rear_high_speed_compression': 'click',
}
CONVERSIONS = {
    'mm': {'mm': 1., 'cm': 10., 'm': 1000., 'in': 25.4, 'inch': 25.4, 'inches': 25.4, '"': 25.4},
    'kPa': {'kpa': 1., 'pa': .001, 'bar': 100., 'psi': 6.894757293},
    'N/mm': {'n/mm': 1., 'n/m': .001, 'kn/m': 1., 'lbs/in': .175126835, 'lb/in': .175126835},
    'deg': {'deg': 1., 'degree': 1., 'degrees': 1., '°': 1., 'rad': 180. / math.pi},
    'Nm': {'nm': 1., 'n-m': 1., 'n*m': 1., 'lb-ft': 1.355817948, 'lbf-ft': 1.355817948, 'ft-lb': 1.355817948},
    '%': {'%': 1., 'pct': 1., 'percent': 1.},
    'click': {'': 1., 'click': 1., 'clicks': 1., 'blade': 1., 'blades': 1.},
}


def setup_observation(setting, raw, declared_unit=None):
    unit = SCHEMA.get(setting)
    result = {'value': None, 'unit': unit, 'source_unit': declared_unit,
              'status': 'UNAVAILABLE', 'semantic_version': VERSION, 'source_stage': 'EMBEDDED_SETUP'}
    if unit is None or raw is None or isinstance(raw, bool):
        return {**result, 'reason': 'MISSING_OR_UNREGISTERED_SETTING'}
    match = re.fullmatch(r'\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*(.*?)\s*', str(raw))
    if not match:
        return {**result, 'reason': 'UNSUPPORTED_VALUE'}
    value = float(match[1])
    suffix = match[2] or declared_unit or ''
    source = re.sub(r'\s+', '', str(suffix)).casefold()
    click_annotations = {'abs_setting': '(abs)', 'tc_setting': '(tc)'}
    if unit == 'click' and source == click_annotations.get(setting):
        source = ''
    factor = CONVERSIONS[unit].get(source)
    if factor is None or not math.isfinite(value):
        return {**result, 'source_unit': suffix or None, 'reason': 'UNKNOWN_OR_INCOMPATIBLE_UNIT'}
    return {**result, 'value': value * factor, 'source_unit': suffix or 'registered_click',
            'status': 'AVAILABLE', 'reason': None}


def setup_value(setting, raw, declared_unit=None):
    return setup_observation(setting, raw, declared_unit)['value']
