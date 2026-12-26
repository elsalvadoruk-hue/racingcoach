"""Turn numbers for circuits whose numbers the driver has not confirmed.

The positions were measured once: a driven lap laid over the official map
(corner_names.suggest), checked to count upwards around the lap, and against
the nine layouts the driver had confirmed. Circuit Paul Ricard has no map
here: its fifteen turns follow the direction of every bend on a driven lap,
which agrees with the published Grand Prix layout. A layout is one iRacing
track id. Le Mans Ultimate drives the same circuits.

These are suggestions only. Keep the driver's confirmed numbers separate from map estimates.
"""
import re

from corner_names import between, first_number, in_order, spoken_call
from lmu_ibt import official_track_id

TURNS = {
    # Road America Full Course
    '18': '1@0.098 3@0.172 5@0.357 6@0.401 7@0.438 8@0.504 9@0.540 10@0.582 11@0.662 11a@0.718 12@0.789 '
           '13-13a@0.838 14@0.901',
    # Sebring International Raceway International
    '95': '1@0.087 2@0.137 3@0.161 4@0.174 5@0.191 6@0.245 7@0.341 8@0.375 9@0.419 10@0.477 11@0.499 12@0.532 '
           '13@0.560 14@0.632 15@0.693 16@0.748 17@0.926',
    # Canadian Tire Motorsport Park
    '144': '1@0.067 2@0.191 3@0.317 4@0.444 5@0.509 8@0.872 9@0.909 10@0.941',
    # Long Beach
    '179': '2-3@0.285 4@0.329 5@0.374 6@0.505 7@0.530 8@0.608 9@0.795 10@0.847 11@0.882',
    # Mobility Resort Motegi Full Road Course
    '195': '1-2@0.060 3@0.201 4@0.241 5@0.345 6@0.416 7@0.479 8@0.506 9@0.573 10@0.664 11@0.841 12@0.885 '
           '13-14@0.921',
    # Oran Park Raceway Grand Prix
    '202': '1@0.173 2@0.229 3@0.357 4-5@0.429 6@0.506 7@0.600 8@0.635 9@0.693 10@0.777 11@0.807 12@0.888',
    # Autódromo José Carlos Pace Grand Prix
    '212': '1@0.082 2@0.103 3@0.155 4@0.325 5@0.376 6@0.479 7@0.496 8@0.545 9@0.572 10@0.640 11@0.670 12@0.753 '
           '13@0.780 14@0.852 15@0.925',
    # Mount Panorama Circuit
    '219': '1@0.060 2@0.241 3@0.305 4@0.323 5@0.351 6@0.374 7@0.393 8@0.407 9@0.441 10@0.481 11-12@0.535 '
           '13-14@0.556 15@0.568 16@0.593 17@0.606 18@0.626 19@0.662 20@0.842 21@0.887 22@0.900 23@0.980',
    # Autodromo Nazionale Monza
    '239': '1-2@0.168 3@0.244 4-5@0.370 6@0.440 7@0.496 8@0.682 9@0.700 10@0.718 11@0.917',
    # Five Flags Speedway Oval
    '248': '1@0.123 2@0.352 3@0.656 4@0.784',
    # Autodromo Enzo e Dino Ferrari
    '266': '2-3@0.143 4@0.177 5@0.269 6@0.286 7@0.349 8@0.472 9@0.558 10@0.580 11-12@0.689 13@0.799 14@0.841 '
           '15@0.865 16@0.941',
    # Circuit des 24 Heures du Mans
    '268': '1@0.043 2@0.049 3@0.066 4@0.079 5@0.087 6-7@0.110 8@0.139 11@0.310 12@0.457 14@0.554 15@0.568 '
           '16@0.624 18@0.708 19@0.722 20@0.746 23@0.837 24@0.864 25@0.875 26@0.894 27@0.911 28@0.932 29@0.940 '
           '30-31-32@0.976 33@0.986',
    # Myrtle Beach Speedway Oval
    '286': '1@0.244 2@0.371 3@0.649 4@0.763',
    # Lanier National Speedway
    '288': '1@0.220 2@0.355 3@0.579 4@0.755',
    # Detroit Grand Prix
    '319': '1@0.048 2@0.069 3@0.273 4@0.325 5@0.381 6@0.429 7@0.633 8@0.673 9@0.707 10@0.729 11@0.756 12@0.837 '
           '13@0.872 14@0.964',
    # Wild West Motorsports Park Off Road Circuit
    '332': '1@0.157 2@0.375 3@0.513 4@0.781',
    # Silverstone Circuit Arena Grand Prix
    '341': '1@0.071 2@0.109 3@0.156 4@0.193 5@0.226 6@0.345 7@0.368 8@0.437 9@0.528 10@0.606 11@0.633 12@0.661 '
           '13@0.685 14@0.711 15@0.852 16@0.929 17@0.941 18@0.988',
    # Hockenheimring Baden-Württemberg Grand Prix
    '390': '1@0.059 2-3@0.184 4@0.212 6@0.460 7@0.565 8@0.619 9@0.636 10@0.656 11@0.752 12@0.832 13@0.861 '
           '14@0.886 15@0.911 16@0.937',
    # Knockhill Racing Circuit International
    '423': '1@0.200 2@0.246 3@0.308 4@0.367 5-6@0.429 7@0.565 8@0.692 9@0.867',
    # Watkins Glen Boot
    '434': '1@0.064 2@0.137 3@0.180 4@0.226 5@0.424 6@0.517 7@0.603 8@0.734 9@0.792 10@0.865 11@0.925',
    # Watkins Glen Classic Boot
    '435': '1@0.064 2@0.136 3@0.168 4@0.230 5@0.432 6@0.506 7@0.601 8@0.732 9@0.804 10@0.867 11@0.923',
    # Fuji Speedway No Chicane
    '445': '1-2@0.195 3@0.290 4@0.343 5@0.387 6-7@0.444 8@0.513 9@0.561 10@0.628 11@0.691 12@0.719 13@0.747 '
           '14@0.806',
    # Autódromo Internacional do Algarve Grand Prix
    '509': '1@0.145 2@0.177 3@0.215 4@0.255 5@0.372 6@0.434 7@0.473 8@0.503 9@0.589 10-11@0.650 12@0.692 '
           '13@0.745 14@0.791 15@0.890',
    # Circuit de Spa-Francorchamps Grand Prix
    '523': '1@0.055 2@0.147 3@0.163 4@0.188 5-6@0.358 7@0.377 8@0.436 9@0.469 10@0.543 11@0.586 12@0.643 '
           '13@0.669 14@0.707 15@0.737 16@0.842 17@0.887 18-19@0.973',
    # Autódromo Hermanos Rodriguez Grand Prix
    '572': '1@0.286 2@0.304 3@0.325 4-5@0.494 6@0.529 7@0.606 8-9@0.646 10@0.693 11@0.716 12@0.855 13-14@0.893 '
           '15-16@0.934 17@0.968',
    # Adelaide Street Circuit Street Circuit
    '580': '1-2@0.075 3@0.119 4@0.220 5@0.266 6@0.311 7@0.357 8@0.584 9@0.691 10@0.728 11@0.763 12@0.804 '
           '13@0.872 14@0.917',
    # WeatherTech Raceway Laguna Seca
    '586': '1@0.058 2@0.126 3@0.216 4@0.297 5@0.419 6@0.535 7@0.651 8@0.680 9@0.745 10@0.828 11@0.905',
    # Road America 2026, the same circuit under a new id
    '596': '1@0.098 3@0.172 5@0.357 6@0.401 7@0.438 8@0.504 9@0.540 10@0.582 11@0.662 11a@0.718 12@0.789 '
           '13-13a@0.838 14@0.901',
    # Circuit Paul Ricard Grand Prix
    '606': '1@0.114 2@0.132 3@0.225 4@0.239 5@0.261 6@0.279 7@0.318 8@0.509 9@0.525 10@0.684 11@0.750 12@0.830 '
           '13@0.870 14@0.918 15@0.944',
}


