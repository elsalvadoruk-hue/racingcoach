"""Background preparation must read caches without synthesis or cloud locking."""
import asyncio
import unittest
import test_radio_optional_parts as fixtures


class PreparedPrefetchTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.OptionalRadioPartsTests()
        self.fixture.setUp()

    def test_background_cache_miss_never_synthesizes(self):
        f=self.fixture
        f.stored.clear()
        value=asyncio.run(f.render('run:1',prepared=True))
        self.assertEqual(value,{'busy':True,'prepared_unavailable':True})
        f.synthesize.assert_not_called()
        f.coach.fixed_audio.phrase.assert_not_called()

    def test_background_read_does_not_wait_on_a_question_or_synthesize_optional_parts(self):
        f=self.fixture
        async def during_question():
            async with f.coach.cloud_lock:
                return await asyncio.wait_for(f.render('run:1',prepared=True),.5)
        value=asyncio.run(during_question())
        self.assertEqual(value['audio_parts'],['cached:'+f.first,'cached:'+f.place])
        f.synthesize.assert_not_called()
