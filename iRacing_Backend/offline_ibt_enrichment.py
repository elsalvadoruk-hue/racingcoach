"""Explicit archived IBT evidence, without an application/store/SDK lifecycle.

Phase 1 supports local Windows files only. Deadlines are cooperative, not an
OS I/O cancellation guarantee. The bounded format adapter below mirrors the
IBTReader v1/v2 header layout and decoder, and reuses only pure IRSDK_DTYPES.
It deliberately does not import IBTReader or its analysis dependencies.
"""
from __future__ import annotations

import contextlib
import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
import time
import uuid

import yaml
from telemetry_channels import IRSDK_DTYPES

SCHEMA_VERSION = "offline-ibt-evidence/1"
TOOL_VERSION = "1.0.0"
PARSER_CONTRACT_VERSION = "ibt-v1-v2-scalar-bounded/2"
CHANNELS = ("SessionTime", "SessionTick", "SessionNum", "Lap", "LapDistPct",
            "Brake", "BrakeABSactive", "RPM", "Speed", "Gear", "Throttle",
            "Clutch", "LFspeed", "RFspeed", "LRspeed", "RRspeed",
            "IsReplayPlaying", "OnPitRoad", "PlayerTrackSurface")
SETTINGS = {"channels": CHANNELS, "maximum_interval_s": 0.2,
            "format_dependency": {str(k): v.str for k, v in IRSDK_DTYPES.items()},
            "yaml_library_version": yaml.__version__,
            "braking_rule": "both adjacent endpoints have Brake > 0, unit %, range [0,1]",
            "abs_rule": "both endpoints known binary; active only when both are 1",
            "clock_policy": "no duration across duplicate, reversal, gap, missing clock, lap or SessionNum boundary",
            "lap_rule": "both consecutive Lap increments observed; no clock/context break; timed validity unknown"}


@dataclass(frozen=True)
class Limits:
    inputs: int = 16
    file_bytes: int = 2 * 1024**3
    total_bytes: int = 8 * 1024**3
    metadata_bytes: int = 4 * 1024**2
    headers: int = 4096
    stride: int = 1024**2
    rows: int = 5_000_000
    channels: int = 32
    laps: int = 20_000
    read_bytes: int = 1024**2
    batch_rows: int = 4096
    decode_bytes: int = 8 * 1024**2
    memory_bytes: int = 256 * 1024**2
    # Stricter phase-1 serialization ceiling bounds validation's Python tree.
    artifact_bytes: int = 8 * 1024**2
    yaml_events: int = 100_000
    yaml_depth: int = 16
    file_seconds: float = 120.0
    job_seconds: float = 600.0


LIMITS = Limits()
CONTEXT_GAPS = ["replay_context_unverified", "traffic_unverified", "corner_revision_unknown",
                "setup_unknown", "tyre_unknown", "clutch_polarity_unverified", "physics_unverified",
                "timed_lap_validity_unknown", "raw_units_not_independently_verified"]


class EvidenceError(Exception):
    def __init__(self, code, reason):
        self.code, self.reason = code, reason
        super().__init__(reason)


def fail(code, reason):
    raise EvidenceError(code, reason)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat()


class Budget:
    def __init__(self, cancel=None, checkpoint=None, limits=LIMITS):
        # Limits may only be tightened by embedding callers; CLI has no overrides.
        for key, value in asdict(limits).items():
            default = getattr(LIMITS, key)
            typed = type(value) is int if type(default) is int else type(value) in (int, float)
            if not typed or not math.isfinite(value) or not 0 < value <= default:
                fail("CAP", "invalid_or_unbounded_limit:" + key)
        self.limits, self.cancel, self.hook = limits, cancel, checkpoint
        self.start = time.monotonic()
        self.file_start = None
        self.bytes_read = self.rows_seen = self.max_read = self.max_batch = 0
        self.started_at = utc()

    def check(self, stage):
        if self.hook:
            self.hook(stage)
        if self.cancel and self.cancel():
            fail("CANCELLED", stage)
        now = time.monotonic()
        if now - self.start > self.limits.job_seconds:
            fail("DEADLINE", "job:" + stage)
        if self.file_start is not None and now - self.file_start > self.limits.file_seconds:
            fail("DEADLINE", "file:" + stage)

    def read(self, f, n, stage="read"):
        self.check(stage)
        if not 0 <= n <= self.limits.read_bytes:
            fail("CAP", "physical_read")
        data = f.read(n)
        self.bytes_read += len(data)
        self.max_read = max(self.max_read, n)
        self.check(stage)
        return data

    def exact(self, f, n, stage="read"):
        chunks = []
        while n:
            piece = self.read(f, min(n, self.limits.read_bytes), stage)
            if not piece:
                fail("INCOMPLETE", "short_read")
            chunks.append(piece)
            n -= len(piece)
        return b"".join(chunks)


def path_checked(value, *, file=False):
    raw = os.fspath(value)
    if not raw or raw.startswith(("\\\\", "//")) or any(c in raw for c in "*?\x00"):
        fail("UNSAFE_PATH", "device_unc_or_pattern")
    p = Path(os.path.abspath(raw))
    if not p.drive or ":" in str(p)[len(p.drive):]:
        fail("UNSAFE_PATH", "nonlocal_or_stream")
    if os.name == "nt":
        drive_type = ctypes.windll.kernel32.GetDriveTypeW
        drive_type.argtypes = (wintypes.LPCWSTR,)
        drive_type.restype = wintypes.UINT
        if drive_type(p.anchor) != 3:
            fail("UNSAFE_PATH", "only_local_fixed_volumes_supported")
    for part in p.parts[1:]:
        if part.endswith((".", " ")) or re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", part):
            fail("UNSAFE_PATH", "reserved_component")
    for component in reversed((p, *p.parents)):
        if not os.path.lexists(component):
            continue
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            fail("UNSAFE_PATH", "reparse_component")
    if file:
        s = p.stat()
        if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
            fail("UNSAFE_PATH", "nonregular_or_hardlinked")
    return p


def identity(s):
    return {"device": s.st_dev, "file_id": s.st_ino}


def signature(s):
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_nlink)


def win_open(path, *, directory=False, delete_access=False):
    """Use actual Win32 sharing, including denial of existing writer handles."""
    if os.name != "nt":
        fail("UNSUPPORTED_PLATFORM", "writer_exclusion_requires_windows")
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    create = k.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = k.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    # OPEN_REPARSE_POINT avoids following a last-component swap.
    handle = create(str(path), 0 if directory else 0x80000000 | (0x10000 if delete_access else 0),
                    3 if directory else 1, None, 3,
                    0x00200000 | (0x02000000 if directory else 0x08000000), None)
    if handle == ctypes.c_void_p(-1).value:
        fail("BUSY", "windows_open_" + str(ctypes.get_last_error()))
    if directory:
        return handle, close
    import msvcrt
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    return os.fdopen(fd, "rb", buffering=0)


