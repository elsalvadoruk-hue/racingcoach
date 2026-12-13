"""Identify a recorded lap segment without changing the simulator's lap number."""

from analysis_support import canonical_source


def lap_key(lap):
    return (int(lap.lap_number),int(lap.start_idx),int(lap.end_idx))


def segment_fields(lap):
    return {'lap_number': int(lap.lap_number), 'sample_range': [int(lap.start_idx), int(lap.end_idx)]}


def source_lap_key(path, lap):
    return (canonical_source(path), *lap_key(lap))


def profile_key(item):
    span = item.get('sample_range')
    return (int(item['lap_number']), *map(int, span)) if span is not None else None


def resolve_lap(laps, number, sample_range=None):
    """Legacy numbers resolve only among eligible segments; exact selectors never fall back."""
    if number is None:
        if sample_range is not None:
            raise ValueError('랩 구간을 선택할 때 랩 번호도 지정하세요.')
        return None
    matches = [lap for lap in laps if lap.lap_number == number]
    if sample_range is not None:
        span = tuple(sample_range)
        matches = [lap for lap in matches if (lap.start_idx, lap.end_idx) == span]
        if not matches:
            raise ValueError('선택한 랩 번호와 표본 구간이 일치하지 않습니다.')
    if len(matches) > 1:
        raise ValueError('같은 랩 번호의 구간이 여러 개입니다. 표본 구간(sample_range)을 지정하세요.')
    return matches[0] if matches else None


def grid_lap(analyzer,grid):
    registered=getattr(analyzer,'_grid_ids',{}).get(id(grid))
    if registered is None or registered[0] is not grid or registered[1][0]!='lap':
        return None
    key=registered[1]
    if len(key)==4:
        return next((lap for lap in analyzer.telemetry.laps if lap_key(lap)==key[1:]),None)
    # Older isolated callers may register a grid without a segment span. That
    # is safe only when its displayed lap number resolves to a single segment.
    candidates=[lap for lap in analyzer.telemetry.laps if lap.lap_number==grid.get('_lap_number')]
    return candidates[0] if len(candidates)==1 else None


def clean_windows_for(lap,context):
    return [window for window in context.get('lap_windows',{}).get(lap.lap_number,[])
            if lap.start_idx<=window.get('start_idx',-1)<=window.get('end_idx',-1)<=lap.end_idx]
