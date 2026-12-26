"""Synthetic records only. No application imports or external state."""
import json
import unittest
from copy import deepcopy

from .delivery import analyze


def event(status, key="fuel", eid="e", reason="", **extra):
    return dict(status=status, key=key, run_id="run", event_id=eid, session_time=12,
                reason=reason) | extra


def audit(*events, health=(), game="iracing", timing=(), traffic=()):
    return analyze(game, ({}, timing), ({}, traffic), events, health)


def kinds(items):
    return {r["kind"]: r["status"] for r in items}


class Delivery(unittest.TestCase):
    def test_unconfirmed_feedback_is_not_a_drop(self):
        flags = kinds(audit(event("started", diagnostics_unconfirmed=1, diagnostics_dropped=0)))
        self.assertEqual(flags["receive_feedback_unconfirmed"], "unknown")
        self.assertNotIn("receive_feedback_loss", flags)

    def test_no_evidence_or_only_observations(self):
        for rows in ([], [event("observed", "radio_path_observation")]):
            self.assertEqual(kinds(audit(*rows)), {"receive_coverage": "unknown", "radio_missing": "unknown"})

    def test_receipt_first_even_when_health_succeeds(self):
        context = dict(captured_at=104, matched_run=True, sample_age_s=.02,
                       pipeline=dict(game="lmu", run_id="run", read_elapsed_ms=3, source_gap_ms=20))
        conn = dict(trigger="frame_timeout", health_result="live", health_http_status=200,
                    reconnects=2, socket_state=0, outage_ms=1700)
        log = event("cancelled", "unavailable", reason="source_still_live", at=100,
                    connection=conn, feedback_context=context)
        rows = audit(event("started"), log, game="lmu")
        self.assertEqual(rows[0]["kind"], "receive_coverage")
        self.assertEqual(rows[-1]["kind"], "radio_missing_end")
        self.assertNotIn("radio_cancelled", kinds(rows))
        record = next(r for r in rows if r["kind"] == "receive_connection")
        self.assertEqual(record["status"], "review")
        for key, val in dict(feedback_ms=4000, reconnects=2, read_elapsed_ms=3, socket_state=0).items():
            self.assertEqual(record["details"][key], val)

    def test_stale_and_missing_diagnostics(self):
        sample = dict(state="STALE", sample_age_s=3, pipeline=dict(max_read_gap_ms=700))
        results = audit(event("observed", observation={"counts": {"stale_frame": 2}},
                              diagnostics_dropped=7), health=[sample, sample])
        self.assertEqual(kinds(results)["receive_feedback_loss"], "unknown")
        for k in ("receive_stale", "receive_backend_peak", "receive_stale_frame"):
            self.assertEqual(kinds(results)[k], "review")
        self.assertIsNone(next(r["t"] for r in results if r["kind"] == "receive_backend_peak"))

    def test_archive_clock_separate_and_bounded(self):
        samples = (dict(t=i) for i in range(10000))
        rows = audit(timing=[dict(t=1), dict(t=2)], traffic=samples)
        gaps = [r for r in rows if r["kind"] == "receive_archive_gap"]
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["details"]["count"], 9999)
        self.assertEqual(gaps[0]["status"], "unknown")

    def test_all_keys_with_fixed_output_and_no_raw_data(self):
        for game in ("iracing", "lmu"):
            pair = [event(s, "private_key", "private_id", text="private", reason="private_reason",
                          playback={"attempt_id": "private_attempt"}) for s in ("started", "completed")]
            original = deepcopy(pair)
            rows = audit(*pair, game=game)
            self.assertEqual(pair, original)
            self.assertEqual(kinds(rows)["radio_completed"], "observed")
            self.assertNotIn("private", json.dumps(rows, allow_nan=False))
            for r in rows:
                self.assertEqual(set(r), {"kind", "t", "status", "reason", "details"})

    def test_resumption_and_duplicate(self):
        for key in ("position", "lap_time", "personal_best", "strategy"):
            rows = [event("started", key), event("interrupted", key, reason="preempted"),
                    event("started", key), event("completed", key)]
            self.assertEqual("radio_duplicate_start" in kinds(audit(*rows)), key != "strategy")
        self.assertIn("radio_duplicate_start", kinds(audit(event("started"), event("started"))))

    def test_attempts_cannot_cross_pair(self):
        a, b = {"attempt_id": "a"}, {"attempt_id": "b"}
        result = kinds(audit(event("started", playback=a), event("completed", playback=b),
                             event("failed", playback=b)))
        self.assertNotIn("radio_completed", result)
        self.assertEqual(result["radio_terminal_conflict"], "conflict")
        self.assertEqual(result["radio_missing_end"], "unknown")
        self.assertEqual(result["radio_missing_start"], "unknown")

    def test_repeated_terminal_observations_do_not_consume_a_second_start(self):
        a, b = dict(attempt_id="a"), dict(attempt_id="b")
        stop = event("interrupted", playback=a, reason="preempted")
        done = event("completed", playback=b)
        rows = audit(event("started", playback=a), stop, deepcopy(stop),
                     event("started", playback=b), done, deepcopy(done))
        self.assertEqual({r["kind"]: r["details"]["count"] for r in rows},
                         dict(receive_coverage=1, radio_cancelled=1, radio_completed=1))

    def test_cancellations_mute_and_failure(self):
        rows = audit(event("cancelled", reason="condition_or_session_changed"),
                     event("muted", reason="volume_or_mute"), event("failed"),
                     event("expired", "red", waiting={"last_reason": "alerts_disabled"}))
        for k in ("radio_cancelled", "radio_muted", "radio_filtered"):
            self.assertEqual(kinds(rows)[k], "blocked")
        self.assertEqual(kinds(rows)["radio_failed"], "review")
        self.assertNotIn("radio_safety_expired", kinds(rows))

    def test_a_repeat_left_out_is_not_a_muted_radio(self):
        self.assertNotIn("radio_muted", kinds(audit(event("muted", "blue", reason="already_heard"))))

    def test_expired_priority_and_partial_audio(self):
        for key in ("red", "caution", "hazard_slow_ahead", "clear_all", "yellow"):
            result = kinds(audit(event("expired", key, waiting={"last_reason": "queue_priority"})))
            self.assertEqual(result["radio_priority"], "review")
            self.assertEqual(result["radio_safety_expired"], "review")
        result = kinds(audit(event("started"), event("completed", dropped_parts=1)))
        self.assertEqual(result["radio_partial"], "review")
        self.assertNotIn("radio_completed", result)

    def test_late_only_at_start(self):
        wait = dict(first_seen_at=5, preparation=dict(requested_ms=100, deadline_remaining_ms=500))
        rows = audit(event("started", "red", at=5.6, waiting=wait),
                     event("completed", "red", at=9, waiting=wait))
        self.assertNotIn("radio_after_deadline", kinds(rows))
        rows = audit(event("started", "left", at=5.601, playback={"created_at": 5.001}, waiting=wait))
        self.assertEqual(kinds(rows)["radio_after_deadline"], "review")
        self.assertEqual(kinds(rows)["radio_overlap_delay"], "review")

    def test_attempt_age_does_not_imply_frame_age(self):
        for key in ("clear_left", "red", "ordinary"):
            for ms in (599, 600):
                rows = audit(event("started", key, playback={"elapsed_ms": ms}))
                self.assertEqual("radio_overlap_delay" in kinds(rows), key == "clear_left" and ms == 600)
                self.assertNotIn("receive_stale_frame", kinds(rows))

    def test_suppressed_notice_is_not_receipt(self):
        rows = audit(event("cancelled", "unavailable", reason="connection_notice_suppressed",
                           connection={"trigger": "inactive_frame", "health_result": "timeout"}))
        self.assertEqual(kinds(rows)["receive_connection"], "unknown")
        self.assertEqual(kinds(rows)["radio_missing"], "unknown")

    def test_expiry_then_playback(self):
        result = kinds(audit(event("expired", "yellow"), event("started", "yellow")))
        self.assertEqual(result["radio_start_after_expiry"], "review")

    def test_transport_is_not_playback(self):
        wait = dict(preparation=dict(transport_age_ms=620))
        result = kinds(audit(event("expired", "fuel", waiting=wait)))
        self.assertEqual(result["receive_transport_delay"], "review")
        self.assertNotIn("radio_overlap_delay", result)

    def test_transport_peak_across_interruption_and_repeated_snapshots(self):
        def row(state, attempt, t, age, **prep):
            return event(state, "strategy", session_time=t, playback=dict(attempt_id=attempt),
                         reason="preempted" if state == "interrupted" else "",
                         waiting=dict(preparation=dict(transport_age_ms=age, frame_age_ms=t * 10, **prep)))

        for render, count in (({}, 2), (dict(render_attempt_id="shared"), 1)):
            rows = [row("started", "a", 1, 610, **render),
                    row("interrupted", "a", 2, 610, **render),
                    row("started", "b", 3, 7100, **render),
                    row("completed", "b", 4, 7100, **render)]
            results = audit(*rows)
            peak, = [r for r in results if r["kind"] == "receive_transport_delay"]
            self.assertEqual(peak["t"], 3)
            self.assertEqual(peak["details"], dict(transport_age_ms=7100, frame_age_ms=30, count=count))
            self.assertNotIn("radio_duplicate_start", kinds(results))
            self.assertEqual(kinds(results)["radio_completed"], "observed")

    def test_transport_without_attempt_ids_keeps_one_maximum(self):
        rows = [event("observed", session_time=i, waiting=dict(preparation=dict(transport_age_ms=age)))
                for i, age in enumerate((599, 600, 810, 700, 810))]
        peak, = [r for r in audit(*rows) if r["kind"] == "receive_transport_delay"]
        self.assertEqual(peak["t"], 2)
        self.assertEqual(peak["details"], dict(transport_age_ms=810, count=1))

    def test_preempted_overlap_and_normal_interrupt(self):
        for key in ("hold_right", "strategy"):
            rows = audit(event("started", key), event("interrupted", key, reason="preempted"))
            self.assertEqual("radio_priority" in kinds(rows), key == "hold_right")

    def test_conflicting_clock_and_missing_feedback(self):
        rows = audit(event("failed", at=5, session_time=float("nan"), recorded_at=4),
                     event("cancelled", reason="alerts_changed"))
        json.dumps(rows, allow_nan=False)
        self.assertNotIn("receive_feedback_delay", kinds(rows))
        self.assertEqual(kinds(rows)["radio_cancelled"], "blocked")

    def test_wrong_run_does_not_supply_pipeline_evidence(self):
        ctx = dict(matched_run=True, pipeline=dict(run_id="different", max_read_elapsed_ms=900))
        row = event("failed", feedback_context=ctx)
        self.assertNotIn("receive_backend_peak", kinds(audit(row)))
        ctx["pipeline"]["run_id"] = "run"
        self.assertIn("receive_backend_peak", kinds(audit(row)))

    def test_same_lap_token_under_another_event(self):
        rows = [event("started", "lap_time", eid=eid, lap_delivery_key="lap-x") for eid in ("a", "b")]
        self.assertEqual(kinds(audit(*rows))["radio_duplicate_start"], "review")

    def test_clock_reversal_and_contradiction_do_not_confirm_playback(self):
        for end, issue in ((event("completed", at=8), "radio_clock"),
                           (event("completed", playback={"started": False}), "radio_lifecycle_conflict")):
            result = kinds(audit(event("started", at=9), end))
            self.assertNotIn("radio_completed", result)
            self.assertIn(issue, result)

    def test_contradictory_start_cannot_confirm_completion_or_allow_resumption(self):
        attempt = dict(attempt_id="a")
        bad = event("started", playback=dict(attempt, started=False))
        for repeat in ([], [event("started", playback=attempt)]):
            for terminal in (attempt, dict(attempt, started=True), dict(attempt, started=False)):
                rows = audit(bad, *repeat, event("completed", playback=terminal))
                self.assertEqual(kinds(rows)["radio_lifecycle_conflict"], "conflict")
                self.assertNotIn("radio_completed", kinds(rows))
                self.assertNotIn("radio_missing_end", kinds(rows))
        for first, end in ((bad, attempt), (event("started", playback=attempt), dict(attempt, started=False))):
            rows = audit(first, event("interrupted", playback=end, reason="preempted"),
                         event("started", playback=dict(attempt_id="b")),
                         event("completed", playback=dict(attempt_id="b")))
            self.assertEqual(kinds(rows)["radio_lifecycle_conflict"], "conflict")
            self.assertEqual(kinds(rows)["radio_duplicate_start"], "review")
            self.assertEqual(kinds(rows)["radio_completed"], "observed")

    def test_same_trigger_preserves_one_complete_snapshot(self):
        rows = [event("cancelled", "unavailable", at=t, connection=dict(
            trigger="frame_delayed", outage_ms=ms, reconnects=i, health_result="live"),
            recorded_at=t+lag) for t, i, ms, lag in ((3, 2, 1000, 3), (8, 1, 2000, 1))]
        connections = [r["details"] for r in audit(*rows) if r["kind"] == "receive_connection"]
        self.assertEqual(len(connections), 1)
        self.assertEqual(connections[0]["count"], 2)
        self.assertEqual(connections[0]["feedback_ms"], 1000)
        self.assertEqual(connections[0]["reconnects"], 1)
