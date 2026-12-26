"""HTTP practice endpoints with explicit runtime dependencies."""
from __future__ import annotations
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable, Literal, Optional
import logging
from fastapi import HTTPException
import asyncio
from api_route_models import DrillStartRequest, PracticeCloseRequest, PracticeStartRequest
from analysis_models import CornerNamesRequest
from practice import InactivePracticeTask

logger = logging.getLogger("iRacingSetupTuner")
SAVE_ERROR = "연습 과제를 저장하지 못해 기존 기록을 유지했습니다. 파일 상태와 저장 공간을 확인해 주세요."


@dataclass(frozen=True)
class PracticeRoutesServices:
    get_corner_definition_store: Callable[..., Any]
    corner_names_payload: Callable[..., Any]
    drill_fuel: Callable[..., Any]
    drill_lap_time: Callable[..., Any]
    get_live_telemetry: Callable[..., Any]
    display_lock: Any
    get_practice_store: Callable[..., Any]
    refresh_live_practice: Callable[..., Any]
    get_repository: Callable[..., Any]
    resolve_telemetry_file: Callable[..., Any]
    get_shared_sync_state: Callable[..., Any]
    warmup_crossings: Callable[..., Any]


def register_routes(app, services: PracticeRoutesServices):
    @app.post("/api/practice/start")
    async def start_practice(payload: PracticeStartRequest) -> dict[str, Any]:
        """Keep one of the last analysis' ranked focuses as the driver's practice task."""
        result = services.get_shared_sync_state().get("analysis_result") or {}
        if (result.get("file") or {}).get("name") != payload.filename:
            raise HTTPException(status_code=409, detail="이 파일을 먼저 분석한 뒤 과제를 시작해 주세요.")
        focuses = ((result.get("practice_focuses") or {}).get(payload.source) if payload.source
                   else (result.get("closed_loop_coach") or {}).get("ranked_focuses")) or []
        if payload.focus_index >= len(focuses):
            raise HTTPException(status_code=404, detail="고를 수 있는 과제가 없습니다.")

        def start_if_current():
            # Selection and an explicit start must commit in the same order,
            # even if this job had to wait in the worker pool.
            with services.display_lock:
                if services.get_shared_sync_state().get("analysis_result") is not result:
                    raise HTTPException(status_code=409, detail="분석이 바뀌었습니다. 현재 과제를 다시 확인해 주세요.")
                try:
                    view = services.get_practice_store().record(result, new_focus=focuses[payload.focus_index])
                except OSError as exc:
                    raise HTTPException(status_code=503, detail=SAVE_ERROR) from exc
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                result["practice"] = view
                services.refresh_live_practice()
                return view

        view = await asyncio.to_thread(start_if_current)
        return {"task": view["active"], "practice": view}

    @app.post("/api/practice/{task_id}/drill")
    async def start_drill(task_id: str, payload: DrillStartRequest) -> dict[str, Any]:
        """Corner drill with Active Reset for one corner of a running practice task (live_drill). The plan comes
        from the analysis on screen; the live session measures the attempts."""
        result = services.get_shared_sync_state().get("analysis_result") or {}
        if (result.get("file") or {}).get("name") != payload.filename:
            raise HTTPException(status_code=409, detail="과제를 정한 차·트랙의 주행 파일을 먼저 분석해 주세요.")
        live = services.get_live_telemetry()
        store = services.get_practice_store()
        run, token = live.run_id, live.drill.start_token

        def active_task():
            return next((t for t in store.data["tasks"] if t.get("id") == task_id and t.get("status") == "ACTIVE"), None)

        def read_task():
            with store.lock:
                task = active_task()
                return dict(task) if task else None

        task = await asyncio.to_thread(read_task)
        if task is None:
            raise HTTPException(status_code=404, detail="진행 중인 과제를 찾을 수 없습니다.")
        from practice import identity as practice_identity
        if practice_identity(result.get('session') or {}) != task.get('identity'):
            raise HTTPException(status_code=409, detail='과제와 같은 차·트랙·레이아웃의 파일을 분석해 주세요.')
        from copy import deepcopy
        from practice_live import bundle
        saved = task.get('live_bundle') or bundle(task, result)
        plan = next((deepcopy(p) for p in saved.get('plans', []) if p.get('label') == payload.corner_label), None)
        if plan is None:
            raise HTTPException(status_code=422, detail='과제의 코너 측정 정보를 찾지 못했습니다. 과제를 정한 파일을 다시 분석해 주세요.')
        if plan.get('reference_available') is False:
            raise HTTPException(status_code=422, detail='과제의 Garage61 기준을 확인할 수 없습니다. 과제를 정한 파일과 기준을 다시 분석해 주세요.')
        reference = saved.get('reference') or {}
        plan.update({"task_id": task_id, "title": task.get("title"), "track_name": task.get("track_name"),
                     'continue_after_goal': True,
                     'identity': task.get('identity'),
                     "reference_source": reference.get('source'), "reference_label": reference.get('label')})
        plan["lap_time_s"] = services.drill_lap_time(result)
        plan["warmup_crossings"] = services.warmup_crossings(plan["lap_time_s"])
        try:
            plan["fuel"] = await asyncio.to_thread(services.drill_fuel, result, payload.filename, plan["warmup_crossings"])
        except Exception:
            logger.exception("Could not suggest the drill fuel")
            plan["fuel"] = None

        def start_if_current():
            # Computing the fuel suggestion may take seconds. A task switch,
            # stop, new analysis or new session must win over that old request.
            with store.lock, live.lock:
                current = active_task()
                if (not current or current.get('live_bundle') is not task.get('live_bundle')
                        or live.drill.start_token is not token or live.run_id != run
                        or services.get_shared_sync_state().get("analysis_result") is not result):
                    raise HTTPException(status_code=409, detail="연습이나 주행이 바뀌어 시작하지 않았습니다. 과제를 다시 확인해 주세요.")
                if not live.drill_allowed():
                    raise HTTPException(status_code=409, detail="구간 반복은 오프라인 연습에서 시작해 주세요.")
                live.practice.pause()
                live.clear_drill_advice()
                return live.drill.start(plan, warmup=payload.warmup)

        return await asyncio.to_thread(start_if_current)

    def with_live_lock(action):
        live = services.get_live_telemetry()
        with live.lock:
            return action(live)

    @app.post("/api/drill/skip-warmup")
    async def skip_drill_warmup() -> dict[str, Any]:
        def skip(live):
            if live.drill.plan and live.drill.phase == 'WARMUP':
                live.clear_drill_advice()
            return live.drill.skip_warmup()

        return await asyncio.to_thread(with_live_lock, skip)

    @app.get("/api/drill")
    async def drill_status() -> dict[str, Any]:
        return await asyncio.to_thread(with_live_lock, lambda live: live.drill.view())

    @app.delete("/api/drill")
    async def stop_drill() -> dict[str, Any]:
        def stop(live):
            live.practice.pause()
            return live.stop_drill()

        result = await asyncio.to_thread(with_live_lock, stop)
        await asyncio.to_thread(services.get_live_telemetry().drill.history.flush)
        return result

    @app.get('/api/practice/{task_id}/drills')
    async def practice_drills(task_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(services.get_live_telemetry().drill.history.view, task_id)

    @app.post("/api/practice/{task_id}/close")
    async def close_practice(task_id: str, payload: PracticeCloseRequest) -> dict[str, Any]:
        def stop_matching(live):
            if (live.drill.plan or {}).get('task_id') == task_id:
                live.stop_drill()

        def close_and_refresh():
            # Keep the selected task, the persisted history and the live view
            # in the same order as an analysis publication or a new start.
            with services.display_lock:
                store = services.get_practice_store()
                try:
                    task = store.close(task_id, payload.status)
                except InactivePracticeTask as exc:
                    raise HTTPException(status_code=409, detail="이미 종료되거나 교체된 과제입니다. 파일을 다시 열어 현재 과제를 확인해 주세요.") from exc
                except KeyError as exc:
                    raise HTTPException(status_code=404, detail="과제를 찾을 수 없습니다.") from exc
                except OSError as exc:
                    raise HTTPException(status_code=503, detail=SAVE_ERROR) from exc
                history = store.history(task.get('identity'))
                result = services.get_shared_sync_state().get('analysis_result') or {}
                view = result.get('practice') or {}
                if (view.get('active') or {}).get('id') == task_id:
                    result['practice'] = {**view, 'active': None, 'check': None, 'history': history}
                with_live_lock(stop_matching)
                services.refresh_live_practice()
                return {"task": dict(task), "history": history}

        response = await asyncio.to_thread(close_and_refresh)
        await asyncio.to_thread(services.get_live_telemetry().drill.history.flush)
        return response

    @app.get("/api/corner-names")
    async def get_corner_names(filename: str) -> dict[str, Any]:
        path = await asyncio.to_thread(services.resolve_telemetry_file, filename)
        if path is None:
            raise HTTPException(status_code=404, detail="선택한 IBT 파일을 찾을 수 없습니다.")
        telemetry = await asyncio.to_thread(services.get_repository().load, path)
        return await asyncio.to_thread(services.corner_names_payload, telemetry)

    @app.put("/api/corner-names")
    async def put_corner_names(payload: CornerNamesRequest) -> dict[str, Any]:
        path = await asyncio.to_thread(services.resolve_telemetry_file, payload.filename)
        if path is None:
            raise HTTPException(status_code=404, detail="선택한 IBT 파일을 찾을 수 없습니다.")
        telemetry = await asyncio.to_thread(services.get_repository().load, path)
        current = await asyncio.to_thread(services.corner_names_payload, telemetry)
        positions = {corner["id"]: corner["apex_pct"] for corner in current["corners"]}
        points = []
        for corner in payload.corners:
            number, name, spoken = ((value or "").strip() or None for value in (corner.number, corner.name, corner.spoken))
            if corner.id in positions and (number or name or spoken):
                points.append({"pct": positions[corner.id], "number": number, "name": name, "spoken": spoken})
        try:
            await asyncio.to_thread(services.get_corner_definition_store().set_track_names, current["track_id"], current["track_config"], points)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return await asyncio.to_thread(services.corner_names_payload, telemetry)

    return SimpleNamespace(
        start_practice=start_practice,
        start_drill=start_drill,
        skip_drill_warmup=skip_drill_warmup,
        drill_status=drill_status,
        stop_drill=stop_drill,
        practice_drills=practice_drills,
        close_practice=close_practice,
        get_corner_names=get_corner_names,
        put_corner_names=put_corner_names,
    )
