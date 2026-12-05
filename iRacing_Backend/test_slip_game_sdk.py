"""Actual AutoGameSdk boundaries with fake frozen providers; no SDK attachment."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from game_sdk import AutoGameSdk, default_game_sdk
from slip_live import frozen_observation
from slip_live_passes import CORE, OPTIONAL_UNITS, analyze_live_pass
from test_slip_live_passes import producer, sample
from test_slip_lmu_passes import sample as lmu_sample


class FrozenProvider(dict):
    def __init__(self, game='iracing', available=True):
        super().__init__()
        self.game = game
        self.available = available
        self.is_initialized = self.is_connected = False
        self.headers = {}
        self.frame = None
        self.header_reads = self.snapshot_reads = self.freezes = self.unfreezes = 0

    @property
    def _var_headers_dict(self):
        self.header_reads += 1
        return self.headers

    @property
    def snapshot(self):
        self.snapshot_reads += 1
        return self.frame

    @property
    def var_headers_names(self):
        return list(self)

    def startup(self):
        self.is_initialized = self.is_connected = self.available
        return self.available

    def shutdown(self):
        self.is_initialized = self.is_connected = False

    def freeze_var_buffer_latest(self):
        self.freezes += 1

    def unfreeze_var_buffer_latest(self):
        self.unfreezes += 1


def iracing_provider():
    sdk = FrozenProvider()
    units = {**CORE, **{name:allowed[0] for name,allowed in OPTIONAL_UNITS.items()},
             'SessionTick':'', 'SessionNum':'', 'Lap':''}
    sdk.headers = {key:SimpleNamespace(unit=unit,count=1) for key,unit in units.items()}
    sdk.update(dict.fromkeys(units, 0.))
    return sdk


def observed(sdk, frame, *, game='iracing'):
    native = sdk.active if isinstance(sdk, AutoGameSdk) else sdk
    if game == 'iracing':
        native.update(VelocityX=50., VelocityY=-.5, YawRate=.3,
                      SessionTick=10000+round((frame['session_time']-100)*20),
                      SessionTime=frame['session_time'], LapDistPct=frame['distance_pct'], Lap=frame['lap_number'])
        frame['yaw_rate'] = .3
    sdk.freeze_var_buffer_latest()
    try:
        return frozen_observation(sdk, set(sdk.var_headers_names), frame, game, frame['session_time']+1000)
    finally:
        sdk.unfreeze_var_buffer_latest()


class AutoSlipSourceTests(unittest.TestCase):
    def test_iracing_real_wrapper_preserves_native_units_and_same_frozen_observation(self):
        native = iracing_provider(); auto = AutoGameSdk([('iracing',native)])
        self.assertTrue(auto.startup())
        frame = sample(1)
        direct = observed(native, deepcopy(frame))
        wrapped = observed(auto, deepcopy(frame))
        self.assertTrue(wrapped['supported'])
        self.assertEqual(wrapped, direct)
        self.assertEqual(wrapped['channel_units']['LapDistPct'], '%')
        self.assertEqual(wrapped['unit_counts']['VelocityX'], 1)
        self.assertFalse(wrapped['origin_verified'])
        self.assertFalse(wrapped['live_validated'])
        self.assertFalse(wrapped['coaching_eligible'])
        self.assertEqual(native.freezes, native.unfreezes)

    def test_default_factory_wrapper_reaches_strict_producer_exit_and_outcome_without_approval(self):
        native = iracing_provider(); inactive = FrozenProvider('lmu',available=False)
        with patch('irsdk.IRSDK',return_value=native), patch('lmu_irsdk.shared',return_value=inactive):
            auto = default_game_sdk()
        self.assertIsInstance(auto, AutoGameSdk); self.assertTrue(auto.startup())
        value = producer(); jobs = []
        for i in range(401):
            frame = sample(i)
            frame['slip_observation'] = dict(observed(auto,frame),session_epoch='run-live')
            result = value.ingest(frame,now=frame['session_time']+1000,occurred_at=1700000000+frame['session_time'])
            self.assertNotIn('SOURCE_CHANNEL_OR_UNIT_UNVERIFIED',result['reason_codes'])
            jobs.extend(result['jobs'])
        self.assertEqual([job.kind for job in jobs],['exit','outcome'])
        result = analyze_live_pass(jobs[-1])
        self.assertTrue(result['rows'])
        self.assertTrue(all(not row['checks']['origin_verified'] and not row['checks']['geometry_verified'] for row in result['rows']))
        self.assertFalse(result['learning_eligible']); self.assertFalse(result['live_enabled'])
        self.assertEqual(inactive.snapshot_reads,0)

    def test_lmu_real_wrapper_preserves_native_snapshot_and_stale_clock_rejection(self):
        native = FrozenProvider('lmu'); frame = lmu_sample(1)
        native.frame = dict(slip_observation=dict(frame['slip_observation'],origin_verified=False,live_validated=False,coaching_eligible=False))
        off = FrozenProvider(available=False); auto = AutoGameSdk([('iracing',off),('lmu',native)])
        self.assertTrue(auto.startup()); self.assertEqual(auto.game,'lmu')
        wrapped = observed(auto,frame,game='lmu')
        self.assertTrue(wrapped['supported'])
        self.assertEqual(wrapped,observed(native,frame,game='lmu'))
        self.assertEqual(wrapped['channel_timestamps_s'],native.frame['slip_observation']['channel_timestamps_s'])
        native.frame['slip_observation']['timestamp_s'] -= .05
        stale = observed(auto,frame,game='lmu')
        self.assertFalse(stale['supported']); self.assertIn('STALE_CHANNEL',stale['reason_codes'])
        self.assertEqual(off.header_reads,0)

    def test_unknown_units_counts_and_missing_headers_are_not_backfilled(self):
        for key,attribute,bad in (('VelocityX','unit','km/h'),('YawRate','count',2),
                                  ('SessionTime','count',True),('LapDistPct','unit','ratio')):
            with self.subTest(key=key,attribute=attribute,bad=bad):
                native = iracing_provider();auto=AutoGameSdk([('iracing',native)]);auto.startup()
                setattr(native.headers[key],attribute,bad)
                frame=sample(1);frame['slip_observation']=dict(observed(auto,frame),session_epoch='run-live')
                value=producer();result=value.ingest(frame,now=1100.05,occurred_at=1700000100.05)
                self.assertEqual(value.status()['buffered'],0)
                self.assertIn('SOURCE_CHANNEL_OR_UNIT_UNVERIFIED',result['reason_codes'])
                self.assertEqual(getattr(native.headers[key],attribute),bad)
        native=iracing_provider();del native.headers['VelocityY']
        auto=AutoGameSdk([('iracing',native)]);auto.startup()
        self.assertFalse(observed(auto,sample(1))['supported'])
        self.assertNotIn('VelocityY',native.headers)

    def test_disconnect_shutdown_uninitialized_and_wrong_game_never_expose_old_sources(self):
        native=iracing_provider();native.frame={'slip_observation':{'from_wrong_game':True}}
        auto=AutoGameSdk([('iracing',native)])
        self.assertEqual(auto._var_headers_dict,{})
        self.assertIsNone(auto.snapshot)
        auto.startup();self.assertIs(auto._var_headers_dict,native.headers)
        self.assertIsNone(auto.snapshot)
        native.is_connected=False
        self.assertEqual(auto._var_headers_dict,{})
        native.is_connected=True;native.is_initialized=False
        self.assertEqual(auto._var_headers_dict,{})
        auto.shutdown();self.assertEqual(auto._var_headers_dict,{})
        self.assertIsNone(auto.snapshot)
        self.assertEqual(native.snapshot_reads,0)

    def test_game_switch_uses_only_new_provider_and_does_not_cache_snapshot(self):
        ir=iracing_provider();lm=FrozenProvider('lmu');lm.frame={'sequence':1}
        auto=AutoGameSdk([('iracing',ir),('lmu',lm)])
        auto.startup();self.assertIs(auto._var_headers_dict,ir.headers)
        auto.shutdown();ir.available=False;auto.startup()
        self.assertEqual(auto.game,'lmu');self.assertEqual(auto._var_headers_dict,{})
        self.assertIs(auto.snapshot,lm.frame)
        lm.frame={'sequence':2};self.assertEqual(auto.snapshot,{'sequence':2})
        lm.is_connected=False;self.assertIsNone(auto.snapshot)
        auto.shutdown();ir.available=True;auto.startup()
        self.assertIsNone(auto.snapshot);self.assertIs(auto._var_headers_dict,ir.headers)
        self.assertEqual(lm.header_reads,0)

    def test_malformed_or_unavailable_source_data_stays_unavailable(self):
        for game in ('iracing','lmu'):
            native=iracing_provider() if game=='iracing' else FrozenProvider('lmu')
            auto=AutoGameSdk([(game,native)]);auto.startup()
            for malformed in (None, [], 'bad', True):
                native.headers=malformed;native.frame=malformed
                self.assertEqual(auto._var_headers_dict,{})
                self.assertIsNone(auto.snapshot)
        auto=AutoGameSdk([('iracing',FrozenProvider(available=False))])
        self.assertFalse(auto.startup());self.assertEqual(auto._var_headers_dict,{})
        self.assertIsNone(auto.snapshot)

    def test_provider_switch_during_metadata_read_does_not_return_old_frame(self):
        other=FrozenProvider('lmu');other.startup();other.frame={'new':True}
        class SwitchingProvider(FrozenProvider):
            @property
            def _var_headers_dict(self):
                auto.active=other
                return {'old':SimpleNamespace(unit='m/s',count=1)}
        native=SwitchingProvider();auto=AutoGameSdk([('iracing',native)]);auto.startup()
        self.assertEqual(auto._var_headers_dict,{})
        self.assertEqual(auto.snapshot,{'new':True})

    def test_disconnect_during_snapshot_read_withholds_frame_and_accessors_cannot_be_assigned(self):
        class DisconnectingProvider(FrozenProvider):
            @property
            def snapshot(self):
                self.is_connected=False
                return {'old':True}
        native=DisconnectingProvider('lmu');auto=AutoGameSdk([('lmu',native)]);auto.startup()
        self.assertIsNone(auto.snapshot)
        with self.assertRaises(AttributeError):auto.snapshot={'forged':True}
        with self.assertRaises(AttributeError):auto._var_headers_dict={'forged':True}


if __name__ == '__main__':
    unittest.main()