def rename_held_file(f, target):
    """Rename the validated object through its DELETE-capable held handle.

    FILE_SHARE_READ denies unrelated write/delete handles throughout commit;
    a pathname rename would conflict with that guard. FileRenameInfo acts on
    this very object, with ReplaceIfExists false and an absolute local target.
    """
    import msvcrt

    class RenameInfo(ctypes.Structure):
        _fields_ = [("flags", wintypes.DWORD), ("root", wintypes.HANDLE),
                    ("length", wintypes.DWORD), ("name", wintypes.WCHAR * 1)]

    encoded = str(target).encode("utf-16-le")
    # Keep a terminating WCHAR in the native buffer even though Length counts
    # only name bytes. The Win32 absolute-name conversion reads that terminator.
    size = RenameInfo.name.offset + len(encoded) + ctypes.sizeof(wintypes.WCHAR)
    raw = ctypes.create_string_buffer(max(size, ctypes.sizeof(RenameInfo)))
    info = RenameInfo.from_buffer(raw)
    info.flags, info.root, info.length = 0, None, len(encoded)
    ctypes.memmove(ctypes.addressof(raw) + RenameInfo.name.offset, encoded, len(encoded))
    api = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    api.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    api.restype = wintypes.BOOL
    if not api(msvcrt.get_osfhandle(f.fileno()), 3, raw, size):
        error = ctypes.get_last_error()
        if error in (80, 183) or os.path.lexists(target):
            fail("CONFLICT", "publication_race")
        raise ctypes.WinError(error)


def remove_owned_stage(path, own):
    """Delete only a still-owned object, with no stat-to-unlink race."""
    import msvcrt

    if not os.path.lexists(path):
        return
    try:
        with win_open(path, delete_access=True) as held:
            if identity(os.fstat(held.fileno())) != own:
                return
            remove = wintypes.BOOL(True)
            api = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
            api.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
            api.restype = wintypes.BOOL
            if not api(msvcrt.get_osfhandle(held.fileno()), 4, ctypes.byref(remove), ctypes.sizeof(remove)):
                raise ctypes.WinError(ctypes.get_last_error())
    except EvidenceError as exc:
        if exc.code != "BUSY":
            raise
        # An unrelated handle may have acquired the abandoned stage before
        # our guard. Leave it in place rather than unlink an unbound pathname.


@contextlib.contextmanager
def directory_guards(paths):
    handles = []
    try:
        dirs = {p for path in paths for p in (path, *path.parents)}
        for p in sorted(dirs, key=lambda p: (len(p.parts), str(p).casefold())):
            path_checked(p)
            if p.exists():
                before = identity(p.stat())
                h, close = win_open(p, directory=True)
                handles.append((h, close))
                path_checked(p)
                if before != identity(p.stat()):
                    fail("CHANGED", "directory_identity")
        yield
    finally:
        for h, close in reversed(handles):
            close(h)


def verify_source(path, f, original):
    path_checked(path, file=True)
    if signature(os.fstat(f.fileno())) != signature(original) or signature(path.stat()) != signature(original):
        fail("CHANGED", "source_identity_or_stat")


def hash_handle(f, budget):
    f.seek(0)
    h = hashlib.sha256()
    while data := budget.read(f, budget.limits.read_bytes, "hash"):
        h.update(data)
    return h.hexdigest()


