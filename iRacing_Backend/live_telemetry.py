"""Read-only iRacing SDK sampling and bounded, timestamped question context."""
from __future__ import annotations
from live_coaching import LiveCoaching
from temerario_controls import CAR as TEMERARIO
from live_energy import EnergyWatch
from live_views import LiveViews
from live_reporting import LiveReporting
from live_drive_lifecycle import DriveLifecycle, sdk_boolean
from live_input_channels import InputChannelTracker, idle_input_channels_view
from live_pipeline_diagnostics import GCWindow, PipelineDiagnostics, ReadWait
from live_delay_probe import DelayProbe, cpu_sample
from time import perf_counter

from collections import deque
from contextlib import contextmanager, nullcontext
import ctypes
import gc
import logging
import math
import random
import statistics
import os
import sys
import threading
import time
import uuid
from race_engineer import RaceEngineer, read_race, parse_measure, confirmed_position, wheel_order
from spotter import AlongsideSpeed, Spotter
from race_radio import RaceRadio
from qualifying_traffic import is_open_qualifying
from radio_policy import TrackSpeechWindows, HOLD_DEFAULT_S
from speech_window_cache import SpeechWindowCache
import radio_phrases
from live_corners import LiveCornerCoach, call_seconds, CALL_EARLY_S
from live_formation import FormationBrief, RaceHistory, history_facts
from radio_audio import shown_text
from live_controls import ControlAdvisor
from control_recommendations import ControlRecommendations
from corner_controls import CornerControls
from race_wheelspin import RaceWheelspin
from tc_exit_coach import ExitCoach
from race_braking import WetAbsReminder
from setup_advisor import SetupAdvisor
from setup_capabilities import read_setup_channels,session_setup_values,fixed_setup
from race_result import RaceResultTracker
from live_drill import CornerDrill, VOICE_KINDS as DRILL_VOICE
from practice_live import LivePractice
from overlay_session import session_panel
from overlay_cards import OverlayLapEvents
from radio_audio import CALLS as FIXED_CALLS
from live_sectors import LapSectors, RivalSectors, place_name
from live_damage import DamageWatch, PitStopWatch, damage_parts, repair_parts
from live_pit import COLD_TYRE_S, PitKnowledge, PitLossWatch, TyreWatch, clear_entry_flags, stall_estimate, tyre_advice
from timing_log import TimingLog
from traffic_log import TrafficLog, traffic_snapshot
from oval_spotter import track_context, read_pacing
from banter_shadow import BanterShadow
from oval_procedures import OvalProcedures
from driving_service import DrivingLearningService

logger = logging.getLogger('iRacingLive')

# Python 3.11+ uses a waitable timer for sleep on Windows. Event.wait can
# round a 30 Hz deadline to the next 15.6 ms tick. Never change system timers.
_sample_sleep = time.sleep if os.name == 'nt' and sys.version_info >= (3, 11) else None


def number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _fuel_flags_changed(before, after):
    # Losing the channel is different from a confirmed clear track.
    return before != after and (before is None or after is None or bool((int(before) ^ int(after)) & 0xC119))


def _repair_revised(old, sample):
    """An active repair can count down one 60 Hz tick on a held iRacing clock."""
    for key in ('pit_repair_left_s', 'pit_optional_repair_left_s'):
        if old.get(key) == sample.get(key):
            continue
        a, b = number(old.get(key)), number(sample.get(key))
        tick = number(old.get('session_tick'))
        # The original positive timer has already excluded fuel-only delay.
        # Never admit a start, end, missing value or a changed service here.
        if not (a is not None and b is not None and 0 < b < a and a-b <= .017
                and tick is not None and tick.is_integer() and number(sample.get('session_tick')) == tick+1
                and old.get('track_surface') == sample.get('track_surface') == 1
                and old.get('pit_service_status') == sample.get('pit_service_status') == 1
                and sample.get('on_pit_road') is True):
            return True
    return False


def session_identity(weekend, driver_info):
    drivers = driver_info.get('Drivers') or []
    driver = next((d for d in drivers if d.get('CarIdx') == driver_info.get('DriverCarIdx')), {})
    return {
        'session_id': str(weekend.get('SessionID') or ''),
        **({'lmu_shared_session': weekend['LmuSharedSession']} if weekend.get('LmuSharedSession') else {}),
        'series_id': str(weekend.get('SeriesID') or ''),
        'subsession_id': str(weekend.get('SubSessionID') or ''),
        'track_id': str(weekend.get('TrackID') or ''),
        'track_path': weekend.get('TrackName') or '',
        'track_name': weekend.get('TrackDisplayName') or '',
        'track_config': weekend.get('TrackConfigName') or '',
        'car_id': str(driver.get('CarID') or ''),
        **({'car_version': driver_info['DriverCarVersion']}
           if driver.get('CarPath') == TEMERARIO and driver_info.get('DriverCarVersion') else {}),
        'car_path': driver.get('CarPath') or '',
        'car_name': driver.get('CarScreenName') or '',
    }


CHANNELS = {
    **{f'{w}_wheel_speed': f'{w}speed' for w in ('LF','RF','LR','RR')},
    **{f'{w}_shock': f'{w}shockDefl' for w in ('LF','RF','LR','RR')},
    **{f'{w}_rumble': f'Tire{w}_RumblePitch' for w in ('LF','RF','LR','RR')},
    'session_time': 'SessionTime', 'session_num': 'SessionNum', 'session_tick': 'SessionTick', 'lap_number': 'Lap',
    'distance_pct': 'LapDistPct', 'speed_mps': 'Speed', 'brake': 'Brake',
    'throttle': 'Throttle', 'throttle_raw': 'ThrottleRaw', 'brake_raw': 'BrakeRaw',
    'pitch_rate': 'PitchRate', 'roll_rate': 'RollRate',
    'steering_rad': 'SteeringWheelAngle', 'steering_lock_ratio': 'SteeringLockRatio', 'gear': 'Gear',
    'rpm': 'RPM', 'clutch': 'Clutch',
    'fuel_l': 'FuelLevel', 'virtual_energy_pct': 'VirtualEnergyPct', 'brake_bias': 'dcBrakeBias', 'abs_setting': 'dcABS',
    'tc_setting': 'dcTractionControl', 'tc_setting_2': 'dcTractionControl2',
    'tc_active': 'LmuTcActive', 'on_track': 'IsOnTrack', 'on_pit_road': 'OnPitRoad',
    'is_replay': 'IsReplayPlaying', 'track_temp_c': 'TrackTempCrew',
    'air_temp_c': 'AirTemp', 'incidents': 'PlayerCarMyIncidentCount',
    'incident_severity': 'PlayerIncidents',
    'car_left_right': 'CarLeftRight',
    'car_ahead_m': 'CarDistAhead', 'car_behind_m': 'CarDistBehind',
    'session_state': 'SessionState', 'session_flags': 'SessionFlags',
    'session_time_remaining_s': 'SessionTimeRemain', 'session_laps_remaining': 'SessionLapsRemainEx',
    'lap_completed': 'LapCompleted', 'lap_last_s': 'LapLastLapTime', 'lap_best_s': 'LapBestLapTime',
    'lap_current_s': 'LapCurrentLapTime',
    'track_surface': 'PlayerTrackSurface',
    'position': 'PlayerCarPosition', 'class_position': 'PlayerCarClassPosition',
    'engine_warnings': 'EngineWarnings', 'pit_service_status': 'PlayerCarPitSvStatus',
    'pit_repair_left_s': 'PitRepairLeft', 'pit_optional_repair_left_s': 'PitOptRepairLeft',
    'tow_time_s': 'PlayerCarTowTime',
    'abs_active': 'BrakeABSactive', 'yaw_rate': 'YawRate',
    'lat_accel_mps2': 'LatAccel', 'long_accel_mps2': 'LongAccel', 'vert_accel_mps2': 'VertAccel',
    'track_wetness': 'TrackWetness', 'declared_wet': 'WeatherDeclaredWet', 'tire_compound': 'PlayerTireCompound',
    'pit_sv_fuel': 'PitSvFuel', 'pit_sv_flags': 'PitSvFlags',
    'pit_sv_tire_compound': 'PitSvTireCompound',
    **{f'pit_sv_{wheel.lower()}p': f'PitSv{wheel}P' for wheel in ('LF','RF','LR','RR')},
    'finish_status': 'PlayerFinishStatus',
    'virtual_energy_sample_time': 'VirtualEnergySampleTime',
    'lmu_parts_detached': 'LmuPartsDetached', 'lmu_overheating': 'LmuOverheating',
    'lmu_warning_sample_time': 'LmuWarningSampleTime',
    'lmu_last_impact_et': 'LmuLastImpactET', 'lmu_last_impact_magnitude': 'LmuLastImpactMagnitude',
    'lmu_lap_invalidated': 'LmuLapInvalidated', 'lmu_count_lap_flag': 'LmuCountLapFlag',
    'lmu_track_limits_steps': 'LmuTrackLimitsSteps', 'lmu_wheels': 'LmuWheels',
    'lmu_track_limits_steps_per_penalty': 'LmuTrackLimitsStepsPerPenalty',
    'lmu_wheel_sample_time': 'LmuWheelSampleTime',
    'lmu_scoring_sample_time': 'LmuScoringSampleTime', 'lmu_telemetry_sample_time': 'LmuTelemetrySampleTime',
    'lmu_scoring_held': 'LmuScoringHeld',
    'lmu_telemetry_updated': 'LmuTelemetryUpdated', 'lmu_scoring_updated': 'LmuScoringUpdated',
    'lmu_individual_phase': 'LmuIndividualPhase',
    'lmu_rpm_quality': 'LmuRpmQuality', 'lmu_clutch_quality': 'LmuClutchQuality',
    'lmu_abs_active_quality': 'LmuAbsActiveQuality', 'lmu_tc_active_quality': 'LmuTcActiveQuality',
}


GAME_NAMES = {'iracing': 'iRacing', 'lmu': 'LMU'}
TREAD_CHANNELS = tuple(f'{corner}wear{part}' for corner in ('LF', 'RF', 'LR', 'RR') for part in ('L', 'M', 'R'))

