"""Read explicitly named archived IBTs; never open the app, SDK or a database.

Example: python -B -X utf8 scripts/verify_tc_exit.py drive.ibt --track-id 239
         --segment 16.8:19.0 --segment 37.4:39.5 --json
Segments are user-selected apex:exit positions in percent, within one lap.
Only complete, incident-free solo dry practice laps qualify. Output is stdout
only, omits paths/identities, and never recommends or changes a TC setting.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
import ctypes
import importlib
import json
import math
import os
from pathlib import Path
import re
import stat
import statistics
import struct
import sys

sys.dont_write_bytecode = True

CAR = "lamborghinitemerariogt3"
CAR_VERSION = "2026.12.07.03"
FORMATS = ("b", "B", "i", "I", "f", "d")
FIELDS = {
    "SessionTime": "session_time", "Speed": "speed_mps", "Gear": "gear",
    "RPM": "rpm", "Clutch": "clutch", "ThrottleRaw": "throttle_raw",
    "Throttle": "throttle", "Brake": "brake", "SteeringWheelAngle": "steering_rad",
    "YawRate": "yaw_rate", "VertAccel": "vert_accel_mps2", "LapDistPct": "distance_pct",
    **{side + "speed": side + "_wheel_speed" for side in ("LF", "RF", "LR", "RR")},
}
CONTEXT = ("SessionNum", "Lap", "IsOnTrack", "OnPitRoad", "IsReplayPlaying",
           "PlayerTrackSurface", "PlayerCarMyIncidentCount", "TrackWetness",
           "PlayerTireCompound", "dcTractionControl", "CarLeftRight")
WHEELS = {side + "speed" for side in ("LF", "RF", "LR", "RR")}
OPTIONAL_CONTEXT = {"IsReplayPlaying", "CarLeftRight"}
REQUIRED = (set(FIELDS).difference(WHEELS) | set(CONTEXT)).difference(OPTIONAL_CONTEXT)
BOOLEANS = {"IsOnTrack", "OnPitRoad", "IsReplayPlaying"}
INTEGERS = set(CONTEXT).difference(BOOLEANS, {"dcTractionControl"}) | {"Gear"}
BOUNDS = {"SessionTime": (0, 1e7), "Speed": (0, 150), "Gear": (-1, 10),
          "RPM": (0, 20000), "Clutch": (0, 1), "ThrottleRaw": (0, 1),
          "Throttle": (0, 1), "Brake": (0, 1), "SteeringWheelAngle": (-20, 20),
          "YawRate": (-10, 10), "VertAccel": (-100, 100), "LapDistPct": (0, 1),
          "SessionNum": (0, 1000), "Lap": (0, 20000), "PlayerTrackSurface": (-1, 3),
          "PlayerCarMyIncidentCount": (0, 100000), "TrackWetness": (0, 7),
          "PlayerTireCompound": (0, 10), "dcTractionControl": (0, 12),
          "CarLeftRight": (0, 6), **{k: (0, 240) for k in WHEELS},
          **{k: (0, 1) for k in BOOLEANS}}
UNITS = {"SessionTime": "s", "Speed": "m/s", "LapDistPct": "%",
         "SteeringWheelAngle": "rad", "YawRate": "rad/s", "VertAccel": "m/s^2",
         **{k: "m/s" for k in WHEELS}}


class InvalidIBT(ValueError):
    """Messages are fixed diagnostic codes and contain no input text."""


def require(ok, code):
    if not ok:
        raise InvalidIBT(code)


def local_path(value):
    raw = os.fspath(value)
    require(bool(raw) and not raw.startswith(("\\\\", "//"))
            and not any(c in raw for c in "*?\x00"), "local_file_required")
    p = Path(os.path.abspath(raw))
    require(p.suffix.lower() == ".ibt" and ":" not in str(p)[len(p.drive):],
            "local_ibt_required")
    if os.name == "nt":
        require(ctypes.windll.kernel32.GetDriveTypeW(str(p.anchor)) == 3, "local_volume_required")
    for part in (p, *p.parents):
        info = part.lstat()
        require(not stat.S_ISLNK(info.st_mode)
                and not getattr(info, "st_file_attributes", 0) & 0x400, "link_not_allowed")
    info = p.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "regular_file_required")
    return p


def metadata(raw):
    # Bound YAML before constructing it; reject aliases and duplicate keys.
    import yaml

    class Loader(yaml.BaseLoader):
        pass

    def mapping(loader, node):
        pairs = loader.construct_pairs(node)
        require(all(isinstance(k, str) for k, _ in pairs)
                and len({k for k, _ in pairs}) == len(pairs), "metadata_keys")
        return dict(pairs)

    Loader.add_constructor("tag:yaml.org,2002:map", mapping)
    try:
        raw = raw.rstrip(b"\x00")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.translate(bytes.maketrans(b"\x81\x8d\x8f\x90\x9d", b"     ")).decode("cp1252")
        text = re.sub(r"(?m)^([ \t]*(?:-[ \t]+)?[\w ./'()\-]+:[ \t]*)(\?)([ \t]*$)",
                      r'\1"?"\3', text)
        depth = 0
        for count, event in enumerate(yaml.parse(text), 1):
            require(count <= 100000 and not isinstance(event, yaml.AliasEvent), "metadata_budget")
            if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                depth += 1
                require(depth <= 24, "metadata_depth")
            elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                depth -= 1
        result = yaml.load(text, Loader=Loader)
        require(isinstance(result, dict), "metadata_mapping")
        return result
    except (yaml.YAMLError, UnicodeError, TypeError, RecursionError):
        raise InvalidIBT("metadata_invalid") from None


def selected_context(meta, track_id):
    try:
        weekend, drivers = meta["WeekendInfo"], meta["DriverInfo"]
        require(int(weekend["TrackID"]) == track_id, "track_mismatch")
        player = int(drivers["DriverCarIdx"])
        entries = drivers["Drivers"]
        require(isinstance(entries, list) and len(entries) <= 256, "driver_metadata")
        matches = [d for d in entries if int(d["CarIdx"]) == player]
        require(len(matches) == 1, "player_metadata")
        own = matches[0]
        require(own["CarPath"] == CAR and drivers["DriverCarVersion"] == CAR_VERSION
                and own.get("CarVersion", CAR_VERSION) == CAR_VERSION, "car_version_unsupported")
        require(sum(int(d["CarIsPaceCar"]) == 0 for d in entries) == 1
                and int(own["CarIsPaceCar"]) == 0, "traffic_unverified")
        sessions = meta["SessionInfo"]["Sessions"]
        practice = {int(s["SessionNum"]) for s in sessions
                    if s["SessionType"].strip().lower() in
                    ("practice", "offline testing", "testing", "test")}
        require(bool(practice), "practice_required")
        return practice
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        if isinstance(exc, InvalidIBT):
            raise
        raise InvalidIBT("context_metadata_missing") from None


class ScalarIBT:
    """Bounded native v1/v2 disk headers and scalar rows, with no app imports."""

    def __init__(self, handle):
        self.handle = handle
        self.before = os.fstat(handle.fileno())
        size = self.before.st_size
        require(144 <= size <= 2 * 1024**3, "file_size")
        raw = handle.read(144)
        version, _, self.hz, _, slen, soff, count, voff, buffers, self.stride = struct.unpack_from("<10i", raw)
        require(version in (1, 2) and self.hz in (30, 60) and buffers == 1, "format_or_rate")
        require(0 < slen <= 1024**2 and 0 < count <= 4096 and 0 < self.stride <= 1024**2, "header_dimensions")
        vend, send = voff + count * 144, soff + slen
        self.offset = struct.unpack_from("<i", raw, 52)[0]
        self.count = struct.unpack_from("<i", raw, 140)[0]
        require(min(voff, soff) >= 144 and max(vend, send) <= size
                and (vend <= soff or send <= voff), "header_bounds")
        require(self.offset >= max(vend, send) and 0 < self.count <= 5000000
                and self.offset + self.count * self.stride == size, "record_bounds")
        handle.seek(voff)
        selected, names, ranges = {}, set(), []
        for _ in range(count):
            v = handle.read(144)
            typ, pos, n = struct.unpack_from("<3i", v)
            require(0 <= typ < len(FORMATS) and n > 0 and v[12] in (0, 1), "variable_type")
            fmt = struct.Struct("<" + FORMATS[typ])
            require(0 <= pos and pos + fmt.size * n <= self.stride, "variable_bounds")
            name = v[16:48].split(b"\x00")[0].decode("ascii", errors="replace")
            require(bool(name) and name not in names, "variable_name")
            names.add(name)
            ranges.append((pos, pos + fmt.size * n))
            if name in REQUIRED | WHEELS | OPTIONAL_CONTEXT:
                require(n == 1 and v[12] == 0, "scalar_required")
                require(typ in ((1,) if name in BOOLEANS else (2, 3) if name in INTEGERS else (4, 5)),
                        "scalar_type")
                if name in UNITS:
                    require(v[112:144].split(b"\x00")[0].decode("ascii") == UNITS[name], "scalar_unit")
                selected[name] = (fmt, pos)
        ranges.sort()
        require(all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:])), "variable_overlap")
        require(REQUIRED <= selected.keys(), "required_channel_missing")
        self.selected = selected
        handle.seek(soff)
        self.meta = metadata(handle.read(slen))

    def records(self):
        f = self.handle
        f.seek(self.offset)
        for _ in range(self.count):
            raw = f.read(self.stride)
            require(len(raw) == self.stride, "short_record")
            row = {k: fmt.unpack_from(raw, pos)[0] for k, (fmt, pos) in self.selected.items()}
            for k in ("Throttle", "Brake", "ThrottleRaw", "Clutch"):
                if -2**-23 <= row[k] <= 1 + 2**-23:
                    row[k] = max(0., min(1., row[k]))
            # Preserve invalid rows as a continuity break, never drop and join them.
            row["valid"] = all(math.isfinite(v) and BOUNDS[k][0] <= v <= BOUNDS[k][1]
                               for k, v in row.items())
            yield row
        after = os.fstat(f.fileno())
        require((self.before.st_size, self.before.st_mtime_ns) == (after.st_size, after.st_mtime_ns),
                "input_changed")


def sample(row):
    return {live: row[native] for native, live in FIELDS.items() if native in row}


def interpolate(a, b, key, target):
    require(a[key] <= target <= b[key] and a[key] < b[key], "interpolation_bounds")
    f = (target - a[key]) / (b[key] - a[key])
    return {k: a[k] + f * (b[k] - a[k]) for k in a.keys() & b.keys()}


def clip(points, lo, hi, key="distance_pct"):
    require(len(points) >= 2 and all(a[key] < b[key] for a, b in zip(points, points[1:])), "clip_order")
    values = [p[key] for p in points]
    require(values[0] <= lo < hi <= values[-1], "clip_coverage")
    def endpoint(x):
        i = bisect_left(values, x)
        return dict(points[i]) if values[i] == x else interpolate(points[i-1], points[i], key, x)
    return [endpoint(lo), *(p for p in points if lo < p[key] < hi), endpoint(hi)]


def aggregate(pairs):
    counts = dict(paired=0, both_above=0, proxy_only=0, measured_only=0, neither=0)
    errors = []
    for proxy, measured in pairs:
        if proxy is None or measured is None or not all(math.isfinite(v) for v in (proxy, measured)):
            continue
        counts["paired"] += 1
        key = ("both_above" if measured > 8 else "proxy_only") if proxy > 8 else (
            "measured_only" if measured > 8 else "neither")
        counts[key] += 1
        errors.append(abs(proxy-measured))
    counts["mae_pp"] = round(statistics.mean(errors), 3) if errors else None
    counts["bias_pp"] = None
    usable = [(a, b) for a, b in pairs if a is not None and b is not None
              and math.isfinite(a) and math.isfinite(b)]
    if usable:
        counts["bias_pp"] = round(statistics.mean(a-b for a, b in usable), 3)
    counts["diagnostic"] = "추가검증필요" if errors else "대조자료없음"
    return counts


def combined_aggregates(files):
    parts = [f["windows_8pct"] for f in files if "windows_8pct" in f]
    result = {k: sum(p[k] for p in parts) for k in
              ("paired", "both_above", "proxy_only", "measured_only", "neither")}
    n = result["paired"]
    for key in ("mae_pp", "bias_pp"):
        result[key] = round(sum(p[key]*p["paired"] for p in parts if p["paired"])/n, 3) if n else None
    result["diagnostic"] = "추가검증필요" if n else "대조자료없음"
    return result


def analyze_rows(rows, hz, segments, practice, api):
    passes, pairs, rejected = [], [], Counter()
    state = None
    previous = None
    earlier = None

    def finish(closed):
        if state is None:
            return
        for index, (lo, hi) in enumerate(segments):
            points = state["points"][index]
            if not state["started"] or not closed:
                rejected["incomplete_lap"] += 1
                continue
            if state["incident"] or index in state["bad"]:
                rejected["unsafe_or_discontinuous"] += 1
                continue
            if len(points) < 2 or points[0]["distance_pct"] > lo or points[-1]["distance_pct"] < hi:
                rejected["incomplete_pass"] += 1
                continue
            try:
                # Decimate original observations before interpolating exact boundaries.
                reference = clip(points, lo, hi)
                live = clip(points[::2] if hz == 60 else points, lo, hi)
            except InvalidIBT:
                rejected["boundary_coverage"] += 1
                continue
            metrics = api.measure(live)
            if metrics is None:
                rejected["metrics_unavailable"] += 1
                continue
            item = dict(lap=state["lap"], session_number=state["session"],
                        position_pct=[lo*100, hi*100], tc=state["tc"][index],
                        simulated_live_hz=30, reference_hz=hz, **metrics)
            matched = []
            reference_windows = {(round(w["start_s"], 6), round(w["end_s"], 6)): w
                                 for w in api.windows(reference)}
            item["reference_measured_pct"] = max((w["measured_pct"] for w in reference_windows.values()
                                                   if w["measured_pct"] is not None), default=None)
            for window in api.windows(live):
                # Exact endpoints, not independent maxima from different times.
                ref = reference_windows.get((round(window["start_s"], 6), round(window["end_s"], 6)))
                if ref is not None:
                    matched.append((window["proxy_pct"], ref["measured_pct"]))
            pairs.extend(matched)
            item["windows_8pct"] = aggregate(matched)
            require(len(passes) < 10000, "result_budget")
            passes.append(item)

    for row in rows:
        key = (row["SessionNum"], row["Lap"])
        if state is None or key != (state["session"], state["lap"]):
            crossing = (previous is not None and previous["valid"] and row["valid"]
                        and row["SessionNum"] == previous["SessionNum"]
                        and row["Lap"] == previous["Lap"] + 1
                        and previous["LapDistPct"] > .9 and row["LapDistPct"] < .1
                        and 0 < row["SessionTime"]-previous["SessionTime"] <= 1.5/hz)
            finish(crossing)
            state = dict(session=key[0], lap=key[1], started=crossing,
                         incident=False, initial_incident=row["PlayerCarMyIncidentCount"],
                         points=[[] for _ in segments], tc={}, bad=set())
        state["incident"] |= row["PlayerCarMyIncidentCount"] != state["initial_incident"]
        for index, (lo, hi) in enumerate(segments):
            points = state["points"][index]
            trailing_guard = (len(points) >= 2 and points[-1]["distance_pct"] > hi
                              and points[-2]["distance_pct"] <= hi)
            if previous is None or not (lo <= row["LapDistPct"] <= hi
                    or lo <= previous["LapDistPct"] <= hi
                    or previous["LapDistPct"] < lo < hi < row["LapDistPct"] or trailing_guard):
                continue
            context_rows = (previous, row)
            if not points and earlier is not None:
                context_rows = (earlier, previous, row)
            safe = (row["valid"] and previous["valid"] and key == (previous["SessionNum"], previous["Lap"])
                    and key[0] in practice and key[1] >= 1
                    and 0 < row["SessionTime"]-previous["SessionTime"] <= 1.5/hz
                    and 0 < row["LapDistPct"]-previous["LapDistPct"] <= .01
                    and all(r["IsOnTrack"] == 1 and r["OnPitRoad"] == 0
                            and r.get("IsReplayPlaying", 0) == 0 and r["PlayerTrackSurface"] == 3
                            and r["TrackWetness"] == 1 and r["PlayerTireCompound"] == 0
                            and r.get("CarLeftRight", 1) == 1 and 2 <= r["dcTractionControl"] <= 7
                            for r in context_rows)
                    and row["dcTractionControl"] == previous["dcTractionControl"])
            if len(context_rows) == 3:
                safe = (safe and earlier["valid"] and key == (earlier["SessionNum"], earlier["Lap"])
                        and 0 < previous["SessionTime"]-earlier["SessionTime"] <= 1.5/hz
                        and 0 < previous["LapDistPct"]-earlier["LapDistPct"] <= .01
                        and earlier["dcTractionControl"] == row["dcTractionControl"])
            if not safe:
                state["bad"].add(index)
                continue
            state["tc"].setdefault(index, row["dcTractionControl"])
            if row["dcTractionControl"] != state["tc"][index]:
                state["bad"].add(index)
            if not points:
                if earlier is not None:
                    points.append(sample(earlier))
                points.append(sample(previous))
            points.append(sample(row))
            require(len(points) <= 4096, "pass_budget")
        earlier, previous = previous, row
    finish(False)
    return dict(passes=passes, windows_8pct=aggregate(pairs), rejected=dict(rejected))


def metrics_api():
    backend = str(Path(__file__).resolve().parents[1] / "iRacing_Backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    return importlib.import_module("tc_exit_metrics")


def verify(path, track_id, segments, api=None):
    require(type(track_id) is int and track_id > 0 and 0 < len(segments) <= 20
            and all(math.isfinite(a) and math.isfinite(b) and 0 <= a < b <= 1 for a, b in segments),
            "invalid_track_or_segment")
    with local_path(path).open("rb") as handle:
        reader = ScalarIBT(handle)
        practice = selected_context(reader.meta, track_id)
        result = analyze_rows(reader.records(), reader.hz, segments, practice, api or metrics_api())
        unknown = sorted(OPTIONAL_CONTEXT.difference(reader.selected))
    return dict(status="complete", track_id=track_id, car_version=CAR_VERSION,
                evidence_scope="offline_signal_validation", coaching_eligible=False,
                context_unknown=unknown, solo_driving_verified=False, **result)


def main(argv=None):
    parser = argparse.ArgumentParser(description="테메라리오 드라이 연습 IBT 탈출 검증 (읽기 전용·표준출력)")
    parser.add_argument("input", nargs="+", help="주행 종료 후 보관한 로컬 .ibt 경로 (최대 16개)")
    parser.add_argument("--track-id", type=int, help="해당 IBT의 숫자 TrackID")
    parser.add_argument("--monza", action="store_true", help="TrackID 239 몬자 연구 구간 3개 사용")
    parser.add_argument("--segment", action="append", metavar="APEX:EXIT",
                        help="같은 랩의 거리 백분율, 예: 16.8:19.0 (최대 20개)")
    parser.add_argument("--json", action="store_true", help="개인정보 없는 JSON을 표준출력으로 표시")
    args = parser.parse_args(argv)
    try:
        require(len(args.input) <= 16, "input_budget")
        require(not args.monza or (args.track_id in (None, 239) and not args.segment), "preset_conflict")
        require(args.monza or (args.track_id is not None and args.segment), "segment_required")
        segments = ([(.168, .19), (.374, .395), (.686, .704)] if args.monza else
                    [tuple(float(v)/100 for v in s.split(":")) for s in args.segment])
        require(all(len(s) == 2 for s in segments), "segment_format")
        results = []
        for index, path in enumerate(args.input, 1):
            try:
                item = verify(path, 239 if args.monza else args.track_id, segments)
            except (InvalidIBT, OSError, UnicodeError, ImportError) as exc:
                item = dict(status="rejected", reason=str(exc) if isinstance(exc, InvalidIBT) else "local_read_or_api_error")
            results.append(dict(input_number=index, **item))
        report = dict(schema="tc-exit-offline/1", files=results,
                      aggregate_8pct=combined_aggregates(results),
                      calibration=dict(gears=[1, 2], status="탐색 보정·독립 주행 검증 필요",
                                       automatic_adjustment=False, tc_intervention_identified=False),
                      limitations=["8%는 탐색 기준이며 TC 개입 판정이 아닙니다.",
                                   "겹치는 0.30초 창은 독립 표본이 아닙니다.",
                                   "30Hz는 원천 교대 추출이며 실제 지터·결측을 재현하지 않습니다.",
                                   "보정은 다른 차량·버전·기어비에 전용하지 않습니다. 자동 보정·설정 변경 없음.",
                                   "타이어 온도·마모·연료·라인 효과는 분리하지 않았습니다. 실주행 추가 검증이 필요합니다."])
        if args.json:
            print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
        else:
            for item in results:
                print(f"입력 {item['input_number']}: " + ("검증 완료" if item["status"] == "complete" else "제외 " + item["reason"]))
                if item.get("context_unknown"):
                    print("  원천 미확인: " + ", ".join(item["context_unknown"]) + "; 오프라인 신호 대조만 유효, 단독·라이브 검증 아님")
                for p in item.get("passes", []):
                    proxy = "미확인" if p["proxy_pct"] is None else f"{p['proxy_pct']:.2f}%"
                    measured = ("미확인" if p["reference_measured_pct"] is None
                                else f"{p['reference_measured_pct']:.2f}%")
                    print(f"  {p['lap']}랩 {p['position_pct'][0]:.2f}~{p['position_pct'][1]:.2f}% "
                          f"TC {p['tc']:g}: {p['entry_kph']:.1f}→{p['exit_kph']:.1f}km/h "
                          f"{p['elapsed_s']:.3f}초, 재리프트 {p['lift_pct']:.1f}%p, "
                          f"조향수정 {'있음' if p['correction'] else '없음'}, 추정30Hz {proxy}/실측{p['reference_hz']}Hz {measured}")
                if "windows_8pct" in item:
                    a = item["windows_8pct"]
                    print(f"  8% 대조 {a['paired']}창: 양쪽 {a['both_above']}, 추정만 {a['proxy_only']}, 실측만 {a['measured_only']}; "
                          f"보정 진단 {a['diagnostic']}, MAE {a['mae_pp']}%p, 편향 {a['bias_pp']}%p")
                    print("  제외: " + json.dumps(item["rejected"], ensure_ascii=False))
            for line in report["limitations"]:
                print(line)
            a = report["aggregate_8pct"]
            print(f"전체 8% 대조 {a['paired']}창: 양쪽 {a['both_above']}, 추정만 {a['proxy_only']}, 실측만 {a['measured_only']}; "
                  f"MAE {a['mae_pp']}%p, 편향 {a['bias_pp']}%p. 저단 탐색 보정·독립 주행 검증 필요")
        return 0 if all(x["status"] == "complete" for x in results) else 2
    except (InvalidIBT, ValueError, TypeError):
        print('{"status":"rejected","reason":"invalid_arguments"}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
