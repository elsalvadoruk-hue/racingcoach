"""Workspace adapter for automatic, condition-matched personal bests (iRacing and LMU)."""
from pathlib import Path
import functools
import logging
import math

from personal_reference import PersonalReferenceIndex, compatibility, identity, INDEX_VERSION, default_sample_basis
from analysis_support import canonical_source
from analysis_lap_identity import lap_key
from reference_conditions import telemetry_reference_conditions, normalized_game
from analysis_support import OBSERVATION_CONTRACT_VERSION

logger = logging.getLogger(__name__)


def _metadata_match(left, right, car=True):
    """Older file-list cache rows omit IDs; compare their exact paths/names."""
    def token(value):
        return ' '.join(str(value or '').casefold().split())
    for prefix in ('car', 'track') if car else ('track',):
        a, b = left.get(prefix + '_platform_id'), right.get(prefix + '_platform_id')
        if a and b:
            if str(a) != str(b):
                return False
            continue
        a = token(left.get(prefix + '_path') or left.get(prefix + '_name'))
        b = token(right.get(prefix + '_path') or right.get(prefix + '_name'))
        if not a or a != b:
            return False
        if prefix == 'track' and token(left.get('track_config')) != token(right.get('track_config')):
            return False
    return True


def _game(telemetry):
    game = normalized_game(telemetry.metadata or {})
    if game is not None:
        return game.upper()
    if not (telemetry.metadata or {}).get('game') and Path(telemetry.path).suffix.casefold() == '.ibt':
        return 'IRACING'
    raise ValueError('기록의 게임 출처를 확인할 수 없습니다.')


# Raise when what is stored per lap changes, so older index rows are read again.


def _conditions(telemetry, lap):
    measured = telemetry_reference_conditions(telemetry, lap)
    if _game(telemetry) == 'LMU':
        conditions = telemetry.metadata.get('lmu_lap_conditions', {})
        exact = conditions.get(lap_key(lap))
        if exact is not None:
            measured.update(exact)
        elif sum(other.lap_number == lap.lap_number for other in telemetry.laps) == 1:
            measured.update(conditions.get(lap.lap_number, {}))
    return measured


def _compatibility(game, current, reference, same_file):
    if game == 'LMU':
        from lmu_personal_reference import reference_compatibility
        return reference_compatibility(current, reference)
    return compatibility(current, reference, same_file)


def _imported(services, game, path):
    """A downloaded recording may be someone else's lap: say so, with the name it carries."""
    if game != 'LMU':
        return {}
    from lmu_imports import import_dir
    if path.resolve().parent != import_dir().resolve():
        return {'imported': False}
    return {'imported': True, 'driver_name': _driver_name(path)}


@functools.lru_cache(maxsize=64)
def _recorded_driver(path, size, mtime_ns):
    import duckdb
    with duckdb.connect(path, read_only=True) as db:
        row = db.execute("SELECT value FROM metadata WHERE key = 'DriverName'").fetchone()
    return str(row[0]).strip() or None if row and row[0] else None


def _driver_name(path):
    # One metadata row, not a parse of the whole recording.
    try:
        stat = path.stat()
        return _recorded_driver(str(path.resolve()), stat.st_size, stat.st_mtime_ns)
    except Exception:  # duckdb raises its own error types for unreadable files
        return None


def _recordings(services, telemetry):
    """Every recording that may be resolved by name, listed once."""
    if _game(telemetry) == 'LMU':
        import lmu_recordings
        listed = lmu_recordings.recordings()
    else:
        listed = services.list_ibt_files(None)
    known = {}
    for path in listed:
        known.setdefault(Path(path).name, Path(path))
    return known


def index_telemetry(telemetry, index=None):
    index = index or PersonalReferenceIndex()
    game = _game(telemetry)
    version = INDEX_VERSION[game]
    if game == 'LMU' and telemetry.metadata.get('observation_contract_version') != OBSERVATION_CONTRACT_VERSION:
        # A retained pre-repair parse cannot acquire current eligibility by reindexing.
        version = 'legacy-lmu-parser-unverified'

    def eligible(lap):
        if not (lap.valid and lap.complete):
            return False
        if game != 'LMU':
            return True
        return any(row.get('lap_number') == lap.lap_number
                   and row.get('sample_range') == [lap.start_idx,lap.end_idx]
                   and row.get('clean_claim_supported') is True and row.get('status') == 'VALID'
                   for row in telemetry.metadata.get('lmu_lap_support', []))

    rows=[]
    clock=getattr(telemetry,'channels',{}).get('SessionTime')
    for lap in telemetry.laps:
        start,end=getattr(lap,'start_idx',None),getattr(lap,'end_idx',None)
        if type(start) is not int or type(end) is not int or not 0<=start<=end:
            raise ValueError('기록에서 확인한 실제 랩 표본 구간이 필요합니다.')
        first,last=None,None
        if clock is not None and end<len(clock):
            first,last=float(clock[start]),float(clock[end])
            if not (math.isfinite(first) and math.isfinite(last) and 0<=first<last):
                first,last=None,None
        rows.append({'lap':lap.lap_number,'lap_time_s':lap.lap_time_s,'sample_range':[start,end],
            'source_start_s':first,'source_end_s':last,'eligible':eligible(lap),'conditions':_conditions(telemetry,lap)})
    if game == 'LMU' and any(lap.valid and lap.complete and not eligible(lap) for lap in telemetry.laps):
        version = 'legacy-lmu-support-unverified'
    index.index_recording(game,telemetry.path,identity(telemetry.metadata),rows,
        expected_signature=telemetry.signature,version=version,sample_basis=default_sample_basis(game))


