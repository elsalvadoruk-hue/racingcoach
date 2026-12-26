"""Small, independently testable helpers for file discovery and partial coaching."""
import json
import math
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

import numpy as np


OBSERVATION_CONTRACT_VERSION = 'units-validity-support-segment-v1'


def canonical_source(path):
    return os.path.normcase(str(Path(path).resolve()))


def observation_support(required_channels, sample_count, total_count, *, window=None,
                        source_units=None, source_stage=None, reason=None, minimum_coverage=1.0):
    """Describe observed support independently of a metric's value (including zero)."""
    coverage = sample_count / total_count if total_count else 0.0
    available = sample_count > 0 and coverage >= minimum_coverage and reason is None
    return {'observation_contract_version': OBSERVATION_CONTRACT_VERSION,
            'status': 'AVAILABLE' if available else 'UNAVAILABLE',
            'required_channels': list(required_channels), 'source_units': source_units or {},
            'source_stage': source_stage or 'UNKNOWN', 'sample_count': int(sample_count),
            'total_count': int(total_count), 'coverage': float(coverage),
            'window': window, 'reason': None if available else reason or 'INSUFFICIENT_OBSERVED_SUPPORT'}


def channel_provenance(telemetry, names):
    units, stages = {}, {}
    native = (getattr(telemetry, 'metadata', {}) or {}).get('lmu_channel_support', {})
    for name in names:
        header = getattr(telemetry, 'variables', {}).get(name)
        units[name] = getattr(header, 'unit', None) or 'UNKNOWN'
        stages[name] = 'GAME_PROCESSED' if name in ('Brake','Throttle') else 'UNFILTERED' if name in ('BrakeRaw','ThrottleRaw') else 'SDK_CHANNEL'
        for raw, support in native.items():
            if name in support.get('output_channels', []) or raw == name:
                units[name] = support.get('source_unit') or 'UNKNOWN'
                stages[name] = support.get('input_stage') or support.get('sampling') or 'UNKNOWN'
                break
    return {'source_units': units, 'source_stage': stages}


def legacy_observation_view(value):
    """A nonmutating current view; never promote saved numbers to new measurements."""
    if isinstance(value, list):
        return [legacy_observation_view(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: legacy_observation_view(item) for key, item in value.items()}
    phases = result.get('phases')
    if isinstance(phases, dict) and phases.get('observation_contract_version') != OBSERVATION_CONTRACT_VERSION:
        for key in ('approach', 'braking', 'rotation', 'drive', 'straight_after'):
            phases[key] = None
        phases.update(unexplained_s=None, unexplained_reason='LEGACY_UNVERIFIED', support_status='LEGACY_UNVERIFIED')
        result['first_deviation'] = None
    if result.get('issue_type') == 'DATA_GAP' or result.get('measurement_usable') is False:
        if isinstance(result.get('phases'), dict):
            for key in ('approach', 'braking', 'rotation', 'drive', 'straight_after'):
                result['phases'][key] = None
            result['phases'].update(unexplained_s=None, unexplained_reason='DATA_GAP')
        result['first_deviation'] = None
    if 'brake_events' in result or 'steering_work_deg' in result or 'brake_events_median' in result:
        if result.get('observation_contract_version') != OBSERVATION_CONTRACT_VERSION:
            for key in ('brake_events', 'brake_energy_proxy', 'full_throttle_ratio', 'steering_work_deg',
                        'abs_duty_while_braking_pct', 'brake_events_median', 'steering_work_deg_median'):
                if key in result:
                    result[key] = None
            result['support_status'] = 'LEGACY_UNVERIFIED'
    return result


class FileMetadataIndex:
    """Signature-keyed metadata, separate from personal learning records."""

    VERSION = 7  # Recheck stale transient errors and nested WeekendOptions in IBT headers.
    LMU_VERSION = 7  # Declared units and independently observed pit/track validity.

    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            connection.execute("CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, size INTEGER, modified INTEGER, version INTEGER, payload TEXT)")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def get(self, signature):
        with self._connect() as connection:
            row = connection.execute("SELECT payload FROM files WHERE path=? AND size=? AND modified=? AND version=?", (*signature, self._version(signature))).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, signature, payload):
        with self._connect() as connection:
            connection.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)", (*signature, self._version(signature), json.dumps(payload, ensure_ascii=False)))

    def _version(self, signature):
        return max(self.VERSION, self.LMU_VERSION) if Path(signature[0]).suffix.casefold() == '.duckdb' else self.VERSION


