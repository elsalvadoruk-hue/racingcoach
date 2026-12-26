"""Offline, single-run diagnostics. Session time never substitutes for wall time."""
from math import isfinite


# Mirror src/lib/safetyAudio.js. Priority 2 alone does not confer safety rank.
_OVERLAP = frozenset("""
left right both two_left two_right left_only right_only left_one right_one
clear_left clear_right clear_all hold hold_left hold_right hold_both hold_two_left hold_two_right
""".split())
_SAFETY = _OVERLAP | {"red", "caution", "yellow", "debris", "hazard_slow_ahead", "hazard_off_ahead"}
_TRIGGERS = ("inactive_frame", "frame_timeout", "frame_delayed", "socket_closed", "socket_error")
_HEALTH = ("live", "paused", "source_unavailable", "wrong_game", "timeout", "http_error",
           "network_error", "invalid_response", "cancelled")
_RESUME = ("preempted", "nearby_car", "output_removed", "output_error")
_EXPECTED = ("condition_or_session_changed", "condition_changed", "event_cancelled",
             "realtime_state_changed", "preempted", "nearby_car", "driving_workload",
             "speech_window_too_short", "page_closed", "output_changed", "alerts_changed",
             "voice_changed", "game_changed", "connection_closed")


def _obj(value):
    return value if isinstance(value, dict) else {}


def _num(x):
    if type(x) in (int, float) and abs(x) < 1e15 and isfinite(x):
        return float(x)


def _id(x):
    return x if isinstance(x, str) else ""


class _Groups:
    """Keep one representative (largest score) and count per finding."""
    def __init__(self):
        self.items = {}

    def add(self, kind, status, t, reason, *, group="", score=0, **facts):
        key = kind, status, group
        old = self.items.get(key)
        count = 1
        if old:
            count += old[1]["details"]["count"]
            if score <= old[0]:
                old[1]["details"]["count"] = count
                return
        details = {k: v for k, v in facts.items() if v is not None}
        self.items[key] = score, dict(kind=kind, status=status, t=_num(t), reason=reason,
                                     details=dict(details, count=count))


def _feedback_ms(row):
    at = _num(row.get("at"))
    end = _num(_obj(row.get("feedback_context")).get("captured_at"))
    if end is None:
        end = _num(row.get("recorded_at"))
    if at is not None and end is not None:
        return round((end - at) * 1000, 3)


def _backend_peak(pipe, game, add):
    # Running maxima can repeat across snapshots and have no incident timestamp.
    gap, elapsed = (_num(pipe.get(k)) for k in ("max_read_gap_ms", "max_read_elapsed_ms"))
    peak = max(gap or 0, elapsed or 0)
    if peak >= 600 and pipe.get("game", game) == game:
        add("receive_backend_peak", "review", None, "읽기 간격 또는 처리 시간 누적 최댓값이 600ms 이상입니다",
            score=peak, max_read_gap_ms=gap, max_read_elapsed_ms=elapsed)