def select_personal_reference(services, telemetry, target_lap=None, target_sample_range=None):
    index = PersonalReferenceIndex()
    index_telemetry(telemetry, index)
    key = identity(telemetry.metadata)
    analyzer = services.get_telemetry_analyzer()(telemetry)
    target, _, _ = analyzer._select_laps(target_lap, None, target_sample_range=target_sample_range)
    if target is None:
        return {'status': 'UNAVAILABLE', 'reason': 'NO_TARGET_LAP'}
    current = _conditions(telemetry, target)
    # Existing compact analysis records seed older files; current discovery adds
    # recordings that predate automatic persistence. Only configured roots may
    # resolve a candidate, even when its original absolute path remains on disk.
    game = _game(telemetry)
    known = _recordings(services, telemetry)  # one folder scan, not one per candidate

    def resolve(name):
        return known.get(Path(name).name)
    paths = {str(path): path for path in known.values()}
    paths.update({str(path): path for path in index.previous_analysis_paths()})
    indexed = index.current_recordings(game, known.values(), INDEX_VERSION[game], sample_basis=default_sample_basis(game))
    for path in paths.values():
        try:
            resolved = resolve(path.name)
            if resolved is None or Path(resolved).resolve() != Path(path).resolve() or canonical_source(path) in indexed:
                continue
            # The quick header read is IBT-only; LMU recordings use the cached full parse.
            metadata = (services.telemetry_file_visibility if game == 'LMU' else services.quick_file_visibility)(path)
            # An LMU entry name differs between liveries; the loaded model key decides below.
            if not _metadata_match(metadata, telemetry.metadata, car=game != 'LMU'):
                continue
            other = services.get_repository().load(path)
            if identity(other.metadata) == key:
                index_telemetry(other, index)
                indexed.add(canonical_source(path))
        except (OSError, ValueError, KeyError):
            continue
    for candidate in index.candidates(game, key, sample_basis=default_sample_basis(game)):
        resolved = resolve(candidate['filename'])
        if resolved is None or Path(resolved).resolve() != Path(candidate['path']).resolve():
            continue
        if canonical_source(candidate['path']) not in indexed:
            # An older parser's eligible row cannot survive a failed re-read
            # under the current native-clock validation contract.
            continue
        match = _compatibility(game, current, candidate['conditions'], Path(candidate['path']).resolve() == telemetry.path.resolve())
        if match['compatible']:
            return {'status': 'READY', 'filename': candidate['filename'], 'lap': candidate['lap'],
                    'sample_range': candidate['sample_range'], 'index_version': candidate['index_version'],
                    'support_status': candidate['support_status'],
                    'sample_basis': candidate['sample_basis'], 'range_end': candidate['range_end'],
                    'source_start_s': candidate['source_start_s'], 'source_end_s': candidate['source_end_s'],
                    'eligibility_authority': candidate['eligibility_authority'],
                    'lap_time_s': candidate['lap_time_s'], 'conditions': match, 'selection': 'FASTEST_COMPATIBLE_PERSONAL_LAP',
                    'same_lap': canonical_source(candidate['path']) == canonical_source(telemetry.path)
                                and (candidate['lap'], *candidate['sample_range']) == lap_key(target),
                    **_imported(services, game, Path(candidate['path']))}
    return {'status': 'UNAVAILABLE', 'reason': 'NO_COMPATIBLE_PERSONAL_LAP'}


def validate_personal_reference(telemetry, target, reference_telemetry, reference):
    if _game(telemetry) != _game(reference_telemetry):
        raise ValueError('내 기준 랩은 같은 게임이어야 합니다.')
    if identity(telemetry.metadata) != identity(reference_telemetry.metadata):
        raise ValueError('내 기준 랩은 같은 차량·트랙·레이아웃이어야 합니다.')
    if reference is None or not reference.valid or not reference.complete:
        raise ValueError('유효하게 완주한 내 기준 랩을 선택하세요.')
    match = _compatibility(_game(telemetry), _conditions(telemetry, target),
                          _conditions(reference_telemetry, reference),
                          telemetry.path.resolve() == reference_telemetry.path.resolve())
    if not match['compatible']:
        raise ValueError('내 기준 랩의 주행 조건이 다르거나 확인되지 않았습니다. ' + ', '.join(match['reasons']))
    return match