class JsonCache:
    """Results worked out from a file, kept on disk so that starting the app again does not redo them.

    Keyed by canonical full source, signature and semantic/parser context.
    It holds derived values only: deleting it costs one slow first look, nothing else.
    """
    VERSION = 2

    def __init__(self, path, limit=4000):
        self.path = Path(path)
        self.limit = limit
        self.lock = threading.RLock()
        self.entries = None

    @staticmethod
    def key(path, *extra):
        stat = Path(path).stat()
        return json.dumps([canonical_source(path), stat.st_size, stat.st_mtime_ns,
                           OBSERVATION_CONTRACT_VERSION, *extra], ensure_ascii=False, default=str)

    def _load(self):
        if self.entries is None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get('version') == 1:
                    # Preserve the old file; a successor uses its own disk namespace.
                    self.path = self.path.with_name(self.path.stem + '.v2' + self.path.suffix)
                    data = json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {}
                valid = isinstance(data, dict) and data.get("version") == self.VERSION and isinstance(data.get("entries"), dict)
                self.entries = data["entries"] if valid else {}
            except (OSError, ValueError):
                self.entries = {}
        return self.entries

    def get(self, key):
        with self.lock:
            value = self._load().get(key)
            return json.loads(json.dumps(value)) if value is not None else None

    def put(self, key, value):
        with self.lock:
            entries = self._load()
            entries.pop(key, None)
            entries[key] = value
            while len(entries) > self.limit:
                entries.pop(next(iter(entries)))
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.path.with_suffix(".tmp")
                temporary.write_text(json.dumps({"version": self.VERSION, "entries": entries}, ensure_ascii=False), encoding="utf-8")
                temporary.replace(self.path)
            except OSError:
                pass                                   # still kept for this run