def _receive(game, timing, traffic, events, health, add):
    add("receive_coverage", "unknown", None, "표본 사이의 송수신 연속성과 최초 지연 원인은 미확인입니다",
        health_samples=len(health), feedback_rows=len(events))
    # Sparse scoring (~1 Hz) and traffic (~10 Hz) are archive coverage only.
    for stream, (_, rows), threshold in (("timing", timing, 2.5), ("traffic", traffic, .6)):
        previous = None
        for row in rows:
            t = _num(_obj(row).get("t"))
            if t is None:
                continue
            if previous is not None and t - previous >= threshold - 1e-8:
                gap = round(t - previous, 3)
                add("receive_archive_gap", "unknown", previous, "보관 표본 사이의 수신 상태는 알 수 없습니다",
                    group=stream, score=gap, stream=stream, gap_s=gap)
            previous = t

    for row in health:
        age = _num(row.get("sample_age_s"))
        if row.get("state") == "STALE" or (row.get("state") == "CONNECTED" and (age or 0) >= 2):
            add("receive_stale", "review", row.get("session_time"), "백엔드에 오래된 원천 표본이 남았습니다",
                score=age or 0, age_s=age)
        _backend_peak(_obj(row.get("pipeline")), game, add)

    delayed = {}
    for row in events:
        t, lag = row.get("session_time"), _feedback_ms(row)
        ctx = _obj(row.get("feedback_context"))
        pipe = _obj(ctx.get("pipeline"))
        matched = (ctx.get("matched_run") is True and pipe.get("run_id") == row.get("run_id")
                   and pipe.get("game", game) == game)
        if matched:
            _backend_peak(pipe, game, add)
        if lag is not None and lag >= 2000:
            add("receive_feedback_delay", "review", t, "무전 진단 생성부터 서버 상태 기록 또는 저장 준비까지 2초 이상 걸렸습니다",
                score=lag, feedback_ms=lag, matched_pipeline=matched,
                endpoint="captured_at" if _num(ctx.get("captured_at")) is not None else "recorded_at")
        dropped = _num(row.get("diagnostics_dropped"))
        if dropped and dropped > 0:
            add("receive_feedback_loss", "unknown", t, "진단 대기열의 누적 폐기 기록입니다. 구버전은 다른 실행도 포함할 수 있습니다",
                score=dropped, dropped=dropped)
        unconfirmed = _num(row.get("diagnostics_unconfirmed"))
        if unconfirmed and unconfirmed > 0:
            add("receive_feedback_unconfirmed", "unknown", t, "서버 저장 확인이 지연된 누적 건수입니다. 저장 여부는 미확인입니다",
                score=unconfirmed, unconfirmed=unconfirmed)
        counts = _obj(_obj(row.get("observation")).get("counts"))
        stale = _num(counts.get("stale_frame"))
        if stale and stale > 0:
            add("receive_stale_frame", "review", t, "무전 대기열이 오래된 프레임을 관측했습니다",
                score=stale, stale_frames=stale)
        prep = _obj(_obj(row.get("waiting")).get("preparation"))
        age = _num(prep.get("transport_age_ms"))
        if age is not None and age >= 600:
            # Resumed playback can reuse a render. Keep its largest intact snapshot.
            attempt = _id(prep.get("render_attempt_id")) or _id(_obj(row.get("playback")).get("attempt_id"))
            token = _id(row.get("run_id")), _id(row.get("event_id")), attempt
            if token not in delayed or age > delayed[token][0]:
                delayed[token] = age, t, _num(prep.get("frame_age_ms"))
        conn = _obj(row.get("connection"))
        if not conn and row.get("reason") not in ("connection_notice_suppressed", "source_still_live"):
            continue
        trigger, result = conn.get("trigger"), conn.get("health_result")
        trigger = trigger if trigger in _TRIGGERS else "unknown"
        result = result if result in _HEALTH else "unknown"
        facts = {k: _num(conn.get(k)) for k in (
            "outage_ms", "frame_age_ms", "frame_lag_ms", "socket_state", "reconnects",
            "health_elapsed_ms", "health_http_status", "health_sample_age_s")}
        if ctx.get("matched_run") is True:
            facts["feedback_age_s"] = _num(ctx.get("sample_age_s"))
            if matched:
                for k in ("source_gap_ms", "read_start_gap_ms", "read_elapsed_ms"):
                    facts[k] = _num(pipe.get(k))
        status = "unknown" if trigger in ("inactive_frame", "unknown") else "review"
        add("receive_connection", status, t, "연결 진단 시점의 프레임 수신과 복구 경계를 확인하세요",
            group=(trigger, result), score=facts["outage_ms"] or 0, trigger=trigger,
            health=result, feedback_ms=lag, **facts)
    for age, t, frame_age in delayed.values():
        add("receive_transport_delay", "review", t, "무전 준비 때 추정 전송 지연이 600ms 이상입니다",
            score=age, transport_age_ms=age, frame_age_ms=frame_age)


def _late(row, key, add):
    playback, wait = _obj(row.get("playback")), _obj(row.get("waiting"))
    prep = _obj(wait.get("preparation"))
    start = _num(playback.get("started_at"))
    if start is None:
        start = _num(row.get("at"))
    if key in _OVERLAP:
        created = _num(playback.get("created_at"))
        elapsed = _num(playback.get("elapsed_ms"))
        if start is not None and created is not None:
            elapsed = round((start - created) * 1000, 3)
        if elapsed is not None and elapsed >= 600:
            add("radio_overlap_delay", "review", row.get("session_time"), "좌우 재생 준비가 600ms 이상 걸려 새 프레임 확인이 필요합니다",
                score=elapsed, attempt_ms=elapsed)
    if start is None:
        return
    first, requested, remaining = (_num(wait.get("first_seen_at")), _num(prep.get("requested_ms")),
                                   _num(prep.get("deadline_remaining_ms")))
    if None not in (first, requested, remaining) and max(requested, remaining) < 120000:
        late = round((start - first) * 1000 - requested - remaining, 3)
        if late > 0:
            add("radio_after_deadline", "review", row.get("session_time"), "재생 시작이 준비 시점의 만료 시각보다 늦습니다",
                score=late, late_ms=late, safety=int(key in _SAFETY))


