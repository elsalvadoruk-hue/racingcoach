"""M7/P8 silent input channel wiring, validation, source clocks, and journal schema tests."""
from __future__ import annotations

from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

if 'IRACING_TUNER_DB_PATH' not in os.environ:
    import atexit
    # Later modules may share the same imported backend until process exit.
    _runtime = tempfile.TemporaryDirectory(prefix='voice-m7-channels-')
    atexit.register(_runtime.cleanup)
    os.environ.setdefault('IRACING_TUNER_DB_PATH', os.path.join(_runtime.name, 'voice-m7-channels.sqlite3'))

from live_telemetry import CHANNELS, LiveTelemetry
from lmu_irsdk import LmuIrsdk
from lmu_journal import FrameJournal, SLIP_FIELDS, SLIP_PAYLOAD
from lmu_python_reader import FrameProcessor
from lmu_sdk_layout import load_layout
from lmu_shared_memory import resolve_sdk_dir
from test_lmu_irsdk import Source, frame as lmu_frame
from test_slip_lmu_inputs import reader_frame


_SDK = resolve_sdk_dir()
_HAS_SDK = all((_SDK / name).is_file() for name in ('SharedMemoryInterface.hpp', 'InternalsPlugin.hpp', 'PluginObjects.hpp'))


class FakeIracingSdk:
    game = 'iracing'

    def __init__(self, frames):
        self.frames = list(frames)
        self.current = {}
        self.is_initialized = False
        self.is_connected = False
        self.info = {
            'WeekendInfo': {'SessionID': 10, 'SubSessionID': 20, 'SeriesID': 30,
                            'TrackID': 40, 'TrackName': 'monza', 'TrackDisplayName': 'Monza',
                            'TrackConfigName': '', 'TrackLength': '5.7930 km',
                            'WeekendOptions': {'IncidentLimit': 'unlimited'}},
            'DriverInfo': {'DriverCarIdx': 0, 'Drivers': [{'CarIdx': 0, 'CarID': 1, 'CarPath': 'bmwm4gt3',
                                                           'CarScreenName': 'BMW M4 GT3', 'UserID': 1}]},
            'SessionInfo': {'Sessions': [{'SessionNum': 0, 'SessionType': 'Race',
                                          'SessionLaps': '20', 'SessionTime': '1800.0000 sec'}]},
            'CarSetup': {},
        }

    def startup(self):
        self.is_initialized = True
        self.is_connected = True
        return True

    def shutdown(self):
        self.is_initialized = False
        self.is_connected = False

    def freeze_var_buffer_latest(self):
        if self.frames:
            self.current = dict(self.frames.pop(0))

    def unfreeze_var_buffer_latest(self):
        pass

    @property
    def var_headers_names(self):
        return [k for k, v in self.current.items() if v is not None]

    def __getitem__(self, name):
        if name in self.info:
            return self.info[name]
        return self.current.get(name)


def iracing_frame(session_time=100., *, tick=1, rpm=6500., clutch=1.0, abs_active=False, **extra):
    data = {
        'SessionTime': session_time, 'SessionNum': 0, 'SessionTick': tick,
        'Lap': 2, 'LapCompleted': 1, 'LapDistPct': 0.25,
        'Speed': 55.0, 'Throttle': 0.8, 'Brake': 0.0, 'SteeringWheelAngle': 0.02,
        'Gear': 4, 'RPM': rpm, 'Clutch': clutch, 'FuelLevel': 40.0,
        'dcBrakeBias': 54.0, 'dcABS': 4, 'dcTractionControl': 3,
        'IsOnTrack': True, 'OnPitRoad': False, 'IsReplayPlaying': False,
        'TrackTempCrew': 30.0, 'AirTemp': 22.0, 'PlayerCarMyIncidentCount': 0,
        'PlayerIncidents': 0, 'CarLeftRight': 1, 'SessionState': 4, 'SessionFlags': 0x4,
        'PlayerTrackSurface': 3, 'BrakeABSactive': abs_active, 'YawRate': 0.01,
        'TrackWetness': 1, 'WeatherDeclaredWet': False, 'PlayerTireCompound': 0,
    }
    data.update(extra)
    return data