class CornerDefinitionStore:
    """Keeps automatic corner segments stable across restarts.

    Segment ids are stored with lap history, so the first clean lap that
    defines a car/track/layout must keep defining it. Delete the file to
    re-detect. Unreadable or outdated files are ignored, never repaired.
    """

    VERSION = 1

    def __init__(self, path):
        self.path = Path(path)
        self._items = None
        self._tracks = {}
        self._automatic = self._live_automatic = {}
        self._carried = {}
        self._lock = threading.RLock()
        self._live = ({}, {})
        self.names_version = 0  # one more each time the driver settles the numbers of a track
        self._releases = {}

    def prepare_live(self):
        """Warm the read-only view before starting the SDK reader."""
        with self._lock:
            self._load()

    def _publish_live(self):
        # Writers replace entire layouts. Publish both indexes together only
        # after loading or a successful save, never while replacing the file.
        index = {}
        for key, definitions in self._items.items():
            try:
                identity = json.loads(key)
                if isinstance(identity, list) and len(identity) >= 7:
                    index[str(identity[0]), str(identity[3]), str(identity[6] or '')] = definitions
            except (TypeError, ValueError):
                continue
        self._carried = self._carry_names()
        self._releases = self._same_circuits()
        self._live = index, {**self._carried, **self._tracks}
        self._live_automatic = self._automatic

    def _same_circuits(self):
        """Every other id under which exactly this circuit and layout has been driven, newest first."""
        layouts = {}
        for key, definitions in self._items.items():
            try:
                _, _, _, track_id, _, name, config, _, length = json.loads(key)
                length = float(length)
                if name and str(track_id).isdigit() and math.isfinite(length) and length > 0:
                    layouts.setdefault((name, str(config or '')), {}).setdefault(str(track_id), []).append((length, definitions))
            except (TypeError, ValueError):
                continue
        found = {}
        for (_, config), releases in layouts.items():
            for here, rows in releases.items():
                same = [there for there, others in releases.items() if there != here and any(
                    abs(a - b) <= .001 * a and self._same_corners(mine, {'points': [{'pct': d['apex_pct']} for d in theirs or ()]})
                    for a, mine in rows for b, theirs in others)]
                if same:
                    found[here, config] = tuple(sorted(same, key=int, reverse=True))
        return found

    def releases(self, track_id, track_config):
        """No file access: published together with the live view."""
        return self._releases.get((str(track_id or ''), str(track_config or '')), ())

    def _carry_names(self):
        """Numbers the driver confirmed on an earlier release of exactly the same circuit.

        iRacing gives a rescanned track a new id. Its name, layout and length
        stay, and so does every corner. All of that must agree, and any number
        the driver confirms on the new release itself comes first.
        """
        layouts = {}
        for key, definitions in self._items.items():
            try:
                _, _, _, track_id, _, name, config, _, length = json.loads(key)
                length = float(length)
                if name and str(track_id).isdigit() and math.isfinite(length) and length > 0:
                    layouts.setdefault(self._track_key(track_id, config), []).append(
                        ((name, str(config or '')), length, definitions))
            except (TypeError, ValueError):
                continue
        carried = {}
        for key, cars in layouts.items():
            if key in self._tracks:
                continue
            found = []
            for other, saved in self._tracks.items():
                lengths = [abs(there[1] - here[1]) / here[1] for there in layouts.get(other, ()) for here in cars
                           if there[0] == here[0]]
                if (saved.get('confirmed') and lengths and max(lengths) <= .001
                        and any(self._same_corners(definitions, saved) for _, _, definitions in cars)):
                    found.append((max(lengths), other, saved))
            if len(found) == 1:  # two earlier releases with their own numbers leave no single answer
                carried[key] = {**found[0][2], 'carried_from': found[0][1]}
        return carried

    @staticmethod
    def _same_corners(definitions, saved):
        """Nearly every confirmed corner is still there, and its slowest point has not moved."""
        points = [p['pct'] for p in saved.get('points') or []]
        if len(points) < 5 or not definitions:
            return False
        inside = sum(any(d['entry_pct'] - .004 <= p <= d['exit_pct'] + .004 for d in definitions) for p in points)
        moved = sorted(min(abs(d['apex_pct'] - p) for d in definitions) for p in points)
        return inside >= .8 * len(points) and moved[len(moved) // 2] <= .004

    def live_segments(self, car_id, track_id, track_config):
        """No file access or writer lock while telemetry owns the live lock."""
        index, tracks = self._live
        if not car_id or not track_id:
            return None, {}
        definitions = index.get((str(car_id), str(track_id), str(track_config or '')))
        saved = tracks.get(self._track_key(track_id, track_config))
        return definitions, self._names_for(definitions or [], saved)

    def find(self, car_id, track_id, track_config):
        """Definitions for the car on track now; the live SDK has no file-style identity."""
        if not car_id or not track_id:
            return None
        with self._lock:
            for key, definitions in reversed(list(self._load().items())):
                identity = json.loads(key)
                if (str(identity[0]), str(identity[3]), str(identity[6] or '')) == (str(car_id), str(track_id), str(track_config or '')):
                    return definitions
        return None

    @staticmethod
    def _key(identity):
        return json.dumps(list(identity), ensure_ascii=False)

    def _load(self, *, for_update=False):
        if self._items is None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data.get("version") != self.VERSION:
                    raise ValueError("코너 정의 파일 버전을 확인하세요.")
                self._items, self._tracks = dict(data["items"]), dict(data.get("tracks") or {})
                automatic = data.get("automatic")
                self._automatic = dict(automatic) if isinstance(automatic, dict) else {}
            except FileNotFoundError:
                self._items, self._tracks = {}, {}
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                if for_update:
                    raise
                return {}  # Retry the original on the next read, especially before a write.
            self._publish_live()
        return self._items

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        data = {"version": self.VERSION, "items": self._items, "tracks": self._tracks}
        if self._automatic:
            data["automatic"] = self._automatic
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.path)
        self._publish_live()

    # Confirmed turn numbers and names belong to the layout, not to one car: they are
    # kept as positions on the lap and laid over whatever segments a car produced.
    @staticmethod
    def _track_key(track_id, track_config):
        return json.dumps([str(track_id or ""), str(track_config or "")], ensure_ascii=False)

    def track_names(self, track_id, track_config):
        with self._lock:
            self._load()
            key = self._track_key(track_id, track_config)
            return (self._tracks.get(key) or self._carried.get(key)) if track_id else None

    def set_track_names(self, track_id, track_config, points, *, only_new=False):
        if not track_id:
            raise ValueError("트랙 ID가 없어 코너 번호를 저장할 수 없습니다.")
        with self._lock:
            self._load(for_update=True)
            previous = self._tracks
            if only_new and self._track_key(track_id, track_config) in {**self._carried, **previous}:
                return False
            self._tracks = previous.copy()
            self._tracks[self._track_key(track_id, track_config)] = {"confirmed": True, "points": points}
            try:
                self._save()
            except Exception:
                self._tracks = previous
                raise
            self.names_version += 1

    def automatic_points(self, track_id, track_config):
        """Numbers read off the official map without the driver. No file access; never shown as confirmed."""
        return self._live_automatic.get(self._track_key(track_id, track_config)) or []

    def confirmed(self, track_id, track_config):
        """Has the driver settled the numbers of this layout, be it by leaving them empty? No file access."""
        return bool((self._live[1].get(self._track_key(track_id, track_config)) or {}).get("confirmed"))

    def set_automatic(self, track_id, track_config, points):
        with self._lock:
            self._load(for_update=True)
            previous = self._automatic
            self._automatic = {**previous, self._track_key(track_id, track_config): points}
            try:
                self._save()
            except Exception:
                self._automatic = previous
                raise

    def names_for(self, definitions, track_id, track_config):
        """{segment id: {number, name, spoken}} from the confirmed positions, or {} when nothing is confirmed."""
        return self._names_for(definitions, self.track_names(track_id, track_config))

    @staticmethod
    def _names_for(definitions, saved):
        if not saved or not saved.get("confirmed"):
            return {}
        names = {}
        for point in saved.get("points") or []:
            inside = [d for d in definitions if d["entry_pct"] - .004 <= point["pct"] <= d["exit_pct"] + .004]
            if inside:
                segment = min(inside, key=lambda d: abs(d["apex_pct"] - point["pct"]))
                names.setdefault(segment["id"], {key: point.get(key) for key in ("number", "name", "spoken")})
        return names

    def get(self, identity):
        with self._lock:
            return self._load().get(self._key(identity))

    def put(self, identity, definitions):
        with self._lock:
            items = self._load(for_update=True)
            if self._key(identity) in items:
                return
            key = self._key(identity)
            items[key] = definitions
            try:
                self._save()
            except Exception:
                del items[key]
                raise


