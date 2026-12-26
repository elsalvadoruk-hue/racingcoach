"""Bounded queries for live pressure and weather advice.

Sort only IDs using the history index. Sorting the full JSON records, then
fetching all 20,000 into Python, used tens of MiB for each background job.
Select the window *before* validating data, so bad rows cannot pull older
evidence into the calculation. Only fixed, internal field names enter SQL.
"""
from .snapshot import WHEELS


def _number(path):
    # SQLite would otherwise turn a JSON boolean into 0 or 1.
    return (f"CASE WHEN json_type(data,'$.{path}') IN ('integer','real') "
            f"THEN json_extract(data,'$.{path}') END")


def _recent(scope, fields):
    return (f"SELECT {', '.join(fields)} FROM tire_observations "
            "WHERE id IN (SELECT id FROM tire_observations "
            f"WHERE game=? AND {scope}=? ORDER BY id DESC LIMIT 20000) "
            "AND json_valid(data) ORDER BY id DESC")


PRESSURES = _recent('car', (
    field for wheel in WHEELS for field in (
        f"json_extract(data,'$.wheels.{wheel}.pressure_state')",
        _number(f'wheels.{wheel}.pressure_kpa'))))

COLD = _recent('car', (_number(f'{key}.{wheel}') for wheel in WHEELS
                       for key in ('cold_pressure_kpa', 'installed_cold_kpa')))

TEMPERATURES = _recent('track', map(_number, ('session_time_of_day_s', 'air_temp_c', 'track_temp_c')))