def _radio(events, add):
    active, starts, resumable, terminals = {}, {}, set(), {}
    expired, laps, invalid_starts = set(), set(), set()
    seen = False
    for row in events:
        state, reason, key = row.get("status"), row.get("reason"), _id(row.get("key"))
        if state == "observed" or (key == "unavailable" and state == "cancelled"):
            continue
        seen = True
        t = row.get("session_time")
        event = _id(row.get("run_id")), _id(row.get("event_id"))
        if not event[1] or not key:
            add("radio_identity", "unknown", t, "무전 식별 정보가 부족합니다")
            continue
        playback = _obj(row.get("playback"))
        attempt = _id(playback.get("attempt_id"))
        token = event, attempt
        safety = key in _SAFETY
        category = "overlap" if key in _OVERLAP else key if safety else "other"

        def issue(kind, status, message, **facts):
            add(kind, status, t, message, group=category, category=category, **facts)

        if state == "started":
            lap = event[0], _id(row.get("lap_delivery_key"))
            if event in expired:
                issue("radio_start_after_expiry", "review", "만료 기록 뒤 같은 무전의 시작이 기록됐습니다")
            if lap in laps or (event in starts and (event not in resumable or token in terminals or starts[event] >= 3)):
                issue("radio_duplicate_start", "review", "같은 무전이 허용된 재개 외에 다시 시작됐습니다")
            if lap[1]:
                laps.add(lap)
            resumable.discard(event)
            starts[event] = starts.get(event, 0) + 1
            active[token] = (key, t, _num(row.get("at")))
            if playback.get("started") is False and token not in invalid_starts:
                invalid_starts.add(token)
                issue("radio_lifecycle_conflict", "conflict", "재생 시작 기록이 미시작 진단과 충돌합니다")
            _late(row, key, add)
            if key == "unavailable":
                issue("radio_stop_notice", "review", "연결 중지 안내의 재생 시작이 기록됐습니다")
            continue

        if state not in ("completed", "interrupted", "cancelled", "failed", "expired", "muted"):
            issue("radio_state", "unknown", "무전 결과를 분류할 수 없습니다")
            continue
        if attempt:
            previous = terminals.get(token)
            if previous is not None and previous.get("status") != state:
                issue("radio_terminal_conflict", "conflict", "한 재생 시도에 서로 다른 종료 결과가 있습니다")
                continue
            # A repeated receipt is not another interruption or an unpaired completion.
            if state in ("completed", "interrupted") and previous == row:
                continue
            terminals[token] = row
        begin = active.pop(token, None)
        invalid_start = token in invalid_starts
        invalid_starts.discard(token)
        at = _num(row.get("at"))
        if begin and (begin[0] != key or state == "expired"):
            issue("radio_lifecycle_conflict", "conflict", "시작한 무전과 종료 기록이 일치하지 않습니다")
            continue
        if begin and at is not None and begin[2] is not None and at < begin[2]:
            issue("radio_clock", "unknown", "브라우저 종료 시각이 시작 시각보다 앞섭니다")
            continue
        if state in ("completed", "interrupted"):
            if invalid_start:
                continue
            if playback.get("started") is False:
                issue("radio_lifecycle_conflict", "conflict", "재생 종료 결과가 미시작 진단과 충돌합니다")
                continue
        if state == "completed":
            if not begin:
                issue("radio_missing_start", "unknown", "완료 기록과 짝이 되는 시작 기록이 없습니다")
            elif (_num(row.get("dropped_parts")) or 0) > 0:
                issue("radio_partial", "review", "재생 완료 문장 일부가 누락됐습니다")
            else:
                add("radio_completed", "observed", begin[1], "시작과 완료 기록이 짝을 이룹니다")
        elif reason == "already_heard":
            continue  # The same thing was just said, so this repeat was left out on purpose.
        elif state == "muted" or reason in ("volume_or_mute", "spotter_disabled"):
            issue("radio_muted", "blocked", "음소거 또는 안내 끄기 설정이 적용됐습니다")
        elif state == "failed" or reason in ("missing_custom_audio", "missing_prepared_audio", "output_error", "output_removed"):
            issue("radio_failed", "review", "음원 준비 또는 재생에 실패했습니다")
        elif state == "expired" or reason == "start_deadline":
            if state == "expired":
                expired.add(event)
            gate = _obj(row.get("waiting")).get("last_reason")
            if gate in ("alerts_disabled", "level_filtered", "specialists_disabled"):
                issue("radio_filtered", "blocked", "안내 설정에 따라 무전을 제외했습니다")
            elif safety:
                issue("radio_safety_expired", "review", "안전 안내가 시작 전에 만료됐습니다")
                if gate in ("queue_priority", "audio_busy", "coach_busy"):
                    issue("radio_priority", "review", "안전 안내 만료 전 다른 무전 대기가 기록됐습니다", gate=gate)
            else:
                issue("radio_expired", "blocked", "유효 시간 안에 재생하지 못해 만료됐습니다")
        elif reason in _EXPECTED:
            if key in _OVERLAP and reason == "preempted":
                issue("radio_priority", "review", "최우선 좌우 안내가 다른 재생에 밀렸습니다")
            else:
                issue("radio_cancelled", "blocked", "조건 변경 또는 우선권에 따라 재생을 중단했습니다")
        else:
            issue("radio_incomplete", "review", "무전 취소 또는 중단 사유를 확인하세요")
        if (begin and state == "interrupted" and reason in _RESUME
                and key not in ("lap_time", "personal_best", "position") and not row.get("lap_delivery_key")):
            resumable.add(event)
    for key, t, _ in active.values():
        add("radio_missing_end", "unknown", t, "재생 시작 뒤 종료 기록이 없습니다", group=key in _SAFETY,
            safety=int(key in _SAFETY))
    if not seen:
        add("radio_missing", "unknown", None, "자동 무전 재생 이력이 없습니다")


def analyze(game, timing, traffic, events, health):
    """Use one run's export order. Count equal findings, retaining one intact example."""
    groups = _Groups()
    _receive(game, timing, traffic, events, health, groups.add)
    _radio(events, groups.add)
    return [result for _, result in groups.items.values()]
