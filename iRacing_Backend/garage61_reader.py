"""Garage61 CSV parsing; the caller supplies local metadata lookup."""
from __future__ import annotations
import csv
import copy
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, Optional
import numpy as np
import weakref
from analysis_numeric import round_or_none
from telemetry_types import ExternalReferenceLap


def _web_source_binding(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('Garage61 source link is not eligible')
    before = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    after = path.stat()
    signature = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)
    if signature(before) != signature(after):
        raise ValueError('Garage61 source changed while reading')
    return (str(path.resolve()), *signature(after), digest)


def _web_parsed_binding(lap):
    digest = hashlib.sha256(json.dumps(lap.metadata, sort_keys=True, allow_nan=False).encode('utf-8'))
    for name, values in [('distance_pct', lap.distance_pct), ('sample_time_s', lap.sample_time_s), *sorted(lap.channels.items())]:
        array = np.asarray(values)
        digest.update(name.encode('utf-8'))
        digest.update(str((array.dtype.str, array.shape)).encode('ascii'))
        digest.update(array.tobytes())
    return digest.hexdigest()


def _web_eligibility_binding(path):
    """Worker-only I/O: absence of either sidecar and current catalog membership.

    Keep the catalog file identity/content, even when it contains only other laps.
    A changed or replaced input needs a new issuance, including an observed ABA.
    The application stores its catalog next to exports, one level above live/.
    """
    from garage61_filename import garage61_filename_metadata
    path = Path(path)
    meta = garage61_filename_metadata(path)
    if meta is None:
        raise ValueError('Garage61 web filename identity is missing')
    for sidecar in (path.with_suffix('.meta.json'), Path(str(path)+'.meta.json')):
        try:
            sidecar.lstat()  # Also reject empty, malformed and dangling-link sidecars.
        except FileNotFoundError:
            continue
        raise ValueError('Garage61 sidecar source is not a filename-only web export')
    folders = [path.parent]
    if path.parent.name.casefold() == 'live':
        folders.append(path.parent.parent)
    catalogs = []
    for folder in folders:
        catalog = folder/'garage61_catalog.json'
        try:
            catalog.lstat()
        except FileNotFoundError:
            catalogs.append((str(catalog.resolve()), None))
            continue
        binding = _web_source_binding(catalog)
        payload = json.loads(catalog.read_text(encoding='utf-8'))
        if not isinstance(payload, dict) or binding != _web_source_binding(catalog):
            raise ValueError('Garage61 catalog changed or is invalid')
        laps = payload.get('laps') or {}
        known = {str(key).strip().upper() for key in laps} if isinstance(laps, dict) else set()
        known.update(str(item.get('lap_id', '')).strip().upper()
                     for item in payload.get('items', []) if isinstance(item, dict))
        if meta['lap_id'].strip().upper() in known:
            raise ValueError('Garage61 catalog source is not a filename-only web export')
        catalogs.append(binding)
    return tuple(catalogs)


def _web_metadata_eligible(metadata):
    if (not isinstance(metadata, dict) or 'source_type' in metadata
            or ('metadata_enriched' in metadata and metadata['metadata_enriched'] is not False)
            or ('metadata_source' in metadata and metadata['metadata_source'] != 'CSV_FILENAME_ONLY')):
        raise ValueError('Garage61 parsed metadata is not filename-only web metadata')
    for key in ('game', 'simulator'):
        if key in metadata and str(metadata[key] or '').strip().casefold() not in ('iracing', 'i-racing'):
            raise ValueError('Garage61 source simulator is not verified iRacing')


def _web_metadata_binding(metadata):
    return hashlib.sha256(json.dumps(metadata, sort_keys=True, allow_nan=False).encode('utf-8')).hexdigest()


@dataclass(frozen=True, eq=False)
class _Garage61WebOrigin:
    registration: object = field(repr=False)
    lap: ExternalReferenceLap = field(repr=False)
    source_binding: tuple = field(repr=False)
    parsed_binding: str = field(repr=False)
    track_length_m: float
    quality: dict = field(repr=False)
    eligibility_binding: tuple = field(default=(), repr=False)
    metadata_binding: str = field(default='', repr=False)
    metadata_context: str = field(default='', repr=False)
    schema_version: int = field(default=1, init=False)
    provider: str = field(default='GARAGE61', init=False)
    parser: str = field(default='GARAGE61_CSV_V1', init=False)


