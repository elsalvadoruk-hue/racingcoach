"""Exercise the real collector loop with synthetic time and its existing SDK."""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from live_telemetry import LiveTelemetry


class SyntheticClock:
    def __init__(self):
        self.now=100.

    def monotonic(self):
        return self.now


class SyntheticStop:
    def __init__(self,clock,quantum=None):
        self.clock=clock
        self.quantum=quantum
        self.stopped=False
        self.waits=[]

    def is_set(self):
        return self.stopped

    def wait(self,seconds):
        self.waits.append(seconds)
        if not self.stopped:
            self.clock.now+=(math.ceil(seconds/self.quantum-1e-10)*self.quantum
                             if self.quantum else seconds)
        return self.stopped


class LiveSamplingDeadlineTests(unittest.TestCase):
    def run_loop(self,*,game='lmu',ticks=12,tick_cost=.007,hotkey_cost=.004,
                 results=None,costs=None,quantum=None,games=None):
        clock=SyntheticClock()
        stop=SyntheticStop(clock,quantum)
        sdk=SimpleNamespace(game=game,shutdown=Mock())
        live=LiveTelemetry.__new__(LiveTelemetry)
        live.sdk_factory=Mock(return_value=sdk)
        live.stop_event=stop
        live._logged_failure=-math.inf
        live._reset_live=Mock()
        observed=[]

        def hotkey():
            clock.now+=hotkey_cost

        def tick(connected_sdk):
            self.assertIs(connected_sdk,sdk)
            index=len(observed)
            if games is not None:
                sdk.game=games[index]
            observed.append(clock.now)
            clock.now+=(costs[index] if costs is not None else tick_cost)
            if len(observed)==ticks:
                stop.stopped=True
            result=results[index] if results is not None else True
            if isinstance(result,Exception):
                raise result
            return result

        live._poll_hotkey=Mock(side_effect=hotkey)
        live._tick=Mock(side_effect=tick)
        with patch('live_telemetry.time.monotonic',side_effect=clock.monotonic), \
             patch('live_telemetry.logger'):
            live._loop()
        live.sdk_factory.assert_called_once_with()
        self.assertEqual(live._poll_hotkey.call_count,ticks)
        self.assertEqual(live.state,'STOPPED')
        return observed,stop,sdk,live

    def test_lmu_deadlines_include_existing_hotkey_and_tick_work_in_the_sample_period(self):
        observed,stop,sdk,_=self.run_loop()
        self.assertAlmostEqual(observed[-1]-observed[0],(len(observed)-1)/30,places=9)
        self.assertTrue(all(0<seconds<=1/30 for seconds in stop.waits))
        sdk.shutdown.assert_called_once_with()

    def test_quantized_waits_do_not_accumulate_a_full_extra_tick_of_work_every_sample(self):
        quantum=1/64
        observed,stop,_,_=self.run_loop(ticks=90,tick_cost=.003,hotkey_cost=.002,quantum=quantum)
        expected=(len(observed)-1)/30
        self.assertLessEqual(abs(observed[-1]-observed[0]-expected),quantum+.005)
        self.assertTrue(all(seconds>0 for seconds in stop.waits))
        # Scheduling cannot remove OS wake quantization; short and long real
        # gaps remain. It only prevents their error accumulating unboundedly.
        gaps=[b-a for a,b in zip(observed,observed[1:])]
        self.assertGreater(max(gaps)-min(gaps),quantum/2)

    def test_an_overrun_skips_missed_slots_and_resumes_without_a_catchup_spin(self):
        observed,stop,_,_=self.run_loop(ticks=7,costs=[.007,.21,.007,.007,.007,.007,.007])
        self.assertGreater(observed[2]-observed[1],.21)
        self.assertTrue(all(0<seconds<=1/30 for seconds in stop.waits))
        for a,b in zip(observed[2:],observed[3:]):
            self.assertAlmostEqual(b-a,1/30,places=9)

    def test_iracing_keeps_its_existing_post_tick_wait_contract(self):
        tick_cost=.007
        hotkey_cost=.004
        observed,stop,sdk,_=self.run_loop(game='iracing',tick_cost=tick_cost,hotkey_cost=hotkey_cost)
        for a,b in zip(observed,observed[1:]):
            self.assertAlmostEqual(b-a,1/30+tick_cost+hotkey_cost,places=9)
        self.assertTrue(all(seconds==1/30 for seconds in stop.waits))
        sdk.shutdown.assert_called_once_with()

    def test_lmu_failed_or_disconnected_ticks_keep_the_existing_backoffs(self):
        for result,seconds in ((False,1.),(None,.5)):
            with self.subTest(result=result):
                _,stop,sdk,_=self.run_loop(ticks=2,results=[result,True])
                self.assertEqual(stop.waits[0],seconds)
                self.assertAlmostEqual(stop.waits[1],1/30-.011,places=9)
                sdk.shutdown.assert_called_once_with()

    def test_changing_games_drops_lmu_deadlines_before_using_each_games_wait_contract(self):
        observed,_,_,_=self.run_loop(ticks=5,games=['lmu','lmu','iracing','lmu','lmu'])
        gaps=[b-a for a,b in zip(observed,observed[1:])]
        self.assertAlmostEqual(gaps[0],1/30,places=9)
        self.assertAlmostEqual(gaps[1],1/30,places=9)
        self.assertAlmostEqual(gaps[2],1/30+.011,places=9)
        self.assertAlmostEqual(gaps[3],1/30,places=9)

    def test_exception_retry_keeps_one_second_and_normal_wait_then_resets_lmu_phase(self):
        _,stop,sdk,live=self.run_loop(ticks=2,results=[RuntimeError('synthetic'),True])
        self.assertEqual(stop.waits[:2],[1.,1/30])
        self.assertAlmostEqual(stop.waits[2],1/30-.011,places=9)
        self.assertEqual(sdk.shutdown.call_count,2)
        live._reset_live.assert_called_once_with('DISCONNECTED')


if __name__=='__main__':
    unittest.main()
