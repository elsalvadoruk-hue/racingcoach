"""HTTP analysis endpoints with explicit runtime dependencies."""
from __future__ import annotations
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable, Literal, Optional
import logging
from fastapi import Body
from fastapi import HTTPException
from fastapi import Query
from fastapi.responses import StreamingResponse
import asyncio
import json
from analysis_models import AnalyzeRequest, ComparisonDetailRequest, LapOverlayRequest
import analysis_progress
from recording_selection import FILTER_POLICY, is_selectable_recording

logger = logging.getLogger("iRacingSetupTuner")


@dataclass(frozen=True)
class AnalysisRoutesServices:
    get_app_version: Callable[..., Any]
    get_external_reference_dir: Callable[..., Any]
    get_external_reference_max_selection: Callable[..., Any]
    get_external_reference_min_decision: Callable[..., Any]
    get_file_scan_limit: Callable[..., Any]
    get_min_display_laps: Callable[..., Any]
    get_min_display_valid_laps: Callable[..., Any]
    get_telemetry_dirs: Callable[..., Any]
    get_telemetry_analyzer: Callable[..., Any]
    get_telemetry_file_busy: Callable[..., Any]
    _external_reference_paths: Callable[..., Any]
    get_ai_client: Callable[..., Any]
    ai_runtime_info: Callable[..., Any]
    comparison_detail_payload: Callable[..., Any]
    file_laps_payload: Callable[..., Any]
    file_signature: Callable[..., Any]
    json_safe: Callable[..., Any]
    lap_overlay_payload: Callable[..., Any]
    list_ibt_files: Callable[..., Any]
    load_analysis: Callable[..., Any]
    memory_runtime_info: Callable[..., Any]
    get_memory_store: Callable[..., Any]
    quick_file_visibility: Callable[..., Any]
    get_repository: Callable[..., Any]
    resolve_telemetry_file: Callable[..., Any]
    shared_state_summary: Callable[..., Any]
    telemetry_file_visibility: Callable[..., Any]


