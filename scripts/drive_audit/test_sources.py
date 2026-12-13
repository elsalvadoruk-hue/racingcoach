"""Synthetic input regressions. Never open the user's data directory."""
from contextlib import closing
import gzip
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from . import delivery, sources

RUN = '12345678-1234-4321-bcde-123456789abc'
OTHER = '12345678-1234-4321-bcde-123456789abd'
HEAD = dict(format='iracing-coach-traffic', run_id=RUN, identity=dict(game='iracing'),
            own_fields=['car_left_right', 'on_pit_road'])
ROWS = [dict(t=i/10, own=[2, 0]) for i in range(6)]


class SourceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / 'iracing_tuner.sqlite3'
        self.logs = self.root / 'traffic-logs'
        self.logs.mkdir()
        self.enterContext(patch.object(sys, 'path', [str(sources.ROOT/'iRacing_Backend'), *sys.path]))

    def local(self):
        with gzip.open(self.logs/'a.jsonl.gz', 'wt', encoding='utf-8') as stream:
            stream.write('\n'.join(map(json.dumps, [HEAD, *ROWS])))

    def archive(self, health=None, reduced=None, event=None):
        import log_pack
        path = self.root/'a.zip'
        with ZipFile(path, 'w') as z:
            z.writestr('manifest.json', json.dumps(dict(format='iracing-coach-log',
                       format_version=1, game='iracing', run_id=RUN)))
            z.writestr('radio.jsonl', json.dumps(event) if event else '')
            if health:
                z.writestr('session-health.json', json.dumps(health))
            if reduced is not None:
                head = dict(HEAD, export_selection=dict(source_rows=6, omitted_rows=5)) if reduced else HEAD
                z.writestr('traffic.packed.xz', log_pack.pack(head, ROWS[:1] if reduced else ROWS))
        return path

    def test_local_game_and_feedback(self):
        self.local()
        sample = dict(state='STALE', session_time=42)
        event = dict(key='left', status='started', event_id='a', at=100, run_id=RUN,
                     session=dict(game='iracing'))
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('create table session_health(run_id, identity_json, health_json)')
            db.execute('create table radio_delivery(id, run_id, created_at, event_json)')
            db.execute('insert into session_health values(?,?,?)',
                       (RUN, json.dumps(dict(game='lmu')), json.dumps(dict(samples=[sample]))))
            db.execute('insert into radio_delivery values(1,?,103,?)', (RUN, json.dumps(event)))
            db.execute('insert into radio_delivery values(2,?,104,?)',
                       (RUN, json.dumps(dict(event, session={}))))
            db.commit()
        runs, counts, errors = sources.discover([], self.root)
        self.assertFalse(errors)
        self.assertEqual(counts['unassigned_local'], 1)
        by_game = {r['game']: r for r in runs}
        events, health = sources.load(by_game['iracing'])[2:4]
        with self.subTest('health'):
            self.assertEqual(health, [])
        with self.subTest('timestamp'):
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].get('recorded_at'), 103)
            findings = delivery.analyze('iracing', ({}, []), ({}, []), events, health)
            self.assertEqual([r['details']['feedback_ms'] for r in findings
                              if r['kind'] == 'receive_feedback_delay'], [3000])
        with self.subTest('radio'):
            self.assertEqual(sources.load(by_game['lmu'])[2:4], ([], [sample]))

    def test_foreign_health(self):
        for mismatch in (dict(run_id=OTHER), dict(identity=dict(run_id=OTHER)), dict(game='lmu')):
            path = self.archive(health=dict(mismatch, samples=[dict(session_time=1)]))
            with self.subTest(mismatch=mismatch), self.assertRaises(ValueError):
                sources.load(sources.discover([path])[0][0])

    def test_reduced_only_yields_to_local(self):
        self.local()
        for reduced in (True, False):
            runs, counts, errors = sources.discover([self.archive(reduced=reduced)], self.root)
            self.assertEqual((len(runs), counts['zip_files'], errors), (1, 1, []))
            self.assertEqual(sources.load(runs[0])[1][1], ROWS)
            self.assertEqual('local' in runs[0], reduced)
            self.assertEqual(counts['duplicate_zip' if reduced else 'duplicate_local'], 1)

    def test_broken_local_isolated(self):
        (self.logs/'PRIVATE.jsonl.gz').write_bytes(b'broken')
        runs, _, errors = sources.discover([self.archive()], self.root)
        self.assertEqual((len(runs), len(errors)), (1, 1))
        self.assertNotIn('PRIVATE', str(errors))

    def test_archive_alone_keeps_original_metrics(self):
        sample = dict(pipeline=dict(game='iracing', run_id=RUN, max_read_gap_ms=781))
        path = self.archive(health=dict(run_id=RUN, samples=[sample]), reduced=True)
        runs, _, errors = sources.discover([path])
        self.assertFalse(errors)
        _, traffic, _, health, _, _ = sources.load(runs[0])
        self.assertEqual(health, [sample])
        self.assertEqual(traffic[0]['export_selection'], dict(source_rows=6, omitted_rows=5))
        self.assertEqual(traffic[1], ROWS[:1])

    def test_wal_active_and_closed(self):
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute('pragma journal_mode=wal')
            writer.execute('create table t(x)')
            writer.execute('insert into t values (42)')
            writer.commit()
            with sources.database(self.db) as reader:
                self.assertEqual(reader.execute('select * from t').fetchall(), [(42,)])
        before = set(self.root.iterdir())
        with sources.database(self.db) as reader:
            self.assertEqual(reader.execute('select * from t').fetchall(), [(42,)])
        self.assertEqual(set(self.root.iterdir()), before)

    def test_unsafe_wal_and_changed_snapshot(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('create table t(x)')
        wal = Path(str(self.db)+'-wal')
        with self.subTest('changed'), self.assertRaises(ValueError):
            with sources.database(self.db):
                wal.write_bytes(b'unsafe')
        with self.subTest('missing shm'), self.assertRaises(ValueError):
            with sources.database(self.db):
                pass
        self.assertFalse(Path(str(self.db)+'-shm').exists())

    def test_duplicate_preserves_radio_health_and_full_traffic(self):
        event = dict(key='left', status='started', event_id='a', at=100, recorded_at=103,
                     run_id=RUN, session_time=.4)
        sample = dict(state='STALE', session_time=42)
        self.archive(reduced=False).rename(self.root/'b.zip')
        a = self.archive(dict(samples=[sample]), True, event)
        self.local()
        for inputs, folder in [([self.root], None), ([a], self.root)]:
            with self.subTest(local=bool(folder)):
                entries, _, errors = sources.discover(inputs, folder)
                self.assertFalse(errors)
                entry, = entries
                timing, traffic, events, health, *_ = sources.load(entry)
                self.assertEqual(traffic[1], ROWS)
                self.assertEqual((events, health), ([event], [sample]))
                flags = delivery.analyze('iracing', timing, traffic, events, health)
                self.assertTrue({'receive_feedback_delay', 'receive_stale'} <=
                                {r['kind'] for r in flags if r['status']=='review'})

    def test_invalid_json_is_reported_without_losing_other_runs(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('create table session_health(run_id, identity_json, health_json)')
            db.execute('create table radio_delivery(id, run_id, created_at, event_json)')
            db.execute('insert into radio_delivery values(1,?,103,?)', (OTHER, '{'))
            db.commit()
        entries, _, errors = sources.discover([self.archive(reduced=False)], self.root)
        self.assertEqual(len(errors), 1)
        self.assertEqual(sources.load(entries[0])[1][1], ROWS)
