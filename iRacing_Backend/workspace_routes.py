"""Desktop workspace endpoints backed by the application's real stores and calculators.

Presentation adapters never import the Lab, start runtime services or change
environment variables. Analysis remains local, with explicit memory assignment.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Literal

from fastapi import Body, HTTPException
from pydantic import ValidationError

import analysis_progress
from analysis_models import AnalyzeRequest, ComparisonDetailRequest, ExperimentRequest, LapOverlayRequest
from workspace_controls import comparison_controls
from workspace_setup import setup_plan
from workspace_summary import practice_summary
from workspace_personal_reference import select_personal_reference, validate_personal_reference
from analysis_numeric import format_lap_time
from recording_selection import FILTER_POLICY, is_selectable_recording
from analysis_lap_identity import resolve_lap, source_lap_key
from personal_reference import default_sample_basis
from telemetry_repository import TelemetryFileChanged


@dataclass(frozen=True)
class WorkspaceRoutesServices:
    get_telemetry_analyzer: Callable[..., Any]
    get_ibt_reader: Callable[..., Any]
    get_repository: Callable[..., Any]
    get_external_reference_repository: Callable[..., Any]
    resolve_telemetry_file: Callable[..., Any]
    resolve_external_reference_file: Callable[..., Any]
    telemetry_file_visibility: Callable[..., Any]
    quick_file_visibility: Callable[..., Any]
    list_ibt_files: Callable[..., Any]
    list_external_reference_metadata: Callable[..., Any]
    comparison_detail_payload: Callable[..., Any]
    file_laps_payload: Callable[..., Any]
    lap_overlay_payload: Callable[..., Any]
    load_analysis: Callable[..., Any]
    begin_display: Callable[..., Any]
    compare_setup_experiments: Callable[..., Any]
    build_closed_loop_coach: Callable[..., Any]
    extract_setup_summary: Callable[..., Any]
    setup_exploration_candidate: Callable[..., Any]
    json_safe: Callable[..., Any]
    align_reference_grid: Callable[..., Any]
    flush_race_timing: Callable[..., Any] | None = None


def _filename(name):
    if not isinstance(name, str) or not name or Path(name).name != name or '/' in name or '\\' in name:
        raise HTTPException(status_code=422, detail='목록에서 주행 파일을 선택하세요.')
    return name


def _recording(services, name, *, include_visibility=False):
    path = services.resolve_telemetry_file(_filename(name))
    if path is None:
        raise HTTPException(status_code=404, detail='주행 파일을 찾을 수 없습니다. 목록을 새로 불러오세요.')
    analysis_progress.file_size(path)
    telemetry = services.get_repository().load(path)
    visibility = services.telemetry_file_visibility(path, telemetry)
    return (telemetry, visibility) if include_visibility else telemetry


def _sample_basis(telemetry):
    return default_sample_basis(str(telemetry.metadata.get('game') or 'IRACING').upper())


def _validate_selector_basis(telemetry, body):
    expected_basis = _sample_basis(telemetry)
    for prefix in ('target','reference'):
        if body.get(prefix+'_sample_range') is not None:
            basis = body.get(prefix+'_sample_basis',body.get('sample_basis'))
            end = body.get(prefix+'_range_end',body.get('range_end'))
            if basis not in (None,expected_basis) or (end is not None and str(end).upper() != 'INCLUSIVE'):
                raise ValueError('이 비교는 현재 기록의 포함형 표본 구간만 지원합니다. 네이티브 LMU 구간은 이 경로에서 선택할 수 없습니다.')


def workspace_comparison(services, telemetry, body, *, recordings=None):
    _validate_selector_basis(telemetry,body)
    request = ComparisonDetailRequest(**body)
    analyzer = services.get_telemetry_analyzer()(telemetry)
    separate = bool(request.reference_filename and request.reference_filename != telemetry.path.name)
    target, reference, _ = analyzer._select_laps(request.target_lap, None if separate else request.reference_lap,
        request.target_sample_range, None if separate else request.reference_sample_range)
    if target is None:
        raise ValueError('비교할 수 있는 랩이 없습니다.')
    controls_api = SimpleNamespace(IBTReader=services.get_ibt_reader())
    if request.reference_mode != 'LOCAL':
        if request.reference_mode == 'SINGLE' and len(request.external_reference_files) != 1:
            raise ValueError('단일 비교에는 Garage61 랩 한 개를 선택하세요.')
        external = analyzer._external_reference_analysis(target, request.external_reference_files)
        if external.get('status') != 'READY':
            raise ValueError('사용 가능한 Garage61 기준 랩이 없습니다.')
        aggregate = external['aggregate']
        detail = services.comparison_detail_payload(telemetry, request)
        source = getattr(analyzer, '_external_line_source', {}) or {}
        path = (services.resolve_external_reference_file(source.get('reference_file'))
                if source.get('reference_file') else None)
        signals = comparison_controls(controls_api, telemetry, target, None,
            analyzer._lap_grid(target) if target.valid else analyzer._coaching_grid(target),
            services.get_external_reference_repository().load(path) if path is not None else None)

        return {**detail, 'corners': external['corners'], 'targetTime': aggregate.get('target_time_s'),
                'referenceTime': aggregate.get('reference_time_s'), 'delta': aggregate.get('gap_to_reference_s'),
                'warnings': external.get('warnings', []), 'aggregate': aggregate, 'controlEvents': signals,
                'setupInfluence': (external.get('performance_diagnostics') or {}).get('setup_influence')}
    # An explicitly chosen self-comparison stays a zero baseline rather than
    # silently selecting a different lap as the legacy default selector does.
    if target.valid and request.reference_lap is not None and not separate:
        explicit = resolve_lap([lap for lap in telemetry.laps if lap.valid and lap.complete],
                               request.reference_lap, request.reference_sample_range)
        if explicit is not None: reference = explicit
    if (body.get('personalReference') or {}).get('status') == 'UNAVAILABLE':
        reference = None
    reference_telemetry = telemetry
    if request.reference_filename and request.reference_filename != telemetry.path.name:
        reference_telemetry = _recording(services, request.reference_filename)
        reference = resolve_lap([lap for lap in reference_telemetry.laps if lap.valid and lap.complete],
                                request.reference_lap, request.reference_sample_range)
        if reference is None:
            raise ValueError('선택한 파일에 기준 랩이 없습니다.')
    reference_match = (validate_personal_reference(telemetry, target, reference_telemetry, reference)
                       if reference is not None else None)
    grid = analyzer._lap_grid(target) if target.valid else analyzer._coaching_grid(target)
    if reference_telemetry is not telemetry:
        # Use the same observed-only distance resampling as the detailed chart.
        base = services.align_reference_grid(services.get_telemetry_analyzer()(reference_telemetry)._lap_grid(reference), grid['distance_pct'])
    else:
        base = analyzer._lap_grid(reference) if reference else None
    definitions = analyzer._detect_corners(base if base is not None else grid)
    # A clean section can expose its observed inputs without a timed reference.
    # Dropping those corners would discard coaching-only recordings entirely.
    corners = analyzer._corner_analysis(grid, base, definitions)
    if hasattr(analyzer, '_name_corners'):
        analyzer._name_corners(corners, definitions)
    visual = analyzer._visualizations(grid, base, corners)
    detail = services.comparison_detail_payload(telemetry, request, reference_telemetry=reference_telemetry if reference is not None else None,
                                               suppress_local_reference=reference is None)
    if reference is target and reference_telemetry is telemetry:
        detail = {**detail, **visual, 'reference_track_path': visual.get('track_path', []),
                  'reference_label': f'내 기준 랩 {target.lap_number}', 'reference_lap': target.lap_number,
                  'reference_line_source': {'type': 'LOCAL_ACTUAL_LAP', 'label': f'내 기준 랩 {target.lap_number}', 'chart_basis': 'ACTUAL_LAP'},
                  'quality': {**detail['quality'], 'reference_coverage_ratio': detail['quality']['target_coverage_ratio'], 'trace_points': len(visual.get('trace', []))}}
    own_time = target.lap_time_s if target.valid else None
    base_time = reference.lap_time_s if reference and reference.valid else None
    signals = comparison_controls(controls_api, telemetry, target, reference if reference_telemetry is telemetry else None, grid)
    if reference_telemetry is not telemetry:
        from workspace_controls import lap_controls
        reference_controls = lap_controls(controls_api, reference_telemetry, reference)
        for kind in signals:
            signals[kind]['reference'] = reference_controls[kind]
    metrics = analyzer._comparison(target, reference, grid, base) if target.valid else {}
    if recordings is not None and reference_telemetry is not telemetry:
        recordings.append(reference_telemetry)
    return {**detail, 'corners': corners, 'targetTime': own_time, 'referenceTime': base_time,
            'target_sample_range': [target.start_idx,target.end_idx],
            'reference_sample_range': [reference.start_idx,reference.end_idx] if reference else None,
            'target_sample_basis': _sample_basis(telemetry),
            'reference_sample_basis': _sample_basis(reference_telemetry),
            'range_end': 'INCLUSIVE',
            'delta': own_time - base_time if own_time is not None and base_time is not None else None,
            'reference_filename': reference_telemetry.path.name if reference else None,
            'personalReference': ({'status': 'READY', 'filename': reference_telemetry.path.name, 'lap': reference.lap_number,
                'lap_time_s': base_time, 'conditions': reference_match,
                'sample_range': [reference.start_idx,reference.end_idx],
                'sample_basis': _sample_basis(reference_telemetry),
                'range_end': 'INCLUSIVE',
                'same_lap': source_lap_key(reference_telemetry.path,reference) == source_lap_key(telemetry.path,target)} if reference else body.get('personalReference')),
            'comparisonMetrics': metrics,
            'controlEvents': signals}


def _attach_practice(services, full, comparison, body):
    external = body.get('reference_mode', 'LOCAL') != 'LOCAL'
    if not external:
        full['lap_selection'] = {**full.get('lap_selection', {}),
            'target_lap': comparison.get('target_lap'), 'reference_lap': comparison.get('reference_lap'),
            'target_sample_range': comparison.get('target_sample_range'),
            'reference_sample_range': comparison.get('reference_sample_range'),
            'reference_filename': comparison.get('reference_filename')}
        full['performance']['corners'] = comparison['corners']
        full['performance']['top_losses'] = sorted([corner for corner in comparison['corners'] if (corner.get('delta_s') or 0) > 0],
                                                  key=lambda corner: corner['delta_s'], reverse=True)
        full['performance']['top_gains'] = sorted([corner for corner in comparison['corners'] if (corner.get('delta_s') or 0) < 0],
                                                  key=lambda corner: corner['delta_s'])[:3]
        selected = full.get('comparison') or {}
        full['comparison'] = {**selected, **comparison.pop('comparisonMetrics', {}), 'target_lap': comparison.get('target_lap'), 'reference_lap': comparison.get('reference_lap'),
            'target_time_s': comparison.get('targetTime'), 'reference_time_s': comparison.get('referenceTime'),
            'target_time': format_lap_time(comparison.get('targetTime')), 'reference_time': format_lap_time(comparison.get('referenceTime')),
            'delta_s': comparison.get('delta'), 'total_delta_s': comparison.get('delta')}
        full['comparison'].update(reference_filename=comparison.get('reference_filename'), personal_reference=comparison.get('personalReference'))
        full['visualizations'] = {**full.get('visualizations', {}), **{key: comparison[key] for key in
            ('trace', 'track_path', 'reference_track_path', 'reference_line_source') if key in comparison}}
        if not comparison.get('quality', {}).get('pace_eligible', True):
            full['comparison'].update(status='COACHING_ONLY', scope='CLEAN_SEGMENTS_ONLY',
                                      target_time_s=None, reference_time_s=None, delta_s=None, total_delta_s=None)
        if (comparison.get('personalReference') or {}).get('same_lap') or comparison.get('reference_filename') != body.get('filename'):
            full['setup_recommendation'] = {}
    summary = practice_summary(services.build_closed_loop_coach, full, comparison['corners'], external)
    # The summary's displayed focus is addressable through the existing practice
    # lifecycle. Keep the original personal/Garage61 lists for older clients.
    for index, option in enumerate(summary['options']):
        option.update(practice_source='WORKSPACE', practice_focus_index=index)
    full.setdefault('practice_focuses', {})['WORKSPACE'] = [option['focus'] for option in summary['options']]
    comparison.update(practiceSummary=summary, analysisResult=full,
                      handling=full.get('handling'),
                      practice=full.get('practice'), practiceFocuses=full.get('practice_focuses'))
    return comparison


def _file_rows(services, paths):
    fields = ('car_name', 'car_path', 'track_name', 'track_path', 'track_config', 'track_platform_id', 'analyzable', 'reason',
              'detected_laps', 'complete_laps', 'valid_laps', 'measurement_laps', 'metadata_pending', 'status', 'retryable',
              'session_type', 'session_duration_s', 'suggested_session_mode', 'best_lap_s', 'recording_time')
    rows = []
    for path in paths:
        try:
            visibility = services.quick_file_visibility(path)
        except OSError:
            continue
        if visibility.get('status') == 'ERROR':
            # Only confirmed disappearance should hide an existing error.
            try:
                path.stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                pass  # The recorded error still explains why the file cannot be opened.
        rows.append({'name': path.name, **{key: visibility.get(key) for key in fields},
                     'selectable': is_selectable_recording(visibility)})
    return rows


def register_routes(app, services: WorkspaceRoutesServices):
    # Session changes are serialized so a practice start always refers to the
    # comparison most recently completed by the desktop workspace.
    request_lock = asyncio.Lock()

    @app.get('/api/workspace/progress/{job_id}')
    def workspace_progress(job_id: str):
        """The picker's progress bar. Outside the request lock so it answers while an analysis runs."""
        return analysis_progress.status(job_id) or {'percent': None, 'stage': 'unknown'}

    @app.post('/api/workspace/{route}')
    async def workspace_request(route: Literal['files', 'session', 'file-laps', 'references', 'overlay', 'comparison', 'setup-plan', 'setup-compare', 'race-positions'],
                                body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
        display = route in ('session', 'comparison') and not body.get('preview')
        publish = services.begin_display() if display else None
        async with request_lock:
            progress = analysis_progress.start(body.get('progress_id')) if route in ('session', 'comparison') else None
            success = False
            try:
                if route == 'files':
                    paths = await asyncio.to_thread(services.list_ibt_files, 250)
                    files = []
                    for start in range(0, len(paths), 16):
                        files.extend(await asyncio.to_thread(_file_rows, services, paths[start:start + 16]))
                    return await asyncio.to_thread(services.json_safe, {'files': files, 'filter_policy': FILTER_POLICY})
                if route == 'setup-compare':
                    _filename(body.get('baseline_file'))
                    _filename(body.get('candidate_file'))
                    payload = ExperimentRequest(**body)
                    response = await services.compare_setup_experiments(payload)
                    return await asyncio.to_thread(services.json_safe,
                                                   {**response['comparison'], 'memory_record': response.get('memory_record')})
                telemetry, visibility = await asyncio.to_thread(_recording, services, body.get('filename'), include_visibility=True)
                if route == 'session' and body.get('preview') and not is_selectable_recording(visibility):
                    # The picker learns the counts from this first read without
                    # searching references or calculating an unselectable file.
                    result = {'kind': 'LIVE_LOCAL', 'filename': body['filename'], 'selectable': False,
                              'availability': visibility, **{key: visibility.get(key) for key in (
                                  'detected_laps', 'complete_laps', 'valid_laps', 'measurement_laps', 'status', 'reason')},
                              'session': {key: telemetry.metadata.get(key) for key in (
                                  'car_name', 'car_path', 'track_name', 'track_path', 'track_config', 'track_length_m',
                                  'track_platform_id', 'session_type', 'session_duration_s', 'suggested_session_mode', 'game')},
                              'laps': [], 'corners': [], 'defaultTarget': None, 'defaultReference': None}
                    response = await asyncio.to_thread(services.json_safe, result)
                    success = True
                    return response
                if route == 'race-positions':
                    from race_positions import read_history
                    if services.flush_race_timing is not None:
                        await asyncio.to_thread(services.flush_race_timing)
                    result = await asyncio.to_thread(read_history, telemetry)
                elif route == 'file-laps':
                    result = await asyncio.to_thread(services.file_laps_payload, telemetry)
                elif route == 'references':
                    try:
                        catalog = await asyncio.to_thread(services.list_external_reference_metadata, telemetry,
                            retained_files=body.get('external_reference_files') or [])
                    except (OSError, ValueError):
                        catalog = {'files': []}
                    fields = ('name', 'driver_name', 'car_name', 'track_name', 'track_config', 'track_platform_id',
                              'lap_time_s', 'usable', 'compatible', 'compatibility_reason', 'condition_similarity', 'validation_error')
                    personal = await asyncio.to_thread(select_personal_reference, services, telemetry, body.get('target_lap'), body.get('target_sample_range'))
                    result = {'files': [{key: row.get(key) for key in fields} for row in catalog['files']],
                              'api_token_configured': catalog.get('api_token_configured'),
                              'effective_selection_mode': catalog.get('effective_selection_mode'),
                              'configured_selection_mode': catalog.get('configured_selection_mode'),
                              'recommended_selection': catalog.get('recommended_selection', []), 'personalReference': personal}
                elif route == 'overlay':
                    result = await asyncio.to_thread(services.lap_overlay_payload, telemetry, LapOverlayRequest(**body))
                elif route == 'setup-plan':
                    api = SimpleNamespace(TelemetryAnalyzer=services.get_telemetry_analyzer(), AnalyzeRequest=AnalyzeRequest,
                        extract_setup_summary=services.extract_setup_summary, setup_exploration_candidate=services.setup_exploration_candidate)
                    result = await asyncio.to_thread(setup_plan, api, telemetry, body)
                else:
                    body = dict(body)
                    _validate_selector_basis(telemetry,body)
                    if body.get('preview') and body.get('persist_memory'):
                        raise ValueError('미리보기에서는 기억을 저장할 수 없습니다. 미리보기를 마친 뒤 저장해 주세요.')
                    if body.get('reference_mode') == 'SINGLE' and len(body.get('external_reference_files', [])) != 1:
                        raise ValueError('단일 비교에는 Garage61 랩 한 개를 선택하세요.')
                    if body.get('reference_mode', 'LOCAL') != 'LOCAL':
                        try:
                            catalog = await asyncio.to_thread(services.list_external_reference_metadata, telemetry,
                                retained_files=body.get('external_reference_files') or [])
                            # Without a token nothing is collected automatically, but laps the
                            # driver brought in from the Garage61 website stay usable.
                            usable = {row.get('name') for row in catalog.get('files', []) if row.get('usable') and row.get('compatible')}
                        except (OSError, ValueError):
                            usable = set()
                        selected_files = body.get('external_reference_files') or []
                        if not selected_files or selected_files[0] not in usable:
                            body.update(reference_mode='LOCAL', reference_selection='AUTO', reference_lap=None,
                                        reference_filename=None, external_reference_files=[], referenceFallback='GARAGE61_UNAVAILABLE')
                    automatic = body.get('reference_mode', 'LOCAL') == 'LOCAL' and (
                        body.get('reference_selection') == 'AUTO' or ('reference_selection' not in body and body.get('reference_lap') is None))
                    personal = None
                    if automatic:
                        analysis_progress.stage('reference')
                        personal = await asyncio.to_thread(select_personal_reference, services, telemetry, body.get('target_lap'), body.get('target_sample_range'))
                        body['personalReference'] = personal
                        body['reference_filename'] = personal.get('filename')
                        body['reference_lap'] = personal.get('lap')
                        body['reference_sample_range'] = personal.get('sample_range')
                        if personal.get('sample_range') is not None:
                            body['reference_sample_basis'] = personal.get('sample_basis')
                            body['reference_range_end'] = personal.get('range_end')
                    selection_request = ComparisonDetailRequest(**body)
                    if selection_request.reference_mode == 'SINGLE' and len(selection_request.external_reference_files) != 1:
                        raise ValueError('단일 비교에는 Garage61 랩 한 개를 선택하세요.')
                    # Resolve a number-only local reference before analysis can substitute a peer.
                    if (not automatic and selection_request.reference_mode == 'LOCAL'
                            and (not selection_request.reference_filename or selection_request.reference_filename == body['filename'])
                            and selection_request.reference_lap is not None
                            and selection_request.target_lap in (None, selection_request.reference_lap)
                            and selection_request.reference_sample_range is None):
                        explicit = resolve_lap([lap for lap in telemetry.laps if lap.valid and lap.complete],
                                               selection_request.reference_lap)
                        if explicit is not None and explicit.lap_time_s:
                            body['reference_sample_range'] = [explicit.start_idx, explicit.end_idx]
                            _validate_selector_basis(telemetry, body)
                    request = AnalyzeRequest(
                        filename=body['filename'], session_mode=body.get('session_mode') or telemetry.metadata.get('suggested_session_mode') or 'BASELINE_3LAP',
                        target_lap=body.get('target_lap'), reference_lap=body.get('reference_lap') if not body.get('reference_filename') or body['reference_filename'] == body['filename'] else None,
                        target_sample_range=body.get('target_sample_range'),
                        reference_sample_range=body.get('reference_sample_range') if not body.get('reference_filename') or body['reference_filename'] == body['filename'] else None,
                        external_reference_files=body.get('external_reference_files', []) if body.get('reference_mode', 'LOCAL') != 'LOCAL' else [],
                        include_ai=False, persist_memory=body.get('persist_memory', False),
                        replace_existing_mode=body.get('replace_existing_mode', False),
                        **{key: body[key] for key in ('user_feedback', 'feedback_phase', 'feedback_speed', 'feedback_symptom',
                            'setup_mode', 'pit_rule') if key in body})
                    # Delay publication until comparison and response assembly
                    # succeed. Preview and failed selections leave the current file intact.
                    full = await services.load_analysis(request, update_current_analysis=False, parsed_telemetry=telemetry)
                    selected = full.get('comparison') or {}
                    lap_selection = full.get('lap_selection') or {}
                    target = body.get('target_lap') if body.get('target_lap') is not None else selected.get('target_lap')
                    reference = body.get('reference_lap') if body.get('reference_lap') is not None else selected.get('reference_lap')
                    if target is None:
                        target = lap_selection.get('target_lap')
                    if reference is None:
                        reference = lap_selection.get('reference_lap')
                    clean_corners = (full.get('coaching') or {}).get('clean_segment_corners') or []
                    if target is None:
                        target = next((corner.get('lap_number') for corner in clean_corners if corner.get('lap_number') is not None), None)
                    if target is None:
                        raise ValueError('비교할 랩을 찾지 못했습니다.')
                    selection = {**body, 'target_lap': target, 'reference_lap': reference,
                        'target_sample_range': body.get('target_sample_range') or lap_selection.get('target_sample_range'),
                        'reference_sample_range': body.get('reference_sample_range') or (lap_selection.get('reference_sample_range')
                            if not body.get('reference_filename') or body['reference_filename'] == body['filename'] else None)}
                    analysis_progress.stage('comparison')
                    recordings = [telemetry]
                    result = await asyncio.to_thread(workspace_comparison, services, telemetry, selection,
                                                     recordings=recordings)
                    # Grade against the recorded run, before swapping in the
                    # selected comparison. Only a published analysis may save it.
                    practice_result = ({**full, 'performance': dict(full.get('performance') or {})}
                                       if display else None)
                    result.update(referenceFallback=body.get('referenceFallback'),
                                  reference_selection='AUTO' if automatic else 'MANUAL')
                    target = result.get('target_lap', target)
                    if body.get('reference_mode', 'LOCAL') == 'LOCAL':
                        reference = result.get('reference_lap')
                    selection.update(target_lap=target, reference_lap=reference)
                    if not result['corners']:
                        result['corners'] = [corner for corner in clean_corners if corner.get('lap_number') in (None, target)]
                    await asyncio.to_thread(_attach_practice, services, full, result, selection)
                    if route == 'session':
                        reference_laps = full['laps']
                        if len(recordings) == 2:
                            # Reuse the exact reference from the comparison, avoiding a second file read.
                            reference_laps = (await asyncio.to_thread(services.file_laps_payload, recordings[-1])).get('laps', [])
                        initial = {key: value for key, value in result.items() if key not in ('analysisResult', 'practice', 'practiceFocuses')}
                        result = {'kind': 'LIVE_LOCAL', 'filename': body['filename'],
                            'target_sample_range': result.get('target_sample_range'),
                            'reference_sample_range': result.get('reference_sample_range'),
                            'target_sample_basis': result.get('target_sample_basis'),
                            'reference_sample_basis': result.get('reference_sample_basis'),
                            'range_end': 'INCLUSIVE',
                            'defaultTarget': target, 'defaultReference': reference,
                            'defaultReferenceFile': result.get('reference_filename'), 'personalReference': result.get('personalReference'),
                            'reference_selection': 'AUTO' if automatic else 'MANUAL',
                            'referenceFallback': body.get('referenceFallback'),
                            'reference_laps': reference_laps,
                            'session': {key: full['session'].get(key, telemetry.metadata.get(key)) for key in (
                                'car_name', 'car_path', 'track_name', 'track_path', 'track_config', 'track_length_m', 'track_platform_id',
                                'session_type', 'session_duration_s', 'session_laps_limit', 'suggested_session_mode',
                                'game', 'official_track_id', 'steering_half_range_deg', 'steering_scale', 'car_class')},
                            'laps': full['laps'], 'corners': result['corners'], 'initialComparison': initial,
                            'consistency': full['performance'].get('corner_consistency', {}),
                            'comparisonSummary': full['comparison'], 'lapSelection': full.get('lap_selection'),
                            'quality': full.get('data_quality'), 'priorities': full.get('coaching', {}).get('priorities', []),
                            'analysisResult': full, 'practice': full.get('practice'), 'practiceFocuses': full.get('practice_focuses')}
                response = await asyncio.to_thread(services.json_safe, result)
                if publish is not None:
                    practice = await publish(full, *recordings, practice_result=practice_result)
                    if practice is not None:
                        response['practice'] = response['analysisResult']['practice'] = practice
                success = True
                return response
            except TelemetryFileChanged:
                raise
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail=exc.errors(include_context=False, include_input=False)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            finally:
                analysis_progress.finish(progress, success=success)

    return SimpleNamespace(workspace_request=workspace_request, workspace_progress=workspace_progress)