# AlignedReference.window and CornerDiagnostics need a longer trail than
# voice and tire coaching. Include the vetoes and conditions, not just pedals.
_OVERLAY_HISTORY_FIELDS = (
    'session_time', 'wall_time', 'run_id', 'lap_number', 'distance_pct',
    'brake', 'throttle', 'steering_rad', 'speed_mps',
    'on_track', 'is_replay', 'on_pit_road', 'session_flags', 'car_left_right', 'incidents',
    'fuel_l', 'track_temp_c', 'track_wetness', 'tire_compound',
)


class LiveTelemetry(LiveReporting, LiveViews, LiveCoaching):
    SAMPLE_RATE_HZ, BUFFER_SECONDS = 30, 180
    _settle_due, _settled_at = False, -math.inf  # see _settle_heap

    def __init__(self, sdk_factory=None, clock=time.time, result_observer=None, *, retain_full_history=False):
        self.clock = clock
        self.sdk_factory = sdk_factory
        self.slip_shadow_enabled = os.getenv('IRACING_SLIP_SHADOW', '1') == '1'
        from slip_safety import SlipSafety
        self.slip_safety = SlipSafety(clock=self.clock)
        self._slip_setup = None
        self.result_observer = result_observer
        self._result_read_at = -math.inf
        self.lock = threading.RLock()
        self.drive_lifecycle = DriveLifecycle()
        self.stop_event = threading.Event()
        self.overlay_updated = threading.Event()
        self.thread = None
        self.samples = deque(maxlen=self.SAMPLE_RATE_HZ * self.BUFFER_SECONDS)
        self._overlay_points = None
        self._retain_full_history = retain_full_history
        self._full_sample_count = 0
        self.identity = {}
        self.game = 'iracing'
        self.pipeline_diagnostics = PipelineDiagnostics()
        self.input_channel_tracker = InputChannelTracker()
        self._race_read_at, self._race_session = -math.inf, None
        self.run_id = None
        self.overlay_preparation = None
        self.state = 'STOPPED'
        self.message = '실시간 수집을 시작하지 않았습니다.'
        self.hotkey_down = False
        self.button_owns_f8 = lambda game, key_state: False
        self.wait_f8_release = False
        self.hotkey_serial = 0
        self.hotkey_events = deque(maxlen=32)
        self.last_clock = None
        self.lap_fuel = None
        self.fuel_history = deque(maxlen=5)
        self.energy = EnergyWatch()
        self.fuel_feedback = deque(maxlen=3)
        self.speech_windows = TrackSpeechWindows()
        self.speech_window_cache = SpeechWindowCache()
        self.speech_hold_s = HOLD_DEFAULT_S   # seconds before braking/steering in which no call starts; below zero is off
        self.pit_wall = RaceEngineer()
        self.spotter = Spotter()
        self.banter = BanterShadow()
        self.oval_procedures = OvalProcedures()
        self.alongside = AlongsideSpeed()     # how fast the car beside us passes (iRacing lap positions)
        self.radio = RaceRadio()
        from race_plan import RacePlan
        self.race_plan = RacePlan()
        self.plan_options = {}
        self.radio.pit_trial_due = self._pit_trial_due
        self.radio.plan_valid = lambda item, now: self.race_plan.pending_valid(self, item, now)
        self.pit_wall.traffic = self.radio.traffic
        self.pit_wall.shared_traffic = True
        self.corners = LiveCornerCoach()
        self.driving_learning = DrivingLearningService()
        self.driving_audio_ready = lambda text: False
        self.radio.driving_valid = lambda token, now: self.driving_learning.valid(token,now)
        self.radio.driving_result_valid = lambda token, now: self.driving_learning.valid_result(token,now)
        self.radio.corner_conflicts = lambda corner, cause, now: self.driving_learning.corner_conflicts(corner,cause,now)
        self.controls = ControlAdvisor(self.radio.control_trials)
        self.corner_controls = CornerControls()
        self.wheelspin = RaceWheelspin()
        self.tc_exit = ExitCoach()
        self.radio.tc_exit_valid = lambda token, now, text: self.tc_exit.valid(
            token, self.radio.latest, self.radio, now, text)
        self.wet_abs = WetAbsReminder()
        self.radio.wet_abs_valid = lambda token,now:self.wet_abs.event_valid(token,self.radio.latest,self.radio,now)
        self.radio.corner_bias_valid = lambda token,now:self.corner_controls.bias_valid(token,self.radio.latest,self.radio,now)
        self.radio.wheelspin_valid = lambda token, now, text: self.wheelspin.valid(
            token, self.radio.latest, now, self.radio, text)
        self.control_recommendations = ControlRecommendations(self.radio)
        self.setup_advisor = SetupAdvisor()
        self.setup_audio_ready = lambda text:False
        self.brief_audio_ready = lambda role, parts: False
        self.race_result = RaceResultTracker()
        self._corner_failure = False
        self._control_lap = None
        self._corner_call = (None, [])
        self.formation = FormationBrief()
        self.race_history = RaceHistory()        # in memory unless the app gives it a file
        self.history_lookup = None               # the last analysed session at a track, when the app provides it
        self.notes_lookup = None
        from formation_archive import FormationArchive
        from formation_text import FormationContext, FormationLapRecords
        self.formation_archive = FormationArchive(self)
        self.formation_context = FormationContext()
        self.formation_records = FormationLapRecords()
        self._history_saved = None
        self._briefed = {}
        self._brief_attempts = {}
        self._stint = {}
        self.lap_sectors = LapSectors()
        self.rival_sectors = RivalSectors()
        self.damage = DamageWatch()
        self.pit_stop = PitStopWatch()
        self.pit_knowledge = PitKnowledge()   # in memory until the backend gives it a file beside the database
        self.timing_log = TimingLog()         # raw race timing (F2Time study); written only once the backend gives it a folder
        self.traffic_log = TrafficLog()
        self.tyres = TyreWatch()
        self.pit_loss = PitLossWatch()
        self.drill = CornerDrill(clock)          # today's practice corner with Active Reset (live_drill)
        self.practice = LivePractice()
        self.overlay_laps = OverlayLapEvents()
        self._drill_spoken = 0
        self.pit_rule = None                  # 'CONCURRENT' or 'SEQUENTIAL', as the driver set it for this series
        self.race_options = {'reserve_laps': .5, 'pit_loss_s': None, 'fuel_save_mode': 'finish'}
        self._logged_failure = -math.inf
        self._link = None                     # last logged link state, so drops leave a trace
        self._link_observation = (None, None)  # actual recent SDK state, independent of log deduplication

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.pit_knowledge.enable_background()
        if self.speech_window_cache is None:
            self.speech_window_cache = SpeechWindowCache()
        self.timing_log.resume()
        self.driving_learning.resume()
        self.formation_archive.closing = False
        self.thread = threading.Thread(target=self._loop, kwargs={'monitor': True},
                                       name='iracing-live-reader', daemon=True)
        self.thread.start()

    def stop(self):
        primary = None
        try:
            self.stop_event.set()
            if self.thread:
                self.thread.join(timeout=3)
            if self.speech_window_cache is not None:
                # Shutdown only: allow up to 3 more seconds after the reader join
                # for pending writes; stuck OS I/O remains best effort. No reader I/O.
                self.speech_window_cache.close(wait=True)
                self.speech_window_cache = None
            self.traffic_log.close()
            self.driving_learning.close()
            self.formation_archive.close()
            with self.lock:
                self._overlay_points = None
                self._flush_timing()
            self.timing_log.close()
        except BaseException as error:
            primary = error
            raise
        finally:
            # The runtime retries other stores on failure, but does not own this writer.
            try:
                knowledge = getattr(self, 'pit_knowledge', None)
                if knowledge is not None and not knowledge.flush():
                    if knowledge.writer_alive():
                        raise TimeoutError('Pit knowledge writer still running at shutdown')
                    logger.warning('Pit knowledge save incomplete at shutdown')
            except BaseException as secondary:
                if primary is None:
                    raise
                primary.add_note(f'Pit knowledge cleanup: {secondary!r}')

    def _flush_timing(self):
        try:
            self.timing_log.flush()
        except OSError:
            logger.exception('Could not flush the final race timing samples')

    def flush_race_timing(self, run_id=None):
        """Synchronize the partial batch before a local export or graph read."""
        with self.lock:
            if run_id is None or self.timing_log.run_id == run_id:
                self.timing_log.flush()
        return self.timing_log.flush_wait(run_id=run_id)

    def flush_session_logs(self, run_id=None):
        """Export-only barrier; the SDK and timing graphs never wait on traffic I/O."""
        timing_ready = self.flush_race_timing(run_id)
        traffic_ready = self.traffic_log.flush_wait()
        return timing_ready and traffic_ready

    def radio_delivery(self, identifier, status, *, dropped_parts=0, session_time=None, playback=None, reason=''):
        with self.lock:
            now = self.clock()
            # Playback receipts survive ACK and opportunity expiry. Prefixes and
            # RaceRadio.delivery's return value are not ownership evidence.
            receipt = self.radio._deliveries.get(identifier)
            control_status = status
            if (receipt and self.run_id and self.run_id == self.radio.run_id == receipt['run_id']
                    and receipt.get('control_attempt') and status != 'observed'):
                attempt = receipt['control_attempt']
                if not receipt.get('completed'):
                    stage = 'partial' if status == 'completed' and dropped_parts else status
                    self.radio.control_trials.trace(attempt.control, attempt.opportunity, stage, self.radio.latest,
                                                    attempt.level, receipt['attempt_number'])
                began = attempt.started
                attempt.feedback(identifier, status, now, reason, playback)
                if not began and attempt.started:
                    if status not in ('started', 'completed'):
                        control_status = 'started'
                    if identifier != attempt.identifier:
                        # A late start consumes the same opportunity, including
                        # a queued replacement, never an unrelated later offer.
                        self.control_recommendations.delivery(attempt.identifier, 'cancelled', now)
                elif attempt.started and attempt.started_id != identifier:
                    control_status = 'cancelled'
                if (receipt['key'] == 'control_tc_wheelspin' and attempt.level == 'B' and status == 'completed'
                        and attempt.started_id == identifier and not dropped_parts and not receipt.get('completed')):
                    sample = self.radio.latest
                    card = self.wheelspin.completed_trial(attempt, self.radio, sample, now)
                    if card:
                        self.corner_controls.completed_trial(card, sample)
                    else:
                        self.radio.control_trials.trace('tc', attempt.opportunity, 'inconclusive', sample, 'B')
            if (self.run_id and self.run_id == self.radio.run_id
                    and receipt and receipt['run_id'] == self.run_id
                    and receipt.get('control_delivery') and status != 'observed'):
                self.control_recommendations.delivery(identifier, control_status, now)
                if control_status == 'started' and status != 'started':
                    self.control_recommendations.delivery(identifier, status, now)
            self.driving_learning.delivery(identifier, status, dropped_parts)
            self.wheelspin.delivery(identifier, control_status)
            self.wet_abs.delivery(identifier,control_status)
            self.corner_controls.bias_delivery(identifier,control_status)
            receipt = self.radio.delivery(identifier, status, dropped_parts=dropped_parts, session_time=session_time,
                                         playback=playback, now=now)
            if receipt and 'plan_token' in receipt:
                self.race_plan.delivered(receipt['key'],receipt['plan_token'],now)
            if receipt and receipt.get('brief'):
                commit = dict(receipt['brief'])
                commit['at'] = now
                average = commit.pop('stint_average', None)
                self._briefed.update(commit)
                if average is not None and self._stint.get('average') == average:
                    self._stint['average'] = None

    @contextmanager
    def _timed_lock(self, section):
        started = time.perf_counter()
        with self.lock:
            acquired = time.perf_counter()
            try:
                yield
            finally:
                self.pipeline_diagnostics.observe_lock(
                    self.run_id, self.game, section, acquired - started, time.perf_counter() - acquired)

    def ingest(self, identity, sample, race=None):
        """Also used by isolated tests. Never accepts telemetry through an HTTP endpoint."""
        raw_rpm = sample.get('rpm')
        raw_clutch = sample.get('clutch')
        raw_abs_active = sample.get('abs_active')
        raw_tc_active = sample.get('tc_active')
        has_lmu_ts = 'lmu_telemetry_sample_time' in sample
        raw_lmu_ts = sample.get('lmu_telemetry_sample_time')
        raw_tel_updated = sample.get('lmu_telemetry_updated')
        raw_session_tick = sample.get('session_tick')
        adapter_quality = {
            'rpm': sample.get('lmu_rpm_quality'),
            'clutch': sample.get('lmu_clutch_quality'),
            'abs_active': sample.get('lmu_abs_active_quality'),
            'tc_active': sample.get('lmu_tc_active_quality'),
        }
        sample = {key: (None if isinstance(value, float) and not math.isfinite(value) else value) for key, value in sample.items()}
        session_time = number(sample.get('session_time'))
        if session_time is None:
            return
        now = self.clock()
        with self._timed_lock('ingest'):
            self.overlay_preparation = None
            if identity.get('game') in ('iracing', 'lmu'):
                self.game = identity['game']
            identity = {**identity, 'session_num': sample.get('session_num')}
            changed = identity != self.identity or (self.last_clock is not None and session_time < self.last_clock - 2)
            if changed or self.run_id is None:
                if self.run_id is not None:
                    self.drill.stop('SESSION_CHANGED')
                    self.practice.reset('SESSION_CHANGED')
                self._settle_due = True
                self.samples.clear()
                self._overlay_points = None
                self._full_sample_count = 0
                self.lap_fuel = None
                self.fuel_history.clear()
                self.fuel_feedback.clear()
                self._fuel_measured_at = self._fuel_previous_at = self._fuel_condition = None
                self.energy.reset()
                self.speech_windows.reset()
                self.pit_wall.reset()
                self.spotter.reset()
                self.radio.reset()
                self.race_plan = type(self.race_plan)()
                self.corners.reset()
                self.driving_learning.reset()
                self.controls.reset()
                self.corner_controls.reset()
                self.tc_exit.reset()
                self.wheelspin = RaceWheelspin()
                self.wet_abs = WetAbsReminder()
                self.control_recommendations.reset()
                self.setup_advisor.reset()
                self.race_result.reset()
                self._control_lap = None
                self._control_checked_at = -1e9
                self.lap_sectors.reset()
                self.overlay_laps.reset()
                self.rival_sectors.reset()
                self.damage.reset()
                self.pit_stop.reset()
                self.tyres.reset()
                self.pit_loss.reset()
                self._stint = {}
                self._briefed = {}
                self._brief_attempts = {}
                self.run_id = str(uuid.uuid4())
                self.identity = identity
                self.input_channel_tracker.reset(run_id=self.run_id, game=self.game)
                self.spotter.configure_track(identity)
            self.last_clock = session_time
            sample.update(self.input_channel_tracker.observe(
                run_id=self.run_id, game=self.game, session_time=session_time,
                raw_rpm=raw_rpm, raw_clutch=raw_clutch,
                raw_abs_active=raw_abs_active, raw_tc_active=raw_tc_active,
                telemetry_sample_time=raw_lmu_ts, telemetry_sample_time_present=has_lmu_ts,
                telemetry_updated=raw_tel_updated, session_tick=raw_session_tick,
                adapter_quality=adapter_quality if self.game == 'lmu' else None,
            ))
            if isinstance(sample.get('slip_observation'), dict):
                observation = dict(sample['slip_observation'], session_epoch=self.run_id)
                previous = self.samples[-1] if self.samples else None
                if previous and session_time < previous['session_time']:
                    observation.update(supported=False, body_beta_deg=None, reason_codes=['SOURCE_RESET'])
                sample['slip_observation'] = observation
            if self.samples and self.samples[-1]['session_time'] == session_time:
                self._check_fuel_revision(self.samples[-1], sample, race)
                # A newer tick can withdraw side clearance on a paused session clock.
                before, after = number(self.samples[-1].get('session_tick')), number(raw_session_tick)
                if (self.spotter.run_id == self.run_id and before is not None and after is not None
                        and after > before and sample.get('car_left_right') in (2, 3, 4, 5, 6)):
                    self.spotter.revoke_clear(sample['car_left_right'], now)
                # LMU scoring can revoke an earlier lap without a new telemetry
                # tick. Preserve lifecycle evidence without replaying fuel,
                # audio, question, timing or other telemetry consumers.
                if self.game == 'lmu':
                    self.radio.revoke_lmu_scoring(sample, race, now)
                    self.corner_controls.revoke_scoring(sample)
                    if self.controls.revoke_scoring(sample):
                        active = self.control_recommendations.active
                        if active and active.get('action')=='observe':
                            self.control_recommendations.active = None
                    self._observe_slip(identity,sample,now)
                return
            cache = self.speech_window_cache
            if cache is not None:
                cache.configure(self.speech_windows,identity={**identity,'game':self.game},sample=sample,run_id=self.run_id)
            self.speech_windows.ingest(sample)
            if cache is not None:
                cache.observe(self.speech_windows)
            sample = {**sample, **self.speech_windows.view(sample),
                      'lap_workload_in_s': self.speech_windows.lap_budget(sample),
                      'lap_preparation_ready': self.speech_windows.lap_ready(sample, preparation=True), 'speech_hold_s': self.speech_hold_s}
            if race is not None:
                old_owner = self.pit_wall.fuel_owner
                self.pit_wall.ingest(race, self.run_id, session_time)
                if old_owner is not None and self.pit_wall.fuel_owner != old_owner:
                    self._forget_tank()
                try:
                    self.timing_log.record(race, self.run_id, session_time, identity=identity, wall_time=now)
                except Exception:
                    if not self._briefed.get('timing_log_failed'):
                        self._briefed['timing_log_failed'] = True
                        logger.exception('Race timing log failed; recording stopped for this run')
            if self.samples:
                self._check_fuel_transition(self.samples[-1], sample)
            self._track_fuel(sample)
            sample['fuel_revision'] = self.pit_wall.fuel_revision
            sample['fuel_approach_revision'] = self.pit_wall.fuel_approach_revision
            self.energy.ingest(sample)
            sample['fuel_l_per_lap'] = max(self.fuel_history) if self.fuel_history else None
            sample['fuel_consumption_samples'] = list(self.fuel_history)
            if self.pit_wall.race.get('game') == 'iracing':
                self.pit_wall.observe_leader_white(sample, self.samples[-1] if self.samples else None)
                sample['position_confirmed'] = confirmed_position(self.pit_wall.race, sample, self.pit_wall.race_at)
            if sample.get('session_state') == 5:
                if (self.last_clock is not None and self.samples and sample.get('on_track') is True
                        and sample.get('is_replay') is False and self.pit_wall.run_id == self.run_id
                        and 0 < session_time - self.samples[-1]['session_time'] <= .5):
                    self.pit_wall.confirm_white_crossing(sample, sample.get('session_flags'), self.samples[-1])
                endpoint = self.pit_wall.final_progress
                completed, pct = number(sample.get('lap_completed')), number(sample.get('distance_pct'))
                if endpoint is not None and completed is not None and pct is not None and 0 <= pct <= 1:
                    sample['fuel_finish_remaining_laps'] = max(0, endpoint-completed-pct)
            # Only explicitly open qualifying has shared-track side calls. Lone/unknown qualifying
            # keeps its existing silence. Use this tick's metadata, including the first session sample.
            session_metadata = race if race is not None else self.radio.metadata
            session = str(session_metadata.get('session_type') or '').strip().lower()
            if ('qual' in session and not is_open_qualifying(session_metadata)) or (session == 'race' and sample.get('session_state') in (1, 2, 3)
                    and self.spotter.profile != 'ASPHALT_OVAL'):
                self.spotter.reset()
            else:
                self.spotter.ingest(sample, self.run_id, now)
            sample['tire_set_id'] = self.tyres.fitted_lap
            self.radio.ingest(sample, self.run_id, now, race, game=self.game)
            self.radio.control_trials.observe(self.run_id, identity, self.radio.metadata.get('session_type'), now)
            if race is not None:
                log = self.radio.control_trials
                for control in ('tc','abs'):
                    if log.eligible[control]:
                        if not self.radio.control_available(control):
                            log.mark(control, 'session_rules', 'restricted_by_rules')
                        if sample.get('setup_fixed') is True:
                            log.mark(control, 'setup', 'fixed_setup_observed')
            self.formation_records.ingest(sample, self.run_id, self.game, list(self.radio.laps))
            formation_context = self.formation_context.ingest(self.radio.metadata, self.run_id)
            if formation_context.get('official_grid') and not self.radio.metadata.get('official_grid'):
                self.radio.metadata['official_grid'] = formation_context['official_grid']
            # Only the pre-grid display and formation briefing read this cache.
            # Result writes have their own submission in _keep_result.
            if (race is not None and sample.get('session_state') in (1, 2, 3)
                    and (self.race_history.path or self.history_lookup or self.notes_lookup)):
                self.formation_archive.submit(self.identity, now)
            self.race_result.ingest(sample, self.radio.metadata, self.run_id, now)
            traffic = self._coach_corners(identity, sample, now)
            self._observe_slip(identity, sample, now, traffic=traffic)
            self.race_plan.ingest(self, sample, race, now)
            try:
                expected = (self.drill.plan or {}).get('identity')
                actual = {'car': str(identity.get('car_path') or identity.get('car_name') or ''),
                          'track': str(identity.get('track_id') or identity.get('track_name') or ''),
                          'config': str(identity.get('track_config') or '')}
                if expected and expected != actual:
                    self.stop_drill('IDENTITY_CHANGED')
                if not self.drill_allowed(sample):
                    if self.drill.plan:
                        self.stop_drill('SESSION_CHANGED')
                    self.practice.pause()
                else:
                    self.drill.ingest(sample, self.radio.metadata.get('track_length_m'))
                    self.practice.ingest(identity, sample, self.run_id, self.drill)
                self._speak_drill(now)
            except Exception:
                if not self._briefed.get('drill_failed'):
                    self._briefed['drill_failed'] = True
                    logger.exception('Corner drill failed; continuing without it')
            try:
                self._track_sectors(identity, sample, race, session_time)
            except Exception:
                if not self._briefed.get('sectors_failed'):
                    self._briefed['sectors_failed'] = True
                    logger.exception('Sector timing failed; continuing without it')
            self._brief_straight(sample, now)
            self._brief_formation(sample, now)
            self._keep_result(sample)
            self.banter.ingest(sample, self.run_id, now, self.spotter.profile == 'ASPHALT_OVAL')
            self.oval_procedures.ingest(sample, self.run_id, now, self.spotter.profile == 'ASPHALT_OVAL',
                self.radio.metadata.get('session_type') or sample.get('session_type'))
            self.overlay_laps.ingest(sample, self.run_id, self.radio.metadata.get('session_type') or sample.get('session_type'))
            self._append_sample({**sample, 'session_time': session_time, 'wall_time': now, 'run_id': self.run_id})
            self.state = 'CONNECTED'
            self.message = f'{GAME_NAMES.get(self.game, "iRacing")} 실시간 텔레메트리를 읽고 있습니다.'

    def _append_sample(self, sample):
        """Keep the full voice window and at least the tire reader's last 96 samples."""
        self.samples.append(sample)
        if self._retain_full_history:
            return
        self._full_sample_count = min(len(self.samples), self._full_sample_count + 1)
        cutoff = sample['wall_time'] - self.VOICE_HISTORY_SECONDS
        if self._overlay_points is not None and self._overlay_points.stamps[-1] < cutoff:
            self._overlay_points = None
        # Normally one row expires per tick. Bound catch-up under the live
        # lock even after a long stall, suspension, or a wall-clock jump.
        for _ in range(4):
            if self._full_sample_count <= 96:
                break
            index = -self._full_sample_count
            old = self.samples[index]
            if not old['wall_time'] < cutoff:
                break
            # An in-flight snapshot can still reference old. Replace, never mutate.
            reduced = {key: old.get(key) for key in _OVERLAY_HISTORY_FIELDS}
            reduced['_overlay_only'] = True
            self.samples[index] = reduced
            self._full_sample_count -= 1

    def _observe_slip(self, identity, sample, now, *, traffic=None):
        if not self.slip_shadow_enabled:
            return
        try:
            # Share only the strict observation from this tick. Corrections
            # and incomplete coaching passes still need their own check.
            if traffic is None:
                from spotter_context import traffic_context
                traffic = traffic_context(self.radio.metadata, sample.get('session_time'))
            definitions = getattr(self.corners, 'definitions', [])
            self.slip_safety.observe_telemetry(sample, run_id=self.run_id, game=self.game,
                corner_zones=definitions, traffic_context=traffic, observed_at=now, now=now,
                track_length_m=self.radio.metadata.get('track_length_m'))
            if isinstance(sample.get('slip_observation'), dict) and self.game in ('iracing','lmu'):
                self.driving_learning.observe_slip(identity, {**sample, 'traffic_context':traffic},
                    self.run_id, definitions, self.radio.metadata.get('track_length_m'), now,
                    setup=self._slip_setup, safety=self._slip_safety_context(self.run_id,self.game,now=now))
        except Exception:
            if not self._briefed.get('slip_shadow_failed'):
                self._briefed['slip_shadow_failed'] = True
                logger.exception('Slip diagnostics unavailable; telemetry and radio continue')


    def observe_slip_reference(self, view):
        """Accept server-enriched timing, then read safety under the live lock.

        Called by the overlay after its reference lock is released. No SDK,
        reference loader, controller call, or audio/coach lock is entered here.
        """
        from slip_safety import finite
        with self.lock:
            now = self.clock()
            latest = self.samples[-1] if self.samples else None
            at = finite(latest.get('wall_time')) if isinstance(latest, dict) else None
            if (not self.slip_shadow_enabled or not isinstance(view, dict)
                    or view.get('run_id') != self.run_id or not self.run_id
                    or self.state != 'CONNECTED' or at is None or finite(now) is None
                    or not 0 <= now-at < 1):
                return dict(observed_at=None, source_fresh=False, reference_covered=False,
                            reference_age_s=None, unknown_reasons=['REFERENCE_SCOPE_OR_SOURCE_CHANGED'],
                            reason_codes=['REFERENCE_SCOPE_OR_SOURCE_CHANGED'])
            accepted = self.slip_safety.observe_reference(view, game=self.game, now=now)
            result = self._slip_safety_context(self.run_id, self.game, now=now)
            if not accepted:
                # An older overlay frame cannot borrow a later frame's stored
                # positive observation. Keep that later state for its own frame.
                reasons = list(dict.fromkeys((*result.get('reason_codes', ()), 'REFERENCE_WINDOW_NOT_ACCEPTED')))
                result.update(reference_covered=False, reference_age_s=None,
                              unknown_reasons=reasons, reason_codes=list(reasons))
            return result

    # A straight this long is quiet enough for one status line; lines are this far apart at least.
    # Each further sentence of the same call needs three more seconds of straight.
    BRIEF_STRAIGHT_S, BRIEF_EVERY_S, BRIEF_SENTENCE_S = 8., 40., 3.
    BRIEF_REPEAT_S = {'gap_ahead': 90., 'gap_behind': 90., 'position': 300., 'time': 600., 'leader_lap': 600., 'ahead_lap': 300.,
                      'rival_ahead': 180., 'rival_behind': 180., 'catch': 600., 'defend': 300., 'theoretical': 600.,
                      'rejoin': 180., 'stint_ahead': 300., 'stint_behind': 300.}
    STINT_DIFFERENT_LAPS = 3     # a stint this many laps longer or shorter than ours is worth saying
    REJOIN_FUEL_LAPS = 6         # where a stop now comes out is said from this many laps of fuel left
    QUALI_BRIEFS = ('corner', 'delta', 'theoretical')   # existing lap coaching in both kinds; open traffic has a separate measured advisor


    def spotter_link_health(self):
        """Read the existing source only; no SDK access, radio work or context copy."""
        with self._timed_lock('health'):
            now=self.clock()
            sample=self.samples[-1] if self.samples else {}
            observed=sample.get('wall_time')
            age=now-observed if type(observed) in (int,float) and math.isfinite(observed) else None
            if age is not None and (not math.isfinite(age) or age<0):age=None
            link,at=self._link_observation
            link=link if (link in ('DRIVING','OFF_TRACK','REPLAY','DISCONNECTED') and at is not None
                          and 0<=now-at<1) else None
            connected=bool(self.state=='CONNECTED' and age is not None and age<Spotter.FRESH_SECONDS)
            return {'version':1,'checked_at':now,'state':self.state,'connected':connected,
                    'link_state':link,'sample_age_s':round(age,4) if age is not None and age<=120 else None,
                    'run_id':self.run_id if connected else None,'game':self.game if connected else None}

    def spotter_status(self, after=0, *, should_publish=None):
        # The fast event path does not copy the 180-second coaching buffer.
        with self._timed_lock('spotter'):
            now = self.clock()
            view = self.spotter.view(now, after, connected=self.state == 'CONNECTED')
            link, observed_at = self._link_observation
            view['link_state'] = (link if link in ('DRIVING', 'OFF_TRACK', 'REPLAY', 'DISCONNECTED')
                                  and observed_at is not None and 0 <= now-observed_at < 1 else None)
            # A new countdown or withdrawal is eligible for the next 20 ms check.
            # With no drill, avoid extra work on unpublished heartbeats.
            if self.drill.plan is not None:
                view['drill'] = self.drill.fast_view(now)
            if should_publish is not None and not should_publish(view):
                return None
            view['game'] = self.game if self.state == 'CONNECTED' else None
            diagnostics = getattr(self, 'pipeline_diagnostics', None)
            pipeline = diagnostics.snapshot() if diagnostics is not None else None
            if pipeline is not None and pipeline['run_id'] == self.run_id:
                view['pipeline'] = pipeline
            view['radio'] = self.radio.view(now) if self.state == 'CONNECTED' else {'connected': False, 'events': [], 'history': [], 'capabilities': {}}
            if view['radio'].get('connected'):
                view['radio']['fuel_revision'] = self.pit_wall.fuel_revision
                view['radio']['fuel_approach_revision'] = self.pit_wall.fuel_approach_revision
                if self.pit_wall.fuel_recheck_at == view['radio'].get('session_time'):
                    view['radio']['fuel_recheck'] = True
            view['settings'] = self.spotter_settings()
            view['banter_shadow'] = self.banter.view(now) if self.state == 'CONNECTED' else []
            view['oval_shadow'] = self.oval_procedures.view(now) if self.state == 'CONNECTED' else []
            # Only the beeps travel on the fast path; the attempts table is read with /drill.
            if 'drill' not in view:
                view['drill'] = self.drill.fast_view(now)
            return view

    def spotter_settings(self):
        return {'voice': radio_phrases.spotter_voice(), 'formation_calls': self.formation.calls,
                'repeat_seconds': self.spotter.repeat_seconds, 'clear_delay': self.spotter.clear_delay,
                'traffic_enabled': self.radio.traffic_enabled, 'pit_box_enabled': self.radio.pit_box_enabled}

    def configure_spotter(self, settings):
        with self.lock:
            self.radio.configure_alerts(settings.get('alerts'), settings.get('wall_alerts'))
            if self.spotter.alerts != self.radio.alerts:
                self.spotter.events.clear()
                self.spotter.alerts = dict(self.radio.alerts)
            self.spotter.repeat_seconds = settings['repeat_seconds']
            if 'formation_calls' in settings:
                self.formation.calls = settings['formation_calls']
            self.spotter.clear_delay = settings['clear_delay']
            self.radio.traffic_enabled = settings['traffic_enabled']
            self.radio.pit_box_enabled = settings['pit_box_enabled']
            return self.spotter_settings()

    def _forget_tank(self):
        self.fuel_history.clear()
        self.fuel_feedback.clear()
        self.lap_fuel = self._fuel_measured_at = self._fuel_previous_at = self._fuel_condition = None
        self.pit_stop.reset()
        self.pit_loss.reset()

    def _check_fuel_transition(self, old, s):
        # A brief driver flag between pit-wall polls cancels only the optional
        # reduction. Ordinary fuel notices retain their own freshness rules.
        if self.pit_wall.entry_order and not clear_entry_flags(s, self.pit_wall.race):
            self.pit_wall.entry_order = None
        # A transient veto between player polls must not disappear when
        # e.g. a driver changes the setting back to its original value.
        if (old.get('on_pit_road') is not s.get('on_pit_road')
                or old.get('on_track') is not s.get('on_track')
                or old.get('is_replay') is not s.get('is_replay')
                or s['session_time'] < old['session_time'] or s['session_time'] - old['session_time'] >= 2
                or old.get('session_state') != s.get('session_state')
                or old.get('track_surface') != s.get('track_surface') and s.get('track_surface') not in (2, 3)
                or old.get('fuel_l') is not None and s.get('fuel_l') is None
                or _fuel_flags_changed(old.get('session_flags'), s.get('session_flags'))
                or old.get('tow_time_s') != s.get('tow_time_s') and (number(s.get('tow_time_s')) or 0) > 0):
            self.pit_wall.revoke_fuel()
        elif ((old.get('pit_sv_flags') != s.get('pit_sv_flags') or old.get('pit_sv_fuel') != s.get('pit_sv_fuel'))
              and self.pit_wall._fuel_setting(old) != self.pit_wall._fuel_setting(s)):
            self.pit_wall.revoke_fuel(setting_only=True)

    def _check_fuel_revision(self, old, s, race):
        """A second observation can only withdraw evidence. Keep the original frame's age."""
        wall = self.pit_wall
        route = getattr(wall, 'nurb_route', None)
        if route:
            route.revise(old, s, race)
        if wall.entry_order and not clear_entry_flags(s, race if race is not None else wall.race):
            wall.entry_order = None
        owner = wall.tank_owner(race)
        if owner is not None and wall.fuel_owner is not None and owner != wall.fuel_owner:
            wall.change_tank()
            self._forget_tank()
            wall.fuel_recheck_at = old['session_time']
            return
        lane_changed = (old.get('on_pit_road') != s.get('on_pit_road')
                        or old.get('track_surface') != s.get('track_surface'))
        # All scoring corrections share the original physics frame. A
        # second correction can match that frame yet contradict the first.
        if (getattr(self, 'game', None) == 'lmu'
                and self.pit_stop.conflicts_with_lmu_lane(s.get('on_pit_road'))):
            self.pit_stop.revoke_visit()
        changed = any(old.get(k) != s.get(k) for k in
                      ('on_track', 'is_replay', 'tow_time_s', 'track_wetness', 'pit_service_status'))
        if old.get('on_pit_road') is True and self.game == 'iracing':
            # A correction can invalidate a fuel-only stop without changing
            # the fuel order. Ignore harmless jitter within a speed band.
            old_speed, speed = number(old.get('speed_mps')), number(s.get('speed_mps'))
            moved = (old_speed != speed and (old_speed is None or speed is None
                                             or (abs(old_speed) < .5) != (abs(speed) < .5)))
            if (moved or _repair_revised(old, s) or old.get('pit_sv_flags') != s.get('pit_sv_flags')
                    or old.get('session_state') != s.get('session_state')):
                self.pit_stop.revoke_visit()
                self.pit_loss.reset()
        lap_changed = old.get('lap_number') != s.get('lap_number') or old.get('lap_completed') != s.get('lap_completed')
        pending_lane = False
        if lane_changed or old.get('fuel_l') != s.get('fuel_l') or old.get('distance_pct') != s.get('distance_pct'):
            # iRacing sometimes advances a single physics tick on a held
            # session clock. A small forward movement is not a correction.
            before, after = number(old.get('session_tick')), number(s.get('session_tick'))
            p, q = number(old.get('distance_pct')), number(s.get('distance_pct'))
            a, b = number(old.get('fuel_l')), number(s.get('fuel_l'))
            motion = (self.game == 'iracing' and None not in (before, after, p, q, a, b)
                      and after == before + 1 and 0 <= q-p <= .004
                      and -.02 <= b-a <= (.11 if s.get('on_pit_road') is True else 0))
            if self.game == 'lmu' and not changed and a is not None and a == b:
                # The 5 Hz scoring stream can catch up with a previously
                # projected position at the very same physics instant.
                # Ignore only that small adjustment. Never advance the
                # sample, add consumption or renew a playback lease here.
                last = number(old.get('lmu_scoring_sample_time'))
                score = number(s.get('lmu_scoring_sample_time'))
                at = number(s.get('lmu_telemetry_sample_time'))
                scoring_only = (None not in (last, score, at, p, q)
                                and old.get('lmu_telemetry_sample_time') == at == s['session_time']
                                and last < score <= at and at - last <= .5
                                and s.get('lmu_scoring_updated') is True and s.get('lmu_telemetry_updated') is False
                                and s.get('lmu_scoring_held') is False and old.get('lmu_scoring_held') is False
                                and 0 <= p < 1 and 0 <= q < 1)
                motion = scoring_only and abs(p-q) <= .002
                if (motion and lane_changed and not lap_changed
                        and old.get('on_track') is True and old.get('is_replay') is False
                        and old.get('session_state') == s.get('session_state') == 4
                        and old.get('session_flags') == s.get('session_flags')
                        and type(old.get('on_pit_road')) is bool and type(s.get('on_pit_road')) is bool
                        and s['on_pit_road'] is not old['on_pit_road']
                        and old.get('track_surface') == (2 if old['on_pit_road'] else 3)
                        and s.get('track_surface') == (2 if s['on_pit_road'] else 3)
                        and wall.fuel_owner and wall.tank_owner(wall.race) == wall.fuel_owner
                        and (race is None or owner == wall.fuel_owner)):
                    # A delayed lane bit revokes the estimate immediately.
                    # It can neither start nor finish a fill before physics
                    # confirms the same lane on the next advancing sample.
                    self.pit_stop.expect_lmu_lane(s['on_pit_road'])
                    pending_lane = True
                if scoring_only and not lane_changed and lap_changed and p >= .998:
                    # The adapter caps projected progress at .9999 while
                    # scoring trails. Bound the new lap by travel since the
                    # last anchor. Only a new physics tick can close the lap.
                    lap = number(old.get('lap_number'))
                    limit = .002
                    speed, length = number(s.get('speed_mps')), number(wall.race.get('track_length_m'))
                    if (p >= .9999-1e-9 and speed is not None and 0 < speed <= 125 and length and length >= 1000
                            and old.get('speed_mps') == speed and wall.race.get('game') == 'lmu'
                            and wall.fuel_owner and wall.tank_owner(wall.race) == wall.fuel_owner
                            and (race is None or owner == wall.fuel_owner)):
                        limit = max(limit, min(.02, (speed * (at-last) + 1.) / length))
                    in_lane = (old.get('on_pit_road') is True and old.get('track_surface') == 2
                               and old.get('session_state') == 4 and wall.race.get('game') == 'lmu'
                               and speed is not None and speed == old.get('speed_mps') and 0 < speed <= 125
                               and length and length >= 1000 and q <= (speed * (at-last) + 1.) / length
                               and wall.fuel_owner
                               and wall.tank_owner(wall.race) == wall.fuel_owner
                               and (race is None or owner == wall.fuel_owner))
                    if (q <= limit and lap is not None and lap.is_integer() and old.get('lap_completed') == lap-1
                            and s.get('lap_number') == lap+1 and s.get('lap_completed') == lap
                            and old.get('on_track') is True and old.get('is_replay') is False
                            and ((old.get('on_pit_road') is False and old.get('track_surface') == 3) or in_lane)
                            and old.get('session_state') == s.get('session_state')
                            and old.get('session_flags') == s.get('session_flags')):
                        if in_lane:
                            # The timing line may run through the pit lane.
                            # Retain the flow observation only, never a lap.
                            self.lap_fuel = None
                            if wall._fuel_setting(old) != wall._fuel_setting(s):
                                self.pit_stop.revoke_visit()
                        wall.revoke_fuel(old['session_time'])
                        return
            if not motion:
                changed = True
        changed = changed or lap_changed or lane_changed
        # On a corrected frame the old sample remains visible. Revoke
        # conflicting pit advice until a fresh observation replaces it.
        setting = (wall._fuel_setting(old) != wall._fuel_setting(s)
                   or wheel_order(old) != wheel_order(s)
                   or bool(old.get('declared_wet')) != bool(s.get('declared_wet')))
        if (not changed and not setting and old.get('session_state') == s.get('session_state')
                and not _fuel_flags_changed(old.get('session_flags'), s.get('session_flags'))):
            return
        wall.revoke_fuel(old['session_time'])
        if changed:
            if route:
                route.revoke(old['session_time'])
            self.lap_fuel = None
            if self._fuel_measured_at == old['session_time']:
                # A contradictory line sample also affects the lap just closed.
                if self.fuel_history:
                    self.fuel_history.pop()
                if self.fuel_feedback and self.fuel_feedback[-1].get('at') == old['session_time']:
                    self.fuel_feedback.pop()
                wall.fuel_profile.reset()
                self._fuel_measured_at = self._fuel_previous_at
                self._fuel_previous_at = None
        if (changed and not pending_lane) or (setting and old.get('on_pit_road') is True):
            self.pit_stop.revoke_visit()
            self.pit_loss.revise(old, s)

    def _track_fuel(self, sample):
        if (getattr(self, 'game', None) == 'iracing'
                and str((getattr(self, 'identity', None) or {}).get('track_id')) == '262'):
            if self.pit_wall.nurb_route is None:
                from nurb_route import NurbRoute
                self.pit_wall.nurb_route = NurbRoute()
            self.pit_wall.nurb_route.observe(sample)
        pct, fuel = number(sample.get('distance_pct')), number(sample.get('fuel_l'))
        lap = number(sample.get('lap_number'))
        at = number(sample.get('session_time'))
        previous = self.lap_fuel
        profile = getattr(self.pit_wall, 'fuel_profile', None)
        continuous = previous is not None and at is not None and 0 < at - previous['at'] <= 2
        # iRacing can report a small residual either side of the line
        # before the lap counter changes. Only normalize this local copy.
        if (continuous and pct is not None and .97 <= previous['pct'] <= 1
                and getattr(self, 'game', None) == 'iracing'):
            if -.0001 <= pct < 0 and lap == previous['lap'] + 1:
                pct = 0.
            elif 1 < pct <= 1.0002 and lap == previous['lap']:
                pct = 1.
        if (at is None or pct is None or not 0 <= pct <= 1 or fuel is None
                or fuel < 0 or lap is None or not lap.is_integer() or lap < 0):
            self.lap_fuel = None
            return
        lap = int(lap)
        usable = (sample.get('on_track') is True and sample.get('is_replay') is False
                  and sample.get('on_pit_road') is False)
        # Refuelling invalidates this lap's measurement, not already measured
        # consumption. A slow fill can add less than .02 L per update.
        refilled = previous is not None and fuel > previous['low'] + .02
        if refilled and self.fuel_feedback:
            self.fuel_feedback.clear()
        last_measurement = getattr(self, '_fuel_measured_at', None)
        wet = number(sample.get('track_wetness'))
        condition = wet >= 3 if wet is not None and wet >= 1 else None
        old_condition = getattr(self, '_fuel_condition', None)
        if (last_measurement is not None and not 0 <= sample['session_time']-last_measurement <= 3600
                or condition is not None and old_condition is not None and condition != old_condition):
            self.fuel_history.clear()
            self.fuel_feedback.clear()
            if profile is not None:
                profile.reset()
            previous = None
            self._fuel_measured_at = self._fuel_previous_at = None
        if condition is not None:
            self._fuel_condition = condition
        line_fuel, line_at = fuel, at
        crossing = False
        if previous and lap != previous['lap']:
            # An earlier pit invalidates the old lap but the two endpoints
            # may still establish a precise *start* for the next lap.
            crossing = (continuous and previous['usable'] and usable and lap == previous['lap'] + 1
                        and .95 <= previous['pct'] <= 1 and pct <= .03 and fuel <= previous['fuel'] + .02)
            if crossing and previous['pct'] == 1.:
                line_fuel, line_at = previous['fuel'], previous['at']
            elif crossing and pct > 0:
                # Use the same physical boundary at both ends of the lap.
                tail = pct / (1. - previous['pct'] + pct)
                line_fuel += tail * (previous['fuel'] - fuel)
                line_at -= tail * (at - previous['at'])
            use = previous['start_fuel'] - line_fuel
            if (crossing and previous['measured'] and not refilled
                    and previous['distance'] >= .94 and .05 < use < previous['start_fuel']):
                self.fuel_history.append(round(use, 3))
                self._fuel_previous_at = last_measurement
                self._fuel_measured_at = sample['session_time']
                clean = (previous['clean'] and sample.get('incidents') == previous['incidents']
                         and not int(sample.get('session_flags') or 0) & 0xC108)
                if profile is not None:
                    profile.complete(previous, line_at, line_fuel, clean)
                if clean:
                    self.fuel_feedback.append({'lap': previous['lap'], 'use_l': round(use, 3),
                        'target_l': previous['target_l'], 'mode': previous['mode'], 'reserve_laps': previous['reserve_laps'], 'at': sample['session_time']})
            previous = None
        if previous is None:
            measured = usable and (crossing or pct <= .002)
            if profile is not None:
                profile.start(pct, at, fuel, crossing=(line_at, line_fuel) if crossing else None)
            view = self.pit_wall.view(sample, max(self.fuel_history) if self.fuel_history else None,
                                      len(self.fuel_history), **self.race_options)
            self.lap_fuel = {'lap': lap, 'pct': pct, 'distance': 0., 'start_fuel': line_fuel, 'fuel': fuel,
                             'incidents': sample.get('incidents'), 'clean': measured, 'measured': measured,
                             'usable': usable, 'low': fuel,
                             'at': sample['session_time'], 'target_l': view.get('fuel_save_target_l_per_lap'),
                             'reserve_laps': self.race_options.get('reserve_laps', .5),
                             'mode': self.race_options.get('fuel_save_mode', 'finish')}
        else:
            delta = pct - previous['pct']
            if not continuous or not usable or not 0 <= delta <= .1 or refilled:
                previous['measured'] = False
            if (not previous['measured']
                    or sample.get('incidents') != previous['incidents'] or int(sample.get('session_flags') or 0) & 0xC108):
                previous['clean'] = False
            if profile is not None:
                profile.advance(previous, pct, at, fuel)
            previous['distance'] += max(0, delta)
            previous['low'] = min(previous['low'], fuel)
            previous['usable'] = usable
            previous['pct'], previous['fuel'] = pct, fuel
            previous['at'] = sample['session_time']

    def status(self, after=0, *, include_class_cars=True):
        with self.lock:
            context = self.context(include_recent=False, include_class_cars=include_class_cars)
            snapshot = context.get('snapshot') if isinstance(context.get('snapshot'), dict) else None
            snapshot_run = snapshot.get('run_id') if snapshot is not None else None
            context_game = context.get('game')
            input_diag = self.input_channel_tracker.snapshot()
            input_channels = (
                {'available': True, **input_diag}
                if (context.get('connected') is True and self.state == 'CONNECTED'
                    and self.run_id is not None and snapshot_run is not None
                    and snapshot_run == self.run_id and input_diag['run_id'] == snapshot_run
                    and context_game is not None and self.game == context_game
                    and input_diag['game'] == context_game)
                else idle_input_channels_view()
            )
            return {**{k: v for k, v in context.items() if k != 'recent'},
                    'state': self.state if context['connected'] else ('STALE' if self.state == 'CONNECTED' else self.state),
                    'message': self.message if context['connected'] else f'{GAME_NAMES.get(self.game, "iRacing")} 실시간 데이터 대기 · 저장된 주행 분석은 계속 사용할 수 있습니다.' if self.state == 'CONNECTED' else self.message,
                    'hotkey': 'F8', 'hotkey_supported': os.name == 'nt', 'hotkey_down': self.hotkey_down,
                    'hotkey_serial': self.hotkey_serial, 'hotkey_events': [e for e in self.hotkey_events if e['serial'] > after],
                    'buffer_seconds': self.BUFFER_SECONDS, 'sample_rate_target_hz': self.SAMPLE_RATE_HZ,
                    'slip_safety': {**self.slip_safety.status(),
                                    'available':self.slip_shadow_enabled and context['connected']},
                    'input_channels': input_channels,
                    'drive_lifecycle': self.drive_lifecycle.view()}

    def hotkey_state(self, after=0):
        # Push-to-talk edges only; the event socket must not rebuild the coaching context.
        with self.lock:
            return {'hotkey_serial': self.hotkey_serial,
                    'hotkey_events': [e for e in self.hotkey_events if e['serial'] > after]}

    def _poll_hotkey(self):
        if os.name != 'nt' or getattr(self, 'speech_shortcuts_managed', False):
            return
        key_state = ctypes.windll.user32.GetAsyncKeyState
        pressed = bool(key_state(0x77) & 0x8000)
        if not pressed:
            self.wait_f8_release = False
        elif not self.hotkey_down and self.button_owns_f8(self.game, key_state):
            self.wait_f8_release = True
        pressed = pressed and not self.wait_f8_release
        with self.lock:
            if pressed != self.hotkey_down:
                self.hotkey_down = pressed
                self.hotkey_serial += 1
                self.hotkey_events.append({'serial': self.hotkey_serial, 'down': pressed,
                                           'at': self.clock(), 'context': self.context() if pressed else None})

    def input_channel_diagnostics(self):
        """Read-only bounded M7 input validation and source-clock diagnostics."""
        with self.lock:
            return self.input_channel_tracker.snapshot()

    def _reset_live(self, reason):
        with self.lock:
            self._overlay_points = None
            self.input_channel_tracker.reset()
            self.slip_safety.reset(reason)
            self.driving_learning.slip_live.reset()
            self.driving_learning.slip_lmu.reset()
            self.driving_learning.slip_coaching.reset()
            self.driving_learning._slip_live_key = None
            self.driving_learning.slip_shadow.reset()
            self.banter.reset()
            self.oval_procedures.reset()
            self._flush_timing()
            self.overlay_preparation = None
            self.spotter.reset()
            self.alongside.reset()
            self.radio.reset(keep_run=True)
            self.race_plan.reset_motion()
            self.drill.stop(reason)
            self.practice.reset(reason)
            self.overlay_laps.reset()
            self.control_recommendations.cancel()
            self.corner_controls.reset()
            self.tc_exit.reset()
            self.wheelspin.reset_stint()
            self.wet_abs = WetAbsReminder()
            self.controls.reset()
            self.setup_advisor.reset()

    def _tick(self, sdk):
        started = perf_counter()
        self._read_marks = None
        cpu = cpu_sample(started)
        wall = self.clock()
        try:
            result = self._read_tick(sdk)
            diagnostics = getattr(self, 'pipeline_diagnostics', None)
            if result and diagnostics is not None:
                # The adapter may expose a mutable diagnostic dictionary. Read
                # the optional evidence before taking the live lock so a
                # legacy/faulty bridge cannot extend the ingest critical path.
                read_stages = None
                if self.game == 'lmu':
                    try:
                        read_stages = getattr(sdk, 'read_diagnostics', None)
                    except Exception:
                        # Optional diagnostics must never turn a good frame
                        # into a reader failure.
                        read_stages = None
                acquiring = perf_counter()
                with self.lock:
                    acquired = perf_counter()
                    sample = self.samples[-1] if self.samples else {}
                    accepted = (self.state == 'CONNECTED' and sample.get('run_id') == self.run_id
                                and number(sample.get('wall_time')) is not None and sample['wall_time'] >= wall)
                    diagnostics.observe(self.run_id, self.game, sample.get('session_time') if accepted else None, wall,
                                        started, perf_counter()-started, wait=getattr(self, '_read_wait', None),
                                        lock_wait=acquired - acquiring, gc_window=getattr(self, '_gc_window', None),
                                        cpu=cpu, probe=getattr(self, '_delay_probe', None),
                                        read_stages=read_stages)
            if result and self._read_marks is not None:
                ended = perf_counter()
                if ended - started >= .100 and ended >= getattr(self, '_next_slow_read_log', 0.):
                    self._next_slow_read_log = ended + 5.
                    marks = (started, *self._read_marks, ended)
                    logger.warning('Slow live read total_ms=%.1f channels_ms=%.1f session_ms=%.1f '
                                   'setup_ms=%.1f race_ms=%.1f ingest_ms=%.1f tail_ms=%.1f',
                                   (ended-started)*1000, *((b-a)*1000 for a,b in zip(marks, marks[1:])))
            return result
        except Exception:
            # Logic/read errors are not evidence that the driver left a game.
            with self.lock:
                self.drive_lifecycle.observe_unknown()
                self._link_observation = (None, None)
            raise

    def _observe_final_result(self, sdk, sample):
        """Offer terminal native snapshots to the app's nonblocking consumer."""
        if (self.result_observer is None or sdk_boolean(sample.get('is_replay')) is not False
                or not self.run_id or self.clock() - self._result_read_at < 1):
            return
        state = number(sample.get('session_state'))
        if not (state is not None and state >= 4 or sample.get('finish_status') in (1, 2, 3)):
            return
        self._result_read_at = self.clock()
        try:
            native = {name: sdk[name] or {} for name in ('WeekendInfo', 'DriverInfo', 'SessionInfo')}
            self.result_observer(native, game=self.game, sample=sample, run_id=self.run_id)
        except Exception as exc:
            logger.warning('Final result capture deferred (%s)', type(exc).__name__)

    def _read_tick(self, sdk):
        """One read of whichever game is connected (iRacing SDK or the LMU adapter)."""
        if not sdk.is_initialized:
            self.state = 'WAITING'
            self.message = getattr(sdk, 'waiting_message', None) or 'iRacing을 실행하고 차량에 탑승하면 연결됩니다.'
            started = sdk.startup()
            if not started:
                with self.lock:
                    if sdk_boolean(started) is False:
                        self.drive_lifecycle.observe_disconnected(getattr(sdk, 'game', None) or self.game, self.clock())
                    else:
                        self.drive_lifecycle.observe_unknown()
                return False
        connected = sdk.is_connected
        if not connected:
            lifecycle_game = getattr(sdk, 'game', None) or self.game
            self._note_link('DISCONNECTED', sdk)
            self._reset_live('DISCONNECTED')
            sdk.shutdown()
            self.state = 'WAITING'
            with self.lock:
                if sdk_boolean(connected) is False:
                    self.drive_lifecycle.observe_disconnected(lifecycle_game, self.clock())
                else:
                    self.drive_lifecycle.observe_unknown()
            return None
        sdk.freeze_var_buffer_latest()
        try:
            names = set(sdk.var_headers_names)
            sample = {key: sdk[name] if name in names else None for key, name in CHANNELS.items()}
            # Least tread left on any part of any tyre; the sim only refreshes it in the pit stall.
            sample['tyre_tread_min'] = min(sdk[name] for name in TREAD_CHANNELS) if names.issuperset(TREAD_CHANNELS) else None
            self.game = getattr(sdk, 'game', 'iracing')
            if self.game != 'lmu':
                sample['tc_active'] = None
                for key in ('lmu_rpm_quality', 'lmu_clutch_quality',
                            'lmu_abs_active_quality', 'lmu_tc_active_quality'):
                    sample[key] = None
            if self.slip_shadow_enabled:
                from slip_live import frozen_observation
                try:
                    sample['slip_observation'] = frozen_observation(sdk, names, sample, self.game, time.monotonic())
                except (AttributeError, KeyError, TypeError, ValueError):
                    sample['slip_observation'] = {'supported': False, 'coaching_eligible': False,
                                                  'reason_codes': ['CHANNEL_UNAVAILABLE']}
            # Replay/spectator data must never masquerade as the driver's current car.
            if sample.get('is_replay') or not sample.get('on_track'):
                link = ('REPLAY' if sdk_boolean(sample.get('is_replay')) is True else
                        'OFF_TRACK' if sdk_boolean(sample.get('on_track')) is False
                        and sdk_boolean(sample.get('is_replay')) is False else 'UNKNOWN')
                self._note_link(link, sdk)
                with self.lock:
                    self.slip_safety.reset(link)
                    if self.run_id and self.slip_shadow_enabled:
                        # Replay positions are not the driver's live lap. The
                        # radio clears its length/metadata below on every tick;
                        # neither may reconfigure or erase the retained passes.
                        try:
                            self.driving_learning.pause_slip(self.run_id, link,
                                self._slip_safety_context(self.run_id,self.game,now=self.clock()))
                        except Exception:
                            if not self._briefed.get('slip_shadow_failed'):
                                self._briefed['slip_shadow_failed'] = True
                                logger.exception('Slip pause unavailable; radio continues')
                    self.banter.reset()
                    self.oval_procedures.reset()
                weekend, drivers = sdk['WeekendInfo'] or {}, sdk['DriverInfo'] or {}
                identity = {**session_identity(weekend, drivers), 'game': self.game,
                            **track_context(weekend, self.game)}
                same = all(identity.get(k)==self.identity.get(k) for k in identity)
                if (same and sample.get('session_num')==self.identity.get('session_num')
                        and sample.get('is_replay') is False and self.run_id
                        and (self.race_result.result or sample.get('finish_status') in (1,2,3))
                        and self.clock()-self._race_read_at>=1):
                    self.race_result.ingest(sample, read_race(sdk,names,sample.get('session_num')),
                                            self.run_id,self.clock())
                    self._race_read_at=self.clock()
                self.control_recommendations.cancel()
                self.corner_controls.reset()
                self.tc_exit.reset()
                self.wheelspin.reset_stint()
                self.wet_abs = WetAbsReminder()
                self.controls.reset()
                self.setup_advisor.reset()
                self.prepare_overlay(identity, sample,
                                     parse_measure(weekend.get('TrackLength'), 'distance'))
                with self.lock:
                    self.spotter.reset()
                    self._flush_timing()
                    self.radio.reset(keep_run=True)
                    self.drill.current = self.drill.prev = self.drill.cue = None
                    self.practice.pause()
                    self.overlay_laps.reset()
                self.state = 'WAITING'
                self.message = '실제 차량 탑승 대기 · 리플레이는 실시간 코칭에 사용하지 않습니다.'
            else:
                self._note_link('DRIVING' if sdk_boolean(sample.get('on_track')) is True
                                and sdk_boolean(sample.get('is_replay')) is False else 'UNKNOWN', sdk)
                channels_at = perf_counter()
                weekend, drivers = sdk['WeekendInfo'] or {}, sdk['DriverInfo'] or {}
                identity = session_identity(weekend, drivers)
                identity['game'] = self.game
                identity.update(track_context(weekend, self.game))
                if self.game == 'iracing':
                    player_idx = sdk['PlayerCarIdx'] if 'PlayerCarIdx' in names else drivers.get('DriverCarIdx')
                    sample.update(read_pacing(sdk, names, player_idx))
                session_at = perf_counter()
                setup_key=(self.game,identity.get('car_path'),identity.get('subsession_id'),sample.get('session_num'))
                if setup_key!=getattr(self,'_setup_cache_key',None) or self.clock()-getattr(self,'_setup_read_at',-1e9)>=1:
                    from race_ibt_costs import profile_key
                    driver = next((d for d in drivers.get('Drivers',[]) if d.get('CarIdx')==drivers.get('DriverCarIdx')), {})
                    self.race_profile_key = profile_key(identity,driver.get('UserID')) if self.game=='iracing' else None
                    try:setup=sdk['CarSetup'] or {}
                    except (KeyError,TypeError):setup={}
                    self._setup_values=session_setup_values(setup) if self.game=='iracing' else {}
                    from driving_observations import digest
                    self._setup_fingerprint = digest(setup) if setup and self.game == 'iracing' else None
                    self._slip_setup = setup if self.game == 'iracing' else None
                    self._setup_cache_key=setup_key;self._setup_read_at=self.clock()
                sample.update(self._setup_values)
                sample['setup_fingerprint'] = self._setup_fingerprint
                sample.update(read_setup_channels(sdk,names))
                sample['setup_fixed']=fixed_setup(weekend) if self.game=='iracing' else None
                # CarSetup is a garage snapshot, not proof of post-stop installation.
                # No current adapter confirms installed wing/cold pressures.
                sample['setup_values_verified']=False
                setup_at = perf_counter()
                sample['side_closing_mps'] = self._side_closing(sdk, names, sample, weekend, drivers)
                sample['side_relative_mps'] = (number(sdk['SideRelativeMps']) if 'SideRelativeMps' in names
                                               else self.alongside.relative if self.game == 'iracing' else None)
                race = None
                race_key = (identity.get('subsession_id'), sample.get('session_num'))
                if self.clock() - self._race_read_at >= 1 or race_key != self._race_session:
                    race = read_race(sdk, names, sample.get('session_num'))
                    self._race_read_at, self._race_session = self.clock(), race_key
                race_at = perf_counter()
                self.ingest(identity, sample, race)
                self._read_marks = (channels_at, session_at, setup_at, race_at, perf_counter())
                if self.traffic_log.folder is not None:
                    try:
                        when = sample.get('session_time')
                        if self.traffic_log.snapshot_due(self.run_id, when):
                            self.traffic_log.record(traffic_snapshot(sdk, names, sample, identity),
                                                    self.run_id, when)
                    except Exception:
                        self.traffic_log.fail(self.run_id)
            self._observe_final_result(sdk, sample)
        finally:
            sdk.unfreeze_var_buffer_latest()
        with self.lock:
            self.drive_lifecycle.observe_sample(self.game, sample, self.clock())
        return True

    def _note_link(self, link, sdk):
        """Log each change between driving, off track, replay and disconnected.

        Voice and overlay both stop on any of these, so a drive that flickers
        needs the reason in the log; LMU adds the frame fields behind it."""
        self._link_observation = (link, self.clock())
        if link == self._link:
            return
        previous, self._link = self._link, link
        detail = ''
        if getattr(sdk, 'game', None) == 'lmu':
            lmu = getattr(sdk, 'active', sdk)
            frame = getattr(lmu, 'snapshot', None) or {}
            received = getattr(lmu, 'received_at', None)
            fields = {key: frame.get(key) for key in ('realtime', 'paused', 'control_code', 'in_garage_stall',
                                                      'finish_status', 'in_pits', 'session_phase')}
            detail = (f" unavailable={getattr(lmu, 'unavailable', None)}"
                      f" frame_age={None if received is None else round(lmu.clock() - received, 2)}"
                      f" fields={fields}")
        logger.info('Live link %s -> %s (%s)%s', previous, link, getattr(sdk, 'game', None), detail)

    def _side_closing(self, sdk, names, sample, weekend, drivers):
        """How fast the car beside us passes along our car, for the spotter (None when unknown).
        The LMU adapter measures it from 3D positions; iRacing's comes from every car's lap position."""
        if getattr(sdk, 'game', 'iracing') != 'iracing':
            return number(sdk['SideClosingMps']) if 'SideClosingMps' in names else None
        if 'CarIdxLapDistPct' not in names:
            return None
        player = sdk['PlayerCarIdx'] if 'PlayerCarIdx' in names else drivers.get('DriverCarIdx')
        positions = sdk['CarIdxLapDistPct'] or []
        surfaces = (sdk['CarIdxTrackSurface'] if 'CarIdxTrackSurface' in names else None) or []
        pits = (sdk['CarIdxOnPitRoad'] if 'CarIdxOnPitRoad' in names else None) or []
        cars = {idx: pct for idx, pct in enumerate(positions)
                if idx != player and (idx >= len(surfaces) or surfaces[idx] == 3) and not (idx < len(pits) and pits[idx])}
        return self.alongside(self.clock(), number(sample.get('distance_pct')), cars,
                              parse_measure(weekend.get('TrackLength'), 'distance'))

    def _loop(self, *, monitor=False):
        # Callback lifetime follows the reader thread, even on exceptional exits.
        with (DelayProbe() if monitor else nullcontext()) as probe, GCWindow() as window:
            self._gc_window = window
            self._delay_probe = probe
            try:
                self._reader_loop(window)
            finally:
                self._delay_probe = None
                self._gc_window = None
                self._read_wait = None

    def _settle_heap(self, now):
        """Clean the heap once as a session begins, so no full collection stops a lap.

        Everything loaded before (libraries, saved laps, the voice) was walked
        again about once a minute, 0.2 s each time, and every walk was a hole in
        the measured lap. It is set aside until the next session begins.
        """
        if not self._settle_due:
            return
        self._settle_due = False
        if now - self._settled_at < 30. or not gc.isenabled():
            return
        self._settled_at = now
        gc.unfreeze()
        gc.collect()
        gc.freeze()

    def _reader_loop(self, window):
        sdk = None
        self._race_read_at, self._race_session = -math.inf, None
        try:
            if self.sdk_factory is None:
                if os.name != 'nt':
                    raise RuntimeError('실시간 SDK는 Windows에서 사용할 수 있습니다.')
                import irsdk
                self.sdk_factory = irsdk.IRSDK
            sdk = self.sdk_factory()
        except (ImportError, RuntimeError) as exc:
            self.state = 'UNAVAILABLE'
            self.message = str(exc) if isinstance(exc, RuntimeError) else '실시간 패키지 설치 필요 · 설치.bat를 실행하세요.'
        last_read = None   # end of the last tick that read data; a long gap starves the 2 s LMU window
        sample_deadline = None
        scheduled_game = None
        sample_period = 1 / self.SAMPLE_RATE_HZ
        sample_sleep = _sample_sleep
        scheduled_wait = None
        overlay_updated = getattr(self, 'overlay_updated', None)
        while not self.stop_event.is_set():
            poll_at = perf_counter()
            self._poll_hotkey()
            self._read_wait = (ReadWait(*scheduled_wait[:4], perf_counter() - poll_at, window, *scheduled_wait[4:])
                               if scheduled_wait else None)
            scheduled_wait = None
            if sdk is None:
                sample_deadline = None
                self.stop_event.wait(.05)
                continue
            try:
                started = time.monotonic()
                if last_read is not None and started - last_read > 1.:
                    logger.warning('Live loop stalled %.2f s between reads', started - last_read)
                ticked = self._tick(sdk)
                self._settle_heap(started)
                tick_returned = perf_counter()
                # Signal after releasing the telemetry lock. No frame, callbacks
                # or queue: a slow HUD always reads just the latest snapshot.
                if overlay_updated is not None:
                    overlay_updated.set()
                last_read = time.monotonic() if ticked else None
                if ticked is False:
                    sample_deadline = None
                    self.stop_event.wait(1)
                    continue
                if ticked is None:
                    sample_deadline = None
                    self.stop_event.wait(.5)
                    continue
            except Exception:
                last_read = None
                sample_deadline = None
                # A logic error here looks like a reconnect to the driver; keep the cause.
                failure = time.monotonic()
                if failure - self._logged_failure >= 10:
                    self._logged_failure = failure
                    logger.exception('Live telemetry tick failed; resetting the SDK connection')
                self._reset_live('DISCONNECTED')
                self.state = 'WAITING'
                self.message = '실시간 데이터 연결을 다시 확인하고 있습니다.'
                if overlay_updated is not None:
                    overlay_updated.set()
                try:
                    sdk.shutdown()
                except Exception:
                    pass
                self.stop_event.wait(1)
                self.stop_event.wait(1 / 30)
                continue
            game = getattr(sdk, 'game', 'iracing')
            if game != scheduled_game:
                sample_deadline = None
                scheduled_game = game
            # Both existing SDKs include work in their deadline. A delayed
            # wake skips missed slots; no duplicate SDK or catch-up reads.
            finished = perf_counter()
            sample_deadline = (poll_at + sample_period if sample_deadline is None
                               else sample_deadline + sample_period)
            if sample_deadline <= finished:
                sample_deadline += (math.floor((finished - sample_deadline) / sample_period) + 1) * sample_period
            requested = sample_deadline - finished
            sampling = perf_counter()
            cpu_before = cpu_sample(sampling)
            before = perf_counter()
            # Only an active frame can delay stop by up to one sample period.
            # Keep all longer disconnected/error waits interruptible.
            if sample_sleep is None or self.stop_event.is_set():
                self.stop_event.wait(requested)
            else:
                try:
                    sample_sleep(requested)
                except OSError:
                    # Do not let a timer failure end collection or keep retrying
                    # that timer on every tick of this reader.
                    sample_sleep = None
                    self.stop_event.wait(max(0., sample_deadline - perf_counter()))
            after = perf_counter()
            scheduled_wait = (tick_returned, requested, before, after,
                              cpu_before if before - sampling <= .005 else None, cpu_sample(after))
        if sdk is not None:
            sdk.shutdown()
        self.state = 'STOPPED'


def live_facts(context):
    """Measurements with explicit absence, and completed-lap fuel use only."""
    snapshot = context.get('snapshot') or {}
    facts = {k: snapshot.get(k) for k in ('fuel_l', 'gear', 'brake_bias', 'abs_setting', 'tc_setting', 'air_temp_c', 'track_temp_c')}
    speed = number(snapshot.get('speed_mps'))
    facts['speed_kph'] = None if speed is None else round(speed * 3.6, 1)
    facts['fuel_l_per_lap'] = context.get('fuel_l_per_lap')
    facts['fuel_observed_laps'] = context.get('fuel_observed_laps', 0)
    return facts