def _native_clean_interval_support(metadata):
    """Validate exact native pit classifications once, without changing evidence."""
    support = metadata.get('lmu_pit_interval_support')
    if not isinstance(support, dict):
        return None
    if (type(support.get('schema_version')) is not int or support['schema_version'] != 1
            or support.get('policy') != 'NATIVE_HELD_INTERVALS_V1'
            or support.get('source_name') != 'In Pits' or support.get('time_unit') != 's'
            or support.get('interval_semantics') != '[start,end)'):
        return None

    def bounds(value):
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            return None
        if any(type(item) not in (int, float) for item in value):
            return None
        try:
            a, b = map(float, value)
        except (OverflowError, ValueError):
            return None
        return (a, b) if np.isfinite(a) and np.isfinite(b) and a < b else None

    coverage = bounds(support.get('coverage_s'))
    if coverage is None:
        return None
    classifications = []
    for field in ('unknown_intervals_s', 'pit_intervals_s'):
        raw = support.get(field)
        if not isinstance(raw, (list, tuple)):
            return None
        intervals = []
        for value in raw:
            pair = bounds(value)
            if (pair is None or pair[0] < coverage[0] or pair[1] > coverage[1]
                    or (intervals and pair[0] < intervals[-1][1])):
                return None
            intervals.append(pair)
        classifications.append(intervals)
    # Merge the two sorted classes in linear time; overlapping classes contradict.
    unknown, pit = classifications
    merged, i, j = [], 0, 0
    while i < len(unknown) or j < len(pit):
        if j == len(pit) or (i < len(unknown) and unknown[i][0] <= pit[j][0]):
            pair = unknown[i]
            i += 1
        else:
            pair = pit[j]
            j += 1
        if merged and pair[0] < merged[-1][1]:
            return None
        merged.append(pair)
    return coverage, merged