def _points(text):
    return [{'pct': float(pct), 'number': number} for number, pct in (item.split('@') for item in text.split())]


POINTS = {track: _points(text) for track, text in TURNS.items()}


CALLED = '번 코너'
# Layouts of LMU circuits that share the name of the main one.
OTHER_LAYOUT = re.compile(r'curva grande|classic|\bnational\b|silverstone.*international|school|outer|paddock|junior|\bclub\b|short', re.I)


def other_layout(identity):
    """The maps and the list only know the main layout of an LMU circuit."""
    return identity.get('game') == 'lmu' and bool(OTHER_LAYOUT.search(str(identity.get('track_name') or '')))


def points(identity):
    """[{pct, number}] for this layout, or []."""
    track = identity.get('track_id')
    if other_layout(identity):
        return []
    if identity.get('game') == 'lmu':
        track = official_track_id(identity.get('track_name'), identity.get('track_config') or '')
    return POINTS.get(str(track or ''), [])


def with_numbers(store, identity, definitions):
    """Return a separate copy with proposed numbers, leaving the live radio calls untouched."""
    if not definitions:
        return definitions
    where = identity.get('track_id'), identity.get('track_config')
    if store.confirmed(*where) or any(d.get('call') for d in definitions):
        # A confirmed number out of order was one digit of another number on the map ("1-1a" for 11a).
        numbers = [{'pct': d['apex_pct'], 'id': d['id'], 'number': d['call'][:-len(CALLED)]} for d in definitions
                   if str(d.get('call') or '').endswith(CALLED) and first_number(d['call'][:-len(CALLED)])]
        wrong = {p['id'] for p in numbers} - {p['id'] for p in in_order(numbers)}
        return [{**d, 'call': None} if d['id'] in wrong else d for d in definitions]
    known = [] if other_layout(identity) else store.automatic_points(*where) or points(identity)
    found = [p for p in known if not between(definitions, p['pct'])]
    names = store._names_for(definitions, {'confirmed': True, 'points': found})
    return [{**d, 'call': spoken_call(names[d['id']]['number'], None) if d['id'] in names else None} for d in definitions]
