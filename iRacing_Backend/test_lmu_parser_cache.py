"""A native-clock parser change refreshes LMU caches without erasing IBT rows."""
from pathlib import Path
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import os
import sqlite3
import tempfile
import unittest
import numpy as np

from analysis_support import FileMetadataIndex, OBSERVATION_CONTRACT_VERSION
from personal_reference import PersonalReferenceIndex, identity
from workspace_personal_reference import INDEX_VERSION, select_personal_reference


class LmuParserCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def test_previous_native_clock_error_is_rechecked_without_discarding_ibt_metadata(self):
        index=FileMetadataIndex(self.root/'files.sqlite3')
        duck=('closed.DUCKDB',100,200)
        ibt=('closed.ibt',100,200)
        error={'status':'ERROR','error':'GPS Time is not continuous'}
        original={'status':'READY','valid_laps':3}
        with index._connect() as db:
            for sig,version,payload in ((duck,5,error),(ibt,index.VERSION,original)):
                db.execute('INSERT INTO files VALUES (?,?,?,?,?)',(*sig,version,json.dumps(payload)))
        self.assertIsNone(index.get(duck))
        self.assertEqual(index.get(ibt),original)
        index.put(duck,original)
        self.assertEqual(FileMetadataIndex(index.path).get(duck),original)
        with closing(sqlite3.connect(index.path)) as db:
            self.assertEqual(db.execute('SELECT version FROM files WHERE path=?',(ibt[0],)).fetchone()[0],index.VERSION)

    def reference_case(self, read_error=False, missing_range=False):
        current=self.root/'current.duckdb'
        old=self.root/'older.duckdb'
        current.write_bytes(b'current original')
        old.write_bytes(b'older original')
        metadata={'game':'lmu','car_model_key':'gt3','car_path':'gt3','track_platform_id':'monza',
                  'track_path':'monza','track_config':''}
        def telemetry(path,seconds):
            stat=path.stat()
            # Explicit synthetic current60Hz source, not spans inferred for old rows.
            count=int(seconds*60)+1
            support={'lap_number':1,'sample_range':[0,count-1],'status':'VALID',
                     'clean_claim_supported':True,'full_pit_support':True,'full_edge_support':True}
            lap=SimpleNamespace(lap_number=1,lap_time_s=seconds,valid=True,complete=True,
                                start_idx=0,end_idx=count-1)
            if missing_range:
                del lap.start_idx
                del lap.end_idx
            return SimpleNamespace(path=path,metadata={**metadata,'observation_contract_version':OBSERVATION_CONTRACT_VERSION,
                'lmu_lap_support':[support]},signature=(str(path),stat.st_size,stat.st_mtime_ns),tick_rate=60,
                channels={'SessionTime':200+np.arange(count)/60,'OnPitRoad':np.zeros(count),
                          'PlayerTrackSurface':np.full(count,3.),'IsOnTrack':np.ones(count)},laps=[lap])
        fresh=telemetry(current,120.)
        older=telemetry(old,110.)
        index=PersonalReferenceIndex(self.root/'references.sqlite3')
        index.index_recording('LMU',old,identity(metadata),
            [{'lap':1,'lap_time_s':110.,'eligible':True,'conditions':{}}],version='lmu-model-1')
        repository=SimpleNamespace(load=Mock(side_effect=ValueError('GPS Time rejected') if read_error else None,
                                             return_value=older))
        services=SimpleNamespace(get_telemetry_analyzer=lambda:lambda _:SimpleNamespace(
            _select_laps=lambda *_,**kwargs:(fresh.laps[0],None,None)),
            telemetry_file_visibility=lambda _:metadata,get_repository=lambda:repository)
        with patch.dict(os.environ,{'IRACING_PERSONAL_REFERENCE_DB_PATH':str(index.path)}), \
             patch('lmu_recordings.recordings',return_value=[current,old]), \
             patch('workspace_personal_reference._conditions',return_value={}):
            result=select_personal_reference(services,fresh,1)
        return result,repository,index,old

    def test_changed_clock_parser_revalidates_a_cached_fastest_lap_before_selecting_it(self):
        result,repository,index,old=self.reference_case()
        repository.load.assert_called_once_with(old)
        self.assertEqual(result['filename'],old.name)
        self.assertEqual(result['lap_time_s'],110.)
        self.assertTrue(index.has_recording('LMU',old,INDEX_VERSION['LMU']))

    def test_unreadable_old_parser_candidate_cannot_override_a_current_readable_lap(self):
        result,repository,_,old=self.reference_case(read_error=True)
        repository.load.assert_called_once_with(old)
        self.assertEqual(result['filename'],'current.duckdb')
        self.assertEqual(result['lap_time_s'],120.)

    def test_current_fixture_without_actual_ranges_has_a_defined_refusal(self):
        with self.assertRaisesRegex(ValueError,'실제 랩 표본 구간'):
            self.reference_case(missing_range=True)

    def test_legacy_number_only_row_has_no_span_or_current_eligibility(self):
        path=self.root/'legacy.duckdb';path.write_bytes(b'legacy placeholder')
        index=PersonalReferenceIndex(self.root/'legacy.sqlite3')
        key={'car':'car','track':'track','layout':''}
        index.index_recording('LMU',path,key,[{'lap':1,'lap_time_s':110.,'eligible':True}],version='lmu-model-1')
        self.assertEqual(index.candidates('LMU',key),[])
        self.assertFalse(index.has_recording('LMU',path,INDEX_VERSION['LMU']))
        with closing(sqlite3.connect(index.path)) as db:
            self.assertEqual(db.execute('SELECT start_idx,end_idx FROM personal_reference_laps').fetchone(),(None,None))


if __name__=='__main__':unittest.main()
