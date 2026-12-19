"""iRacing driver-control boundaries. An observed number alone does not grant permission."""
from temerario_controls import CAR, rule_available, tc_conditions, tc_positions
from math import isfinite

# Ordered by increasing intervention. Car manual references are in the pit-wall guide.
# No OFF or duplicate positions. The Porsche upper bound is a recording limit.
TC_MAPS = {
    'acuransxevo22gt3': range(2, 13), 'amvantageevogt3': range(1, 12),
    'audir8lmsevo2gt3': range(1, 12), 'bmwm4gt3': range(1, 10),
    'chevyvettez06rgt3': range(1, 12), 'ferrari296gt3': range(2, 13),
    'fordmustanggt3': range(2, 13), 'lamborghinievogt3': range(1, 11),
    'mclaren720sgt3': range(2, 13), 'mercedesamgevogt3': range(11, 0, -1),
    'porsche992rgt3': range(1, 13),
}
# For models without published tire boundaries a race trial or a comparison
# must additionally show the adjacent level on this tire. No first-use guess.
TC_WET_START = {'acuransxevo22gt3': 8, 'amvantageevogt3': 7, 'audir8lmsevo2gt3': 7,
                'chevyvettez06rgt3': 7, 'fordmustanggt3': 8, 'mclaren720sgt3': 8}
DRY_ABS = {
    'acuransxevo22gt3': range(2, 8), 'amvantageevogt3': range(1, 7),
    'audir8lmsevo2gt3': range(1, 7), 'bmwm4gt3': range(1, 7),
    'chevyvettez06rgt3': range(1, 7), 'ferrari296gt3': range(2, 8),
    'fordmustanggt3': range(2, 8), 'lamborghinievogt3': range(1, 7),
    'mclaren720sgt3': range(2, 8), 'mercedesamgevogt3': range(7, 12),
    'porsche992rgt3': range(1, 7), CAR: range(2, 8),
}
BIAS_STEP = {'bmwm4gt3': 25, 'mclaren720sgt3': 20}  # hundredths of one percentage point


def bias_ticks(car, value):
    if (car not in BIAS_STEP or type(value) not in (int, float) or not isfinite(value)
            or not 39.9999 <= value <= 65.0001):
        return None
    ticks = round(value * 100)
    if abs(value * 100 - ticks) < .01 and ticks % BIAS_STEP[car] == 0:
        return ticks


def trial_target(car, meta, sample, action):
    """Return an adjacent first trial in a confirmed range, never a general optimum."""
    if action in ('tc','abs'):
        current = sample.get(action+'_setting')
        available = positions(car, meta, sample, action)
        if type(current) in (int,float) and current in available and current+available.step in available:
            return int(current)+available.step
    if (action in ('forward', 'rearward') and authorized(meta, sample, 'brake_bias')
            and sample.get('tire_compound') == 0 and sample.get('track_wetness') == 1):
        ticks = bias_ticks(car, sample.get('brake_bias'))
        # Conservative contiguous dry positions backed by recordings. A
        # catalogue range is not a measured car limit or a linear BB scale.
        verified = {'bmwm4gt3':range(5000,5151,25), 'mclaren720sgt3':range(5240,5441,20)}.get(car, ())
        if ticks in verified:
            target = ticks + BIAS_STEP[car] * (1 if action == 'forward' else -1)
            if target in verified:
                return target/100


def authorized(meta, s, control):
    if s.get('setup_fixed') is not False:
        return False
    if control == 'brake_bias':
        # NOABS/NOTC/NOABSTC affect electronic aids only.
        return rule_available(meta, 'tc') or rule_available(meta, 'abs') or (
            meta.get('car_rule_set_known') is True and isinstance(meta.get('car_rule_set'), str)
            and meta['car_rule_set'].strip().upper() == 'NOABSTC')
    return rule_available(meta, control)


def positions(car, meta, s, control, *, previously_used=False):
    """Verified map family from weakest to strongest for current surface and tire."""
    if car not in DRY_ABS or control not in ('tc', 'abs') or not authorized(meta, s, control):
        return range(0)
    if not tc_conditions(s, meta):
        return range(0)
    tire = s['tire_compound']
    if tire == 0 and 0 in (meta.get('wet_compounds') or ()):
        return range(0)
    if control == 'tc':
        if car == CAR:
            return tc_positions(tire)
        if car in TC_WET_START:
            split = TC_WET_START[car]
            levels = TC_MAPS[car]
            return range(split, levels.stop) if tire == 1 else range(levels.start, split)
        return TC_MAPS[car] if previously_used else range(0)
    # Mercedes ABS documentation describes conflicting directions. Keep the
    # dry-on-wet reminder but don't infer a direction from the number.
    if car == 'mercedesamgevogt3':
        return range(0)
    dry = DRY_ABS[car]
    return range(dry.stop, dry.stop + 5) if tire == 1 else dry


def adjacent(car, meta, sample, control, target, *, previously_used=False):
    """An adjacent move in one known family, including decreasing-number TC."""
    if control == 'brake_bias':
        if not authorized(meta, sample, control) or car not in BIAS_STEP:
            return False
        # A supported step size does not establish the range of an untried value.
        if not previously_used:
            return False
        current = bias_ticks(car, sample.get('brake_bias'))
        other = bias_ticks(car, target)
        return current is not None and other is not None and abs(current-other) == BIAS_STEP[car]
    levels = positions(car, meta, sample, control, previously_used=previously_used)
    current = sample.get(control + '_setting')
    return (type(current) in (int, float) and type(target) in (int, float)
            and current in levels and target in levels and abs(current-target) == 1)
