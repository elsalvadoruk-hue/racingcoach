"""Pure distance-grid corner detection shared by analysis and offline slip tools."""
from __future__ import annotations
import math
from typing import Any
import numpy as np
from analysis_numeric import contiguous_groups, smooth


def detect_corners(grid, track_length_m):
    """Return normalized definitions without caches, persistence, or input mutation."""
    source = grid
    speed = source.get("speed_kph")
    if speed is None:
        return []
    source_n = len(speed)
    spacing = track_length_m / max(1, source_n - 1)
    metres = lambda value: max(1, int(round(value / spacing)))
    coverage = np.asarray(source.get("_coverage", np.isfinite(speed)), dtype=bool).copy()
    coverage &= np.asarray(source.get("_analysis_coverage", np.ones(source_n, dtype=bool)), dtype=bool)
    speed_smooth = smooth(speed, max(3, metres(12) | 1))
    brake = source.get("Brake", np.zeros(source_n))
    throttle = source.get("Throttle", np.ones(source_n))
    steering = np.abs(source.get("SteeringWheelAngle", np.zeros(source_n)))
    candidates: list[dict[str, Any]] = []
    lat, lon = source.get("Lat"), source.get("Lon")
    geometry = None
    if lat is not None and lon is not None:
        valid_geo = coverage & np.isfinite(lat) & np.isfinite(lon) & (np.abs(lat) > 1e-7) & (np.abs(lon) > 1e-7)
        if np.mean(valid_geo) > 0.90:
            # GPS heading change per metre includes flat-out high-speed turns.
            x = np.radians(lon) * 6371000.0 * math.cos(math.radians(float(np.nanmedian(lat))))
            y = np.radians(lat) * 6371000.0
            x, y = smooth(x, max(3, metres(18) | 1)), smooth(y, max(3, metres(18) | 1))
            dx, dy = np.gradient(x), np.gradient(y)
            heading = np.arctan2(dy, dx)
            turns = np.abs(np.arctan2(np.sin(np.diff(heading)), np.cos(np.diff(heading))))
            geometry = smooth(np.r_[turns, turns[-1]] / np.maximum(np.hypot(dx, dy), spacing * .25), max(3, metres(18) | 1))
            curved = valid_geo & np.isfinite(geometry) & (geometry > 0.0018)
            for entry, exit_idx in contiguous_groups(np.flatnonzero(curved), max_gap=metres(20), min_len=metres(25)):
                # Split a complex into separated curvature peaks instead of
                # flattening hundreds of metres into one low-speed minimum.
                peaks = [index for index in range(entry + 1, exit_idx) if geometry[index] >= geometry[index - 1] and geometry[index] > geometry[index + 1]]
                chosen = []
                for index in sorted(peaks, key=lambda i: geometry[i], reverse=True):
                    if all(abs(index - existing) >= metres(70) for existing in chosen):
                        chosen.append(index)
                if not chosen:
                    chosen = [entry + int(np.nanargmax(geometry[entry:exit_idx + 1]))]
                chosen.sort()
                for index, apex in enumerate(chosen):
                    left = entry if index == 0 else (chosen[index - 1] + apex) // 2
                    right = exit_idx if index == len(chosen) - 1 else (apex + chosen[index + 1]) // 2
                    candidates.append({"entry": max(0, left - metres(45)), "apex": apex, "exit": min(source_n - 1, right + metres(60)), "source": "GPS_CURVATURE"})

    brake_groups = contiguous_groups(np.flatnonzero((brake > .08) & coverage), max_gap=metres(12), min_len=max(2, metres(8)))
    for entry, brake_end in brake_groups:
        stop = min(source_n - 1, brake_end + metres(120))
        segment = speed_smooth[entry:stop + 1]
        if not np.any(np.isfinite(segment)):
            continue
        apex = entry + int(np.nanargmin(segment))
        matching = next((item for item in candidates if item["entry"] <= apex <= item["exit"] or abs(item["apex"] - apex) < metres(55)), None)
        if matching is not None:
            matching["entry"] = min(matching["entry"], entry)
            continue
        exit_idx = min(source_n - 1, apex + metres(140))
        recovery = np.flatnonzero((throttle[apex:exit_idx + 1] > .95) & (steering[apex:exit_idx + 1] < .08))
        if len(recovery):
            exit_idx = max(apex + metres(25), apex + int(recovery[0]))
        candidates.append({"entry": entry, "apex": apex, "exit": exit_idx, "source": "BRAKING_METERS"})

    if geometry is None:
        loaded = (steering > .07) | (np.abs(source.get("LatAccel", np.zeros(source_n))) > 6.0)
        for entry, exit_idx in contiguous_groups(np.flatnonzero(loaded & coverage), max_gap=metres(15), min_len=metres(30)):
            if any(item["entry"] <= (entry + exit_idx) // 2 <= item["exit"] for item in candidates):
                continue
            candidates.append({"entry": entry, "apex": entry + int(np.nanargmin(speed_smooth[entry:exit_idx + 1])), "exit": exit_idx, "source": "LOAD_METERS"})
    candidates.sort(key=lambda item: item["apex"])
    finalized = []
    for item in candidates:
        if finalized and item["apex"] - finalized[-1]["apex"] < metres(35):
            finalized[-1]["exit"] = max(finalized[-1]["exit"], item["exit"])
            continue
        finalized.append(item)
    for previous, current in zip(finalized[:-1], finalized[1:]):
        if previous["exit"] >= current["entry"]:
            boundary = (previous["apex"] + current["apex"]) // 2
            previous["exit"] = min(previous["exit"], boundary)
            current["entry"] = max(current["entry"], boundary + 1)
    normalized = []
    edge = metres(10)
    for item in finalized:
        entry, apex, exit_idx = item["entry"], item["apex"], min(source_n - 1, item["exit"])
        # The grid end points at the start/finish line are never observed. Trim
        # a corner that reaches them instead of silently dropping it.
        if entry <= edge:
            covered = np.flatnonzero(coverage[entry:edge + 1])
            entry += int(covered[0]) if len(covered) else 0
        if exit_idx >= source_n - 1 - edge:
            covered = np.flatnonzero(coverage[source_n - 1 - edge:exit_idx + 1])
            exit_idx = source_n - 1 - edge + int(covered[-1]) if len(covered) else exit_idx
        if entry >= apex or exit_idx <= apex or not np.all(coverage[entry:exit_idx + 1]):
            continue
        normalized.append({"id": f"C{len(normalized) + 1}", "source": item["source"], **{f"{key}_pct": float(source["distance_pct"][index]) for key, index in (("entry", entry), ("apex", apex), ("exit", exit_idx))}})
    return normalized