def clean_segment_context(telemetry):
    """Retain measured safe windows without promoting an invalid lap to VALID.

    Unknown pit/on-track state fails closed. Incidents and recording gaps are
    buffered before selecting windows. Lap time is deliberately never inferred.
    """
    channels = getattr(telemetry, "channels", {})
    required = {"SessionTime", "LapDistPct", "Speed", "PlayerTrackSurface", "OnPitRoad"}
    empty = {"status": "UNAVAILABLE", "segments": [], "lap_windows": {}, "coaching_ready": False, "official_laps_added": 0}
    if not required.issubset(channels):
        return {**empty, "reason": "안전한 정상 구간을 확인할 채널이 부족합니다."}
    metadata = getattr(telemetry, "metadata", {}) or {}
    native_safe = None
    if str(metadata.get('game') or '').lower() == 'lmu':
        native = _native_clean_interval_support(metadata)
        if native is None:
            return {**empty, "reason_code": "LMU_NATIVE_PIT_INTERVAL_SUPPORT_UNAVAILABLE",
                    "reason": "LMU 원천 피트 구간의 관측 범위를 확인할 수 없습니다."}
        coverage, intervals = native
        source_time = np.asarray(channels['SessionTime'], dtype=float)
        native_safe = np.isfinite(source_time) & (source_time >= coverage[0]) & (source_time < coverage[1])
        if intervals:
            # Exact half-open exclusions, buffered once. Sorted ends increase even
            # when expanded intervals overlap, so the latest start has the last end.
            starts = np.asarray([a - 1.5 for a, b in intervals])
            ends = np.asarray([b + 1.5 for a, b in intervals])
            covering = np.searchsorted(starts, source_time, side='right') - 1
            native_safe &= (covering < 0) | (source_time >= ends[np.maximum(covering, 0)])
    track_length = float((getattr(telemetry, "metadata", {}) or {}).get("track_length_m") or 1000)
    windows, segments = {}, []
    for lap in telemetry.laps:
        if lap.valid:
            continue
        start, stop = lap.start_idx, lap.end_idx + 1
        time = np.asarray(channels["SessionTime"][start:stop], dtype=float)
        distance = np.asarray(channels["LapDistPct"][start:stop], dtype=float)
        speed = np.asarray(channels["Speed"][start:stop], dtype=float)
        on_track = np.asarray(channels["PlayerTrackSurface"][start:stop], dtype=float)
        pit = np.asarray(channels["OnPitRoad"][start:stop], dtype=float)
        safe = np.isfinite(time) & np.isfinite(distance) & np.isfinite(speed) & np.isfinite(on_track) & np.isfinite(pit)
        safe &= (on_track == 3) & (pit == 0) & (speed >= 4) & (distance >= 0) & (distance <= 1)
        connected = channels.get("IsOnTrack")
        if connected is not None:
            safe &= np.asarray(connected[start:stop], dtype=float) > 0
        incidents = channels.get("PlayerIncidents")
        if incidents is not None:
            counts = np.asarray(incidents[start:stop], dtype=float)
            safe[1:][np.diff(counts) > 0] = False
        if len(time) < 2:
            continue
        jumps = (np.diff(time) <= 0) | (np.diff(time) > .5) | (np.diff(distance) < -1e-5) | (np.diff(distance) * track_length > 80)
        safe[1:][jumps] = False
        safe[:-1][jumps] = False
        yaw = channels.get("YawRate")
        if yaw is not None:
            values = np.asarray(yaw[start:stop], dtype=float)
            safe &= np.isfinite(values) & (np.abs(values) <= 3)
        # Only use a monotonic recording clock for time-based incident padding.
        if not np.all(np.isfinite(time)) or np.any(np.diff(time) <= 0):
            continue
        incident = np.flatnonzero(~safe)
        if len(incident):
            changes = np.zeros(len(safe) + 1, dtype=int)
            left = np.searchsorted(time, time[incident] - 1.5, side="left")
            right = np.searchsorted(time, time[incident] + 1.5, side="right")
            np.add.at(changes, left, 1)
            np.add.at(changes, right, -1)
            safe &= np.cumsum(changes[:-1]) == 0
        # Apply native support after point-incident padding; never pad this mask again.
        if native_safe is not None:
            safe &= native_safe[start:stop]
        edges = np.diff(np.r_[False, safe, False].astype(int))
        for left, right in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
            last = right - 1
            length = (distance[last] - distance[left]) * track_length
            duration = time[last] - time[left]
            if duration < 4 or length < 100:
                continue
            item = {"lap_number": lap.lap_number, "original_status": lap.status,
                    "start_idx": int(start + left), "end_idx": int(start + last),
                    "start_pct": float(distance[left]), "end_pct": float(distance[last]),
                    "distance_m": round(float(length), 1), "duration_s": round(float(duration), 2),
                    "scope": "COACHING_ONLY", "official_valid_lap": False}
            segments.append(item)
            windows.setdefault(lap.lap_number, []).append(item)
    return {"status": "AVAILABLE" if segments else "UNAVAILABLE", "segments": segments,
            "lap_windows": windows, "coaching_ready": bool(segments), "official_laps_added": 0,
            "reason": "정상 구간은 코칭과 탐색에만 사용하며 공식 랩 페이스와 A/B 표본에는 포함하지 않습니다."}


