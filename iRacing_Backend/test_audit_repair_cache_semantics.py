"""Derived cache invalidation never changes the older evidence bytes."""
from contextlib import closing
from pathlib import Path
import json
import os
import sqlite3
import tempfile
import unittest

from analysis_support import JsonCache, FileMetadataIndex


class CacheSemanticContracts(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def test_equal_name_size_mtime_different_sources_never_share_validation_or_suggestions(self):
        files=[]
        for directory,raw in (('a',b'good'),('b',b'fail')):
            path=self.root/directory/'same.csv';path.parent.mkdir();path.write_bytes(raw)
            os.utime(path,ns=(1700000000000000000,1700000000000000000));files.append(path)
        left,right=files
        self.assertNotEqual(JsonCache.key(left),JsonCache.key(right))
        cache=JsonCache(self.root/'cache.json')
        cache.put(JsonCache.key(left),{'usable':True})
        self.assertIsNone(cache.get(JsonCache.key(right)))
        self.assertEqual(cache.get(JsonCache.key(left)),{'usable':True})
        self.assertNotEqual(JsonCache.key(left,'validation-v2'),JsonCache.key(left,'corners-v2'))

    def test_version_one_is_ignored_and_preserved_when_new_results_are_written(self):
        source=self.root/'source.ibt';source.write_bytes(b'unchanged')
        key=JsonCache.key(source);store=self.root/'cache.json'
        old=json.dumps({'version':1,'entries':{key:{'usable':True}}}).encode()
        store.write_bytes(old)
        cache=JsonCache(store)
        self.assertIsNone(cache.get(key))
        self.assertEqual(store.read_bytes(),old)
        cache.put(key,{'usable':False})
        self.assertEqual(store.read_bytes(),old)
        self.assertEqual(JsonCache(store).get(key),{'usable':False})
        self.assertEqual(JsonCache.VERSION,2)

    def test_old_lmu_metadata_misses_before_eligibility_without_deleting_old_row(self):
        store=self.root/'index.sqlite3';index=FileMetadataIndex(store)
        path=self.root/'unchanged.duckdb';path.write_bytes(b'same signature')
        signature=(str(path),path.stat().st_size,path.stat().st_mtime_ns)
        with index._connect() as db:
            db.execute('INSERT INTO files VALUES(?,?,?,?,?)',(*signature,6,'{"eligible":true}'))
        self.assertIsNone(index.get(signature))
        with closing(sqlite3.connect(store)) as db:
            self.assertEqual(db.execute('SELECT version,payload FROM files').fetchall(),[(6,'{"eligible":true}')])
        self.assertEqual(index.VERSION,6)
        self.assertEqual(index.LMU_VERSION,7)
        index.put(signature,{'eligible':False})
        self.assertEqual(index.get(signature),{'eligible':False})

    def test_history_calculation_aliases_advance_without_changing_input_stage(self):
        from driver_history_metrics import CALCULATION_VERSION, INPUT_VERSION
        from driver_history_refresh import METRICS_VERSION
        from driver_style import CALCULATION_VERSION as STYLE_VERSION
        self.assertEqual(CALCULATION_VERSION,'observed-metrics-v5')
        self.assertEqual(METRICS_VERSION,CALCULATION_VERSION)
        self.assertEqual(INPUT_VERSION,STYLE_VERSION)


if __name__=='__main__': unittest.main()