class M7ChannelContractTests(unittest.TestCase):
    def test_common_channels_wire_rpm_clutch_and_lmu_tc_active_only(self):
        self.assertEqual(CHANNELS.get('rpm'), 'RPM')
        self.assertEqual(CHANNELS.get('clutch'), 'Clutch')
        self.assertEqual(CHANNELS.get('tc_active'), 'LmuTcActive')
        self.assertEqual(CHANNELS.get('lmu_telemetry_updated'), 'LmuTelemetryUpdated')
        self.assertEqual(CHANNELS.get('lmu_scoring_updated'), 'LmuScoringUpdated')
        self.assertEqual(CHANNELS.get('lmu_individual_phase'), 'LmuIndividualPhase')

    def test_lmu_adapter_to_live_telemetry_preserves_values_zero_tri_state_and_clocks(self):
        frames = [
            lmu_frame(100.0, engine_rpm=6420.0, clutch_ratio=0.0, tc_active=True, abs_active=False,
                      speed_limiter_active=False, individual_phase=5),
            lmu_frame(100.05, engine_rpm=0.0, clutch_ratio=1.0, tc_active=False, abs_active=True,
                      speed_limiter_active=True, individual_phase=5),
            lmu_frame(100.10, engine_rpm=None, clutch_ratio=None, tc_active=None, abs_active=None),
        ]
        now = [1000.0]
        sdk = LmuIrsdk(source_factory=lambda: Source(frames), clock=lambda: now[0], journal=Mock())
        sdk.lap_verdicts = Mock()
        live = LiveTelemetry(clock=lambda: now[0])
        self.addCleanup(sdk.shutdown)

        for _ in frames:
            now[0] += 0.05
            live._tick(sdk)

        self.assertEqual(len(live.samples), 3)
        s0, s1, s2 = list(live.samples)

        self.assertEqual(s0['rpm'], 6420.0)
        self.assertEqual(s0['clutch'], 0.0)
        self.assertIs(s0['tc_active'], True)
        self.assertIs(s0['abs_active'], False)
        self.assertEqual(s0['input_sample_time_s'], 100.0)
        self.assertIs(s0['input_fresh'], True)
        self.assertIs(s0['input_retransmitted'], False)
        self.assertEqual(s0['lmu_individual_phase'], 5)
        # LMU safety blockers must remain None (never coerced to 0/False).
        self.assertIsNone(s0['incidents'])
        self.assertIsNone(s0['setup_fixed'])

        # Valid 0.0 RPM (normal engine stop) and 1.0 raw clutch preserved.
        self.assertEqual(s1['rpm'], 0.0)
        self.assertEqual(s1['clutch'], 1.0)
        self.assertIs(s1['tc_active'], False)
        self.assertIs(s1['abs_active'], True)
        self.assertEqual(s1['input_sample_time_s'], 100.05)
        self.assertIs(s1['input_fresh'], True)

        # Missing fields remain None (never coerced to 0 or False).
        self.assertIsNone(s2['rpm'])
        self.assertIsNone(s2['clutch'])
        self.assertIsNone(s2['tc_active'])
        self.assertIsNone(s2['abs_active'])

        diag = live.input_channel_diagnostics()
        self.assertEqual(diag['game'], 'lmu')
        self.assertEqual(diag['clutch_polarity'], 'UNVERIFIED_RAW')
        self.assertIs(diag['physics_verified'], False)
        self.assertEqual(diag['channels']['rpm']['zero_count'], 1)
        self.assertEqual(diag['channels']['rpm']['missing_count'], 1)
        self.assertEqual(diag['channels']['clutch']['zero_count'], 1)
        self.assertEqual(diag['channels']['tc_active']['true_count'], 1)
        self.assertEqual(diag['channels']['tc_active']['false_count'], 1)
        self.assertEqual(diag['channels']['tc_active']['missing_count'], 1)

    def test_iracing_never_guesses_tc_active_and_preserves_raw_clutch_and_rpm_zero(self):
        frames = [
            iracing_frame(50.0, tick=10, rpm=7200.0, clutch=1.0, abs_active=False, LmuTcActive=True),
            iracing_frame(50.05, tick=11, rpm=0.0, clutch=0.0, abs_active=1),
            iracing_frame(50.10, tick=12, rpm=None, clutch=None, abs_active=None),
        ]
        now = [2000.0]
        sdk = FakeIracingSdk(frames)
        live = LiveTelemetry(clock=lambda: now[0])
        for _ in frames:
            now[0] += 0.05
            live._tick(sdk)

        s0, s1, s2 = list(live.samples)
        self.assertEqual(s0['rpm'], 7200.0)
        self.assertEqual(s0['clutch'], 1.0)
        self.assertIs(s0['abs_active'], False)
        # Even if a bogus LmuTcActive key appeared, iRacing must keep tc_active=None.
        self.assertIsNone(s0['tc_active'])
        self.assertEqual(s0['input_sample_time_s'], 50.0)

        self.assertEqual(s1['rpm'], 0.0)
        self.assertEqual(s1['clutch'], 0.0)
        self.assertIs(s1['abs_active'], True)
        self.assertIsNone(s1['tc_active'])

        self.assertIsNone(s2['rpm'])
        self.assertIsNone(s2['clutch'])
        self.assertIsNone(s2['abs_active'])
        self.assertIsNone(s2['tc_active'])

        diag = live.input_channel_diagnostics()
        self.assertEqual(diag['game'], 'iracing')
        self.assertEqual(diag['channels']['tc_active']['unsupported_count'], 3)
        self.assertEqual(diag['channels']['tc_active']['true_count'], 0)
        self.assertEqual(diag['clutch_polarity'], 'UNVERIFIED_RAW')

    def test_invalid_values_rejected_and_distinct_from_missing_and_valid_zero(self):
        now = [500.0]
        live = LiveTelemetry(clock=lambda: now[0])
        identity = {'game': 'lmu', 'session_id': 's1', 'track_id': 't1', 'car_id': 'c1'}
        base = {'session_num': 0, 'on_track': True, 'is_replay': False, 'on_pit_road': False,
                'speed_mps': 40.0, 'brake': 0.0, 'throttle': 0.5, 'lap_number': 1, 'distance_pct': 0.2}

        bad_cases = [
            (10.0, dict(rpm=-10.0, clutch=-0.01, tc_active=2, abs_active=-1)),
            (10.05, dict(rpm=float('nan'), clutch=1.5, tc_active=0.5, abs_active='true')),
            (10.10, dict(rpm=True, clutch=False, tc_active=1.0, abs_active=0.0)),
            (10.15, dict(rpm=50000.0, clutch=float('inf'), tc_active='yes', abs_active=2)),
        ]
        for t, overrides in bad_cases:
            now[0] += 0.05
            live.ingest(identity, {**base, 'session_time': t, 'lmu_telemetry_sample_time': t, **overrides})

        self.assertEqual(len(live.samples), 4)
        for sample in live.samples:
            self.assertIsNone(sample['rpm'])
            self.assertIsNone(sample['clutch'])
            self.assertIsNone(sample['tc_active'])
            self.assertIsNone(sample['abs_active'])

        diag = live.input_channel_diagnostics()
        self.assertEqual(diag['channels']['rpm']['invalid_count'], 4)
        self.assertEqual(diag['channels']['clutch']['invalid_count'], 4)
        self.assertEqual(diag['channels']['tc_active']['invalid_count'], 4)
        self.assertEqual(diag['channels']['abs_active']['invalid_count'], 4)
        self.assertEqual(diag['channels']['rpm']['zero_count'], 0)

    def test_retransmission_gap_rewind_stale_and_scoring_hold_distinction(self):
        now = [1000.0]
        live = LiveTelemetry(clock=lambda: now[0])
        identity = {'game': 'lmu', 'session_id': 's1', 'track_id': 't1', 'car_id': 'c1'}
        base = {'session_num': 0, 'on_track': True, 'is_replay': False, 'on_pit_road': False,
                'speed_mps': 40.0, 'brake': 0.0, 'throttle': 0.5, 'lap_number': 1, 'distance_pct': 0.2,
                'rpm': 5000.0, 'clutch': 0.0, 'tc_active': False, 'abs_active': False}

        # 1. Fresh tick
        live.ingest(identity, {**base, 'session_time': 20.0, 'lmu_telemetry_sample_time': 20.0,
                               'lmu_telemetry_updated': True, 'lmu_scoring_held': False})
        # 2. Scoring-only retransmission with identical telemetry_et (early return in ingest!)
        now[0] += 0.03
        live.ingest(identity, {**base, 'session_time': 20.0, 'lmu_telemetry_sample_time': 20.0,
                               'lmu_telemetry_updated': False, 'lmu_scoring_updated': True})
        self.assertEqual(len(live.samples), 1)
        # 3. Fresh 30Hz telemetry while scoring is held: telemetry must stay fresh (not held)!
        now[0] += 0.03
        live.ingest(identity, {**base, 'session_time': 20.05, 'lmu_telemetry_sample_time': 20.05,
                               'lmu_telemetry_updated': True, 'lmu_scoring_held': True})
        # 4. Drop / gap > 0.5s
        now[0] += 0.80
        live.ingest(identity, {**base, 'session_time': 20.85, 'lmu_telemetry_sample_time': 20.85,
                               'lmu_telemetry_updated': True})
        # 5. Small source clock rewind within same run (< 2s back)
        now[0] += 0.05
        live.ingest(identity, {**base, 'session_time': 20.60, 'lmu_telemetry_sample_time': 20.60,
                               'lmu_telemetry_updated': True})
        # 6. Explicit missing source timestamp: must NEVER substitute wall_time (now[0])!
        now[0] += 0.05
        live.ingest(identity, {**base, 'session_time': 20.90, 'lmu_telemetry_sample_time': None,
                               'lmu_telemetry_updated': True})
        # 7. Stale telemetry source timestamp lagging session_time by > 0.5s (advancing past 20.85, not rewound)
        now[0] += 0.05
        live.ingest(identity, {**base, 'session_time': 21.80, 'lmu_telemetry_sample_time': 20.95,
                               'lmu_telemetry_updated': True})

        samples = list(live.samples)
        self.assertEqual(len(samples), 6)
        # Sample 1 (scoring held, telemetry fresh)
        self.assertIs(samples[1]['input_fresh'], True)
        self.assertIs(samples[1]['input_held'], False)
        self.assertIs(samples[1]['lmu_scoring_held'], True)
        # Sample 2 (after 0.8s drop gap)
        self.assertIs(samples[2]['input_after_gap'], True)
        self.assertAlmostEqual(samples[2]['input_gap_s'], 0.8)
        # Sample 3 (rewound)
        self.assertIs(samples[3]['input_rewound'], True)
        self.assertIs(samples[3]['input_stale'], True)
        self.assertIs(samples[3]['input_fresh'], False)
        # Sample 4 (missing source timestamp -> never wall_time!)
        self.assertIsNone(samples[4]['input_sample_time_s'])
        self.assertIs(samples[4]['input_stale'], True)
        self.assertIs(samples[4]['input_fresh'], False)
        # Sample 5 (stale lagging telemetry source clock, not rewound)
        self.assertEqual(samples[5]['input_sample_time_s'], 20.95)
        self.assertIs(samples[5]['input_rewound'], False)
        self.assertIs(samples[5]['input_stale'], True)
        self.assertIs(samples[5]['input_fresh'], False)

        diag = live.input_channel_diagnostics()
        self.assertEqual(diag['retransmitted_ticks'], 1)
        self.assertEqual(diag['gap_ticks'], 1)
        self.assertEqual(diag['rewound_ticks'], 1)
        self.assertEqual(diag['missing_source_time_ticks'], 1)
        self.assertGreaterEqual(diag['stale_ticks'], 1)

    def test_iracing_duplicate_session_tick_marks_retransmitted_and_held(self):
        now = [1000.0]
        live = LiveTelemetry(clock=lambda: now[0])
        identity = {'game': 'iracing', 'session_id': 's1', 'track_id': 't1', 'car_id': 'c1'}
        base = {'session_num': 0, 'on_track': True, 'is_replay': False, 'on_pit_road': False,
                'speed_mps': 50.0, 'brake': 0.0, 'throttle': 0.8, 'lap_number': 1, 'distance_pct': 0.2,
                'rpm': 6000.0, 'clutch': 1.0, 'abs_active': False}
        live.ingest(identity, {**base, 'session_time': 10.0, 'session_tick': 42})
        now[0] += 0.05
        live.ingest(identity, {**base, 'session_time': 10.05, 'session_tick': 42})
        s0, s1 = list(live.samples)
        self.assertIs(s0['input_fresh'], True)
        self.assertIs(s1['input_retransmitted'], True)
        self.assertIs(s1['input_held'], True)
        self.assertIs(s1['input_fresh'], False)

    def test_lmu_tc_active_and_rpm_clutch_never_unlock_wheelspin_or_control_advice(self):
        frames = [
            lmu_frame(100.0 + i * 0.05, engine_rpm=7100.0, clutch_ratio=0.0,
                      tc_active=True, abs_active=False, distance=1000.0 + i * 2.5)
            for i in range(40)
        ]
        now = [1000.0]
        sdk = LmuIrsdk(source_factory=lambda: Source(frames), clock=lambda: now[0], journal=Mock())
        sdk.lap_verdicts = Mock()
        live = LiveTelemetry(clock=lambda: now[0])
        self.addCleanup(sdk.shutdown)
        for _ in frames:
            now[0] += 0.05
            live._tick(sdk)
        latest = live.samples[-1]
        self.assertIs(latest['tc_active'], True)
        self.assertIsNone(latest['incidents'])
        self.assertIsNone(latest['setup_fixed'])
        self.assertEqual(live.wheelspin.offers, {})
        self.assertEqual(live.controls.view()['advice'], [])
        self.assertIsNone(live.control_recommendations.view())

    def test_c_r1_status_exposes_bounded_input_channels_across_repeat_gap_rewind_and_reset(self):
        frames = [
            lmu_frame(100.0, engine_rpm=5000.0, clutch_ratio=0.0, tc_active=False, abs_active=False),
            lmu_frame(100.0, engine_rpm=5000.0, clutch_ratio=0.0, tc_active=False, abs_active=False,
                      telemetry_updated=False, scoring_updated=True),
            lmu_frame(100.8, engine_rpm=5100.0, clutch_ratio=0.0, tc_active=False, abs_active=False),
            lmu_frame(100.5, engine_rpm=5050.0, clutch_ratio=0.0, tc_active=False, abs_active=False),
        ]
        now = [1000.0]
        sdk = LmuIrsdk(source_factory=lambda: Source(frames), clock=lambda: now[0], journal=Mock())
        sdk.lap_verdicts = Mock()
        live = LiveTelemetry(clock=lambda: now[0])
        self.addCleanup(sdk.shutdown)

        # 1. Fresh tick
        live._tick(sdk)
        st0 = live.status()
        ic0 = st0['input_channels']
        self.assertIs(ic0['available'], True)
        self.assertEqual(ic0['run_id'], st0['snapshot']['run_id'])
        self.assertEqual(ic0['retransmitted_ticks'], 0)
        self.assertIs(ic0['last_fresh'], True)
        self.assertIs(ic0['last_retransmitted'], False)
        self.assertEqual(ic0['last_source_time_s'], 100.0)

        # 2. Scoring-only repeat at same telemetry_et=100.0 (early return in ingest)
        now[0] += 0.03
        live._tick(sdk)
        self.assertEqual(len(live.samples), 1)
        st1 = live.status()
        # Original accepted snapshot keeps its immutable flags.
        self.assertIs(st1['snapshot']['input_fresh'], True)
        self.assertIs(st1['snapshot']['input_retransmitted'], False)
        # Public status bounded diagnostics expose the repeated observation.
        ic1 = st1['input_channels']
        self.assertIs(ic1['available'], True)
        self.assertEqual(ic1['run_id'], st1['snapshot']['run_id'])
        self.assertEqual(ic1['retransmitted_ticks'], 1)
        self.assertIs(ic1['last_retransmitted'], True)
        self.assertIs(ic1['last_held'], True)
        self.assertIs(ic1['last_fresh'], False)
        self.assertEqual(ic1['last_source_time_s'], 100.0)

        # 3. Post-gap tick (>0.5s)
        now[0] += 0.80
        live._tick(sdk)
        ic2 = live.status()['input_channels']
        self.assertEqual(ic2['gap_ticks'], 1)
        self.assertIs(ic2['last_after_gap'], True)
        self.assertAlmostEqual(ic2['last_gap_s'], 0.8)

        # 4. Rewound tick (below high-water 100.8)
        now[0] += 0.05
        live._tick(sdk)
        ic3 = live.status()['input_channels']
        self.assertEqual(ic3['rewound_ticks'], 1)
        self.assertIs(ic3['last_rewound'], True)
        self.assertIs(ic3['last_stale'], True)
        self.assertAlmostEqual(ic3['last_gap_s'], -0.3)

        # 5. Stale / disconnected status must not leak active run counters
        now[0] += 3.0
        st_stale = live.status()
        self.assertFalse(st_stale['connected'])
        self.assertIs(st_stale['input_channels']['available'], False)
        self.assertIsNone(st_stale['input_channels']['run_id'])
        self.assertEqual(st_stale['input_channels']['retransmitted_ticks'], 0)

        # 6. Fresh run after reset starts with clean run ownership and zero counters
        live._reset_live('DISCONNECTED')
        sdk2 = LmuIrsdk(source_factory=lambda: Source([lmu_frame(10.0, session_id='session-2', engine_rpm=4000.0)]),
                        clock=lambda: now[0], journal=Mock())
        sdk2.lap_verdicts = Mock()
        self.addCleanup(sdk2.shutdown)
        live._tick(sdk2)
        st_new = live.status()
        ic_new = st_new['input_channels']
        self.assertIs(ic_new['available'], True)
        self.assertEqual(ic_new['run_id'], st_new['snapshot']['run_id'])
        self.assertNotEqual(ic_new['run_id'], st1['snapshot']['run_id'])
        self.assertEqual(ic_new['ticks_observed'], 1)
        self.assertEqual(ic_new['retransmitted_ticks'], 0)
        self.assertEqual(ic_new['last_source_time_s'], 10.0)

    def test_c_r2_lmu_adapter_preserves_invalid_vs_missing_end_to_end_for_all_four_channels(self):
        invalid_frames = [
            lmu_frame(100.00, engine_rpm=50000.0, clutch_ratio=1.5, tc_active=2, abs_active='bad'),
            lmu_frame(100.05, engine_rpm=-5.0, clutch_ratio=-0.1, tc_active='yes', abs_active=2),
            lmu_frame(100.10, engine_rpm=float('nan'), clutch_ratio=True, tc_active=0.5, abs_active=0.5),
            lmu_frame(100.15, engine_rpm=True, clutch_ratio=float('inf'), tc_active=1, abs_active=0),
        ]
        now = [1000.0]
        sdk = LmuIrsdk(source_factory=lambda: Source(invalid_frames), clock=lambda: now[0], journal=Mock())
        sdk.lap_verdicts = Mock()
        live = LiveTelemetry(clock=lambda: now[0])
        self.addCleanup(sdk.shutdown)
        for _ in invalid_frames:
            now[0] += 0.05
            live._tick(sdk)

        for sample in live.samples:
            self.assertIsNone(sample['rpm'])
            self.assertIsNone(sample['clutch'])
            self.assertIsNone(sample['tc_active'])
            self.assertIsNone(sample['abs_active'])
            self.assertIsNone(sample['incidents'])
            self.assertIsNone(sample['setup_fixed'])

        channels = live.status()['input_channels']['channels']
        for name in ('rpm', 'clutch', 'tc_active', 'abs_active'):
            self.assertEqual(channels[name]['invalid_count'], 4, f'{name} should count 4 invalid')
            self.assertEqual(channels[name]['missing_count'], 0, f'{name} should not count invalid as missing')
            self.assertEqual(channels[name]['last_state'], 'INVALID')

        # Missing control: None upstream stays MISSING (never fabricated as INVALID).
        missing_sdk = LmuIrsdk(
            source_factory=lambda: Source([lmu_frame(200.0, engine_rpm=None, clutch_ratio=None,
                                                     tc_active=None, abs_active=None)]),
            clock=lambda: 1000.0, journal=Mock(),
        )
        missing_sdk.lap_verdicts = Mock()
        missing_live = LiveTelemetry(clock=lambda: 1000.0)
        self.addCleanup(missing_sdk.shutdown)
        missing_live._tick(missing_sdk)
        m_channels = missing_live.status()['input_channels']['channels']
        for name in ('rpm', 'clutch', 'tc_active', 'abs_active'):
            self.assertEqual(m_channels[name]['missing_count'], 1)
            self.assertEqual(m_channels[name]['invalid_count'], 0)
            self.assertEqual(m_channels[name]['last_state'], 'MISSING')

        # iRacing: invalid RPM/Clutch/ABS become INVALID while TC stays UNSUPPORTED even if spoofed.
        ir_sdk = FakeIracingSdk([
            iracing_frame(50.0, tick=1, rpm=50000.0, clutch=1.5, abs_active=2,
                          LmuTcActive=True, LmuTcActiveQuality='INVALID'),
        ])
        ir_live = LiveTelemetry(clock=lambda: 2000.0)
        ir_live._tick(ir_sdk)
        ir_snap = ir_live.status()['snapshot']
        ir_ch = ir_live.status()['input_channels']['channels']
        self.assertIsNone(ir_snap['rpm'])
        self.assertIsNone(ir_snap['clutch'])
        self.assertIsNone(ir_snap['abs_active'])
        self.assertIsNone(ir_snap['tc_active'])
        self.assertEqual(ir_ch['rpm']['invalid_count'], 1)
        self.assertEqual(ir_ch['clutch']['invalid_count'], 1)
        self.assertEqual(ir_ch['abs_active']['invalid_count'], 1)
        self.assertEqual(ir_ch['tc_active']['unsupported_count'], 1)
        self.assertEqual(ir_ch['tc_active']['invalid_count'], 0)
        self.assertEqual(ir_ch['tc_active']['last_state'], 'UNSUPPORTED')

    def test_c_r2_replay_preserves_adapter_invalid_and_never_fabricates_invalid_from_none(self):
        bad_row = lmu_frame(100.0, engine_rpm=50000.0, clutch_ratio=1.5, tc_active=2, abs_active='bad')
        none_row = lmu_frame(100.05, engine_rpm=None, clutch_ratio=None, tc_active=None, abs_active=None)
        sdk = LmuIrsdk(source_factory=lambda: Source([bad_row, none_row]),
                       clock=lambda: 1000.0, normalised=True, journal=Mock())
        sdk.lap_verdicts = Mock()
        live = LiveTelemetry(clock=lambda: 1000.0)
        self.addCleanup(sdk.shutdown)
        live._tick(sdk)
        live._tick(sdk)
        ch = live.status()['input_channels']['channels']
        for name in ('rpm', 'clutch', 'tc_active', 'abs_active'):
            self.assertEqual(ch[name]['invalid_count'], 1)
            self.assertEqual(ch[name]['missing_count'], 1)
            self.assertEqual(ch[name]['last_state'], 'MISSING')

    def test_c_r3_status_holds_lock_atomically_across_context_and_input_channels(self):
        frames = [lmu_frame(100.0, engine_rpm=5000.0), lmu_frame(100.1, session_id='new-session', engine_rpm=6000.0)]
        now = [1000.0]
        sdk = LmuIrsdk(source_factory=lambda: Source(frames), clock=lambda: now[0], journal=Mock())
        sdk.lap_verdicts = Mock()
        live = LiveTelemetry(clock=lambda: now[0])
        self.addCleanup(sdk.shutdown)

        live._tick(sdk)
        run_a = live.run_id
        original = live.context
        in_context = threading.Event()
        producer_attempted = threading.Event()
        producer_finished = threading.Event()
        finished_during_context = []
        errors = []

        def producer():
            if not in_context.wait(2.0):
                errors.append('in_context timeout')
                return
            producer_attempted.set()
            try:
                live._tick(sdk)
            except BaseException as exc:
                errors.append(repr(exc))
            finally:
                producer_finished.set()

        thread = threading.Thread(target=producer)
        thread.start()

        def context_probe(**kwargs):
            result = original(**kwargs)
            in_context.set()
            if not producer_attempted.wait(2.0):
                raise RuntimeError('producer did not attempt tick')
            time.sleep(0.05)
            finished_during_context.append(producer_finished.is_set())
            return result

        with patch.object(live, 'context', side_effect=context_probe):
            st_a = live.status()

        self.assertTrue(producer_finished.wait(2.0))
        thread.join(2.0)
        self.assertEqual(errors, [])
        self.assertEqual(finished_during_context, [False])
        self.assertIs(st_a['input_channels']['available'], True)
        self.assertEqual(st_a['snapshot']['run_id'], run_a)
        self.assertEqual(st_a['input_channels']['run_id'], run_a)
        self.assertEqual(st_a['game'], st_a['input_channels']['game'])

        st_b = live.status()
        self.assertNotEqual(st_b['snapshot']['run_id'], run_a)
        self.assertIs(st_b['input_channels']['available'], True)
        self.assertEqual(st_b['snapshot']['run_id'], st_b['input_channels']['run_id'])

    def test_c_r3_status_marks_input_channels_unavailable_on_reentrant_run_game_or_disconnect_mismatch(self):
        frames = [lmu_frame(100.0, engine_rpm=5000.0), lmu_frame(100.1, session_id='session-b', engine_rpm=5500.0)]
        now = [1000.0]
        sdk = LmuIrsdk(source_factory=lambda: Source(frames), clock=lambda: now[0], journal=Mock())
        sdk.lap_verdicts = Mock()
        live = LiveTelemetry(clock=lambda: now[0])
        self.addCleanup(sdk.shutdown)
        live._tick(sdk)
        original = live.context

        def context_then_new_run(**kwargs):
            result = original(**kwargs)
            live._tick(sdk)
            return result

        with patch.object(live, 'context', side_effect=context_then_new_run):
            st_run = live.status()
        self.assertIs(st_run['input_channels']['available'], False)
        self.assertIsNone(st_run['input_channels']['run_id'])

        ir_sdk = FakeIracingSdk([iracing_frame(50.0, tick=1, rpm=6500.0)])

        def context_then_game_switch(**kwargs):
            result = original(**kwargs)
            live._tick(ir_sdk)
            return result

        with patch.object(live, 'context', side_effect=context_then_game_switch):
            st_game = live.status()
        self.assertIs(st_game['input_channels']['available'], False)
        self.assertIsNone(st_game['input_channels']['game'])

        def context_then_disconnect(**kwargs):
            result = original(**kwargs)
            live._reset_live('DISCONNECTED')
            with live.lock:
                live.state = 'WAITING'
            return result

        with patch.object(live, 'context', side_effect=context_then_disconnect):
            st_disc = live.status()
        self.assertIs(st_disc['input_channels']['available'], False)
        self.assertIsNone(st_disc['input_channels']['run_id'])

    def test_c_r3_repeat_does_not_replay_fuel_coaching_radio_or_timing_consumers(self):
        frames = [
            lmu_frame(100.0, engine_rpm=5000.0),
            lmu_frame(100.0, engine_rpm=5000.0, telemetry_updated=False, scoring_updated=True),
        ]
        now = [1000.0]
        sdk = LmuIrsdk(source_factory=lambda: Source(frames), clock=lambda: now[0], journal=Mock())
        sdk.lap_verdicts = Mock()
        live = LiveTelemetry(clock=lambda: now[0])
        self.addCleanup(sdk.shutdown)
        live._tick(sdk)
        with (patch.object(live, '_track_fuel') as fuel,
              patch.object(live, '_coach_corners') as coach,
              patch.object(live.radio, 'ingest') as radio,
              patch.object(live.timing_log, 'record') as timing,
              patch.object(live.pit_wall, 'ingest') as pit):
            live._tick(sdk)
            for consumer in (fuel, coach, radio, timing, pit):
                consumer.assert_not_called()
        st = live.status()
        self.assertEqual(len(live.samples), 1)
        self.assertTrue(st['snapshot']['input_fresh'])
        self.assertTrue(st['input_channels']['available'])
        self.assertTrue(st['input_channels']['last_retransmitted'])
        self.assertEqual(st['input_channels']['retransmitted_ticks'], 1)


