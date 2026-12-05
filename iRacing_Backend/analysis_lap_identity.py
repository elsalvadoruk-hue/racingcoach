"""Identify a recorded lap segment without changing the simulator's lap number."""


def lap_key(lap):
    return (int(lap.lap_number),int(lap.start_idx),int(lap.end_idx))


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