def register_routes(app, services: AnalysisRoutesServices):
    def health_snapshot() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": services.get_app_version(),
            "ai_enabled": services.get_ai_client() is not None,
            "ai": services.ai_runtime_info(),
            "memory": services.memory_runtime_info(),
            "telemetry_dirs": [str(path) for path in services.get_telemetry_dirs()],
            "file_visibility": {
                "minimum_detected_laps": services.get_min_display_laps(),
                "minimum_valid_laps": services.get_min_display_valid_laps(),
                "scan_limit": services.get_file_scan_limit(),
            },
            "external_references": {
                "directory": str(services.get_external_reference_dir()),
                "csv_files": len(services._external_reference_paths()),
                "max_selection": services.get_external_reference_max_selection(),
                "minimum_for_setup_conclusion": services.get_external_reference_min_decision(),
                "aggregation": "DISTANCE_NORMALIZED_MEDIAN_CONSENSUS",
            },
        }

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return await asyncio.to_thread(health_snapshot)

    def file_rows(files, memory_index, fast):
        visibility_for = services.quick_file_visibility if fast else services.telemetry_file_visibility
        payload_files: list[dict[str, Any]] = []
        for path in files:
            try:
                visibility = visibility_for(path)
                info = path.stat()
            except OSError:
                # Keep the other rows if the recording moved during this scan.
                continue
            payload_files.append(
                {
                    "name": path.name,
                    "size_bytes": info.st_size,
                    "modified_at": info.st_mtime,
                    **{key: visibility.get(key) for key in ("eligible", "analyzable", "comparison_ready", "coaching_ready", "clean_segment_count", "metadata_pending", "status", "reason", "error", "retryable")},
                    "selectable": is_selectable_recording(visibility),
                    "lap_count": visibility.get("detected_laps"),
                    "best_lap_s": visibility.get("best_lap_s"),
                    "recording_time": visibility.get("recording_time"),
                    "complete_laps": visibility.get("complete_laps"),
                    "valid_laps": visibility.get("valid_laps"),
                    "measurement_laps": visibility.get("measurement_laps"),
                    "car_name": visibility.get("car_name") or "Unknown Car",
                    "car_path": visibility.get("car_path") or "",
                    "track_name": visibility.get("track_name") or "Unknown Track",
                    "track_path": visibility.get("track_path") or "",
                    "track_config": visibility.get("track_config") or "",
                    "session_type": visibility.get("session_type"),
                    "session_duration_s": visibility.get("session_duration_s"),
                    "suggested_session_mode": visibility.get("suggested_session_mode"),
                    "memory": memory_index.get(
                        path.name,
                        {
                            "analyzed": False,
                            "analysis_count": 0,
                            "session_modes": [],
                        },
                    ),
                }
            )
        return payload_files

    @app.get("/api/files")
    async def get_files(limit: int = Query(default=20, ge=1, le=100), fast: bool = Query(default=True)) -> dict[str, Any]:
        files = await asyncio.to_thread(services.list_ibt_files, limit)
        store = services.get_memory_store()
        memory_index = await asyncio.to_thread(store.file_analysis_index) if store is not None else {}
        payload_files = []
        # Batch header reads off the event loop. Keep a cancellation point
        # between batches, or after each potentially expensive full parse.
        batch = 16 if fast else 1
        for start in range(0, len(files), batch):
            payload_files.extend(await asyncio.to_thread(file_rows, files[start:start + batch], memory_index, fast))
        return {
            "files": payload_files,
            "memory_enabled": store is not None,
            "minimum_display_laps": services.get_min_display_laps(),
            "minimum_display_valid_laps": services.get_min_display_valid_laps(),
            "filter_policy": FILTER_POLICY,
        }

    def latest_header():
        files = services.list_ibt_files(1)
        if not files:
            return None
        path = files[0]
        try:
            signature = services.file_signature(path)
            visibility = services.quick_file_visibility(path)
            if services.file_signature(path) != signature:
                # Do not announce an earlier header with a later recording's key.
                return None
        except OSError:
            return None
        return {"file_name": path.name, "file_signature": list(signature),
                **visibility, "selectable": is_selectable_recording(visibility)}

    def load_status(path):
        telemetry = services.get_repository().load(path)
        analyzer = services.get_telemetry_analyzer()(telemetry)
        quality = analyzer._data_quality()
        session = analyzer._session_summary()
        laps = analyzer._lap_table()
        latest_valid = next((lap for lap in reversed(laps) if lap["status"] == "VALID"), None)
        return {
            "file_name": path.name,
            "file_signature": list(telemetry.signature),
            "car_name": session["car_name"],
            "track_name": session["track_name"],
            "track_config": session["track_config"],
            "setup_name": session["setup_name"],
            "track_temp_c": session["track_temp_c"],
            "records": telemetry.record_count,
            "tick_rate_hz": telemetry.tick_rate,
            "valid_laps": quality["valid_laps"],
            "complete_laps": quality["complete_laps"],
            "latest_valid_lap": latest_valid,
            "data_quality": quality,
        }

    async def status_payload(telemetry, *, fast):
        payload = {
            "telemetry": telemetry,
            "shared_state": services.shared_state_summary(),
            "ai_enabled": services.get_ai_client() is not None,
            "ai": services.ai_runtime_info(),
            "memory": await asyncio.to_thread(services.memory_runtime_info),
        }
        if fast:
            payload["listing_policy"] = "HEADER_AND_PERSISTENT_INDEX_FIRST"
        return payload

    @app.get("/api/status")
    async def get_status(fast: bool = Query(default=True)) -> dict[str, Any]:
        if fast:
            return await status_payload(await asyncio.to_thread(latest_header), fast=True)
        path = await asyncio.to_thread(services.resolve_telemetry_file)
        try:
            result = await asyncio.to_thread(load_status, path) if path is not None else None
        except FileNotFoundError:
            result = None
        except PermissionError as exc:
            raise services.get_telemetry_file_busy()(path) from exc
        except Exception as exc:
            logger.exception("Status load failed")
            raise HTTPException(status_code=500, detail=f"상태 조회 실패: {exc}") from exc
        return await status_payload(result, fast=False)

    @app.get("/api/channels")
    async def get_channels(filename: Optional[str] = None) -> dict[str, Any]:
        path = await asyncio.to_thread(services.resolve_telemetry_file, filename)
        if path is None:
            raise HTTPException(status_code=404, detail=".ibt 파일이 없습니다.")
        telemetry = await asyncio.to_thread(services.get_repository().load, path)
        quality = await asyncio.to_thread(lambda: services.get_telemetry_analyzer()(telemetry)._data_quality())
        return {
            "file_name": path.name,
            "data_quality": quality,
            "channels": [
                {
                    "name": header.name,
                    "type": header.var_type,
                    "count": header.count,
                    "unit": header.unit,
                    "description": header.description,
                    "loaded": header.name in telemetry.channels,
                }
                for header in sorted(telemetry.variables.values(), key=lambda item: item.offset)
            ],
        }

    @app.post("/api/analyze")
    async def analyze_telemetry(payload: AnalyzeRequest = Body(default=AnalyzeRequest())) -> dict[str, Any]:
        token = analysis_progress.start(payload.progress_id)
        success = False
        try:
            result = await services.load_analysis(payload)
            success = True
            return result
        finally:
            analysis_progress.finish(token, success=success)

    @app.post("/api/lap-overlay")
    async def get_lap_overlay(payload: LapOverlayRequest) -> dict[str, Any]:
        path = await asyncio.to_thread(services.resolve_telemetry_file, payload.filename)
        if path is None:
            raise HTTPException(status_code=404, detail="선택한 IBT 파일을 찾을 수 없습니다.")
        telemetry = await asyncio.to_thread(services.get_repository().load, path)
        return await asyncio.to_thread(services.lap_overlay_payload, telemetry, payload)

    @app.get("/api/file-laps")
    async def get_file_laps(filename: str) -> dict[str, Any]:
        path = await asyncio.to_thread(services.resolve_telemetry_file, filename)
        if path is None:
            raise HTTPException(status_code=404, detail="선택한 IBT 파일을 찾을 수 없습니다.")
        telemetry = await asyncio.to_thread(services.get_repository().load, path)
        return await asyncio.to_thread(services.file_laps_payload, telemetry)

    @app.post("/api/comparison-detail")
    async def get_comparison_detail(payload: ComparisonDetailRequest) -> dict[str, Any]:
        path = await asyncio.to_thread(services.resolve_telemetry_file, payload.filename)
        if path is None:
            raise HTTPException(status_code=404, detail="선택한 IBT 파일을 찾을 수 없습니다.")
        telemetry = await asyncio.to_thread(services.get_repository().load, path)
        return await asyncio.to_thread(services.comparison_detail_payload, telemetry, payload)

    @app.get("/api/events")
    async def telemetry_events() -> StreamingResponse:
        async def event_stream() -> Any:
            last_key = previous_key = None
            while True:
                try:
                    header = await asyncio.to_thread(latest_header)
                    error = None
                except Exception:
                    header, error = None, "파일 목록을 다시 확인하고 있습니다."
                telemetry = header or {}
                # A sharing lock can disappear without changing the recording signature.
                key = (tuple(telemetry.get('file_signature') or []), bool(telemetry.get('retryable')))
                # A recording that is still growing changes every poll. Announce it once
                # it holds still, so the screen does not re-analyse it every two seconds.
                growing = (last_key is not None and previous_key is not None and key != previous_key
                           and key[0][:1] == previous_key[0][:1] and key[1] == previous_key[1])
                previous_key = key
                if key != last_key and not growing:
                    # The event key only depends on the recording. Open SQLite
                    # and count stored analyses only for a delivered snapshot.
                    try:
                        if error is None:
                            payload = await status_payload(header, fast=True)
                            message = json.dumps(services.json_safe(payload), ensure_ascii=False)
                            last_key = key
                    except Exception:
                        error = "분석 상태를 다시 확인하고 있습니다."
                    if error is not None:
                        # Retry the same recording after a transient read error.
                        message = json.dumps({"error": error}, ensure_ascii=False)
                        last_key = None
                    yield f"data: {message}\n\n"
                else:
                    yield ": keepalive\n\n"
                await asyncio.sleep(2.0)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return SimpleNamespace(
        health=health,
        get_files=get_files,
        get_status=get_status,
        get_channels=get_channels,
        analyze_telemetry=analyze_telemetry,
        get_lap_overlay=get_lap_overlay,
        get_file_laps=get_file_laps,
        get_comparison_detail=get_comparison_detail,
        telemetry_events=telemetry_events,
    )
