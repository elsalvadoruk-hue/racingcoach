"""Finite archived signal diagnostics. No live reader, routes or application imports.

JSONL accepts archived LIFECYCLE/SNAPSHOT rows and paired-boundary-v1 records.
JSON accepts exactly one paired-boundary-v1 object (bounded to one line budget).
The latter declares raw/status boundaries, each with run_id, source_tick,
clock_id, source_time_s and signals: {name: {value, unit}}. provenance is
archived_capture or synthetic. Pairing checks identity, never physical truth.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager, ExitStack
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import time
import uuid

try:
    from .live_input_channels import valid_bool_flag, valid_clutch, valid_rpm, valid_wheel_rotation_radps
except ImportError:
    from live_input_channels import valid_bool_flag, valid_clutch, valid_rpm, valid_wheel_rotation_radps

VERSION = 'b4-1'
SCHEMA = 'offline-signal-diagnostics-v1'
MAX_SOURCE_TICK = (1 << 64) - 1
MIB = 1024 * 1024
WHEELS = ('LF', 'RF', 'LR', 'RR')
# Named archival units are schema declarations, not physical calibration.
SPECS = {
    'engine_rpm': ('rpm', 'rpm'), 'clutch_ratio': ('ratio', 'clutch'),
    'tc_active': ('bool', 'flag'), 'abs_active': ('bool', 'flag'),
    'speed_mps': ('m/s', 'number'), 'rotation_radps': ('rad/s', 'rotation'),
    'load_n': ('N', 'nonnegative'), 'sliding_patch_fraction': ('ratio', 'clutch'),
    'longitudinal_ground_mps': ('m/s', 'number'),
    'longitudinal_patch_mps': ('m/s', 'number'), 'contact': ('bool', 'flag'),
}
BASE = ('engine_rpm', 'clutch_ratio', 'tc_active', 'abs_active', 'speed_mps')
WHEEL_FIELDS = ('rotation_radps', 'load_n', 'sliding_patch_fraction',
                'longitudinal_ground_mps', 'longitudinal_patch_mps', 'contact')


@dataclass(frozen=True)
class Limits:
    max_bytes: int = 128 * MIB
    max_rows: int = 100_000
    max_line_bytes: int = MIB
    max_depth: int = 32
    deadline_seconds: float = 120.0
    max_samples: int = 12
    gap_seconds: float = 0.5

    def __post_init__(self):
        bounds = {'max_bytes': 256*MIB, 'max_rows': 200_000, 'max_line_bytes': MIB,
                  'max_depth': 64, 'max_samples': 100}
        for name, cap in bounds.items():
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= cap:
                raise ValueError(f'{name} must be an integer in [1, {cap}]')
        for name, cap in (('deadline_seconds', 600), ('gap_seconds', 60)):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= cap:
                raise ValueError(f'{name} must be finite in (0, {cap}]')


class StopScan(Exception):
    pass


class Budget:
    def __init__(self, limits, cancel=None, clock=time.monotonic):
        self.clock, self.cancel = clock, cancel
        self.start = clock()
        self.end = self.start + limits.deadline_seconds

    def check(self):
        if self.cancel and self.cancel():
            raise StopScan('cancelled')
        if self.clock() >= self.end:
            raise StopScan('deadline')


def _finite(value):
    if type(value) not in (int, float):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _small(value):
    if value is None or type(value) is bool:
        return value
    if type(value) is int:
        # Bounded diagnostic integers stay exact; huge rejected values stay absent.
        return value if -MAX_SOURCE_TICK <= value <= MAX_SOURCE_TICK else None
    if type(value) is float:
        return _finite(value)
    # Invalid arbitrary strings/containers are not copied into evidence.
    return None


def _source_tick(value):
    """Exact unsigned 64-bit imported identity, never a physical float."""
    return value if type(value) is int and 0 <= value <= MAX_SOURCE_TICK else None


def _id(value):
    return value if isinstance(value, str) and 0 < len(value) <= 128 else None


def _strict_json(blob, depth_limit):
    # Scan nesting before json.loads: even ignored records get this protection.
    depth = 0
    quoted = escaped = False
    for char in blob.decode('utf-8-sig'):
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '[{':
            depth += 1
            if depth > depth_limit:
                raise ValueError('depth_limit')
        elif char in ']}':
            depth -= 1

    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError('duplicate_json_key')
            out[key] = value
        return out

    def constant(_):
        raise ValueError('nonfinite_json_constant')

    return json.loads(blob, object_pairs_hook=pairs, parse_constant=constant)


def normalize(name, raw, unit):
    """Normalize only declared units; preserve valid zero and unknown polarity."""
    expected, kind = SPECS[name]
    findings = []
    if unit is None:
        findings.append('unit_missing')
    elif unit != expected and (unit, expected) not in (('km/h', 'm/s'), ('rpm', 'rad/s'), ('percent', 'ratio')):
        findings.append('unit_unknown_or_incompatible')
    numeric = _finite(raw)
    converted = raw
    if numeric is not None:
        if (unit, expected) == ('km/h', 'm/s'):
            converted = numeric / 3.6
        elif (unit, expected) == ('rpm', 'rad/s'):
            converted = numeric * 2 * math.pi / 60
        elif (unit, expected) == ('percent', 'ratio'):
            converted = numeric / 100
    validators = {'rpm': valid_rpm, 'clutch': valid_clutch, 'flag': valid_bool_flag,
                  'rotation': valid_wheel_rotation_radps, 'number': _finite,
                  'nonnegative': lambda v: _finite(v) if _finite(v) is not None and _finite(v) >= 0 else None}
    value = validators[kind](converted)
    state = 'missing' if raw is None else 'invalid' if value is None else 'valid'
    if findings:
        value = None
        if state == 'valid':
            state = 'unit_unverified'
    if name == 'clutch_ratio':
        findings.append('clutch_polarity_unverified')
    if name == 'rotation_radps':
        findings.append('rotation_sign_unverified')
    if name in ('longitudinal_ground_mps', 'longitudinal_patch_mps'):
        findings.append('axis_polarity_unverified')
    if name in ('load_n', 'sliding_patch_fraction', 'contact') and raw == 0:
        findings.append('zero_contact_or_load_unconfirmed')
    return {'raw_type': type(raw).__name__, 'raw_value': _small(raw), 'raw_unit': unit if isinstance(unit, str) and len(unit) < 32 else None,
            'state': state, 'normalized_value': value, 'normalized_unit': expected,
            'rule_version': VERSION, 'findings': findings}


def _stats():
    return {'observations': 0, 'valid': 0, 'missing': 0, 'invalid': 0, 'unit_unverified': 0,
            'true': 0, 'false': 0, 'valid_zero': 0, 'min': None, 'max': None}


class Analyzer:
    def __init__(self, limits):
        self.limits = limits
        self.counts, self.findings, self.comparisons = Counter(), Counter(), Counter()
        self.channels, self.samples = {}, []
        self.clock = {'observations': 0, 'missing': 0, 'duplicates': 0, 'reversals': 0,
                      'gaps': 0, 'max_positive_gap_s': None, 'segments': 0}
        self.previous = None
        self.profile, self.payload = 'standard', None

    def timepoint(self, run, clock_id, value):
        self.clock['observations'] += 1
        stamp = _finite(value)
        if not run or not clock_id or stamp is None or stamp < 0:
            self.clock['missing'] += 1
            self.findings['source_clock_or_run_missing'] += 1
            self.previous = None
            return
        if self.previous is None or self.previous[:2] != (run, clock_id):
            self.clock['segments'] += 1
        else:
            delta = stamp - self.previous[2]
            if delta == 0:
                self.clock['duplicates'] += 1
            elif delta < 0:
                self.clock['reversals'] += 1
                self.clock['segments'] += 1
            else:
                self.clock['max_positive_gap_s'] = max(self.clock['max_positive_gap_s'] or 0, delta)
                if delta > self.limits.gap_seconds:
                    self.clock['gaps'] += 1
                    self.clock['segments'] += 1
        self.previous = (run, clock_id, stamp)

    def signal(self, key, name, raw, unit, sample, status=None, compare=False, *, raw_present=True):
        value = normalize(name, raw, unit)
        if not raw_present:
            # No declaration exists to audit when the whole raw field is absent.
            value['findings'].remove('unit_missing')
        value['raw_field'] = key
        value['unit_provenance'] = ('journal_schema_3_named_channel' if sample['source_kind'] == 'archived_journal'
                                    else 'imported_declaration_unverified')
        self.findings.update(value['findings'])
        stats = self.channels.setdefault(key, _stats())
        stats['observations'] += 1
        stats[value['state']] += 1
        clean = value['normalized_value']
        if clean is not None:
            if type(clean) is bool:
                stats['true' if clean else 'false'] += 1
            else:
                stats['valid_zero'] += int(clean == 0)
                stats['min'] = clean if stats['min'] is None else min(stats['min'], clean)
                stats['max'] = clean if stats['max'] is None else max(stats['max'], clean)
        if compare or isinstance(status, dict):
            if not isinstance(status, dict):
                self.findings['status_field_missing'] += 1
            else:
                other = normalize(name, status.get('value'), status.get('unit'))
                value['recorded_status'] = {'field': key, 'raw_value': _small(status.get('value')),
                                            'raw_unit': other['raw_unit'], 'state': other['state'],
                                            'normalized_value': other['normalized_value']}
                self.findings.update('status_' + f for f in other['findings'])
                right = other['normalized_value']
                if not compare or clean is None or right is None:
                    value['comparison_result'] = 'unavailable'
                else:
                    match = clean == right if type(clean) is bool else math.isclose(clean, right, rel_tol=1e-9, abs_tol=1e-9)
                    value['comparison_result'] = 'equal' if match else 'mismatch'
                    if not match:
                        self.findings['boundary_value_mismatch'] += 1
        sample['signals'][key] = value

    def record(self, row, row_number):
        if not isinstance(row, dict):
            raise ValueError('record_not_object')
        if row.get('schema') == 'paired-boundary-v1':
            self.paired(row, row_number)
            return
        kind = row.get('type')
        if kind == 'LIFECYCLE':
            self.counts['lifecycle'] += 1
            if row.get('reason_code') == 'STARTED':
                profile = row.get('capture_profile', 'standard')
                payload = row.get('capture_payload')
                if profile not in ('standard', 'slip-test') or payload not in (None, 'slip-source-v2'):
                    raise ValueError('unsupported_journal_schema')
                self.profile, self.payload = profile, payload
            return
        if kind != 'SNAPSHOT':
            self.counts['ignored'] += 1
            return
        if type(row.get('schema_version')) is not int or row['schema_version'] != 3:
            raise ValueError('unsupported_journal_schema')
        snap = row.get('snapshot')
        if not isinstance(snap, dict):
            raise ValueError('snapshot_not_object')
        self.counts['snapshots'] += 1
        self.comparisons['synthetic_normalization_of_archived_raw'] += 1
        self.findings['recorded_status_boundary_missing'] += 1
        run = _id(snap.get('session_key'))
        stamp = snap.get('telemetry_et')
        self.timepoint(run, 'telemetry_et', stamp)
        sample = {'row': row_number, 'source_kind': 'archived_journal', 'source_schema': row.get('schema_version'),
                  'profile': self.profile, 'capture_payload': self.payload, 'run_id': run,
                  'clock_id': 'telemetry_et', 'source_time_s': _small(stamp),
                  'source_tick': None, 'comparison_kind': 'synthetic_normalization_of_archived_raw', 'signals': {}}
        for name in BASE:
            self.signal(name, name, snap.get(name), SPECS[name][0], sample)
        self.findings['source_tick_missing'] += 1
        obs = snap.get('slip_observation')
        obs = obs if isinstance(obs, dict) else {}
        wheels = obs.get('wheels', snap.get('wheels'))
        mapped = {}
        if isinstance(wheels, list):
            for wheel in wheels[:4]:
                if not isinstance(wheel, dict):
                    continue
                pos = wheel.get('position')
                # The two named journal contracts are explicit. No value1..4 mapping.
                pos = {'FL': 'LF', 'FR': 'RF', 'RL': 'LR'}.get(pos, pos) if isinstance(pos, str) else None
                if pos in WHEELS and pos not in mapped:
                    mapped[pos] = wheel
                else:
                    self.findings['wheel_mapping_unknown_or_duplicate'] += 1
        if len(mapped) != 4:
            self.findings['wheel_mapping_incomplete'] += 1
        for pos in WHEELS:
            for name in WHEEL_FIELDS:
                wheel = mapped.get(pos, {})
                key = pos + '.' + name
                self.signal(key, name, wheel.get(name), SPECS[name][0], sample)
                prefix = 'slip_observation.' if obs else ''
                original_position = wheel.get('position')
                sample['signals'][key]['raw_field'] = prefix + f'wheels[position={original_position if isinstance(original_position, str) else "missing"}].{name}'
                sample['signals'][key]['archived_boundary'] = {
                    'source': _id(obs.get('source')) if obs else 'journal_snapshot',
                    'schema': _small(obs.get('source_contract_version')) if obs else 3,
                    'run_id': _id(obs.get('source_session_key')) if obs else run,
                    'clock_id': 'wheel.timestamp_s' if obs else 'telemetry_et',
                    'source_time_s': _small(wheel.get('timestamp_s')) if obs else _small(stamp),
                    'source_tick': None,
                    'snapshot_pair_verified': False,
                }
        if obs:
            self.findings['slip_to_snapshot_run_association_unverified'] += 1
        self.keep(sample)

    def paired(self, row, row_number):
        raw, status = row.get('raw'), row.get('status')
        if not isinstance(raw, dict) or not isinstance(raw.get('signals'), dict):
            raise ValueError('paired_raw_signals_required')
        if status is not None and (not isinstance(status, dict) or not isinstance(status.get('signals'), dict)):
            raise ValueError('paired_status_signals_invalid')
        provenance = row.get('provenance')
        if provenance not in ('archived_capture', 'synthetic'):
            raise ValueError('paired_provenance_required')
        signals = raw['signals']
        status_signals = status['signals'] if status is not None else {}
        keys = set(BASE) | set(signals) | set(status_signals)
        if len(signals) > 64 or len(status_signals) > 64 or len(keys) > 64:
            raise ValueError('signal_count_limit')
        for boundary in (raw, status):
            if boundary and any(not isinstance(entry, dict) for entry in boundary['signals'].values()):
                raise ValueError('signal_entry_not_object')
        reasons = []
        if status is None:
            reasons.append('recorded_status_boundary_missing')
        for key in ('run_id', 'clock_id', 'source_tick', 'source_time_s'):
            left, right = raw.get(key), (status or {}).get(key)
            valid = (lambda v: _id(v) is not None) if key in ('run_id', 'clock_id') else (
                (lambda v: _source_tick(v) is not None) if key == 'source_tick' else
                (lambda v: _finite(v) is not None and v >= 0))
            if not valid(left) or not valid(right):
                reasons.append(key + '_missing_or_invalid')
                if key == 'source_tick' and any(type(v) is int and not 0 <= v <= MAX_SOURCE_TICK for v in (left, right)):
                    reasons.append('source_tick_out_of_range')
            elif left != right:
                reasons.append(key + '_mismatch')
        self.findings.update(reasons)
        comparison = ('unavailable' if reasons else 'observed_paired_import' if provenance == 'archived_capture'
                      else 'synthetic_paired_fixture')
        self.counts['paired_records'] += 1
        self.comparisons[comparison] += 1
        self.timepoint(_id(raw.get('run_id')), _id(raw.get('clock_id')), raw.get('source_time_s'))
        sample = {'row': row_number, 'source_kind': provenance, 'source_schema': row['schema'],
                  'run_id': _id(raw.get('run_id')), 'source_tick': _source_tick(raw.get('source_tick')),
                  'clock_id': _id(raw.get('clock_id')), 'source_time_s': _small(raw.get('source_time_s')),
                  'comparison_kind': comparison, 'signals': {}}
        sample['recorded_status_boundary'] = ({
            'run_id': _id(status.get('run_id')), 'clock_id': _id(status.get('clock_id')),
            'source_tick': _source_tick(status.get('source_tick')), 'source_time_s': _small(status.get('source_time_s')),
        } if status is not None else None)
        for key in sorted(keys):
            parts = key.split('.')
            name = parts[-1]
            if name not in SPECS or len(parts) > 2 or (len(parts) == 2 and parts[0] not in WHEELS):
                self.findings['unnamed_or_unknown_channel_mapping'] += 1
                continue
            entry = signals.get(key)
            if entry is not None and not isinstance(entry, dict):
                raise ValueError('signal_entry_not_object')
            entry = entry or {}
            if key not in signals:
                self.findings['raw_field_missing'] += 1
            self.signal(key, name, entry.get('value'), entry.get('unit'), sample,
                        status_signals.get(key), compare=not reasons, raw_present=key in signals)
        self.keep(sample)

    def keep(self, sample):
        if len(self.samples) < self.limits.max_samples:
            self.samples.append(sample)


def scan_stream(handle, *, size, limits=None, format='jsonl', cancel=None, clock=time.monotonic, budget=None):
    """Bounded scan over an already-held binary stream; no path writes."""
    limits = limits or Limits()
    budget = budget or Budget(limits, cancel, clock)
    analyzer = Analyzer(limits)
    consumed = rows = complete_lines = malformed = 0
    physical_read = 0
    pending = b''
    errors = Counter()
    digest = hashlib.sha256()
    terminal = 'complete' if size else 'empty_input'
    try:
        while consumed < size:
            budget.check()
            if rows >= limits.max_rows:
                terminal = 'row_limit'
                break
            available = min(limits.max_line_bytes, limits.max_bytes - consumed)
            if available <= 0:
                terminal = 'byte_limit'
                break
            # At most 64 KiB physical reads and at most one bounded record in memory.
            # Row caps may leave a prefetched tail, explicitly excluded from row coverage.
            parts, length = [], 0
            while length < available:
                budget.check()
                if not pending:
                    allowance = min(65536, limits.max_bytes - physical_read, size - physical_read)
                    if allowance <= 0:
                        break
                    pending = handle.read(allowance)
                    physical_read += len(pending)
                    budget.check()
                    if not pending:
                        break
                end = pending.find(b'\n') + 1 if format == 'jsonl' else 0
                take = min(end or len(pending), available - length)
                part, pending = pending[:take], pending[take:]
                parts.append(part)
                length += take
                if format == 'jsonl' and part.endswith(b'\n'):
                    break
            blob = b''.join(parts)
            consumed += len(blob)
            digest.update(blob)
            budget.check()
            if not blob:
                terminal = 'unexpected_eof'
                break
            rows += 1
            whole = (format == 'json' and consumed == size) or (format == 'jsonl' and (blob.endswith(b'\n') or consumed == size))
            if not whole:
                terminal = 'byte_limit' if consumed >= limits.max_bytes and available < limits.max_line_bytes else 'overlong_record'
                if terminal == 'overlong_record':
                    malformed += 1
                    errors['overlong_record'] += 1
                break
            complete_lines += 1
            try:
                row = _strict_json(blob, limits.max_depth)
                budget.check()
                if format == 'json' and (not isinstance(row, dict) or row.get('schema') != 'paired-boundary-v1'):
                    raise ValueError('json_requires_one_paired_boundary_object')
                analyzer.record(row, rows)
            except (ValueError, UnicodeError, RecursionError) as exc:
                malformed += 1
                reason = str(exc) if str(exc) in ('depth_limit', 'duplicate_json_key', 'nonfinite_json_constant',
                         'record_not_object', 'snapshot_not_object', 'unsupported_journal_schema',
                         'paired_raw_signals_required', 'paired_status_signals_invalid', 'paired_provenance_required',
                         'signal_count_limit', 'signal_entry_not_object', 'json_requires_one_paired_boundary_object') else 'malformed_json'
                errors[reason] += 1
            budget.check()
    except StopScan as exc:
        terminal = str(exc)
    if terminal == 'complete' and malformed:
        terminal = 'malformed_input'
    return {'schema_version': SCHEMA, 'tool_version': VERSION, 'physics_verified': False,
            'physical_verified': False, 'native_abi_verified': False, 'incidents': None,
            'setup_fixed': None, 'clutch_polarity': 'UNVERIFIED_RAW', 'rotation_sign': 'UNVERIFIED',
            'control_advice': None, 'game_session_complete': None,
            'coverage': {'terminal_reason': terminal, 'scan_complete': consumed == size,
                         'diagnostic_complete': terminal == 'complete', 'partial': consumed != size or terminal != 'complete',
                         'bytes_consumed': consumed, 'source_bytes': size, 'records_seen': rows,
                         'physical_bytes_read': physical_read, 'prefetched_unprocessed_bytes': physical_read - consumed,
                         'complete_records_read': complete_lines, 'malformed_records': malformed,
                         'row_coverage_complete': consumed == size and complete_lines == rows and terminal in ('complete', 'malformed_input'),
                         'total_source_records': complete_lines if consumed == size and complete_lines == rows and terminal in ('complete', 'malformed_input') else None,
                         'counts': dict(analyzer.counts), 'errors': dict(errors),
                         'limits': asdict(limits), 'elapsed_seconds': max(0, clock() - budget.start)},
            'consumed_sha256': digest.hexdigest(), 'sha256_scope': 'full_file' if consumed == size else 'consumed_prefix',
            'channels': analyzer.channels, 'clocks': analyzer.clock, 'findings': dict(analyzer.findings),
            'comparison_kinds': dict(analyzer.comparisons), 'samples': analyzer.samples,
            'sample_scope': 'first_n_signal_records', 'formats': {'jsonl': True, 'paired_json': True, 'duckdb': False, 'csv': False}}


def exact_path(value, *, must_exist=True):
    path = Path(os.path.abspath(os.fspath(value)))
    if str(path).startswith(('\\\\', '//')):
        raise ValueError('local_paths_only')
    for component in (path, *path.parents):
        if component.exists() or component.is_symlink():
            st = component.lstat()
            if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_file_attributes', 0) & 0x400:
                raise ValueError('reparse_or_symlink_path')
    if must_exist and not path.is_file():
        raise ValueError('ordinary_input_file_required')
    if must_exist and not stat.S_ISREG(path.stat().st_mode):
        raise ValueError('ordinary_input_file_required')
    return path


@contextmanager
def protected_source(path):
    """Windows handle shares reads only, excluding writes, deletion and rename."""
    if os.name != 'nt':
        raise ValueError('writer_exclusion_unsupported_platform')
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    native = create(str(path), 0x80000000, 1, None, 3, 0x08000000 | 0x00200000, None)
    if native == wintypes.HANDLE(-1).value:
        raise OSError(ctypes.get_last_error(), 'source_busy_or_inaccessible')
    try:
        fd = msvcrt.open_osfhandle(native, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(wintypes.HANDLE(native))
        raise
    with os.fdopen(fd, 'rb', buffering=0) as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError('ordinary_input_file_required')
        yield handle


@contextmanager
def protected_directory(path):
    """Prevent ancestor replacement while publishing; other directory writers work."""
    if os.name != 'nt':
        raise ValueError('directory_guard_unsupported_platform')
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    native = create(str(path), 0x80000000, 3, None, 3, 0x02000000 | 0x00200000, None)
    if native == wintypes.HANDLE(-1).value:
        raise OSError(ctypes.get_last_error(), 'output_directory_guard_failed')
    try:
        exact_path(path, must_exist=False)
        if not path.is_dir():
            raise ValueError('output_parent_changed')
        yield
    finally:
        close(native)


def _signature(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


@contextmanager
def _publication_stage(path):
    """Exclusive creation with write/delete exclusion held until commit/cleanup."""
    if os.name != 'nt':
        raise ValueError('protected_publication_unsupported_platform')
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,
                       wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    native = create(str(path),0x80000000|0x40000000|0x10000,1,None,1,0x00200000,None)
    if native == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(native,os.O_RDWR|os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(wintypes.HANDLE(native))
        raise
    with os.fdopen(fd,'w+b',buffering=0) as held:
        yield held


def _set_held_information(held, kind, buffer, size):
    import ctypes
    from ctypes import wintypes
    import msvcrt
    api = ctypes.WinDLL('kernel32',use_last_error=True).SetFileInformationByHandle
    api.argtypes = (wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD)
    api.restype = wintypes.BOOL
    if not api(msvcrt.get_osfhandle(held.fileno()),kind,buffer,size):
        raise ctypes.WinError(ctypes.get_last_error())


def _commit_verified_stage(held, target):
    """The actual no-replace commit boundary operates on the validated object."""
    import ctypes
    from ctypes import wintypes
    class RenameInfo(ctypes.Structure):
        _fields_ = [('flags',wintypes.DWORD),('root',wintypes.HANDLE),
                    ('length',wintypes.DWORD),('name',wintypes.WCHAR*1)]
    encoded = str(target).encode('utf-16-le')
    size = RenameInfo.name.offset+len(encoded)+ctypes.sizeof(wintypes.WCHAR)
    buffer = ctypes.create_string_buffer(max(size,ctypes.sizeof(RenameInfo)))
    info = RenameInfo.from_buffer(buffer)
    info.flags,info.root,info.length = 0,None,len(encoded)
    ctypes.memmove(ctypes.addressof(buffer)+RenameInfo.name.offset,encoded,len(encoded))
    _set_held_information(held,3,buffer,size)


def _remove_held_stage(held):
    """Delete the owned object through its handle, never an unbound pathname."""
    import ctypes
    from ctypes import wintypes
    remove = wintypes.BOOL(True)
    _set_held_information(held,4,ctypes.byref(remove),ctypes.sizeof(remove))


def _verify_publication_bytes(held, size, expected, check=lambda:None):
    actual = hashlib.sha256()
    held.seek(0)
    left = size
    while left:
        check()
        part = held.read(min(MIB,left))
        check()
        if not part: raise OSError('short_staged_output')
        actual.update(part)
        left -= len(part)
    if held.read(1) or actual.digest() != expected:
        raise OSError('staged_output_changed')


def publish_new(output_dir, result, *, checkpoint=None):
    """Commit once after the final cooperative gate, with no post-commit retry.

    A successful no-replace handle rename is the commit point. Signals observed
    through the last check prevent that attempt; the OS commit cannot be preempted.
    Cancellation after a successful commit does not rewrite committed evidence.
    """
    check = checkpoint if checkpoint is not None else lambda: None
    if os.name != 'nt':
        raise ValueError('protected_publication_unsupported_platform')
    output_dir = exact_path(output_dir, must_exist=False)
    check()
    blob = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False).encode('utf-8')
    check()
    staged = output_dir / ('.stage-' + uuid.uuid4().hex)
    target = output_dir / 'diagnostics.json'
    with ExitStack() as guards:
        for ancestor in reversed((output_dir,*output_dir.parents)):
            guards.enter_context(protected_directory(ancestor))
        check()
        with _publication_stage(staged) as f:
            committed = False
            primary = None
            try:
                own = _signature(os.fstat(f.fileno()))[:2]
                for offset in range(0, len(blob), MIB):
                    check()
                    part = blob[offset:offset + MIB]
                    if f.write(part) != len(part):
                        raise OSError('short_output_write')
                    check()
                f.flush()
                check()
                os.fsync(f.fileno())
                check()
                # Sharing excludes unrelated write/delete access from exclusive
                # creation through validation and the actual held-object commit.
                expected = hashlib.sha256(blob).digest()
                check()
                _verify_publication_bytes(f,len(blob),expected,check)
                check()
                if _signature(os.fstat(f.fileno()))[:2] != own:
                    raise OSError('staged_identity_changed')
                _commit_verified_stage(f,target)
                committed = True
                # No cancellation/retry after commit; verify the same held bytes.
                if _signature(os.fstat(f.fileno()))[:2] != own or _signature(target.stat())[:2] != own:
                    raise OSError('committed_identity_changed')
                _verify_publication_bytes(f,len(blob),expected)
            except BaseException as error:
                primary = error
                raise
            finally:
                if not committed:
                    try: _remove_held_stage(f)
                    except BaseException as secondary:
                        if primary is not None: primary.add_note(f'Owned stage cleanup failed: {secondary!r}')
                        else: raise
    return target


def _publication_abort_result(result, reason):
    """One bounded terminal receipt; do not resume work or retry a full report."""
    reports = []
    for report in result['reports']:
        summary = {key: report[key] for key in (
            'source_path', 'source_identity', 'consumed_sha256', 'after_consumed_sha256', 'sha256_scope',
            'verification_bytes_read', 'before_after_hash_match', 'duplicate_of', 'duplicate_kind',
            'physics_verified', 'physical_verified', 'native_abi_verified', 'incidents', 'setup_fixed',
            'clutch_polarity', 'rotation_sign', 'control_advice') if key in report}
        if 'coverage' in report:
            coverage = report['coverage']
            summary['coverage'] = {**coverage, 'diagnostic_complete': False, 'partial': True,
                'terminal_reason': reason, 'scan_terminal_reason_before_publication': coverage['terminal_reason']}
        reports.append(summary)
    return {**result, 'complete': False, 'job_terminal_reason': reason,
            'publication_kind': 'terminal_receipt', 'publication_aborted_before_commit': True,
            'diagnostic_details_omitted': True, 'reports': reports}


def diagnose(inputs, output_dir, *, limits=None, archived=False, cancel=None, clock=time.monotonic):
    """Explicit local archived files only. Existing output directories are never reused."""
    limits = limits or Limits()
    if not archived:
        raise ValueError('explicit_archived_designation_required')
    if not 1 <= len(inputs) <= 16:
        raise ValueError('input_count_must_be_1_to_16')
    sources = [exact_path(p) for p in inputs]
    if any(p.suffix.lower() not in ('.jsonl', '.json') for p in sources):
        raise ValueError('unsupported_format_only_jsonl_and_paired_json')
    output = exact_path(output_dir, must_exist=False)
    # No source-adjacent/ancestor writes and no product source/build output roots.
    root = Path(__file__).resolve().parents[1]
    for protected in (*(root / name for name in ('iRacing_Backend', 'scripts', 'src', 'public', 'build', '.git',
                                                 'data', 'backups', 'releases', 'node_modules', 'runtime')),
                      Path('D:/SQlite')):
        if output == protected or protected in output.parents:
            raise ValueError('protected_source_output_path')
    for source in sources:
        if output == source.parent or source.parent in output.parents or output in source.parents:
            raise ValueError('input_output_path_overlap')
    if output.exists():
        raise FileExistsError('output_directory_exists_no_overwrite')
    if not output.parent.is_dir():
        raise ValueError('output_parent_must_exist')
    reports, identities, hashes = [], {}, {}
    invocation = uuid.uuid4().hex
    job_budget = Budget(Limits(deadline_seconds=600), cancel, clock)
    file_budgets = []
    def publication_checkpoint():
        job_budget.check()
        # Every unique source owns its original deadline through publication.
        for source_budget in file_budgets:
            source_budget.check()
    job_terminal = 'complete'
    with ExitStack() as stack:
        for ancestor in reversed((output.parent, *output.parent.parents)):
            stack.enter_context(protected_directory(ancestor))
        for source in sources:
            try:
                # Earlier handles and deadlines remain owned through commit.
                # Stop before stat/open/read of another source once any expires.
                publication_checkpoint()
            except StopScan as exc:
                job_terminal = str(exc)
                break
            path_stat = source.stat()
            identity = (path_stat.st_dev, path_stat.st_ino)
            if identity in identities:
                reports.append({'source_path': str(source), 'duplicate_of': identities[identity], 'duplicate_kind': 'same_file_identity'})
                continue
            handle = stack.enter_context(protected_source(source))
            file_budget = Budget(limits, cancel, clock)
            file_budget.end = min(file_budget.end, job_budget.end)
            file_budgets.append(file_budget)
            before = os.fstat(handle.fileno())
            if _signature(before) != _signature(path_stat):
                raise ValueError('source_changed_at_open')
            identities[identity] = len(reports)
            report = scan_stream(handle, size=before.st_size, limits=limits, format=source.suffix.lower()[1:], cancel=cancel, clock=clock, budget=file_budget)
            report['source_path'] = str(source)
            report['source_identity'] = list(identity)
            report['source_protection'] = 'windows_read_handle_deny_write_delete'
            report['archived_designation'] = True
            report['before_after_hash_match'] = None
            report['verification_bytes_read'] = 0
            # Re-read exactly the consumed prefix under the same protected handle.
            if report['coverage']['terminal_reason'] not in ('cancelled', 'deadline'):
                handle.seek(0)
                after_hash = hashlib.sha256()
                left = report['coverage']['bytes_consumed']
                try:
                    while left:
                        job_budget.check()
                        file_budget.check()
                        data = handle.read(min(MIB, left))
                        if not data:
                            raise ValueError('source_short_on_verification')
                        after_hash.update(data)
                        report['verification_bytes_read'] += len(data)
                        left -= len(data)
                    file_budget.check()
                    report['after_consumed_sha256'] = after_hash.hexdigest()
                    report['before_after_hash_match'] = after_hash.hexdigest() == report['consumed_sha256']
                except StopScan as exc:
                    report['coverage'].update(terminal_reason=str(exc), diagnostic_complete=False, partial=True)
                if report['before_after_hash_match'] is False:
                    raise ValueError('source_hash_changed')
            if _signature(before) != _signature(os.fstat(handle.fileno())) or _signature(before) != _signature(source.stat()):
                raise ValueError('source_identity_changed')
            if report['sha256_scope'] == 'full_file':
                sha = report['consumed_sha256']
                if sha in hashes:
                    report['duplicate_of'] = hashes[sha]
                    report['duplicate_kind'] = 'same_full_content'
                else:
                    hashes[sha] = len(reports)
            reports.append(report)
            if report['coverage']['terminal_reason'] in ('cancelled', 'deadline'):
                job_terminal = report['coverage']['terminal_reason']
                break
        try:
            publication_checkpoint()
        except StopScan as exc:
            job_terminal = str(exc)
        result = {'schema_version': SCHEMA, 'invocation_id': invocation,
                  'physics_verified': False, 'physical_verified': False, 'native_abi_verified': False,
                  'input_count': len(sources), 'inputs_processed': len(reports),
                  'unique_full_content_count': len(hashes), 'reports': reports,
                  'aggregation': 'per_source_only_duplicates_are_not_independent_runs',
                  'job_terminal_reason': job_terminal,
                  'complete': job_terminal == 'complete' and len(reports) == len(sources) and all(r.get('coverage', {}).get('diagnostic_complete', 'duplicate_of' in r) for r in reports),
                  'unsupported_formats': ['duckdb', 'csv'],
                  'publication_kind': 'diagnostic',
                  'deadline_contract': 'cooperative_between_bounded_reads_not_OS_read_preemption'}
        # Cancellation still yields an honest partial receipt, never complete evidence.
        exact_path(output, must_exist=False)
        output.mkdir(exist_ok=False)
        stack.enter_context(protected_directory(output))
        if job_terminal in ('cancelled', 'deadline'):
            result = _publication_abort_result(result, job_terminal)
            target = publish_new(output, result)
        else:
            try:
                target = publish_new(output, result, checkpoint=publication_checkpoint)
            except StopScan as exc:
                # The owned success stage was removed. Write one small terminal
                # receipt without restarting scanning or creating complete evidence.
                result = _publication_abort_result(result, str(exc))
                target = publish_new(output, result)
    return target, result
