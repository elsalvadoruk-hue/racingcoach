"""Google synthesis failures must not be mistaken for downloaded-radio requirements."""
from unittest import TestCase
from unittest.mock import Mock
from pathlib import Path
import tempfile
import time
from voice_coach import AudioPreparation


class PreparationAuthTests(TestCase):
    def job(self):
        cache = Mock()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cache.directory = Path(temporary.name)
        cache.cached.return_value = False
        job = AudioPreparation(cache)
        job.WORKERS = 1
        job._items = [('spotter', str(n)) for n in range(3)]
        self.addCleanup(job.close)
        return job

    def test_no_credentials_and_denied_credentials_explain_free_download(self):
        from google.auth.exceptions import DefaultCredentialsError
        from google.api_core.exceptions import PermissionDenied
        for error in (DefaultCredentialsError('missing'), PermissionDenied('denied')):
            with self.subTest(error=type(error).__name__):
                job = self.job()
                job.cache.phrase.side_effect = error
                job.start(); job.join(3)
                self.assertFalse(job.running())
                status = job.status()
                self.assertEqual(status['state'], 'FAILED')
                self.assertIn('Google 직접 합성', status['message'])
                self.assertIn('빠진 음성 받기', status['message'])
                self.assertIn('Google 연결 없이', status['message'])

    def test_completed_download_does_not_keep_old_google_error(self):
        job = self.job()
        job.progress = {'state': 'FAILED', 'failed': 3, 'message': 'old authentication error'}
        job.cache.cached.return_value = True
        for item in job._items:
            from radio_audio import RadioAudioCache
            from unittest.mock import patch
            with patch.dict('os.environ', IRACING_RADIO_AUDIO_DIR=''):
                RadioAudioCache(None, job.cache.directory).path(*item).write_bytes(b'x' * 100)
        job.start_readiness()
        deadline = time.monotonic() + 5
        while job.status()['state'] != 'COMPLETE' and time.monotonic() < deadline:
            job.readiness.stop_event.wait(.01)
        status = job.status()
        self.assertEqual(status['state'], 'COMPLETE')
        self.assertEqual(status['message'], '')
        self.assertEqual(status['failed'], 0)
