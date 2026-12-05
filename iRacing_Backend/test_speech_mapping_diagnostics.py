import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import session_log
import session_log_auto as auto
from personal_speech_mappings import PersonalSpeechMappings
from voice_notes import VoiceNoteStore
from speech_mapping_diagnostics import batch


class MappingDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        env=patch.dict(os.environ,IRACING_DATA_DIR=folder.name,IRACING_LOG_UPLOAD_URL='https://script.google.com/macros/s/test/exec')
        env.start();self.addCleanup(env.stop)
        self.store=VoiceNoteStore(self.root/'notes.sqlite3')
        self.mappings=PersonalSpeechMappings(self.root/'speech-mappings.sqlite3')
        self.runs=[];self.now=3000.;self.current=None;self.sender=Mock()
        runs=patch('session_log.sessions',side_effect=lambda *args:list(self.runs));runs.start();self.addCleanup(runs.stop)
        self.uploader=auto.AutoUploader(self.store,'test',current_run=lambda:self.current,send=self.sender,clock=lambda:self.now)
        auto.set_enabled(True,auto.CONSENT_VERSION,now=100.)

    def save_rule(self,source='시5',replacement='십오',revision=0,at=200.):
        with patch('personal_speech_mappings.time.time',return_value=at):
            return self.mappings.save(source=source,replacement=replacement,game='both',
                                      example='피트 급유 '+source+' 리터',example_game='iracing',revision=revision)

    def drive(self,ident='next-drive',start=300.,end=500.,driven=True):
        return dict(run_id=ident,started_at=start,ended_at=end,calls=0,has_driving_sample=driven)

    def document(self):
        data=self.sender.call_args.args[2]
        manifest,radio,reports=session_log.read(data)
        self.assertEqual(manifest['kind'],'speech-mapping-diagnostics')
        self.assertEqual((radio,reports),([],[]))
        return session_log.read_extras(data)['speech_mappings']

    def test_next_completed_actual_drive_sends_all_existing_mappings_once_without_radio(self):
        self.save_rule()
        self.uploader.run_once();self.sender.assert_not_called()
        for run,current in [(self.drive(driven=False),None),(self.drive(start=150.),None),
                            (self.drive(), 'next-drive'),(self.drive(end=2800.),None)]:
            self.runs=[run];self.current=current
            self.uploader.run_once();self.sender.assert_not_called()
        self.current=None;self.runs=[self.drive()]
        self.uploader.run_once();self.sender.assert_called_once()
        doc=self.document()
        self.assertEqual(doc['snapshot_total'],1);self.assertTrue(doc['complete'])
        self.assertEqual(doc['mappings'][0]['source'],'시5')
        self.uploader.run_once();self.sender.assert_called_once()
        self.assertEqual(auto.status()['mappings']['records'],1)

    def test_edit_and_delete_wait_for_another_drive_and_empty_snapshot_records_deletion(self):
        saved=self.save_rule();self.runs=[self.drive()];self.uploader.run_once()
        ident=saved['mappings'][0]['id']
        with patch('personal_speech_mappings.time.time',return_value=800.):
            self.mappings.save(source='시5',replacement='십육',game='both',example='피트 급유 시5 리터',
                               example_game='iracing',revision=1,mapping_id=ident)
        self.now=5000.;self.uploader.run_once();self.assertEqual(self.sender.call_count,1)
        self.runs.append(self.drive('second',900.,1100.));self.uploader.run_once()
        self.assertEqual(self.sender.call_count,2);self.assertEqual(self.document()['mappings'][0]['replacement'],'십육')
        with patch('personal_speech_mappings.time.time',return_value=1400.):self.mappings.delete(ident,2)
        self.now=7000.;self.uploader.run_once();self.assertEqual(self.sender.call_count,2)
        self.runs.append(self.drive('third',1500.,1700.));self.uploader.run_once()
        self.assertEqual(self.sender.call_count,3)
        self.assertEqual(self.document()['mappings'],[]);self.assertTrue(self.document()['complete'])

    def test_failure_retries_same_part_and_consent_revocation_never_acknowledges(self):
        self.save_rule();self.runs=[self.drive()]
        self.sender.side_effect=ValueError('offline')
        self.uploader.run_once()
        self.assertNotIn('completed_fingerprint',auto.status()['mappings'])
        self.assertEqual(auto.status()['mappings']['failures'],1)
        self.uploader.run_once();self.assertEqual(self.sender.call_count,1)
        self.now+=auto.RETRY_AFTER_S+1
        self.sender.side_effect=lambda *args:auto.set_enabled(False)
        self.uploader.run_once()
        self.assertIsNone(auto.status()['consented_at'])
        self.assertNotIn('completed_fingerprint',auto.status()['mappings'])

    def test_old_consent_and_preconsent_drives_never_send_dictionary(self):
        self.save_rule();self.runs=[self.drive()]
        auto.save({'consent':{'version':6,'given_at':100.},'runs':{}})
        self.uploader.run_once();self.sender.assert_not_called()
        auto.set_enabled(True,auto.CONSENT_VERSION,now=700.)
        self.uploader.run_once();self.sender.assert_not_called()
        self.runs.append(self.drive('after-new-consent',800.,1000.))
        self.uploader.run_once();self.sender.assert_called_once()

    def test_large_snapshot_chunks_are_bounded_and_revision_changes_start_a_new_snapshot(self):
        for i in range(105):self.save_rule(source='궈'+chr(0xac00+i),replacement='십오',revision=i)
        self.runs=[self.drive()];self.uploader.run_once()
        first=self.document();self.assertEqual(len(first['mappings']),100);self.assertFalse(first['complete'])
        self.now+=61;self.uploader.run_once()
        second=self.document();self.assertEqual(len(second['mappings']),5);self.assertTrue(second['complete'])
        self.assertEqual(first['fingerprint'],second['fingerprint'])
        self.assertEqual(len({row['id'] for row in first['mappings']+second['mappings']}),105)
        self.save_rule(source='궈마지막',revision=105,at=4000.)
        self.now=10000.;self.uploader.run_once();self.assertEqual(self.sender.call_count,2)
        self.runs.append(self.drive('later',4100.,4300.));self.uploader.run_once()
        self.assertEqual(self.document()['offset'],0)
        self.assertNotEqual(first['fingerprint'],self.document()['fingerprint'])

    def test_old_schema_export_is_read_only_and_unrelated_private_settings_are_excluded(self):
        self.save_rule()
        with self.mappings._write() as db:
            db.execute('CREATE TABLE unrelated(secret TEXT)')
            db.execute("INSERT INTO unrelated VALUES ('never-upload')")
            db.execute('ALTER TABLE metadata DROP COLUMN updated_at')
        before=self.mappings.path.read_bytes()
        payload=batch(self.store,{'given_at':100.},{},[self.drive()],None,3000.,'test')
        self.assertEqual(self.mappings.path.read_bytes(),before)
        with zipfile.ZipFile(io.BytesIO(payload['data'])) as archive:
            self.assertEqual(set(archive.namelist()),{'manifest.json','radio.jsonl','reports.jsonl','speech-mappings.json'})
            raw=archive.read('speech-mappings.json').decode('utf-8')
            self.assertNotIn('never-upload',raw);self.assertNotIn(str(self.root),raw)