class RegisteredGarage61Provider:
    """Explicit application registration, never inferred from a filename or loader metadata.

    Ordinary reader calls do not attest a provider. Only this registered parser
    path can issue a short-lived, source-bound capsule after schema and quality
    checks; dictionaries and copies of capsules cannot impersonate that issuance.
    This is in-process authority, not authentication of a remote download.
    """
    def __init__(self, metadata_lookup):
        self._metadata_lookup = metadata_lookup
        self._registration = object()
        self._issued = weakref.WeakSet()
        self._consumed = weakref.WeakSet()

    def __call__(self, path):
        return Garage61ReferenceReader(path, metadata_lookup=lambda value: copy.deepcopy(self._metadata_lookup(value))).parse()

    def _web_metadata(self, path, eligibility):
        if _web_eligibility_binding(path) != eligibility:
            raise ValueError('Garage61 web eligibility changed before metadata lookup')
        metadata = copy.deepcopy(self._metadata_lookup(path))
        _web_metadata_eligible(metadata)
        if _web_eligibility_binding(path) != eligibility:
            raise ValueError('Garage61 web eligibility changed during metadata lookup')
        return metadata

    def parse_web(self, path, length):
        from overlay_reference_quality import check_csv, check_lap
        eligibility = _web_eligibility_binding(path)
        binding = _web_source_binding(path)
        check_csv(path)
        # The actual reader consumes this checked lookup, with no second CSV parse.
        raw = self._web_metadata(path, eligibility)
        metadata_binding = _web_metadata_binding(raw)
        lap = Garage61ReferenceReader(path, metadata_lookup=lambda value: copy.deepcopy(raw)).parse()
        quality = check_lap(lap, length)
        _web_metadata_eligible(lap.metadata)
        if (binding != _web_source_binding(path) or Path(lap.path).resolve() != Path(path).resolve()
                or metadata_binding != _web_metadata_binding(self._web_metadata(path, eligibility))):
            raise ValueError('Garage61 parsed source changed')
        origin = _Garage61WebOrigin(self._registration, lap, binding, _web_parsed_binding(lap), float(length), quality,
                                   eligibility, metadata_binding, metadata_context=str(Path(path).absolute()))
        self._issued.add(origin)
        return origin

    def _validate(self, origin, path, length, *, consumed=False):
        membership = self._consumed if consumed else self._issued
        if (type(origin) is not _Garage61WebOrigin or origin not in membership
                or origin.registration is not self._registration
                or origin.schema_version != 1 or origin.provider != 'GARAGE61' or origin.parser != 'GARAGE61_CSV_V1'
                or origin.track_length_m != float(length)):
            raise ValueError('Garage61 parser origin is missing, stale or belongs to another source')
        owned_path = Path(origin.source_binding[0])
        caller_path = Path(os.path.abspath(path))
        # Admit the directory entry without following its possibly changed leaf.
        if (caller_path != owned_path
                and caller_path.parent.resolve()/caller_path.name != owned_path):
            raise ValueError('Garage61 parser origin belongs to another source')
        try:
            # Observe the canonical source independently of the caller spelling.
            # Owned source/lap failures spend authority, including through aliases.
            if (origin.source_binding != _web_source_binding(owned_path)
                    or Path(origin.lap.path).resolve() != owned_path
                    or origin.parsed_binding != _web_parsed_binding(origin.lap)):
                raise ValueError('Garage61 bound source or parsed data changed')
            _web_metadata_eligible(origin.lap.metadata)
            # Metadata eligibility belongs to the issuance lookup context.
            # Canonical source observation must not change live-parent catalogs.
            if origin.metadata_binding != _web_metadata_binding(self._web_metadata(Path(origin.metadata_context), origin.eligibility_binding)):
                raise ValueError('Garage61 web metadata association changed')
        except (OSError, ValueError, KeyError, TypeError):
            # Once observed ineligible, this operation cannot recover by deleting a
            # marker or restoring an old input. Only a new issuance may recover.
            self._issued.discard(origin)
            self._consumed.discard(origin)
            raise

    def compatibility_metadata(self, origin, path, length):
        self._validate(origin, path, length)
        metadata = copy.deepcopy(origin.lap.metadata)
        if 'game' not in metadata and 'simulator' not in metadata:
            metadata['game'] = 'iracing'  # The explicit provider registration owns this fact.
        return metadata

    def consume(self, origin, path, length):
        self._validate(origin, path, length)
        self._issued.discard(origin)
        self._consumed.add(origin)
        return origin.lap, dict(origin.quality)

    def validate_publication(self, origin, path, length):
        """Last worker I/O fence, outside the controller condition lock."""
        self._validate(origin, path, length, consumed=True)
        self._consumed.discard(origin)