class M7JournalAndRotationTests(unittest.TestCase):
    def test_slip_fields_include_m7_numeric_diagnostics_without_per_frame_car_track_names(self):
        for field in ('tc_active', 'abs_active', 'engine_rpm', 'clutch_ratio',
                      'speed_limiter_active', 'individual_phase'):
            self.assertIn(field, SLIP_FIELDS)
        for verbose in ('car_name', 'track_name', 'vehicle_model', 'traffic', 'scoring_cars'):
            self.assertNotIn(verbose, SLIP_FIELDS)

    def test_slip_test_journal_records_m7_fields_run_metadata_and_sanitizes_invalid_values(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = FrameJournal(folder, clock=lambda: 100.0)
            journal.start(profile='slip-test', run_metadata={'track_path': 'lmu-track-monza',
                                                             'car_path': 'lmu-car-bmw-m4-lmgt3'})
            journal.write(
                {'telemetry_et': 10.0, 'game_version': 14200, 'session_key': 'a' * 64,
                 'tc_active': True, 'abs_active': False, 'engine_rpm': 0.0, 'clutch_ratio': 0.0,
                 'speed_limiter_active': False, 'individual_phase': 5,
                 'car_name': 'Team WRT #32', 'track_name': 'Monza',
                 'slip_test_identity': {'track_path': 'lmu-track-monza', 'car_path': 'lmu-car-bmw-m4-lmgt3'}},
                slip_observation=None,
            )
            journal.write(
                {'telemetry_et': 10.05, 'game_version': 14200, 'session_key': 'a' * 64,
                 'tc_active': 2, 'abs_active': 'bad', 'engine_rpm': float('nan'), 'clutch_ratio': -0.2,
                 'speed_limiter_active': 9, 'individual_phase': 99,
                 'slip_test_identity': {'track_path': 'lmu-track-monza', 'car_path': 'lmu-car-bmw-m4-lmgt3'}},
                slip_observation=None,
            )
            journal.stop()
            raw_text = journal.path.read_text(encoding='utf-8')
            self.assertNotIn('NaN', raw_text)
            rows = [json.loads(line) for line in raw_text.splitlines()]

            header, r0, r1, footer = rows
            self.assertEqual(header['schema_version'], 3)
            self.assertEqual(header['capture_payload'], SLIP_PAYLOAD)
            self.assertEqual(header['slip_fields_revision'], 2)
            self.assertEqual(header['run_metadata']['track_path'], 'lmu-track-monza')
            self.assertEqual(header['run_metadata']['car_path'], 'lmu-car-bmw-m4-lmgt3')

            snap0 = r0['snapshot']
            self.assertIs(snap0['tc_active'], True)
            self.assertIs(snap0['abs_active'], False)
            self.assertEqual(snap0['engine_rpm'], 0.0)
            self.assertEqual(snap0['clutch_ratio'], 0.0)
            self.assertIs(snap0['speed_limiter_active'], False)
            self.assertEqual(snap0['individual_phase'], 5)
            self.assertNotIn('car_name', snap0)
            self.assertNotIn('track_name', snap0)

            snap1 = r1['snapshot']
            for k in ('tc_active', 'abs_active', 'engine_rpm', 'clutch_ratio',
                      'speed_limiter_active', 'individual_phase'):
                self.assertIsNone(snap1[k])

            self.assertIn('run_metadata', footer)
            self.assertEqual(footer['run_metadata']['identities'],
                             [{'track_path': 'lmu-track-monza', 'car_path': 'lmu-car-bmw-m4-lmgt3'}])
            self.assertEqual(footer['run_metadata']['game_versions'], [14200])

    @unittest.skipUnless(os.name == 'nt' and _HAS_SDK, 'Windows and installed LMU SDK required')
    def test_mrotation_decoded_only_when_slip_enabled_and_sdk_supports_it(self):
        layout = load_layout()
        builder = reader_frame(layout)
        builder.set('telemetry.telemInfo[0].mTCMax', 5)
        builder.set('telemetry.telemInfo[0].mABSMax', 5)
        builder.set('telemetry.telemInfo[0].mTC', 3)
        builder.set('telemetry.telemInfo[0].mABS', 2)
        builder.set('telemetry.telemInfo[0].mTCActive', True)
        builder.set('telemetry.telemInfo[0].mABSActive', False)
        builder.set('telemetry.telemInfo[0].mEngineRPM', 6750.0)
        builder.set('telemetry.telemInfo[0].mUnfilteredClutch', 0.0)
        builder.set('scoring.vehScoringInfo[0].mIndividualPhase', 5)
        for i, rot in enumerate((-51.5, -51.2, -52.0, 0.0)):
            builder.set(f'telemetry.telemInfo[0].mWheel[{i}].mRotation', rot)

        # 1. include_slip=False: must NOT decode slip_observation or mRotation
        off_proc = FrameProcessor(layout, include_slip=False)
        raw_off = off_proc.process_frame(builder.data)
        self.assertNotIn('slip_observation', raw_off)

        # 2. include_slip=True: decodes mRotation -> rotation_radps through adapter & slip-test journal
        on_proc = FrameProcessor(layout, include_slip=True)
        raw_on = on_proc.process_frame(builder.data)
        self.assertEqual([w['rotation_radps'] for w in raw_on['slip_observation']['wheels']],
                         [-51.5, -51.2, -52.0, 0.0])

        with tempfile.TemporaryDirectory() as folder:
            journal = FrameJournal(folder, clock=lambda: 100.0)
            journal.start(profile='slip-test')
            sdk = LmuIrsdk(source_factory=lambda: Source([raw_on]), journal=journal, clock=lambda: 100.0)
            sdk.lap_verdicts = Mock()
            self.addCleanup(sdk.shutdown)
            with patch.dict('os.environ', {'IRACING_SLIP_SHADOW': '1'}):
                sdk.startup()
                sdk.freeze_var_buffer_latest()
            journal.stop()

            self.assertIs(sdk['LmuTcActive'], True)
            self.assertEqual(sdk['RPM'], 6750.0)
            self.assertEqual(sdk['Clutch'], 0.0)
            obs = sdk.snapshot['slip_observation']
            self.assertEqual([w['rotation_radps'] for w in obs['wheels']], [-51.5, -51.2, -52.0, 0.0])
            self.assertFalse(obs['wheel_quality']['physics_verified'])
            self.assertFalse(obs['axis_verified'])
            self.assertFalse(obs['coaching_eligible'])

            rows = [json.loads(line) for line in journal.path.read_text(encoding='utf-8').splitlines()]
            snap = rows[1]['snapshot']
            self.assertIs(snap['tc_active'], True)
            self.assertIs(snap['abs_active'], False)
            self.assertEqual(snap['engine_rpm'], 6750.0)
            self.assertEqual(snap['clutch_ratio'], 0.0)
            self.assertEqual(snap['individual_phase'], 5)
            self.assertEqual([w['rotation_radps'] for w in snap['slip_observation']['wheels']],
                             [-51.5, -51.2, -52.0, 0.0])

            # Existing lmu_slip_test.analyse remains compatible with the enriched slip-source-v2 journal.
            from scripts import lmu_slip_test as tool
            report = tool.analyse(journal.path)
            self.assertEqual(report['source_frames'], 1)
            self.assertFalse(report['activation_eligible'])

    @unittest.skipUnless(os.name == 'nt' and _HAS_SDK, 'Windows and installed LMU SDK required')
    def test_missing_mrotation_in_older_sdk_header_is_never_faked(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            shutil.copytree(_SDK, folder, dirs_exist_ok=True)
            header = folder / 'InternalsPlugin.hpp'
            text = header.read_text(encoding='utf-8-sig')
            patched, count = re.subn(r'\bdouble\s+mRotation\s*;', 'double mRotationRemovedForTest;', text, count=1)
            self.assertEqual(count, 1)
            header.write_text(patched, encoding='utf-8')
            old_layout = load_layout(folder)
            proc = FrameProcessor(old_layout, include_slip=True)
            raw = proc.process_frame(reader_frame(old_layout).data)
            for wheel in raw['slip_observation']['wheels']:
                self.assertNotIn('rotation_radps', wheel)

            sdk = LmuIrsdk(source_factory=lambda: Source([raw]), journal=Mock(), clock=lambda: 100.0)
            sdk.lap_verdicts = Mock()
            self.addCleanup(sdk.shutdown)
            with patch.dict('os.environ', {'IRACING_SLIP_SHADOW': '1'}):
                sdk.startup()
                sdk.freeze_var_buffer_latest()
            for wheel in sdk.snapshot['slip_observation']['wheels']:
                self.assertNotIn('rotation_radps', wheel)

    def test_native_rollback_and_replay_never_fabricate_slip_or_mrotation(self):
        native_raw = lmu_frame(50.0, tc_active=True, abs_active=False, engine_rpm=5000.0, clutch_ratio=0.0)
        sdk = LmuIrsdk(source_factory=lambda: Source([native_raw]), journal=Mock(), clock=lambda: 100.0)
        sdk.lap_verdicts = Mock()
        self.addCleanup(sdk.shutdown)
        with patch.dict('os.environ', {'IRACING_SLIP_SHADOW': '1'}):
            sdk.startup()
            sdk.freeze_var_buffer_latest()
        obs = sdk.snapshot['slip_observation']
        self.assertEqual(obs['source'], 'LMU_NATIVE')
        self.assertFalse(obs['supported'])
        self.assertNotIn('wheels', obs)
        # Native rollback still exposes verified LmuTcActive / RPM / Clutch!
        self.assertIs(sdk['LmuTcActive'], True)
        self.assertEqual(sdk['RPM'], 5000.0)
        self.assertEqual(sdk['Clutch'], 0.0)

        # Normalised replay keeps LMU_REPLAY and never fabricates live slip or rotation_radps.
        replay_sdk = LmuIrsdk(source_factory=lambda: Source([deepcopy(native_raw)]),
                              journal=Mock(), clock=lambda: 100.0, normalised=True)
        replay_sdk.lap_verdicts = Mock()
        self.addCleanup(replay_sdk.shutdown)
        with patch.dict('os.environ', {'IRACING_SLIP_SHADOW': '1'}):
            replay_sdk.startup()
            replay_sdk.freeze_var_buffer_latest()
        replay_obs = replay_sdk.snapshot['slip_observation']
        self.assertEqual(replay_obs['source'], 'LMU_REPLAY')
        self.assertFalse(replay_obs['supported'])
        self.assertNotIn('wheels', replay_obs)
        self.assertIs(replay_sdk['LmuTcActive'], True)

    @unittest.skipUnless(os.name == 'nt' and _HAS_SDK, 'Windows and installed LMU SDK required')
    def test_invalid_mrotation_sanitized_while_zero_and_signed_preserved(self):
        layout = load_layout()
        builder = reader_frame(layout)
        for i, rot in enumerate((0.0, -45.2, float('nan'), 5000.0)):
            builder.set(f'telemetry.telemInfo[0].mWheel[{i}].mRotation', rot)
        raw = FrameProcessor(layout, include_slip=True).process_frame(builder.data)
        sdk = LmuIrsdk(source_factory=lambda: Source([raw]), journal=Mock(), clock=lambda: 100.0)
        sdk.lap_verdicts = Mock()
        self.addCleanup(sdk.shutdown)
        with patch.dict('os.environ', {'IRACING_SLIP_SHADOW': '1'}):
            sdk.startup()
            sdk.freeze_var_buffer_latest()
        rotations = [w['rotation_radps'] for w in sdk.snapshot['slip_observation']['wheels']]
        self.assertEqual(rotations, [0.0, -45.2, None, None])

    def test_legacy_and_new_journal_schemas_parse_without_coercing_missing_fields(self):
        from lmu_journal import read_journal_summary
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # Legacy slip-source-v2 (missing tc_active/abs_active/engine_rpm/clutch_ratio)
            old_v2 = root / 'old_v2.jsonl'
            old_v2.write_text(
                json.dumps({'type': 'LIFECYCLE', 'reason_code': 'STARTED', 'schema_version': 3,
                            'capture_profile': 'slip-test', 'capture_payload': 'slip-source-v2'}) + '\n'
                + json.dumps({'type': 'SNAPSHOT', 'schema_version': 3, 'sequence': 0,
                              'snapshot': {'telemetry_et': 10.0, 'gear': 3, 'slip_observation': None}}) + '\n'
                + json.dumps({'type': 'LIFECYCLE', 'reason_code': 'STOPPED', 'schema_version': 3}) + '\n',
                encoding='utf-8',
            )
            summary = read_journal_summary(old_v2)
            self.assertEqual(summary['schema_version'], 3)
            self.assertEqual(summary['capture_payload'], 'slip-source-v2')
            self.assertEqual(summary['snapshot_rows'], 1)
            self.assertEqual(summary['field_counts']['tc_active']['missing'], 1)
            self.assertEqual(summary['field_counts']['engine_rpm']['missing'], 1)
            self.assertEqual(summary['field_counts']['clutch_ratio']['missing'], 1)
            self.assertEqual(summary['field_counts']['tc_active']['false'], 0)
            self.assertEqual(summary['field_counts']['engine_rpm']['zero'], 0)

    def test_archived_journals_read_only_compatibility_and_immutability(self):
        from lmu_journal import read_journal_summary
        archive_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        candidates = (
            ('slip-v2.jsonl', {'capture_profile': 'slip-test', 'capture_payload': 'slip-source-v2'},
             {'slip_observation': None}),
            ('slip-v1.jsonl', {'capture_profile': 'slip-test'},
             {'tc_active': False, 'abs_active': False, 'engine_rpm': 0.0, 'clutch_ratio': 0.0}),
            ('standard.jsonl', {}, {}),
        )
        for name, metadata, fields in candidates:
            path = archive_dir / name
            rows = [{'type': 'LIFECYCLE', 'reason_code': 'STARTED', 'schema_version': 3, **metadata}]
            rows.extend({'type': 'SNAPSHOT', 'schema_version': 3, 'sequence': i,
                         'snapshot': {'telemetry_et': 10.0 + i, 'gear': 3, **fields}} for i in range(21))
            rows.append({'type': 'LIFECYCLE', 'reason_code': 'STOPPED', 'schema_version': 3})
            original = ''.join(json.dumps(row) + '\n' for row in rows).encode('utf-8')
            path.write_bytes(original)
            self.assertTrue(path.is_file())
            before = path.stat()
            summary = read_journal_summary(path, max_rows=20)
            after = path.stat()
            self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
            self.assertEqual(summary['schema_version'], 3)
            self.assertGreater(summary['snapshot_rows'], 0)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(summary['snapshot_rows'], 20)
            self.assertEqual(summary['capture_profile'], metadata.get('capture_profile', 'standard'))
            self.assertEqual(summary['capture_payload'], metadata.get('capture_payload'))
            counts = summary['field_counts']
            if name == 'slip-v2.jsonl':
                self.assertEqual(counts['abs_active']['missing'], 20)
                self.assertEqual(counts['tc_active']['false'], 0)
                self.assertEqual(counts['abs_active']['false'], 0)
                self.assertEqual(counts['engine_rpm']['zero'], 0)
                self.assertEqual(counts['clutch_ratio']['zero'], 0)
                self.assertEqual(summary['field_counts']['tc_active']['missing'], summary['snapshot_rows'])
                self.assertEqual(summary['field_counts']['engine_rpm']['missing'], summary['snapshot_rows'])
                self.assertEqual(summary['field_counts']['clutch_ratio']['missing'], summary['snapshot_rows'])
            elif name == 'slip-v1.jsonl':
                self.assertEqual(counts['tc_active']['false'], 20)
                self.assertEqual(counts['abs_active']['false'], 20)
                self.assertEqual(counts['engine_rpm']['zero'], 20)
                self.assertEqual(summary['field_counts']['clutch_ratio']['zero'], summary['snapshot_rows'])
                self.assertEqual(summary['field_counts']['tc_active']['missing'], 0)


if __name__ == '__main__':
    unittest.main()
