"""One live connection for whichever sim is running: iRacing or LMU.

Both expose the pyirsdk ``IRSDK`` interface (LMU through ``LmuIrsdk``), so the
live coach does not care which game it reads. The first game that starts
answering is used until it disconnects.
"""
from __future__ import annotations

import gc
import sys
import threading


# On CPython 3.12 a single pyirsdk YAML tree can span many nursery
# collections. Most nodes die before __getitem__ returns. Keep collection
# enabled, with a finite budget for just this call, including on large grids.
_DEFAULT = (700, 10, 10)
_YAML_BUDGET = (16384, 10, 10)
_tune_yaml = sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 12)
_budget_owner = threading.Lock()
_section = threading.local()


def reader_section():
    return getattr(_section, 'name', None)


def _read_section(sdk, key):
    previous = reader_section()
    _section.name = key
    try:
        # Thresholds are process-wide. Never wait behind another reader,
        # override custom settings, or reset a concurrent policy change.
        if not _tune_yaml or not gc.isenabled() or not _budget_owner.acquire(False):
            return sdk[key]
        try:
            if gc.get_threshold() != _DEFAULT:
                return sdk[key]
            try:
                gc.set_threshold(*_YAML_BUDGET)
                return sdk[key]
            finally:
                if gc.get_threshold() == _YAML_BUDGET:
                    gc.set_threshold(*_DEFAULT)
        finally:
            _budget_owner.release()
    finally:
        _section.name = previous


class AutoGameSdk:
    def __init__(self, candidates):
        # [(game, sdk)] in preference order. Each sdk is created once and reused.
        self.candidates = list(candidates)
        self.active = None

    @property
    def game(self):
        return None if self.active is None else getattr(self.active, 'game', 'iracing')

    @property
    def is_initialized(self):
        return self.active is not None and self.active.is_initialized

    @property
    def is_connected(self):
        return self.active is not None and self.active.is_connected

    @property
    def waiting_message(self):
        notes = [sdk.status_message() for _, sdk in self.candidates if hasattr(sdk, 'status_message')]
        note = next((n for n in notes if n), None)  # only actionable notes (e.g. bridge not built)
        base = 'iRacing 또는 LMU를 실행하고 차량에 탑승하면 연결됩니다.'
        return f'{base} {note}' if note else base

    def startup(self, *args, **kwargs):
        for game, sdk in self.candidates:
            try:
                started = sdk.startup(*args, **kwargs)
            except Exception:
                started = False
            if started:
                if not getattr(sdk, 'game', None):
                    try:
                        sdk.game = game
                    except AttributeError:
                        pass
                self.active = sdk
                return True
        return False

    def shutdown(self):
        active, self.active = self.active, None
        if active is not None:
            active.shutdown()

    def freeze_var_buffer_latest(self):
        self.active.freeze_var_buffer_latest()

    @property
    def read_diagnostics(self):
        active = self.active
        details = getattr(active, 'read_diagnostics', None) if active is not None else None
        return details if isinstance(details, dict) else None

    def unfreeze_var_buffer_latest(self):
        self.active.unfreeze_var_buffer_latest()

    @property
    def var_headers_names(self):
        return self.active.var_headers_names

    def _active_mapping(self, game, attribute):
        """Read source metadata from this connection only; never cache or infer it."""
        active = self.active
        if active is None or getattr(active, 'game', 'iracing') != game:
            return None
        if not active.is_initialized or not active.is_connected:
            return None
        value = getattr(active, attribute, None)
        if self.active is not active or not active.is_initialized or not active.is_connected:
            return None
        return value if isinstance(value, dict) else None

    @property
    def _var_headers_dict(self):
        # Keep the original unit/count objects. Slip validation still checks
        # every required channel; compatibility names are not unit evidence.
        return self._active_mapping('iracing', '_var_headers_dict') or {}

    @property
    def snapshot(self):
        # LmuIrsdk owns and replaces the already-frozen normalized frame.
        return self._active_mapping('lmu', 'snapshot')

    def explicit_blank_asset_tag(self, weekend):
        """Verify the documented blank value that pyirsdk parses as YAML null.

        Only requested by the 1 Hz race reader for a present, null-valued
        key. Do not infer permissions from missing data, or rewrite SDK data.
        """
        sdk = self.active
        try:
            if (self.game != 'iracing' or 'AltAssetTag' not in weekend or weekend['AltAssetTag'] is not None
                    or sdk.parse_yaml_async is not False or not sdk.is_initialized or not sdk.is_connected):
                return False
            update = sdk.session_info_update
            if (type(update) is not int or update != sdk.last_session_info_update
                    or sdk['WeekendInfo'] is not weekend):
                return False
            # Optional pyirsdk 1.3.7 section accessor. No second YAML parse.
            raw = sdk._get_session_info_binary('WeekendInfo')
            return (type(raw) is bytes and raw.startswith(b'WeekendInfo:\n')
                    and raw.count(b'AltAssetTag') == 1 and b'\n AltAssetTag: \n' in raw
                    and self.active is sdk and sdk.is_initialized and sdk.is_connected
                    and sdk.last_session_info_update == update == sdk.session_info_update)
        except Exception:
            # Unavailable API, disconnect or changed SDK format stays unknown.
            return False

    def __getitem__(self, name):
        if name in ('DriverInfo', 'SessionInfo', 'WeekendInfo', 'CarSetup') and self.game == 'iracing':
            return _read_section(self.active, name)
        return self.active[name]


def default_game_sdk():
    import irsdk
    from lmu_irsdk import shared
    return AutoGameSdk([('iracing', irsdk.IRSDK()), ('lmu', shared())])
