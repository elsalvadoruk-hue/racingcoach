"""The heap is set aside as a session begins, never while a lap is being driven."""
import gc
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from live_telemetry import LiveTelemetry


class Settling(TestCase):
    def setUp(self):
        self.addCleanup(gc.unfreeze)

    def test_only_a_new_session_asks_for_it(self):
        live = LiveTelemetry()
        identity = dict(game='iracing', car_id='car', track_id='1', track_config='')
        due = []
        for num, at in ((0, 1.), (0, 2.), (0, 3.), (2, 4.), (2, 5.)):
            live.ingest(identity, dict(session_time=at, session_num=num))
            due.append(live._settle_due)
            live._settle_due = False
        self.assertEqual(due, [True, False, False, True, False])

    def test_it_runs_once_in_order_and_not_again_at_once(self):
        live, calls = LiveTelemetry(), []
        fake = SimpleNamespace(isenabled=lambda: True, **{
            name: lambda name=name: calls.append(name) for name in ('unfreeze', 'collect', 'freeze')})
        with patch('live_telemetry.gc', fake):
            live._settle_heap(100.)
            self.assertEqual(calls, [])
            for at, times in ((100., 1), (101., 1), (129., 1), (140., 2)):
                live._settle_due = True
                live._settle_heap(at)
                self.assertFalse(live._settle_due)
                self.assertEqual(calls, ['unfreeze', 'collect', 'freeze'] * times, at)
            fake.isenabled = lambda: False
            live._settle_due = True
            live._settle_heap(500.)
            self.assertEqual(len(calls), 6)

    def test_later_collections_skip_what_was_there_before(self):
        before = [[i] for i in range(1000)]
        live = LiveTelemetry()
        live._settle_due = True
        live._settle_heap(100.)
        walked = {id(x) for x in gc.get_objects()}
        self.assertFalse(walked.intersection(map(id, before)))
        self.assertGreaterEqual(gc.get_freeze_count(), 1000)

    def test_the_reader_asks_after_each_read(self):
        live, seen = LiveTelemetry(), []
        live.sdk_factory = lambda: SimpleNamespace(shutdown=lambda: None)

        def tick(_):
            seen.append('tick')
            if len(seen) > 3:
                live.stop_event.set()
            return True

        live._tick, live._settle_heap = tick, lambda now: seen.append('settle')
        live._poll_hotkey = lambda: None
        live._loop()
        self.assertEqual(seen, ['tick', 'settle'] * 3)
