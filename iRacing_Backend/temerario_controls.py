"""Measured Temerario positions; these tables alone do not authorize an action.

Evidence: logs/temerario-drive-20261213/bias.csv and the supplied TC/ABS help.
BB observations used 21.8/16.8 mm master cylinders and Medium friction pads.
Display strings, button counts and braking benefit remain unverified.
"""
import math


CAR = 'lamborghinitemerariogt3'
DRY_ABS = range(2, 8)
BB_POSITIONS = (
    58.053589, 58.285759, 58.518482, 58.751724, 58.985508, 59.219807,
    59.454655, 59.690048, 59.925972, 60.162449, 60.399460, 60.637016,
    60.875130, 61.113785, 61.352997, 61.592758, 61.833076, 62.073963,
)
PRACTICE_SESSIONS = frozenset(('practice', 'offline testing', 'testing', 'test', 'warmup'))


def tc_positions(compound):
    """Increasing intervention within the fitted tire; 1 is OFF in both cases."""
    if type(compound) not in (int, float) or not math.isfinite(compound):
        return range(0)
    return range(2, 8) if compound == 0 else range(8, 13) if compound == 1 else range(0)


def bb_neighbor(value, direction):
    """Return only a measured adjacent raw position, never an action or display target."""
    if (type(value) not in (int, float) or not math.isfinite(value)
            or type(direction) not in (int, float) or direction not in (-1, 1)):
        return None
    for index, position in enumerate(BB_POSITIONS):
        # The source table retained six decimals of the SDK float32 percentage.
        if abs(value-position) <= .000001:
            neighbor = index + int(direction)
            return BB_POSITIONS[neighbor] if 0 <= neighbor < len(BB_POSITIONS) else None
    return None


def rule_available(metadata, control):
    """Require an observed supported rule, including an explicitly empty default tag."""
    rule = metadata.get('car_rule_set')
    if metadata.get('car_rule_set_known') is not True or not isinstance(rule, str):
        return False
    rule = rule.strip().upper()
    if rule not in ('', 'NONE', 'DEFAULT', 'IMSA', 'NEC', 'DTM', 'NOTC', 'NOABS', 'NOABSTC'):
        return False
    if control == 'tc':
        return rule not in ('NOTC', 'NOABSTC')
    if control == 'abs':
        return rule not in ('NOABS', 'NOABSTC')
    return False


def session_allowed(metadata, practice=False):
    session = str(metadata.get('session_type') or '').strip().lower()
    return session in PRACTICE_SESSIONS if practice is True else session == 'race'


def tc_conditions(sample, metadata):
    """Numeric trials need matching current tire and measured surface conditions."""
    compound, wetness = sample.get('tire_compound'), sample.get('track_wetness')
    if not tc_positions(compound) or type(wetness) not in (int, float):
        return False
    return (compound == 0 and wetness == 1 or compound == 1 and wetness in (4,5,6,7)
            and 1 in (metadata.get('wet_compounds') or ()))
