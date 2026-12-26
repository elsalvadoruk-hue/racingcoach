"""Read isolation and equivalence of the two live note projections."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import tempfile
import unittest

from formation_archive import FormationArchive
from live_formation import RaceHistory
from live_telemetry import LiveTelemetry
from voice_coach import VoiceCoach
from voice_notes import VoiceNoteStore


class LiveHistoryTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = VoiceNoteStore(Path(work.name) / 'notes.sqlite3')
        self.identity = dict(car_id='1', track_id='2', track_config='', game='iracing')
        self.observation = dict(run_id='a', lap_number=3, distance_pct=.21)
        self.context = dict(game='iracing', identity=self.identity, snapshot=self.observation,
                            controls={'large': [{'event': i} for i in range(250)]})

    def test_formation_skips_green_and_finish_queries_but_keeps_pre_grid_updates(self):
        live = LiveTelemetry(clock=lambda: 40.)
        self.addCleanup(live.driving_learning.close)
        self.addCleanup(live.formation_archive.close)
        live.notes_lookup = Mock(return_value=[])
        live.formation_archive.submit = Mock(return_value=True)
        def sample(state, at):
            live.ingest(self.identity, dict(session_time=at, session_num=1, session_state=state,
                        on_track=True, is_replay=False, speed_mps=2., distance_pct=.15,
                        lap_number=1, fuel_l=20., brake=0., throttle=0.),
                        dict(session_type='Race', cars=[], player_idx=1, track_length_m=4000.))
        for i, state in enumerate((1, 2, 3, 3)):
            sample(state, 20.+i)
        self.assertEqual(live.formation_archive.submit.call_count, 4)
        live.formation_archive.submit.reset_mock()
        for i, state in enumerate((4, 4, 5, 6, None)):
            sample(state, 25.+i)
        self.assertFalse([call for call in live.formation_archive.submit.call_args_list
                          if len(call.args) < 3])
        sample(3, 33.)
        self.assertTrue(live.formation_archive.submit.called)

    def test_formation_reads_only_identity_and_sees_edits_deletion_and_other_games(self):
        record = self.store.save('제동이 불안해요', self.context)
        for source in ('AUTO_REPORT', 'LOCAL_VOICE'):
            self.store.save('앞이 밀려요', self.context, source)
        self.store.save('다른 게임', dict(self.context, identity=dict(self.identity, game='lmu')))
        self.store.save('다른 레이아웃', dict(self.context, identity=dict(self.identity, track_config='GP')))
        self.store.save('타 게임', dict(self.context, game='lmu', identity={'car_id':'1', 'track_id':'2'}))
        owner = SimpleNamespace(notes_lookup=self.store.formation_notes, history_lookup=None,
                                race_history=RaceHistory())
        archive = FormationArchive(owner)
        def result():
            return archive._load(self.identity, None)['notes']
        self.assertEqual(result()[0]['id'], record['id'])
        self.assertNotIn('controls', self.store.formation_notes()[0]['context'])
        self.store.update(record['id'], text='브레이크 불안')
        self.assertEqual(result()[0]['text'], '브레이크 불안')
        with self.store.connect() as db:
            db.execute('DELETE FROM voice_notes WHERE id=?', (record['id'],))
        self.assertEqual(result(), [])

    def test_only_last_hundred_before_filter_and_only_needed_snapshot_fields(self):
        coach = SimpleNamespace(store=self.store, _report_notes=(None, []))
        self.store.save('앞이 밀려요', dict(self.context, snapshot=dict(self.observation, lap_number=1)))
        with self.store.connect() as db:
            db.executemany("INSERT INTO voice_notes(id,created_at,updated_at,text,original_text,source,"
                           "context_json,feeling_json) VALUES(?,2000000000,2000000000,'','','AUTO_REPORT',?,'[]')",
                           ((str(n), json.dumps(self.context)) for n in range(98)))
        regular = self.store.save('가속이 좋아요', self.context, 'VOICE')
        self.store.save('진입에 앞이 밀리네요', self.context, 'LOCAL_VOICE')
        notes = VoiceCoach.report_notes(coach)
        self.assertEqual(len(notes), 2)
        self.assertEqual(notes[0]['context'], {'snapshot': self.observation})
        self.assertEqual(notes[0]['feelings'], ['UNDERSTEER'])
        self.assertEqual(notes[0]['text'], '진입에 앞이 밀리네요')
        self.assertIs(VoiceCoach.report_notes(coach), notes)
        self.store.update(regular['id'], text='코너 메모')
        self.assertEqual(len(VoiceCoach.report_notes(coach)), 1)
        self.assertIn('controls', self.store.get(regular['id'])['context'])