class Garage61ReferenceReader:
    NUMERIC_CHANNELS = [
        "Speed", "Brake", "Throttle", "RPM", "SteeringWheelAngle", "Gear",
        "Lat", "Lon", "LatAccel", "LongAccel", "VertAccel", "Yaw", "YawRate",
        "PositionType",
    ]
    BOOLEAN_CHANNELS = ["ABSActive", "DRSActive"]

    def __init__(self, path: Path, *, metadata_lookup):
        self.path = path
        self.metadata_lookup = metadata_lookup

    @staticmethod
    def _as_float(value: Any) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return math.nan

    @staticmethod
    def _as_bool(value: Any) -> float:
        normalized = str(value if value is not None else "").strip().casefold()
        if normalized in {"1", "true", "yes", "on"}:
            return 1.0
        if normalized in {"0", "false", "no", "off"}:
            return 0.0
        return math.nan

    def parse(self) -> ExternalReferenceLap:
        metadata = self.metadata_lookup(self.path)
        if metadata is None:
            raise ValueError(
                "Garage61 기본 파일명 형식을 인식할 수 없습니다. 파일명을 변경하지 않은 CSV를 사용하십시오."
            )
        with self.path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fieldnames = set(reader.fieldnames or [])
            required = {"Speed", "LapDistPct", "Brake", "Throttle", "SteeringWheelAngle"}
            missing = sorted(required - fieldnames)
            if missing:
                raise ValueError("Garage61 CSV 필수 채널 누락: " + ", ".join(missing))
            distance: list[float] = []
            data: dict[str, list[float]] = {
                name: []
                for name in self.NUMERIC_CHANNELS + self.BOOLEAN_CHANNELS
                if name in fieldnames
            }
            time_channel = next((name for name in ("SessionTime", "Time", "TimeS", "TimeSeconds") if name in fieldnames), None)
            original_indices: list[float] = []
            original_times: list[float] = []
            original_time_origin: Optional[float] = None
            original_time_origin_known = False
            total_rows = 0
            for original_index, row in enumerate(reader):
                total_rows = original_index + 1
                row_time = self._as_float(row.get(time_channel)) if time_channel else math.nan
                if original_index == 0:
                    original_time_origin_known = math.isfinite(row_time)
                if original_time_origin is None and math.isfinite(row_time):
                    original_time_origin = row_time
                lap_dist = self._as_float(row.get("LapDistPct"))
                if not math.isfinite(lap_dist):
                    continue
                distance.append(lap_dist)
                original_indices.append(float(original_index))
                original_times.append(row_time)
                for name in list(data):
                    if name in self.BOOLEAN_CHANNELS:
                        data[name].append(self._as_bool(row.get(name)))
                    else:
                        data[name].append(self._as_float(row.get(name)))

        if len(distance) < 300:
            raise ValueError("Garage61 CSV 표본 수가 너무 적습니다.")
        dist = np.asarray(distance, dtype=float)
        arrays = {name: np.asarray(values, dtype=float) for name, values in data.items()}
        arrays["_original_sample_index"] = np.asarray(original_indices, dtype=float)
        arrays["_source_time"] = np.asarray(original_times, dtype=float)
        timing_last_index = max(1, total_rows - 1)

        # Garage61 exports can include the first few samples of the next lap.
        # Keep the first full monotonic 0→1 traversal and discard the wrap tail.
        wraps = np.flatnonzero(np.diff(dist) < -0.50)
        if len(wraps):
            stop = int(wraps[0]) + 1
            timing_last_index = max(1, int(arrays["_original_sample_index"][stop - 1]))
            dist = dist[:stop]
            arrays = {name: values[:stop] for name, values in arrays.items()}
        monotonic = np.r_[True, dist[1:] > np.maximum.accumulate(dist[:-1]) + 1e-7]
        dist = dist[monotonic]
        arrays = {name: values[monotonic] for name, values in arrays.items()}

        # The API export includes PositionType. If a small pre/post-lap tail is
        # present, keep the on-track traversal only; never discard the lap when
        # PositionType is absent in an older export.
        position = arrays.get("PositionType")
        if position is not None:
            on_track = np.isfinite(position) & (np.rint(position).astype(int) == 3)
            if np.count_nonzero(on_track) >= 250:
                on_track_dist = dist[on_track]
                if len(on_track_dist) >= 250 and float(np.nanmax(on_track_dist) - np.nanmin(on_track_dist)) >= 0.90:
                    dist = on_track_dist
                    arrays = {name: values[on_track] for name, values in arrays.items()}

        if len(dist) < 250 or float(np.nanmax(dist) - np.nanmin(dist)) < 0.90:
            raise ValueError("Garage61 CSV가 한 바퀴 전체를 포함하지 않습니다.")

        # Garage61 API currently exports Speed in m/s. Keep a defensive unit
        # guard so a future/legacy km/h export cannot silently inflate speeds.
        if "Speed" in arrays:
            finite_speed = arrays["Speed"][np.isfinite(arrays["Speed"])]
            if len(finite_speed):
                p95 = float(np.nanpercentile(finite_speed, 95))
                if 130.0 < p95 < 500.0:
                    arrays["Speed"] = arrays["Speed"] / 3.6
                    metadata["speed_unit_normalized_from"] = "km/h"
                else:
                    metadata["speed_unit_normalized_from"] = "m/s"
                metadata["speed_p95_raw"] = round_or_none(p95, 3)
        metadata["telemetry_sample_count"] = int(len(dist))
        metadata["telemetry_distance_coverage"] = round_or_none(float(np.nanmax(dist) - np.nanmin(dist)), 4)
        metadata["observed_distance_range"] = [round_or_none(float(np.min(dist)), 6), round_or_none(float(np.max(dist)), 6)]
        metadata["channel_numeric_coverage"] = {key: round(float(np.mean(np.isfinite(values))), 4) for key, values in arrays.items() if not key.startswith("_")}

        lap_time_s = float(metadata["lap_time_s"])
        source_times = arrays.pop("_source_time")
        source_indices = arrays.pop("_original_sample_index")
        valid_times = np.isfinite(source_times)
        timing_reasons = []
        if time_channel is None:
            timing_reasons.append("TIMESTAMP_COLUMN_ABSENT")
        elif not np.all(valid_times):
            timing_reasons.append("MISSING_TIMESTAMP")
        if time_channel and not original_time_origin_known:
            timing_reasons.append("TIMESTAMP_ORIGIN_MISSING")
        monotonic_times = np.count_nonzero(valid_times) >= 2 and np.all(np.diff(source_times[valid_times]) > 0)
        if time_channel and np.count_nonzero(valid_times) >= 2 and not monotonic_times:
            timing_reasons.append("NONMONOTONIC_TIMESTAMP")
        if original_time_origin_known and np.all(valid_times) and monotonic_times:
            # Trust elapsed timestamps (in seconds) when consistent with lap duration.
            span = float(source_times[valid_times][-1] - source_times[valid_times][0])
            if 0.8 * lap_time_s <= span <= 1.2 * lap_time_s:
                sample_time = source_times.copy()
                sample_time -= original_time_origin if original_time_origin is not None else source_times[valid_times][0]
                metadata["timing_source"] = time_channel
            else:
                sample_time = source_indices / timing_last_index * lap_time_s
                metadata["timing_source"] = "ORIGINAL_SAMPLE_INDEX"
                timing_reasons.append("TIMESTAMP_SPAN_MISMATCH")
        else:
            sample_time = source_indices / timing_last_index * lap_time_s
            metadata["timing_source"] = "ORIGINAL_SAMPLE_INDEX"
        metadata["timestamp_numeric_coverage"] = round(float(np.mean(valid_times)), 4) if time_channel else None
        metadata["timing_quality"] = ("RECORDED_TIMESTAMPS" if metadata["timing_source"] == time_channel
                                      else "ESTIMATED_FROM_ROW_INDEX")
        metadata["timing_reason_codes"] = timing_reasons
        for name in required - {"LapDistPct"}:
            if np.count_nonzero(np.isfinite(arrays[name])) < 250:
                raise ValueError(f"Garage61 CSV channel {name} has insufficient numeric data")
        # Match IBT channel naming so the existing corner engine can be reused.
        if "ABSActive" in arrays:
            arrays["BrakeABSactive"] = arrays.pop("ABSActive")
        return ExternalReferenceLap(
            path=self.path,
            metadata=metadata,
            distance_pct=dist,
            sample_time_s=sample_time,
            channels=arrays,
        )
