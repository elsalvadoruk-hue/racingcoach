"""AUTO_REPORT ACK persistence uses real scratch SQLite and inert live owners."""
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

# Own every import-time store before importing product modules. No historical
# evidence lane is imported or written by these reusable regression tests.
_imports = tempfile.TemporaryDirectory(prefix='ack-imports-')
_import_environment = {_name: str(Path(_imports.name) / _name.lower())
    for _name in ('IRACING_TUNER_DB_PATH', 'IRACING_VOICE_DB_PATH', 'IRACING_MEMORY_DB_PATH',
              'IRACING_PLAN_DB_PATH', 'IRACING_FILE_INDEX_PATH', 'IRACING_CORNER_DEFINITIONS_PATH',
              'IRACING_PIT_KNOWLEDGE_PATH', 'IRACING_DRIVING_HISTORY_PATH', 'IRACING_DRILL_HISTORY_PATH',
              'IRACING_RACE_HISTORY_PATH', 'IRACING_RADIO_AUDIO_DIR', 'IRACING_SPOTTER_AUDIO_DIR',
              'IRACING_PERSONAL_BESTS_PATH', 'IRACING_FORMATION_ARCHIVE_DIR', 'IRACING_OVAL_REVIEW_DIR',
              'IRACING_EXTERNAL_REFERENCE_DIR', 'IRACING_SPEECH_WINDOW_CACHE_PATH', 'IRACING_TIRE_HISTORY_PATH')}
_import_environment.update(IRACING_DATA_DIR=_imports.name, IRACING_AI_ENABLED='0', GARAGE61_AUTO_COLLECT='0',
                           IRACING_IMPORT_LEGACY='0', IRACING_SLIP_SHADOW='0')

from contextlib import contextmanager
from copy import deepcopy
import json
import sqlite3
import threading
import unittest
from unittest.mock import Mock, patch
with patch.dict(os.environ, _import_environment):
    import test_audit_repair_report_revalidation as report_fixture
    from voice_notes import VoiceNoteStore, public_note


class AckPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, IRACING_SLIP_SHADOW='0'))
        self.fixture = report_fixture.ReportRevalidationTests('test_current_valid_exact_audio_and_registered_ack')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.coach, self.store = self.fixture.coach, self.fixture.store
        self.report = self.fixture.report()
        self.assertIsNotNone(self.report)
        self.pending = self.coach.pending_report
        self.note_id = self.report['note']['id']
        self.before = self.store.get(self.note_id)

    def ack(self):
        return self.fixture.client.post('/api/live-coach/reports/' + self.note_id + '/ack', json={'audio_completed':True})

    def assert_refused(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()['accepted'])
        self.assertFalse(self.fixture.engineer.reported)
        self.assertFalse(self.fixture.engineer.spoken)
        self.assertFalse(self.fixture.live.radio.class_notice_recent(1, 'ahead', 101.))
        self.assertEqual(self.coach._report_ack_attempts, {})

    def assert_prepared(self):
        note = self.store.get(self.note_id)
        self.assertEqual(note['context']['report_delivery'], 'PREPARED')
        self.assertNotIn('_report_ack', note['context'])
        return note

    def test_current_duplicate_exactly_once_and_later_fresh_positive(self):
        with patch.object(self.fixture.engineer, 'delivered', wraps=self.fixture.engineer.delivered) as delivered:
            response = self.ack()
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()['accepted'])
            self.assertEqual(delivered.call_count, 1)
            self.assertFalse(self.ack().json()['accepted'])
            self.assertEqual(delivered.call_count, 1)
        note = self.store.get(self.note_id)
        self.assertEqual(note['context']['report_delivery'], 'DELIVERED')
        self.assertEqual(note['reply'], self.before['reply'])
        self.assertEqual(note['text'], self.before['text'])

    def test_expiry_after_commit_return_rejects_and_restores_exact_note(self):
        helper = self.store.deliver_auto_report
        reached = []
        def expires(*args):
            note = helper(*args)
            self.assertIsNotNone(note)
            reached.append(self.store.get(self.note_id)['context']['report_delivery'])
            self.fixture.engineer.received_at -= 3.
            return note
        with patch.object(self.store, 'deliver_auto_report', side_effect=expires):
            self.assert_refused(self.ack())
        self.assertEqual(reached, ['DELIVERED'])
        self.assertEqual(self.store.get(self.note_id), self.before)
        self.assertIsNone(self.coach.pending_report)
        self.fixture.recover()
        self.fixture.assert_positive()

    def test_blocking_sqlite_begin_does_not_block_live_ingestion_or_duplicate_ack(self):
        entered, ingested = threading.Event(), threading.Event()
        original = self.store.connect
        @contextmanager
        def observed(*args, **kwargs):
            with original(*args, **kwargs) as db:
                class Connection:
                    def execute(inner, sql, *values):
                        if sql == 'BEGIN IMMEDIATE': entered.set()
                        return db.execute(sql, *values)
                yield Connection()
        blocker = sqlite3.connect(self.store.path)
        blocker.execute('BEGIN IMMEDIATE')
        result, errors = [], []
        def acknowledge():
            try: result.append(self.ack())
            except BaseException as exc: errors.append(exc)
        worker = threading.Thread(target=acknowledge)
        released = False
        with patch.object(self.store, 'connect', side_effect=observed):
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(self.ack().json()['accepted'])
                def ingest():
                    with self.fixture.live.lock:
                        self.fixture.revoke()
                    ingested.set()
                update = threading.Thread(target=ingest); update.start()
                try: self.assertTrue(ingested.wait(2), 'SQLite wait retained live.lock')
                finally:
                    blocker.rollback(); blocker.close(); released = True; update.join(3)
            finally:
                if not released:
                    blocker.rollback(); blocker.close()
                worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(errors)
        self.assert_refused(result[0])
        self.assertEqual(self.store.get(self.note_id), self.before)

    def test_note_edit_while_waiting_is_cas_refusal_without_any_note_clobber(self):
        helper = self.store.deliver_auto_report
        edited = []
        def changed(*args):
            edited.append(self.store.update(self.note_id, text='사용자가 수정한 제목', reply='사용자가 수정한 답변'))
            return helper(*args)
        with patch.object(self.store, 'deliver_auto_report', side_effect=changed):
            self.assert_refused(self.ack())
        self.assertEqual(self.store.get(self.note_id), edited[0])
        self.assert_prepared()

    def test_rollback_merges_only_owned_delivery_and_preserves_user_context_and_recent(self):
        helper = self.store.deliver_auto_report
        edited = []
        def changed(*args):
            note = helper(*args)
            self.store.update(self.note_id, text='새 제목', reply='새 답변', service_error='유지할 진단')
            with self.store.connect() as db:
                row = db.execute('SELECT context_json FROM voice_notes WHERE id=?', (self.note_id,)).fetchone()
                context = json.loads(row[0]); context['user_field'] = {'keep':[1, 2, 3]}
                db.execute('UPDATE voice_notes SET context_json=?,recent_json=? WHERE id=?',
                    (json.dumps(context, ensure_ascii=False), '[{"sample":7}]', self.note_id))
            edited.append(self.store.get(self.note_id))
            self.fixture.engineer.received_at -= 3.
            return note
        with patch.object(self.store, 'deliver_auto_report', side_effect=changed):
            self.assert_refused(self.ack())
        note = self.assert_prepared()
        for key in ('id','created_at','updated_at','text','original_text','reply','reply_source','feelings','service_error'):
            self.assertEqual(note[key], edited[0][key], key)
        self.assertEqual(note['context']['user_field'], {'keep':[1, 2, 3]})
        self.assertEqual(note['context']['recent'], [{'sample':7}])

    def test_newer_note_attempt_owner_is_not_rolled_back_or_accepted_as_old(self):
        helper = self.store.deliver_auto_report
        newer = []
        def changed(*args):
            note = helper(*args)
            with self.store.connect() as db:
                context = json.loads(db.execute('SELECT context_json FROM voice_notes WHERE id=?', (self.note_id,)).fetchone()[0])
                context['_report_ack'] = {'attempt':'new-owner', 'event_id':'new-event', 'updated_at':456.}
                context['newer_context'] = True
                db.execute('UPDATE voice_notes SET context_json=?,updated_at=? WHERE id=?', (json.dumps(context), 456., self.note_id))
            newer.append(self.store.get(self.note_id)); self.fixture.engineer.received_at -= 3.
            return note
        with patch.object(self.store, 'deliver_auto_report', side_effect=changed):
            self.assert_refused(self.ack())
        self.assertEqual(self.store.get(self.note_id), newer[0])
        self.assertEqual(newer[0]['context']['_report_ack']['attempt'], 'new-owner')

    def test_new_pending_owner_is_not_cleared_by_old_ack_cleanup(self):
        helper = self.store.deliver_auto_report
        newer = []
        def replaced(*args):
            note = helper(*args)
            next_pending = {**self.pending, 'media_event_id':'new-event'}
            next_pending['response'] = {**self.pending['response'], 'note':{**self.pending['response']['note'], 'id':'new-note'}}
            with self.coach.lock:
                self.coach.pending_report = next_pending
                self.coach.prepared_reports.append(next_pending)
            newer.append(next_pending)
            return note
        with patch.object(self.store, 'deliver_auto_report', side_effect=replaced):
            self.assert_refused(self.ack())
        self.assertIs(self.coach.pending_report, newer[0])
        self.assertIn(newer[0], self.coach.prepared_reports)
        self.assertEqual(self.store.get(self.note_id), self.before)

    def test_in_place_genuine_pending_rebind_cannot_freshen_original_ack(self):
        helper = self.store.deliver_auto_report
        def rebound(*args):
            note = helper(*args)
            self.fixture.revoke(); self.fixture.recover()
            decision = self.fixture.decision()
            event = 'genuine-new-event'
            selection = self.coach.report_selection(decision['engineer'], True)
            validity = self.fixture.engineer.report_validity(decision, self.fixture.snapshot,
                event_id=event, selection=selection)
            self.assertEqual(validity['status'], 'CURRENT')
            self.pending.update(decision=decision, binding=validity['binding'], media_event_id=event,
                at=self.fixture.snapshot['session_time'], audible=decision)
            self.pending['response'] = {**self.pending['response'], 'note':{**self.pending['response']['note'], 'id':'genuine-new-note'}}
            self.assertTrue(self.coach.report_is_current(self.pending))
            return note
        with patch.object(self.store, 'deliver_auto_report', side_effect=rebound):
            self.assert_refused(self.ack())
        self.assertIs(self.coach.pending_report, self.pending)
        self.assertEqual(self.pending['media_event_id'], 'genuine-new-event')
        self.assertEqual(self.store.get(self.note_id), self.before)

    def test_engineer_and_selection_replacement_during_persistence_reject(self):
        for change in ('engineer','selection','binding','run','game','event'):
            with self.subTest(change=change):
                helper = self.store.deliver_auto_report
                old_engineer = self.fixture.live.pit_wall
                old_generation = self.coach.custom_packs.generation
                old_binding = self.pending['binding']
                old_event = self.pending['media_event_id']
                old_snapshot = dict(self.fixture.snapshot)
                def changed(*args):
                    note = helper(*args)
                    if change == 'engineer': self.fixture.live.pit_wall = Mock()
                    elif change == 'selection': self.coach.custom_packs.generation += 1
                    elif change == 'binding': self.pending['binding'] = ('replaced',)
                    elif change == 'event': self.pending['media_event_id'] = 'different-event'
                    elif change == 'run': self.fixture.snapshot['run_id'] = 'different-run'
                    else: self.fixture.snapshot['game'] = 'lmu'
                    return note
                with patch.object(self.store, 'deliver_auto_report', side_effect=changed):
                    self.assert_refused(self.ack())
                self.assertEqual(self.store.get(self.note_id), self.before)
                self.fixture.live.pit_wall = old_engineer
                self.coach.custom_packs.generation = old_generation
                self.pending['binding'] = old_binding
                self.pending['media_event_id'] = old_event
                self.fixture.snapshot = old_snapshot
                self.coach.pending_report = self.pending

    def test_exception_after_commit_rolls_back_and_preserves_primary(self):
        helper = self.store.deliver_auto_report
        def failed(*args):
            self.assertIsNotNone(helper(*args))
            raise RuntimeError('after commit primary')
        with patch.object(self.store, 'deliver_auto_report', side_effect=failed):
            with self.assertRaisesRegex(RuntimeError, 'after commit primary'):
                self.coach.acknowledge_report(self.note_id, audio_completed=True)
        self.assertEqual(self.store.get(self.note_id), self.before)
        self.assertFalse(self.fixture.engineer.reported)
        self.assertEqual(self.coach._report_ack_attempts, {})
        self.assertTrue(self.ack().json()['accepted'])

    def test_actual_commit_and_connection_close_boundaries_are_revalidated(self):
        for stage in ('before_commit', 'after_close'):
            with self.subTest(stage=stage):
                original = self.store.connect
                reached = []
                @contextmanager
                def boundary(*args, **kwargs):
                    wrote = [False]
                    with original(*args, **kwargs) as db:
                        class Connection:
                            def execute(inner, sql, *values):
                                result = db.execute(sql, *values)
                                if (sql.startswith('UPDATE voice_notes SET context_json=')
                                        and json.loads(values[0][0]).get('report_delivery') == 'DELIVERED'):
                                    wrote[0] = True
                                return result
                        yield Connection()
                        if wrote[0] and stage == 'before_commit':
                            reached.append(stage); self.fixture.engineer.received_at -= 3.
                    if wrote[0] and stage == 'after_close':
                        reached.append(stage); self.fixture.engineer.received_at -= 3.
                with patch.object(self.store, 'connect', side_effect=boundary):
                    self.assert_refused(self.ack())
                self.assertEqual(reached, [stage])
                self.assertEqual(self.store.get(self.note_id), self.before)
                self.fixture.recover()
                # The original epoch cannot revive; a new report must own this
                # second positive and the next independent boundary test.
                self.report = self.fixture.report(); self.assertIsNotNone(self.report)
                self.pending = self.coach.pending_report
                self.note_id = self.report['note']['id']; self.before = self.store.get(self.note_id)

    def test_real_sqlite_cas_rowcount_refusal_has_current_retry_positive(self):
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER refuse_delivery BEFORE UPDATE OF context_json ON voice_notes "
                       "WHEN instr(NEW.context_json, 'DELIVERED')>0 BEGIN SELECT RAISE(IGNORE); END")
        self.assert_refused(self.ack())
        self.assertEqual(self.store.get(self.note_id), self.before)
        with self.store.connect() as db: db.execute('DROP TRIGGER refuse_delivery')
        self.assertTrue(self.ack().json()['accepted'])

    def test_real_transaction_error_rolls_back_and_current_retry_still_delivers(self):
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_delivery BEFORE UPDATE OF context_json ON voice_notes "
                       "WHEN instr(NEW.context_json, 'DELIVERED')>0 BEGIN SELECT RAISE(ABORT, 'owned write error'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'owned write error'):
            self.coach.acknowledge_report(self.note_id, audio_completed=True)
        self.assertFalse(self.fixture.engineer.reported)
        self.assertEqual(self.store.get(self.note_id), self.before)
        self.assertEqual(self.coach._report_ack_attempts, {})
        with self.store.connect() as db: db.execute('DROP TRIGGER abort_delivery')
        self.assertTrue(self.ack().json()['accepted'])

    def test_postcommit_cleanup_failure_is_raised_with_retained_owner_debt(self):
        helper = self.store.deliver_auto_report
        def expired(*args):
            note = helper(*args); self.fixture.engineer.received_at -= 3.; return note
        with patch.object(self.store, 'deliver_auto_report', side_effect=expired):
            with patch.object(self.store, 'rollback_auto_report', side_effect=OSError('rollback unavailable')):
                with self.assertRaisesRegex(OSError, 'rollback unavailable'):
                    self.coach.acknowledge_report(self.note_id)
        self.assertFalse(self.fixture.engineer.reported)
        self.assertFalse(self.fixture.engineer.spoken)
        self.assertEqual(len(self.coach._report_ack_cleanup_debt), 1)
        debt = next(iter(self.coach._report_ack_cleanup_debt.values()))
        self.assertIs(debt['pending'], self.pending)
        self.assertEqual(debt['event_id'], self.pending['media_event_id'])
        self.assertFalse(self.ack().json()['accepted'])
        self.assertEqual(self.coach._report_ack_cleanup_debt, {})
        self.assertEqual(self.coach._report_ack_attempts, {})
        self.assertEqual(self.store.get(self.note_id), self.before)
        self.fixture.recover(); self.fixture.assert_positive()

    def test_no_write_error_and_cleanup_error_preserve_primary_and_attempt_cleanup(self):
        with patch.object(self.store, 'deliver_auto_report', side_effect=RuntimeError('write primary')):
            with patch.object(self.store, 'rollback_auto_report', side_effect=OSError('cleanup secondary')):
                with self.assertRaisesRegex(RuntimeError, 'write primary') as caught:
                    self.coach.acknowledge_report(self.note_id)
        self.assertIn('cleanup secondary', caught.exception.__notes__[0])
        self.assertEqual(len(self.coach._report_ack_attempts), 1)
        self.assertEqual(len(self.coach._report_ack_cleanup_debt), 1)
        self.assertEqual(self.store.get(self.note_id), self.before)
        self.assertFalse(self.ack().json()['accepted'])
        self.assertTrue(self.ack().json()['accepted'])


class AutoReportCasTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='ack-store-'); self.addCleanup(temporary.cleanup)
        self.store = VoiceNoteStore(Path(temporary.name)/'notes.sqlite3')
        self.note = self.store.save('자동 보고', {'report_delivery':'PREPARED','custom':{'value':0},'recent':[{'keep':1}]}, 'AUTO_REPORT')
        self.expected = public_note(self.note)

    def test_helper_and_rollback_preserve_all_original_columns_and_recent(self):
        note = self.store.deliver_auto_report(self.expected, 'attempt', 'event', lambda:True)
        self.assertEqual(note['context']['report_delivery'], 'DELIVERED')
        self.assertTrue(self.store.rollback_auto_report(self.expected, 'attempt'))
        self.assertEqual(self.store.get(self.note['id']), self.note)
        self.assertFalse(self.store.rollback_auto_report(self.expected, 'attempt'))

    def test_guard_is_reached_after_begin_and_wrong_source_or_changed_note_refuses(self):
        guard = Mock(return_value=False)
        self.assertIsNone(self.store.deliver_auto_report(self.expected, 'attempt', 'event', guard))
        guard.assert_called_once()
        self.assertEqual(self.store.get(self.note['id']), self.note)
        edited = self.store.update(self.note['id'], reply='편집')
        self.assertIsNone(self.store.deliver_auto_report(self.expected, 'attempt', 'event', lambda:True))
        self.assertEqual(self.store.get(self.note['id']), edited)
        ordinary = self.store.save('일반 질문', {'user':1}, 'TEXT')
        self.assertIsNone(self.store.deliver_auto_report(public_note(ordinary), 'attempt', 'event', lambda:True))
        self.assertEqual(self.store.get(ordinary['id']), ordinary)

    def test_new_delivery_value_or_deleted_note_is_not_overwritten_by_rollback(self):
        self.store.deliver_auto_report(self.expected, 'attempt', 'event', lambda:True)
        edited = self.store.update(self.note['id'], report_delivery='USER_DECISION')
        self.assertFalse(self.store.rollback_auto_report(self.expected, 'attempt'))
        self.assertEqual(self.store.get(self.note['id']), edited)
        with self.store.connect() as db:
            db.execute('DELETE FROM voice_notes WHERE id=?', (self.note['id'],))
        self.assertFalse(self.store.rollback_auto_report(self.expected, 'attempt'))


if __name__ == '__main__':
    unittest.main()
