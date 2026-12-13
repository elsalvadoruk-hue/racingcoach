"""Populated scratch SQLite migration and automatic-reference membership contracts."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
import numpy as np
from unittest.mock import patch
from types import SimpleNamespace

from analysis_support import canonical_source, OBSERVATION_CONTRACT_VERSION
from personal_reference import PersonalReferenceIndex, INDEX_VERSION, LMU_NATIVE_SAMPLE_BASIS, LMU_SHARED_SAMPLE_BASIS


class ReferenceMigrationContracts(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.db=self.root/'personal.sqlite3'
        self.source=self.root/'original.ibt';self.source.write_bytes(b'verified original placeholder')
        self.index=PersonalReferenceIndex(self.db);self.identity={'car':'car','track':'track','layout':''}

    def old_store(self):
        s=self.source.stat()
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute('CREATE TABLE notes(id INTEGER PRIMARY KEY,body TEXT)')
            db.execute("INSERT INTO notes VALUES(7,'annotation unchanged')")
            db.execute('''CREATE TABLE personal_reference_laps (
                game TEXT NOT NULL,path TEXT NOT NULL,size INTEGER NOT NULL,mtime_ns INTEGER NOT NULL,
                car TEXT NOT NULL,track TEXT NOT NULL,layout TEXT NOT NULL,lap INTEGER NOT NULL,
                lap_time_s REAL NOT NULL,conditions_json TEXT NOT NULL,PRIMARY KEY(game,path,lap))''')
            db.execute('''CREATE TABLE personal_reference_files(game TEXT,path TEXT,size INTEGER,
                mtime_ns INTEGER,version TEXT,PRIMARY KEY(game,path))''')
            for game in ('IRACING','LMU'):
                path=str(self.source.resolve()) if game=='IRACING' else str(self.root/'missing.duckdb')
                db.execute('INSERT INTO personal_reference_laps VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (game,path,s.st_size,s.st_mtime_ns,'car','track','',1,100.,'{"weather_declared_wet":false}'))
                db.execute('INSERT INTO personal_reference_files VALUES(?,?,?,?,?)',
                    (game,path,s.st_size,s.st_mtime_ns,'' if game=='IRACING' else 'lmu-clock-prefix-2'))
            return [tuple(row) for row in db.execute('SELECT * FROM personal_reference_laps ORDER BY game')]

    def laps(self):
        return [{'lap':1,'sample_range':[0,99],'source_start_s':10.,'source_end_s':110.,'lap_time_s':100.,'eligible':True},
                {'lap':1,'sample_range':[100,199],'source_start_s':110.,'source_end_s':211.,'lap_time_s':101.,'eligible':True}]

    def test_populated_migration_preserves_legacy_rows_missing_sources_annotations_and_is_idempotent(self):
        old=self.old_store()
        for _ in range(2):
            self.assertEqual(self.index.candidates('IRACING',self.identity),[])
            self.assertEqual(self.index.candidates('LMU',self.identity),[])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM personal_reference_laps_legacy_v1 ORDER BY game')],old)
            rows=db.execute('SELECT start_idx,end_idx,support_status,path FROM personal_reference_laps ORDER BY game').fetchall()
            self.assertTrue(all(row[:3]==(None,None,'LEGACY_UNVERIFIED') for row in rows))
            self.assertTrue(rows[1][3].endswith('missing.duckdb'))
            self.assertEqual(db.execute('SELECT * FROM notes').fetchall(),[(7,'annotation unchanged')])

    def test_schema_and_rows_rollback_together_on_injected_migration_failure(self):
        old=self.old_store();original=self.index._ensure_schema
        def fail(db):
            original(db)
            raise RuntimeError('injected after DDL and copy')
        with patch.object(self.index,'_ensure_schema',side_effect=fail),self.assertRaisesRegex(RuntimeError,'injected'):
            self.index.candidates('IRACING',self.identity)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM personal_reference_laps ORDER BY game')],old)
            self.assertNotIn('segment_key',[row[1] for row in db.execute('PRAGMA table_info(personal_reference_laps)')])
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='personal_reference_laps_legacy_v1'").fetchall())
        self.assertEqual(self.index.candidates('IRACING',self.identity),[])

    def test_verified_reindex_keeps_repeated_segments_and_legacy_evidence(self):
        old=self.old_store();self.index.candidates('IRACING',self.identity)
        self.index.index_recording('IRACING',self.source,self.identity,self.laps())
        candidates=self.index.candidates('IRACING',self.identity)
        self.assertEqual([r['sample_range'] for r in candidates],[[0,99],[100,199]])
        self.assertTrue(all(r['index_version']==INDEX_VERSION['IRACING'] for r in candidates))
        self.assertTrue(self.index.has_recording('IRACING',self.source))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM personal_reference_laps_legacy_v1 ORDER BY game')],old)
            self.assertEqual(db.execute("SELECT count(*) FROM personal_reference_laps WHERE support_status='LEGACY_UNVERIFIED'").fetchone()[0],2)

    def test_both_games_require_current_semantics_before_candidates_even_same_signature(self):
        for game in ('IRACING','LMU'):
            self.index.index_recording(game,self.source,self.identity,self.laps(),version='old')
            self.assertEqual(self.index.candidates(game,self.identity),[])
            self.assertEqual(self.index.current_recordings(game,[self.source]),set())
            self.assertFalse(self.index.has_recording(game,self.source))
            # A failed re-read leaves the row intact but cannot resurrect eligibility.
            with self.assertRaises(ValueError):
                self.index.index_recording(game,self.source,self.identity,self.laps(),
                    expected_signature=(str(self.source),0,0))
            self.assertEqual(self.index.candidates(game,self.identity),[])
            self.index.index_recording(game,self.source,self.identity,self.laps())
            self.assertEqual(len(self.index.candidates(game,self.identity)),2)
            self.assertEqual(self.index.current_recordings(game,[self.source]),{canonical_source(self.source)})

    def test_unitless_legacy_lap_number_never_invents_span_or_current_membership(self):
        self.index.index_recording('IRACING',self.source,self.identity,[{'lap':1,'lap_time_s':100.,'eligible':True}])
        self.assertEqual(self.index.candidates('IRACING',self.identity),[])
        self.assertFalse(self.index.has_recording('IRACING',self.source))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT start_idx,end_idx,support_status FROM personal_reference_laps').fetchone(),
                             (None,None,'LEGACY_UNVERIFIED'))

    def test_changed_source_and_index_transaction_failure_preserve_previous_records(self):
        self.index.index_recording('IRACING',self.source,self.identity,self.laps())
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("CREATE TRIGGER refuse_new BEFORE INSERT ON personal_reference_files BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.index.index_recording('IRACING',self.source,self.identity,[])
        self.assertEqual(len(self.index.candidates('IRACING',self.identity)),2)
        self.source.write_bytes(b'changed')
        self.assertEqual(self.index.candidates('IRACING',self.identity),[])

    def test_retained_pre_contract_lmu_parse_cannot_be_relabelled_current(self):
        from workspace_personal_reference import index_telemetry
        from telemetry_types import LapSegment
        telemetry=SimpleNamespace(path=self.source,signature=(str(self.source),self.source.stat().st_size,self.source.stat().st_mtime_ns),
            metadata={'game':'lmu','car_name':'car','track_name':'track'},channels={'SessionTime':np.arange(100)/60},tick_rate=60,
            laps=[LapSegment(1,0,99,True,True,'VALID',100.,0.,1.,1.,0,None)])
        index_telemetry(telemetry,self.index)
        self.assertEqual(self.index.candidates('LMU',self.identity),[])
        self.assertFalse(self.index.has_recording('LMU',self.source))
        token_only=SimpleNamespace(**{**vars(telemetry),'metadata':{**telemetry.metadata,
            'observation_contract_version':OBSERVATION_CONTRACT_VERSION}})
        index_telemetry(token_only,self.index)
        self.assertEqual(self.index.candidates('LMU',self.identity),[])
        self.assertFalse(self.index.has_recording('LMU',self.source))
        current=SimpleNamespace(**{**vars(telemetry),'metadata':{**token_only.metadata,
            'lmu_lap_support':[{'lap_number':1,'sample_range':[0,99],'clean_claim_supported':True,'status':'VALID'}]}})
        index_telemetry(current,self.index)
        self.assertEqual(len(self.index.candidates('LMU',self.identity)),1)
        self.assertNotIn('observation_contract_version',telemetry.metadata)

    def test_native_and_shared_ranges_and_memberships_do_not_collide_on_same_source(self):
        shared=self.laps()[:1]
        native=[{**shared[0],'lap_time_s':90.,'range_end':'EXCLUSIVE'}]
        self.index.index_recording('LMU',self.source,self.identity,shared,sample_basis=LMU_SHARED_SAMPLE_BASIS)
        self.index.index_recording('LMU',self.source,self.identity,native,sample_basis=LMU_NATIVE_SAMPLE_BASIS)
        default=self.index.candidates('LMU',self.identity)
        other=self.index.candidates('LMU',self.identity,sample_basis=LMU_NATIVE_SAMPLE_BASIS)
        self.assertEqual(default[0]['lap_time_s'],100.)
        self.assertEqual(other[0]['lap_time_s'],90.)
        self.assertNotEqual(default[0]['segment_key'],other[0]['segment_key'])
        self.assertEqual(default[0]['range_end'],'INCLUSIVE')
        self.assertEqual(other[0]['range_end'],'EXCLUSIVE')
        for basis in (LMU_NATIVE_SAMPLE_BASIS,LMU_SHARED_SAMPLE_BASIS):
            self.assertTrue(self.index.has_recording('LMU',self.source,sample_basis=basis))
            self.assertEqual(self.index.current_recordings('LMU',[self.source],sample_basis=basis),{canonical_source(self.source)})
        self.index.index_recording('LMU',self.source,self.identity,native,version='old',sample_basis=LMU_NATIVE_SAMPLE_BASIS)
        self.assertEqual(self.index.candidates('LMU',self.identity,sample_basis=LMU_NATIVE_SAMPLE_BASIS),[])
        self.assertEqual(self.index.candidates('LMU',self.identity)[0]['lap_time_s'],100.)

    def test_native_missing_times_stays_unverified_and_wrong_basis_refuses(self):
        native=[{'lap':1,'lap_time_s':90.,'eligible':True,'sample_range':[0,99]}]
        self.index.index_recording('LMU',self.source,self.identity,native,sample_basis=LMU_NATIVE_SAMPLE_BASIS)
        self.assertEqual(self.index.candidates('LMU',self.identity,sample_basis=LMU_NATIVE_SAMPLE_BASIS),[])
        self.assertFalse(self.index.has_recording('LMU',self.source,sample_basis=LMU_NATIVE_SAMPLE_BASIS))
        before=self.index.path.read_bytes()
        with self.assertRaisesRegex(ValueError,'basis'):
            self.index.index_recording('LMU',self.source,self.identity,
                [{**native[0],'sample_basis':LMU_SHARED_SAMPLE_BASIS}],sample_basis=LMU_NATIVE_SAMPLE_BASIS)
        self.assertEqual(self.index.path.read_bytes(),before)

    def old_segment_store(self):
        stat=self.source.stat()
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute('''CREATE TABLE personal_reference_laps(game TEXT,path TEXT,size INTEGER,mtime_ns INTEGER,
                car TEXT,track TEXT,layout TEXT,lap INTEGER,lap_time_s REAL,conditions_json TEXT,
                start_idx INTEGER,end_idx INTEGER,segment_key TEXT,support_status TEXT,index_version TEXT,
                PRIMARY KEY(game,path,segment_key))''')
            db.execute('''CREATE TABLE personal_reference_files(game TEXT,path TEXT,size INTEGER,mtime_ns INTEGER,
                version TEXT,PRIMARY KEY(game,path))''')
            row=('LMU',str(self.source),stat.st_size,stat.st_mtime_ns,'car','track','',1,100.,'{}',0,99,
                 '1:0:99','VERIFIED',INDEX_VERSION['LMU'].removesuffix('-basis2'))
            db.execute('INSERT INTO personal_reference_laps VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',row)
            db.execute('INSERT INTO personal_reference_files VALUES(?,?,?,?,?)',
                ('LMU',str(self.source),stat.st_size,stat.st_mtime_ns,row[-1]))
        return row

    def test_prior_segment_store_basis_migration_preserves_rows_and_is_idempotent(self):
        row=self.old_segment_store()
        for _ in range(2): self.assertEqual(self.index.candidates('LMU',self.identity),[])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT * FROM personal_reference_laps_legacy_segments_v1').fetchone(),row)
            self.assertEqual(db.execute('SELECT start_idx,end_idx,sample_basis,source_start_s,source_end_s,support_status FROM personal_reference_laps').fetchone(),
                (0,99,'LEGACY_UNVERIFIED',None,None,'LEGACY_UNVERIFIED'))
        self.source.unlink()
        self.assertEqual(self.index.candidates('LMU',self.identity),[])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT path FROM personal_reference_laps').fetchone()[0],str(self.source))

    def test_basis_migration_rolls_back_schema_and_data_together(self):
        row=self.old_segment_store();original=self.index._ensure_schema
        def fail(db):
            original(db)
            raise RuntimeError('injected basis migration failure')
        with patch.object(self.index,'_ensure_schema',side_effect=fail),self.assertRaisesRegex(RuntimeError,'injected'):
            self.index.candidates('LMU',self.identity)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT * FROM personal_reference_laps').fetchone(),row)
            self.assertNotIn('sample_basis',[item[1] for item in db.execute('PRAGMA table_info(personal_reference_laps)')])
        self.assertEqual(self.index.candidates('LMU',self.identity),[])


if __name__=='__main__': unittest.main()