class BoundedIBTAdapter:
    """Single format boundary; no heuristic offset or complete-array parse.

    irsdk_header v1/v2: 112 bytes; disk subheader: 32 bytes; var header: 144.
    Only one disk buffer is accepted. Its explicit offset and disk record count
    must agree with the physical byte length. Other layouts fail closed.
    Text decoding matches ibt_reader.decode_iracing_session_bytes.
    """
    HEADER_SIZE = 112
    VAR_HEADER_SIZE = 144

    @staticmethod
    def text(raw):
        raw = raw.rstrip(b"\0")
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return raw.translate(bytes.maketrans(b"\x81\x8d\x8f\x90\x9d", b"     ")).decode("cp1252")

    @staticmethod
    def metadata(raw, budget):
        text = BoundedIBTAdapter.text(raw)
        # Match the narrow existing iRacing bare '?' placeholder repair.
        pattern = r"(?m)^([ \t]*(?:-[ \t]+)?[A-Za-z0-9_][A-Za-z0-9_ ./'()\-]*:[ \t]*)(\?(?:[ \t].*)?)$"
        text = re.sub(pattern, lambda m: m[1] + json.dumps(m[2]), text)
        depth = count = 0
        try:
            for event in yaml.parse(text, Loader=yaml.SafeLoader):
                budget.check("yaml")
                count += 1
                if count > budget.limits.yaml_events:
                    fail("CAP", "yaml_events")
                if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) or getattr(event, "tag", None):
                    fail("INVALID", "yaml_alias_anchor_or_tag")
                if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                    depth += 1
                    if depth > budget.limits.yaml_depth:
                        fail("CAP", "yaml_depth")
                if isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                    depth -= 1
                if isinstance(event, yaml.ScalarEvent) and len(event.value) > 16384:
                    fail("CAP", "yaml_scalar")
            # Reject duplicate keys rather than silently choosing the last ID.
            class UniqueLoader(yaml.SafeLoader):
                pass

            def mapping(loader, node):
                result = {}
                for k, v in node.value:
                    key = loader.construct_object(k)
                    if not isinstance(key, (str, int)) or key in result:
                        fail("INVALID", "yaml_duplicate_or_complex_key")
                    result[key] = loader.construct_object(v)
                return result

            UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
            parsed = yaml.load(text, Loader=UniqueLoader)
            if parsed is None:
                parsed = {}
            budget.check("yaml")
        except yaml.YAMLError:
            fail("INVALID", "malformed_yaml")
        if not isinstance(parsed, dict):
            fail("INVALID", "yaml_root")
        weekend = parsed.get("WeekendInfo", {})
        if not isinstance(weekend, dict):
            fail("INVALID", "weekend_metadata")
        def number(key):
            value = weekend.get(key)
            return value if type(value) is int and 0 <= value < 2**63 else None
        # Do not retain raw YAML, driver identities, free text or user setup.
        return {"session_id": number("SessionID"), "subsession_id": number("SubSessionID"),
                "track_id": number("TrackID"), "car_id": None, "layout": None, "game_build": None}

    def __init__(self, f, size, budget):
        self.f, self.b = f, budget
        f.seek(0)
        raw = budget.exact(f, 144)
        h = struct.unpack_from("<10i", raw)
        version, _, tick, _, slen, soff, nvars, voff, buffers, stride = h
        lim = budget.limits
        if version not in (1, 2) or tick <= 0 or tick > 1000 or buffers != 1:
            fail("UNSUPPORTED", "ibt_version_tick_or_buffers")
        if not 0 < slen <= lim.metadata_bytes or not 0 < nvars <= lim.headers or not 0 < stride <= lim.stride:
            fail("CAP", "header_dimensions")
        vend = voff + nvars * self.VAR_HEADER_SIZE
        send = soff + slen
        offset = struct.unpack_from("<i", raw, 52)[0]
        if voff < 144 or soff < 144 or vend > size or send > size or not (vend <= soff or send <= voff):
            fail("INVALID", "metadata_table_bounds_or_overlap")
        if offset < max(send, vend) or offset >= size:
            fail("INVALID", "explicit_data_offset")
        if (size - offset) % stride:
            fail("INCOMPLETE", "partial_record_tail")
        rows = (size - offset) // stride
        disk_rows = struct.unpack_from("<i", raw, 140)[0]
        if rows != disk_rows:
            fail("INCOMPLETE", "disk_record_count_mismatch")
        if not 0 < rows <= lim.rows:
            fail("CAP", "record_count")
        self.tick, self.stride, self.offset, self.rows = tick, stride, offset, rows
        self.variables = {}
        ranges = []
        f.seek(voff)
        for _ in range(nvars):
            v = budget.exact(f, 144)
            typ, pos, count = struct.unpack_from("<3i", v)
            cat = v[12]
            name = v[16:48].split(b"\0", 1)[0].decode("latin1").strip()
            unit = v[112:144].split(b"\0", 1)[0].decode("latin1").strip()
            if not name or name in self.variables or typ not in IRSDK_DTYPES or count < 1 or cat not in (0, 1):
                fail("INVALID", "variable_name_type_or_count")
            width = IRSDK_DTYPES[typ].itemsize * count
            if pos < 0 or pos + width > stride:
                fail("INVALID", "variable_bounds")
            ranges.append((pos, pos + width))
            self.variables[name] = {"raw_name": name, "raw_type": typ, "raw_unit": unit,
                                    "count": count, "count_as_time": bool(cat), "offset": pos}
        ranges.sort()
        if any(a[1] > b[0] for a, b in zip(ranges, ranges[1:])):
            fail("INVALID", "overlapping_variables")
        f.seek(soff)
        self.meta = self.metadata(budget.exact(f, slen), budget)

    def records(self):
        # struct scalar decoding uses <=1 MiB source bytes and no whole arrays.
        formats = {0: "b", 1: "B", 2: "i", 3: "I", 4: "f", 5: "d"}
        selected = {}
        for name in CHANNELS:
            v = self.variables.get(name)
            if v and v["count"] == 1 and not v["count_as_time"]:
                selected[name] = (struct.Struct("<" + formats[v["raw_type"]]), v["offset"])
        lim = self.b.limits
        if len(CHANNELS) > lim.channels:
            fail("CAP", "selected_channels")
        batch = min(lim.batch_rows, lim.read_bytes // self.stride,
                    lim.decode_bytes // max(self.stride, len(selected) * 32))
        if batch < 1:
            fail("CAP", "decode_batch")
        self.f.seek(self.offset)
        index = 0
        while index < self.rows:
            n = min(batch, self.rows - index)
            self.b.check("decode")
            data = self.b.exact(self.f, n * self.stride, "decode_read")
            self.b.max_batch = max(self.b.max_batch, n)
            for i in range(n):
                if i % 128 == 0:
                    self.b.check("decode")
                row = {name: decoder.unpack_from(data, i * self.stride + off)[0]
                       for name, (decoder, off) in selected.items()}
                self.b.rows_seen += 1
                yield index + i, row
            index += n
            self.b.check("decode")


def finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def valid(name, value):
    if not finite(value):
        return False
    if name in ("Brake", "Throttle", "Clutch", "LapDistPct"):
        return 0 <= value <= 1
    if name in ("BrakeABSactive", "IsReplayPlaying", "OnPitRoad"):
        return value in (0, 1)
    if name in ("SessionTime", "SessionTick", "Lap", "RPM", "Speed"):
        return value >= 0 and (name not in ("SessionTick", "Lap") or int(value) == value)
    return True


class Summary:
    __slots__ = ("observed", "missing", "invalid", "valid_zero", "finite_min", "finite_max", "mean")

    def __init__(self):
        self.observed = self.missing = self.invalid = self.valid_zero = 0
        self.finite_min = self.finite_max = self.mean = None

    def add(self, name, row):
        if name not in row:
            self.missing += 1
        elif not valid(name, row[name]):
            self.invalid += 1
        else:
            v = row[name]
            self.observed += 1
            self.valid_zero += v == 0
            self.finite_min = v if self.finite_min is None else min(self.finite_min, v)
            self.finite_max = v if self.finite_max is None else max(self.finite_max, v)
            # Weighted mean avoids overflow from finite opposite-sign extremes.
            self.mean = v if self.mean is None else self.mean * ((self.observed - 1) / self.observed) + v / self.observed

    def result(self):
        return {key: getattr(self, key) for key in self.__slots__}


def summarize(adapter, budget):
    totals = {n: Summary() for n in CHANNELS}
    laps, segments = [], []
    clock = {"channel": "SessionTime", "unit": adapter.variables.get("SessionTime", {}).get("raw_unit"),
             "first": None, "last": None, "unique_ticks": 0, "duplicates": 0,
             "reversals": 0, "gaps": 0, "positive_gap_max_s": None, "missing": 0, "invalid": 0,
             "unique_tick_definition": "strict increases within epochs; consecutive duplicates excluded"}
    clock_ok = clock["unit"] == "s"
    brake_ok = adapter.variables.get("Brake", {}).get("raw_unit") == "%"
    previous = last_time = lap = None
    last_session = None
    occurrences = {}
    memory_base = 32 * 1024**2  # YAML nodes, parser scratch, bounded chunks/JSON validation.

    def admit():
        estimate = memory_base + (len(laps) + 1) * (65536 + len(CHANNELS) * 2048) + (len(segments) + 1) * 1024
        if estimate > budget.limits.memory_bytes:
            fail("CAP", "summary_memory_admission")
        return estimate

    peak_estimate = admit()

    def finish(end, boundary=False):
        if lap is None:
            return
        lap["index_end_exclusive"] = end
        lap["complete"] = bool(lap.pop("_start") and boundary and not lap["quality_reasons"])
        if not lap["complete"]:
            lap["quality_reasons"].append("incomplete_lap")
        lap["channels"] = {n: s.result() for n, s in lap["channels"].items()}
        if not brake_ok or not clock_ok:
            for key in ("braking_seconds", "abs_known_braking_seconds", "abs_active_braking_seconds", "unknown_braking_seconds"):
                lap[key] = None
            lap["quality_reasons"].append("duration_units_unavailable")
        laps.append(lap)

    for index, row in adapter.records():
        for n, s in totals.items():
            s.add(n, row)
        t = row.get("SessionTime")
        tvalid = valid("SessionTime", t)
        dt = t - last_time if tvalid and last_time is not None else None
        reason = None
        if not tvalid:
            clock["missing" if "SessionTime" not in row else "invalid"] += 1
            reason = "missing_or_invalid_clock"
        else:
            if clock["first"] is None:
                clock["first"] = t
            clock["last"] = t
            if dt == 0:
                clock["duplicates"] += 1
                reason = "duplicate_clock"
            else:
                clock["unique_ticks"] += 1
            if dt is not None and dt < 0:
                clock["reversals"] += 1
                reason = "reversed_clock"
            if dt is not None and dt > 0:
                clock["positive_gap_max_s"] = max(clock["positive_gap_max_s"] or 0, dt)
                if dt > SETTINGS["maximum_interval_s"]:
                    clock["gaps"] += 1
                    reason = "clock_gap"
        source_lap = int(row["Lap"]) if valid("Lap", row.get("Lap")) else None
        # Session context is independent of interval eligibility. A clock reason
        # clears the adjacent endpoint, but must not erase the next boundary.
        session = row.get("SessionNum") if valid("SessionNum", row.get("SessionNum")) else None
        session_change = index > 0 and session != last_session
        last_session = session
        if session_change:
            reason = "session_number_change"
        if reason or not segments:
            if segments:
                segments[-1]["index_end_exclusive"] = index
            segments.append({"index_start": index, "index_end_exclusive": index + 1,
                             "source_time_start": t if tvalid else None, "reason": reason or "start"})
        segments[-1]["index_end_exclusive"] = index + 1
        old_id = lap["source_lap_id"] if lap else None
        if lap is None or old_id != source_lap or session_change:
            consecutive = lap is not None and old_id is not None and source_lap == old_id + 1 and not reason
            finish(index, consecutive)
            if len(laps) >= budget.limits.laps:
                fail("CAP", "lap_segments")
            occurrences[source_lap] = occurrences.get(source_lap, 0) + 1
            lap = {"source_lap_id": source_lap, "occurrence": occurrences[source_lap],
                   "index_start": index, "source_time_start": t if tvalid else None,
                   "source_time_end": None, "validity_known": False, "_start": consecutive,
                   "channels": {n: Summary() for n in CHANNELS}, "braking_seconds": 0.0,
                   "abs_known_braking_seconds": 0.0, "abs_active_braking_seconds": 0.0,
                   "unknown_braking_seconds": 0.0, "eligible_interval_seconds": 0.0,
                   "unknown_brake_interval_seconds": 0.0, "abs_transition_braking_seconds": 0.0,
                   "quality_reasons": []}
            previous = None
        if reason and reason not in lap["quality_reasons"]:
            lap["quality_reasons"].append(reason)
        for n, s in lap["channels"].items():
            s.add(n, row)
        lap["source_time_end"] = t if tvalid else None
        if clock_ok and not reason and dt is not None and previous is not None and 0 < dt <= SETTINGS["maximum_interval_s"]:
            lap["eligible_interval_seconds"] += dt
            brakes = (previous.get("Brake"), row.get("Brake"))
            if not brake_ok or not all(valid("Brake", b) for b in brakes):
                lap["unknown_brake_interval_seconds"] += dt
            elif all(b > 0 for b in brakes):
                lap["braking_seconds"] += dt
                abs_values = (previous.get("BrakeABSactive"), row.get("BrakeABSactive"))
                if all(valid("BrakeABSactive", a) for a in abs_values):
                    lap["abs_known_braking_seconds"] += dt
                    if all(a == 1 for a in abs_values):
                        lap["abs_active_braking_seconds"] += dt
                    elif abs_values[0] != abs_values[1]:
                        lap["abs_transition_braking_seconds"] += dt
                else:
                    lap["unknown_braking_seconds"] += dt
        previous = row if tvalid and not reason else None
        last_time = t if tvalid else None
        peak_estimate = max(peak_estimate, admit())
    finish(adapter.rows)
    channels = {}
    for name, s in totals.items():
        v = adapter.variables.get(name)
        status = "missing" if not v else ("unsupported_array_or_highrate" if v["count"] != 1 or v["count_as_time"] else "scalar")
        channels[name] = {**(v or {"raw_name": name, "raw_type": None, "raw_unit": None, "count": None, "count_as_time": None}),
                          "support_status": status, **s.result(), "normalization_rule": "raw_no_conversion",
                          "quality_reasons": ([status] if status != "scalar" else []) + (["invalid_samples"] if s.invalid else [])}
        channels[name].pop("offset", None)
        if not v or not v["raw_unit"]:
            channels[name]["quality_reasons"].append("units_unspecified")
        if name == "Clutch":
            channels[name]["clutch_polarity"] = "UNVERIFIED_RAW"
    clock["segments"] = segments
    return {"time": clock, "channels": channels, "laps": laps,
            "estimated_working_bytes": peak_estimate}


def _schema(condition, reason):
    if not condition:
        fail("CONFLICT", "artifact_schema:" + reason)


def _members(value, names, reason):
    _schema(type(value) is dict and set(value) == set(names), reason + "_members")


def _integer(value, low=0, high=2**128 - 1):
    return type(value) is int and low <= value <= high


def _number(value, low=None, high=None, nullable=False):
    if value is None:
        return nullable
    try:
        return (type(value) in (int, float) and math.isfinite(value)
                and (low is None or value >= low) and (high is None or value <= high))
    except OverflowError:
        return False


def _strings(value, allowed):
    return (type(value) is list and all(type(v) is str and v in allowed for v in value)
            and len(set(value)) == len(value))


def _timestamp(value):
    _schema(type(value) is str and len(value) <= 40 and value.endswith("+00:00"), "utc_timestamp")
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        fail("CONFLICT", "artifact_schema:utc_timestamp")
    _schema(stamp.tzinfo is not None and stamp.utcoffset().total_seconds() == 0 and stamp.year >= 1970,
            "utc_timestamp_range")
    return stamp


def _summary_schema(summary, count):
    for key in ("observed", "missing", "invalid", "valid_zero"):
        _schema(_integer(summary[key], 0, count), "summary_count")
    observed = summary["observed"]
    _schema(observed + summary["missing"] + summary["invalid"] == count
            and summary["valid_zero"] <= observed, "summary_denominator")
    values = [summary[k] for k in ("finite_min", "finite_max", "mean")]
    if observed == 0:
        _schema(values == [None, None, None], "empty_summary")
    else:
        _schema(all(_number(v) for v in values), "finite_summary")
        lo, hi, mean = values
        # Allow only floating summation rounding, not a changed scientific rule.
        slack = max(abs(lo), abs(hi), 1) * 1e-12
        _schema(lo <= hi and lo - slack <= mean <= hi + slack, "summary_range")
        if summary["valid_zero"]:
            _schema(lo <= 0 <= hi, "zero_range")


def validate_artifact(value, expected_id=None):
    """Closed versioned schema: no unrecognized/raw/private payload members.

    First-capture identity/stat are structurally validated, never compared to
    a later alias. Content-derived fields are additionally rederived on repeat.
    A content hash is integrity evidence, not a substitute for this schema.
    """
    _members(value, ("evidence", "content_sha256"), "envelope")
    e = value["evidence"]
    key_fields = ("source_sha256", "parser_contract_version", "tool_version", "schema_version", "settings_sha256")
    _members(e, (*key_fields, "derivation_id", "scope", "physics_verified", "control_advice", "source",
                 "time", "channels", "laps", "estimated_working_bytes", "settings", "context_gaps",
                 "limits_and_coverage"), "evidence")
    for key in (*key_fields, "derivation_id"):
        _schema(type(e[key]) is str and 0 < len(e[key]) <= 128, key)
    for v in (e["source_sha256"], e["settings_sha256"], e["derivation_id"], value["content_sha256"]):
        _schema(type(v) is str and re.fullmatch(r"[0-9a-f]{64}", v) is not None, "sha256")
    _schema(e["schema_version"] == SCHEMA_VERSION and e["tool_version"] == TOOL_VERSION
            and e["scope"] == "offline_ibt_evidence" and e["physics_verified"] is False
            and e["control_advice"] is None, "version_scope")
    try:
        content_hash = digest(e)
    except (TypeError, ValueError, OverflowError):
        fail("CONFLICT", "artifact_schema:nonfinite_or_invalid_json_value")
    _schema(content_hash == value["content_sha256"], "content_hash")
    computed = digest({k: e[k] for k in key_fields})
    _schema(computed == e["derivation_id"] and (expected_id is None or computed == expected_id), "derivation")
    # Canonical comparison distinguishes bool from numeric values and tuples
    # from their serialized array representation without accepting new fields.
    _schema(canonical(e["settings"]) == canonical(SETTINGS), "settings")
    _schema(e["context_gaps"] == CONTEXT_GAPS, "context_gaps")
    coverage = e["limits_and_coverage"]
    _members(coverage, ("configured_limits", "bytes_read", "byte_read_scope", "rows_seen", "rows_accepted",
                        "capped", "terminal_reason", "excluded_counts", "started_at", "finished_at"), "coverage")
    limits = coverage["configured_limits"]
    _members(limits, asdict(LIMITS), "limits")
    for k, default in asdict(LIMITS).items():
        _schema((_integer(limits[k], 1, default) if type(default) is int else _number(limits[k], 0, default))
                and limits[k] > 0, "limit_" + k)
    _schema(digest({"settings": e["settings"], "limits": limits}) == e["settings_sha256"], "settings_hash")
    _schema(limits["channels"] >= len(CHANNELS), "channel_admission")
    _schema(_integer(e["estimated_working_bytes"], 1, limits["memory_bytes"]), "working_admission")
    _schema(coverage["byte_read_scope"] == "this_source_hash_decode_verify_before_publication"
            and coverage["capped"] is False and coverage["terminal_reason"] == "COMPLETE", "complete_coverage")
    started, finished = _timestamp(coverage["started_at"]), _timestamp(coverage["finished_at"])
    _schema(started <= finished, "timestamp_order")
    _members(coverage["excluded_counts"], ("non_allowlisted_headers",), "exclusions")
    _schema(_integer(coverage["excluded_counts"]["non_allowlisted_headers"], 0, limits["headers"]), "exclusion_count")
    source = e["source"]
    _members(source, ("sha256", "byte_length", "captured_file_identity", "original_stat", "game", "session_id",
                      "subsession_id", "track_id", "car_id", "layout", "game_build", "tick_rate", "data_offset",
                      "record_stride", "record_count", "snapshot_method", "structural_complete",
                      "game_session_complete", "archived_designation", "stable_stats_ms"), "source")
    _members(source["captured_file_identity"], ("device", "file_id"), "captured_identity")
    _schema(_integer(source["captured_file_identity"]["device"], 0, 2**64 - 1)
            and _integer(source["captured_file_identity"]["file_id"], 1), "captured_identity_types")
    _members(source["original_stat"], ("size", "mtime_ns"), "original_stat")
    _schema(_integer(source["original_stat"]["mtime_ns"], 0, 2**63 - 1), "mtime_ns")
    size, rows, stride = source["byte_length"], source["record_count"], source["record_stride"]
    _schema(_integer(size, 145, min(limits["file_bytes"], limits["total_bytes"]))
            and _integer(rows, 1, limits["rows"]) and _integer(stride, 1, limits["stride"]), "source_dimensions")
    _schema(_integer(source["original_stat"]["size"], 145, limits["file_bytes"])
            and source["original_stat"]["size"] == size, "stat_size")
    _schema(_integer(source["data_offset"], 144, size - 1)
            and source["data_offset"] + rows * stride == size, "record_alignment")
    _schema(_integer(source["tick_rate"], 1, 1000) and source["sha256"] == e["source_sha256"], "source_clock_hash")
    for k in ("session_id", "subsession_id", "track_id"):
        _schema(source[k] is None or _integer(source[k], 0, 2**63 - 1), "numeric_metadata")
    _schema(all(source[k] is None for k in ("car_id", "layout", "game_build")), "unknown_metadata")
    _schema(source["game"] == "iRacing" and source["structural_complete"] is True
            and source["game_session_complete"] == "unknown" and source["archived_designation"] == "explicit_caller"
            and source["snapshot_method"] == "win32_read_share_only_held_through_commit"
            and type(source["stable_stats_ms"]) is int and source["stable_stats_ms"] == 500, "source_provenance")
    _schema(_integer(coverage["bytes_read"], 2 * size, 3 * size), "source_read_coverage")
    _schema(all(_integer(coverage[k], 1, rows) and coverage[k] == rows for k in ("rows_seen", "rows_accepted")), "row_coverage")
    summary_keys = set(Summary.__slots__)
    _members(e["channels"], CHANNELS, "channels")
    quality = {"missing", "unsupported_array_or_highrate", "invalid_samples", "units_unspecified"}
    for name, channel in e["channels"].items():
        members = summary_keys | {"raw_name", "raw_type", "raw_unit", "count", "count_as_time", "support_status",
                                  "normalization_rule", "quality_reasons"}
        if name == "Clutch":
            members.add("clutch_polarity")
        _members(channel, members, "channel")
        _summary_schema(channel, rows)
        _schema(channel["raw_name"] == name and channel["normalization_rule"] == "raw_no_conversion"
                and _strings(channel["quality_reasons"], quality), "channel_metadata")
        status = channel["support_status"]
        _schema(status in ("scalar", "missing", "unsupported_array_or_highrate"), "channel_support")
        if status == "missing":
            _schema(all(channel[k] is None for k in ("raw_type", "raw_unit", "count", "count_as_time")), "missing_channel")
        else:
            _schema(_integer(channel["raw_type"], 0, 5) and _integer(channel["count"], 1, stride)
                    and type(channel["count_as_time"]) is bool and type(channel["raw_unit"]) is str
                    and len(channel["raw_unit"]) <= 32, "raw_channel")
            _schema((channel["count"] == 1 and not channel["count_as_time"]) == (status == "scalar"), "scalar_support")
            _schema(IRSDK_DTYPES[channel["raw_type"]].itemsize * channel["count"] <= stride, "raw_width")
        if status != "scalar":
            _schema(channel["missing"] == rows, "unsupported_summary")
        reasons = ([status] if status != "scalar" else []) + (["invalid_samples"] if channel["invalid"] else [])
        if not channel["raw_unit"]:
            reasons.append("units_unspecified")
        _schema(channel["quality_reasons"] == reasons, "channel_reasons")
        if name == "Clutch":
            _schema(channel["clutch_polarity"] == "UNVERIFIED_RAW", "clutch_polarity")
    clock = e["time"]
    _members(clock, ("channel", "unit", "first", "last", "unique_ticks", "duplicates", "reversals", "gaps",
                     "positive_gap_max_s", "missing", "invalid", "unique_tick_definition", "segments"), "clock")
    _schema(clock["channel"] == "SessionTime" and clock["unit"] == e["channels"]["SessionTime"]["raw_unit"]
            and clock["unique_tick_definition"] == "strict increases within epochs; consecutive duplicates excluded", "clock_metadata")
    for k in ("unique_ticks", "duplicates", "reversals", "gaps", "missing", "invalid"):
        _schema(_integer(clock[k], 0, rows), "clock_count")
    _schema(clock["unique_ticks"] + clock["duplicates"] + clock["missing"] + clock["invalid"] == rows, "clock_denominator")
    _schema(clock["missing"] == e["channels"]["SessionTime"]["missing"]
            and clock["invalid"] == e["channels"]["SessionTime"]["invalid"], "clock_missing_invalid")
    for k in ("first", "last", "positive_gap_max_s"):
        _schema(_number(clock[k], 0, nullable=True), "clock_value")
    _schema((clock["first"] is None) == (clock["unique_ticks"] == 0)
            and (clock["last"] is None) == (clock["unique_ticks"] == 0), "clock_endpoints")
    clock_reasons = {"missing_or_invalid_clock", "duplicate_clock", "reversed_clock", "clock_gap", "session_number_change"}
    segments = clock["segments"]
    _schema(type(segments) is list and 0 < len(segments) <= rows, "clock_segments")
    end = 0
    for segment in segments:
        _members(segment, ("index_start", "index_end_exclusive", "source_time_start", "reason"), "clock_segment")
        _schema(_integer(segment["index_start"], 0, rows - 1) and segment["index_start"] == end
                and _integer(segment["index_end_exclusive"], end + 1, rows), "clock_segment_bounds")
        _schema(type(segment["reason"]) is str and segment["reason"] in clock_reasons | {"start"}
                and _number(segment["source_time_start"], 0, nullable=True), "clock_segment_value")
        end = segment["index_end_exclusive"]
    _schema(end == rows, "clock_segment_coverage")
    laps = e["laps"]
    _schema(type(laps) is list and 0 < len(laps) <= min(rows, limits["laps"]), "laps")
    duration_keys = {"braking_seconds", "abs_known_braking_seconds", "abs_active_braking_seconds", "unknown_braking_seconds"}
    other_seconds = {"eligible_interval_seconds", "unknown_brake_interval_seconds", "abs_transition_braking_seconds"}
    lap_keys = {"source_lap_id", "occurrence", "index_start", "index_end_exclusive", "source_time_start", "source_time_end",
                "complete", "validity_known", "channels", "quality_reasons"} | duration_keys | other_seconds
    end, occurrences = 0, {}
    counts = {n: {k: 0 for k in ("observed", "missing", "invalid", "valid_zero")} for n in CHANNELS}
    for lap in laps:
        _members(lap, lap_keys, "lap")
        _schema(_integer(lap["index_start"], 0, rows - 1) and lap["index_start"] == end
                and _integer(lap["index_end_exclusive"], end + 1, rows), "lap_bounds")
        count = lap["index_end_exclusive"] - end
        end = lap["index_end_exclusive"]
        lap_id = lap["source_lap_id"]
        _schema(lap_id is None or _integer(lap_id), "lap_id")
        occurrences[lap_id] = occurrences.get(lap_id, 0) + 1
        _schema(_integer(lap["occurrence"], 1, len(laps)) and lap["occurrence"] == occurrences[lap_id], "lap_occurrence")
        _schema(type(lap["complete"]) is bool and lap["validity_known"] is False, "lap_validity")
        for k in ("source_time_start", "source_time_end"):
            _schema(_number(lap[k], 0, nullable=True), "lap_time")
        _schema(_strings(lap["quality_reasons"], clock_reasons | {"incomplete_lap", "duration_units_unavailable"}), "lap_reasons")
        _schema(("incomplete_lap" not in lap["quality_reasons"]) == lap["complete"], "lap_completion")
        _members(lap["channels"], CHANNELS, "lap_channels")
        for n, summary in lap["channels"].items():
            _members(summary, summary_keys, "lap_summary")
            _summary_schema(summary, count)
            for k in counts[n]:
                counts[n][k] += summary[k]
        known_units = clock["unit"] == "s" and e["channels"]["Brake"]["raw_unit"] == "%"
        for k in duration_keys:
            _schema(_number(lap[k], 0) if known_units else lap[k] is None, "lap_duration")
        for k in other_seconds:
            _schema(_number(lap[k], 0), "interval_duration")
        eligible = lap["eligible_interval_seconds"]
        _schema(eligible <= max(0, count - 1) * SETTINGS["maximum_interval_s"] + 1e-8
                and lap["unknown_brake_interval_seconds"] <= eligible + 1e-8, "interval_upper_bound")
        if known_units:
            braking, known, active, unknown = (lap[k] for k in ("braking_seconds", "abs_known_braking_seconds", "abs_active_braking_seconds", "unknown_braking_seconds"))
            _schema(braking <= eligible + 1e-8 and abs(braking - known - unknown) <= 1e-8
                    and active + lap["abs_transition_braking_seconds"] <= known + 1e-8, "braking_denominator")
    _schema(end == rows, "lap_coverage")
    for n in CHANNELS:
        _schema(all(counts[n][k] == e["channels"][n][k] for k in counts[n]), "lap_summary_totals")
    return e


class _ArtifactStructure:
    """Bound JSON structure before decoding, including incremental encoding."""
    def __init__(self, code):
        self.code = code
        self.depth = self.tokens = 0
        self.quoted = self.escaped = False

    def feed(self, raw, budget=None):
        for i, byte in enumerate(raw):
            if budget is not None and i % 65536 == 0:
                budget.check("artifact_validate")
            if self.quoted:
                if self.escaped:
                    self.escaped = False
                elif byte == 92:
                    self.escaped = True
                elif byte == 34:
                    self.quoted = False
                continue
            if byte == 34:
                self.quoted = True
            elif byte in (91, 123):
                self.depth += 1
                self.tokens += 1
            elif byte in (93, 125):
                self.depth -= 1
            elif byte in (44, 58):
                self.tokens += 1
            if self.depth > 32 or self.tokens > 300_000:
                fail(self.code, "artifact_structure_limit")


def read_json_bounded(path, budget, *, held=None):
    try:
        path_checked(path, file=True)
    except EvidenceError:
        fail("CONFLICT", "artifact_path_alias")
    with (contextlib.nullcontext(held) if held is not None else win_open(path)) as f:
        f.seek(0)
        n = os.fstat(f.fileno()).st_size
        if n > budget.limits.artifact_bytes:
            fail("CONFLICT", "artifact_size")
        raw = budget.exact(f, n, "artifact_read")
    # Bound nesting/container count before constructing Python objects.
    _ArtifactStructure("CONFLICT").feed(raw, budget)
    try:
        def unique_members(pairs):
            result = {}
            for key, val in pairs:
                if key in result:
                    fail("CONFLICT", "json_duplicate_member")
                result[key] = val
            return result
        return json.loads(raw, parse_constant=lambda _: fail("CONFLICT", "json_nonfinite"),
                          object_pairs_hook=unique_members)
    except (ValueError, RecursionError):
        fail("CONFLICT", "artifact_json")


def publish(output, name, value, invocation, budget, *, check_cancel=True):
    """Same-directory flushed staging + Windows no-replace rename."""
    target = output / name
    stage = output / (".stage-" + invocation + "-" + uuid.uuid4().hex)
    own = None
    try:
        fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_BINARY, 0o600)
        own = identity(os.fstat(fd))
        with os.fdopen(fd, "wb") as f:
            written = 0
            written_hash = hashlib.sha256()
            structure = _ArtifactStructure("CAP")
            encoder = json.JSONEncoder(sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            for piece in encoder.iterencode(value):
                if check_cancel:
                    budget.check("serialize")
                data = piece.encode()
                written += len(data)
                if written > budget.limits.artifact_bytes:
                    fail("CAP", "artifact_bytes")
                # Only our generated bytes are resource caps. Re-reading the
                # held stage below still treats tampering/corruption as conflict.
                structure.feed(data)
                f.write(data)
                written_hash.update(data)
            f.flush()
            os.fsync(f.fileno())
        if check_cancel:
            budget.check("finalize")
            budget.check("serialized")
        # Bind identity before reading, then retain write/delete exclusion
        # through handle-based no-replace rename. Never close-and-reopen.
        with win_open(stage, delete_access=True) as held:
            if identity(os.fstat(held.fileno())) != own or identity(stage.stat()) != own:
                fail("CONFLICT", "staging_identity_mismatch")
            if check_cancel:
                staged = read_json_bounded(stage, budget, held=held)
                if "evidence" in value:
                    validate_artifact(staged, value["evidence"]["derivation_id"])
                if digest(staged) != digest(value):
                    fail("CONFLICT", "staging_content_mismatch")
                budget.check("before_publish")
            else:
                # Terminal receipts bypass a cancelled deadline, but still
                # verify the bounded bytes through the protected commit handle.
                _schema(os.fstat(held.fileno()).st_size == written, "receipt_size")
                observed = hashlib.sha256()
                while data := held.read(budget.limits.read_bytes):
                    observed.update(data)
                _schema(observed.digest() == written_hash.digest(), "receipt_content")
            path_checked(output)
            if os.path.lexists(target):
                fail("CONFLICT", "publication_exists")
            rename_held_file(held, target)
        return target
    finally:
        if own is not None:
            remove_owned_stage(stage, own)


def derive(path, output, invocation, budget, parser_version, admitted_signature, admitted_total):
    budget.file_start = time.monotonic()
    initial_bytes_read = budget.bytes_read
    budget.check("open")
    budget.check("before_source_open")
    with win_open(path) as f:
        initial = os.fstat(f.fileno())
        # The admitted object remains authoritative across both pre-open
        # boundaries. Growth and same-size/mtime replacement cannot reset it.
        if signature(initial) != admitted_signature:
            fail("CHANGED", "admitted_source_identity_or_stat")
        if initial.st_size > budget.limits.file_bytes or admitted_total > budget.limits.total_bytes:
            fail("CAP", "held_source_bytes")
        verify_source(path, f, initial)
        # Supplementary quiescence; the user, not this observation, designated archive.
        until = time.monotonic() + .5
        while time.monotonic() < until:
            budget.check("quiescence")
            time.sleep(min(.025, max(0, until - time.monotonic())))
        verify_source(path, f, initial)
        source_hash = hash_handle(f, budget)
        adapter = BoundedIBTAdapter(f, initial.st_size, budget)
        summary = summarize(adapter, budget)
        verify_source(path, f, initial)
        after_hash = hash_handle(f, budget)
        if after_hash != source_hash:
            fail("CHANGED", "source_hash")
        settings_sha = digest({"settings": SETTINGS, "limits": asdict(budget.limits)})
        key = {"source_sha256": source_hash, "parser_contract_version": parser_version,
               "tool_version": TOOL_VERSION, "schema_version": SCHEMA_VERSION, "settings_sha256": settings_sha}
        derivation = digest(key)
        evidence = {**key, "derivation_id": derivation, "scope": "offline_ibt_evidence",
                    "physics_verified": False, "control_advice": None,
                    "source": {"sha256": source_hash, "byte_length": initial.st_size,
                               "captured_file_identity": identity(initial),
                               "original_stat": {"size": initial.st_size, "mtime_ns": initial.st_mtime_ns},
                               "game": "iRacing", **adapter.meta, "tick_rate": adapter.tick,
                               "data_offset": adapter.offset, "record_stride": adapter.stride,
                               "record_count": adapter.rows, "snapshot_method": "win32_read_share_only_held_through_commit",
                               "structural_complete": True, "game_session_complete": "unknown",
                               "archived_designation": "explicit_caller", "stable_stats_ms": 500},
                    **summary, "settings": SETTINGS,
                    "context_gaps": CONTEXT_GAPS,
                    "limits_and_coverage": {"configured_limits": asdict(budget.limits), "bytes_read": budget.bytes_read - initial_bytes_read,
                                            "byte_read_scope": "this_source_hash_decode_verify_before_publication",
                                            "rows_seen": adapter.rows, "rows_accepted": adapter.rows, "capped": False,
                                            "terminal_reason": "COMPLETE", "excluded_counts": {"non_allowlisted_headers": sum(n not in CHANNELS for n in adapter.variables)},
                                            "started_at": budget.started_at, "finished_at": utc()}}
        envelope = {"evidence": evidence, "content_sha256": digest(evidence)}
        validate_artifact(envelope, derivation)
        artifact = output / (derivation + ".json")
        budget.check("before_commit")
        verify_source(path, f, initial)
        if os.path.lexists(artifact):
            old = validate_artifact(read_json_bounded(artifact, budget), derivation)
            # A valid envelope must also match newly computed measurements/settings.
            for field in ("time", "channels", "laps", "settings", "context_gaps", "source_sha256", "parser_contract_version", "tool_version"):
                if canonical(old[field]) != canonical(evidence[field]):
                    fail("CONFLICT", "artifact_measurement_mismatch")
            # File identities/stats belong to the first captured alias; all
            # content-derived source metadata must still match this derivation.
            content_fields = set(evidence["source"]) - {"captured_file_identity", "original_stat"}
            if any(old["source"].get(k) != evidence["source"][k] for k in content_fields):
                fail("CONFLICT", "artifact_source_metadata_mismatch")
            for field in set(evidence["limits_and_coverage"]) - {"started_at", "finished_at"}:
                if canonical(old["limits_and_coverage"][field]) != canonical(evidence["limits_and_coverage"][field]):
                    fail("CONFLICT", "artifact_coverage_mismatch")
            status = "ALREADY_COMPLETE"
        else:
            publish(output, artifact.name, envelope, invocation, budget)
            status = "COMPLETE"
        return {"status": status, "derivation_id": derivation, "artifact": artifact.name,
                "source_sha256_before": source_hash, "source_sha256_after": after_hash,
                "source_stat_before": evidence["source"]["original_stat"],
                "source_stat_after": {"size": os.fstat(f.fileno()).st_size, "mtime_ns": os.fstat(f.fileno()).st_mtime_ns},
                "source_identity": identity(initial)}


def run(inputs, output_dir, *, archived=False, cancel=None, checkpoint=None,
        limits=LIMITS, parser_version=PARSER_CONTRACT_VERSION):
    """One finite job. Failures return a terminal receipt; no complete partial file.

    A completed earlier file in a multi-input job remains immutable if a later
    file fails. The invocation's status is not COMPLETE in that case.
    """
    invocation = uuid.uuid4().hex
    receipt = {"schema_version": "offline-ibt-invocation/1", "invocation_id": invocation,
               "archived_designation": bool(archived), "configured_limits": asdict(limits),
               "inputs": [], "status": "INVALID", "physics_verified": False,
               "control_advice": None, "started_at": utc(), "bytes_read": 0, "rows_seen": 0,
               "maximum_read_bytes": 0, "maximum_decode_rows": 0}
    budget = None
    try:
        budget = Budget(cancel, checkpoint, limits)
        if os.name != "nt":
            fail("UNSUPPORTED_PLATFORM", "writer_exclusion_requires_windows")
        if not archived:
            fail("INVALID", "explicit_archived_designation_required")
        if not isinstance(inputs, (list, tuple)) or not 0 < len(inputs) <= limits.inputs:
            fail("CAP", "input_count")
        if not isinstance(parser_version, str) or not 0 < len(parser_version) <= 128:
            fail("INVALID", "parser_version")
        paths = [path_checked(x, file=True) for x in inputs]
        output = path_checked(output_dir)
        for p in paths:
            a, b = str(p.parent).casefold(), str(output).casefold()
            try:
                common = os.path.commonpath((a, b))
            except ValueError:  # Different local volumes cannot be ancestors.
                common = None
            if common in (a, b):
                fail("UNSAFE_PATH", "output_source_parent_overlap")
        signatures = [signature(p.stat()) for p in paths]
        if any(s[2] > limits.file_bytes for s in signatures) or sum(s[2] for s in signatures) > limits.total_bytes:
            fail("CAP", "source_bytes")
        # Do not implicitly create arbitrary ancestors or select a private data root.
        if not output.parent.is_dir():
            fail("UNSAFE_PATH", "output_parent_must_exist")
        with directory_guards([output.parent, *(p.parent for p in paths)]):
            output.mkdir(exist_ok=True)
            path_checked(output)
            with directory_guards([output]):
                output_identity = identity(output.stat())
                lock = output / ".offline-ibt.lock"
                try:
                    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_BINARY, 0o600)
                except FileExistsError:
                    fail("BUSY", "output_lock_present_manual_inspection_required")
                own = identity(os.fstat(fd))
                lock_guard = None
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(canonical({"invocation_id": invocation, "pid": os.getpid()}))
                        f.flush()
                        os.fsync(f.fileno())
                    lock_guard = win_open(lock)
                    try:
                        seen = {}
                        for p, sig in zip(paths, signatures):
                            budget.check("admission")
                            if signature(p.stat()) != sig:
                                fail("CHANGED", "preflight_identity_or_stat")
                            row = {"input_alias": str(p), "same_identity_as": seen.get(sig[:2])}
                            seen.setdefault(sig[:2], len(receipt["inputs"]))
                            receipt["inputs"].append(row)
                            row.update(derive(p, output, invocation, budget, parser_version, sig,
                                              sum(s[2] for s in signatures)))
                            if identity(output.stat()) != output_identity:
                                fail("CHANGED", "output_identity")
                        receipt["status"] = "ALREADY_COMPLETE" if all(r["status"] == "ALREADY_COMPLETE" for r in receipt["inputs"]) else "COMPLETE"
                    except EvidenceError as exc:
                        receipt.update(status=exc.code, reason=exc.reason)
                    except KeyboardInterrupt:
                        receipt.update(status="CANCELLED", reason="SIGINT")
                    except (OSError, ValueError, RecursionError) as exc:
                        receipt.update(status="ERROR", reason=type(exc).__name__)
                    receipt.update(finished_at=utc(), bytes_read=budget.bytes_read, rows_seen=budget.rows_seen,
                                   maximum_read_bytes=budget.max_read, maximum_decode_rows=budget.max_batch,
                                   elapsed_seconds=time.monotonic() - budget.start)
                    receipt["capped"] = receipt["status"] == "CAP"
                    receipt["excluded_counts"] = {"unattempted_inputs": len(paths) - len(receipt["inputs"])}
                    if receipt["status"] not in ("COMPLETE", "ALREADY_COMPLETE") and receipt["inputs"]:
                        receipt["inputs"][-1].setdefault("status", receipt["status"])
                    # Terminal receipts are small and must survive a cancelled budget.
                    publish(output, "receipt-" + invocation + ".json", receipt, invocation, budget, check_cancel=False)
                finally:
                    if lock_guard:
                        lock_guard.close()
                    remove_owned_stage(lock, own)
    except EvidenceError as exc:
        receipt.update(status=exc.code, reason=exc.reason)
    except KeyboardInterrupt:
        receipt.update(status="CANCELLED", reason="SIGINT")
    except (OSError, ValueError) as exc:
        receipt.update(status="ERROR", reason=type(exc).__name__)
    receipt.setdefault("finished_at", utc())
    receipt.setdefault("capped", receipt["status"] == "CAP")
    receipt.setdefault("excluded_counts", {"unattempted_inputs": max(0, len(inputs) - len(receipt["inputs"])) if isinstance(inputs, (list, tuple)) else None})
    if budget:
        receipt.update(bytes_read=budget.bytes_read, rows_seen=budget.rows_seen,
                       maximum_read_bytes=budget.max_read, maximum_decode_rows=budget.max_batch)
        receipt.setdefault("elapsed_seconds", time.monotonic() - budget.start)
    return receipt