def mask_grid_to_clean_windows(grid, windows):
    output = dict(grid)
    distance = grid["distance_pct"]
    mask = np.zeros(len(distance), dtype=bool)
    for window in windows:
        mask |= (distance >= window["start_pct"]) & (distance <= window["end_pct"])
    for key, value in grid.items():
        if isinstance(value, np.ndarray) and key != "distance_pct" and not key.startswith("_"):
            output[key] = np.where(mask, value, np.nan)
    output["_coverage"] = mask & np.asarray(grid.get("_coverage", np.ones(len(mask), dtype=bool)))
    output["_channel_support"] = {key: np.isfinite(value) for key, value in output.items()
                                  if isinstance(value, np.ndarray) and key != "distance_pct" and not key.startswith("_")}
    return output


ENDURANCE_RACE_S = 3600   # a race of an hour or more is analysed as endurance (the driver's rule)


def session_context(session_info):
    """Which session of the event this file was recorded in, with its length.

    The header lists every session of the event as it stood when recording began:
    sessions already run are marked official, so the first one that is not is the
    session being driven. Nothing is returned for a header without that list.
    """
    sessions = ((session_info or {}).get('SessionInfo') or {}).get('Sessions') if isinstance(session_info, dict) else None
    sessions = [s for s in sessions or [] if isinstance(s, dict)]
    if not sessions:
        return {'session_type': None, 'session_duration_s': None, 'session_laps_limit': None}
    current = next((s for s in sessions if not _number(s.get('ResultsOfficial'))), sessions[-1])

    def limit(value):
        number = _number(str(value).split()[0]) if value is not None and str(value).strip() else None
        return number if number is not None and 0 < number < 7 * 86400 else None
    return {'session_type': str(current.get('SessionType') or '').strip() or None,
            'session_duration_s': limit(current.get('SessionTime')), 'session_laps_limit': limit(current.get('SessionLaps'))}


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def suggested_session_mode(session_type, duration_s=None, laps_limit=None, lap_time_s=None):
    """The analysis mode a file starts in. The driver can still change it; a stored choice always wins.

    Qualifying -> QUALIFYING. A race of an hour or more -> ENDURANCE, a shorter one and
    every practice or test -> BASELINE_3LAP. A lap-limited race is timed by the car's
    estimated lap. An unknown session type suggests nothing.
    """
    kind = str(session_type or '').lower()
    if not kind:
        return None
    if 'qual' in kind:
        return 'QUALIFYING'
    if 'race' in kind:
        if not duration_s or duration_s >= 86400:
            duration_s = laps_limit * lap_time_s if laps_limit and lap_time_s else None
        return 'ENDURANCE' if duration_s and duration_s >= ENDURANCE_RACE_S else 'BASELINE_3LAP'
    return 'BASELINE_3LAP'
