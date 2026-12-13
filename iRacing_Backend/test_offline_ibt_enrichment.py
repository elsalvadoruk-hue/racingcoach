"""Isolated file/Win32 tests; no SDK, user database, application or cloud."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import offline_ibt_enrichment as e


FIELDS = [("SessionTime", 5, "s"), ("Lap", 2, ""), ("Brake", 4, "%"),
          ("BrakeABSactive", 1, ""), ("RPM", 4, "revs/min"), ("SessionNum", 2, "")]


def fixture(path, rows=None, fields=None, metadata=b"WeekendInfo:\n  SessionID: 123\n  TrackID: 45\n"):
    fields = FIELDS if fields is None else fields
    rows = rows or [[0., 1, 1., 1, 0., 0], [.1, 1, 1., 1, 1000., 0],
                    [.2, 2, 1., 0, 2000., 0], [.3, 2, 1., 0, 3000., 0],
                    [.4, 3, 1., 1, 4000., 0]]
    fmts = {0:"b", 1:"B", 2:"i", 3:"I", 4:"f", 5:"d"}
    fmt = "<" + "".join(fmts[t] for _, t, _ in fields)
    stride = struct.calcsize(fmt)
    soff = 144 + len(fields)*144
    offset = soff + len(metadata)
    header = bytearray(144)
    struct.pack_into("<10i", header, 0, 2, 1, 60, 0, len(metadata), soff, len(fields), 144, 1, stride)
    struct.pack_into("<i", header, 52, offset)
    struct.pack_into("<i", header, 140, len(rows))
    variables = bytearray()
    pos = 0
    for name, typ, unit in fields:
        v = bytearray(144)
        struct.pack_into("<4i", v, 0, typ, pos, 1, 0)
        v[16:16+len(name)] = name.encode()
        v[112:112+len(unit)] = unit.encode()
        pos += struct.calcsize(fmts[typ])
        variables.extend(v)
    path.write_bytes(header + variables + metadata + b"".join(struct.pack(fmt, *r) for r in rows))
    return offset, stride


@unittest.skipUnless(os.name == "nt", "real Windows sharing required; production fails closed elsewhere")
class OfflineIBTTests(unittest.TestCase):
    def test_fresh_structure_boundaries_are_caps_with_normal_controls(self):
        cases = [('laps', 878, 'COMPLETE'), ('laps', 880, 'CAP'),
                 ('duplicates', 33100, 'COMPLETE'), ('duplicates', 33200, 'CAP')]
        for kind, count, expected in cases:
            with self.subTest(kind=kind, count=count):
                rows = ([[i * .05, i // 2, 0., 0, 1000., 0] for i in range(count * 2)]
                        if kind == 'laps' else [[1., 1, 0., 0, 0., 0]] * count)
                fixture(self.source, rows=rows)
                output = self.root / f'{kind}-{count}'
                r = e.run([self.source], output, archived=True)
                self.assertEqual(r['status'], expected, r)
                self.assertEqual(r['capped'], expected == 'CAP')
                artifacts = [p for p in output.glob('*.json') if not p.name.startswith('receipt-')]
                self.assertEqual(len(artifacts), int(expected == 'COMPLETE'))
                self.assertFalse(list(output.glob('.*')))
                if expected == 'CAP':
                    self.assertEqual(r['reason'], 'artifact_structure_limit')
                    receipt = json.loads(next(output.glob('receipt-*.json')).read_bytes())
                    self.assertTrue(receipt['capped'])

    def test_cached_and_tampered_structure_limits_stay_conflicts(self):
        r = self.run_job()
        target = self.output / r['inputs'][0]['artifact']
        oversized = b'[' + b'0,' * 300001 + b'0]'
        for malformed in (oversized, b'[' * 33 + b'0' + b']' * 33):
            target.write_bytes(malformed)
            result = self.run_job()
            self.assertEqual((result['status'], result['capped']), ('CONFLICT', False))
            self.assertEqual(result['reason'], 'artifact_structure_limit')
            self.assertEqual(target.read_bytes(), malformed)
        for index, malformed in enumerate((oversized, b'[' * 33 + b'0' + b']' * 33)):
            output = self.root / f'tamper-{index}'
            def tamper(stage):
                if stage == 'serialized':
                    next(output.glob('.stage-*')).write_bytes(malformed)
            result = e.run([self.source], output, archived=True, checkpoint=tamper)
            self.assertEqual((result['status'], result['capped']), ('CONFLICT', False))
            self.assertFalse(list(output.glob('.*')))
            self.assertEqual(len(list(output.glob('*.json'))), 1)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root/"inputs").mkdir()
        self.source = self.root/"inputs"/"source.ibt"
        self.output = self.root/"output"
        fixture(self.source)

    def tearDown(self):
        self.tmp.cleanup()

    def run_job(self, **kw):
        return e.run([self.source], self.output, archived=True, **kw)

    def artifact(self):
        paths = [p for p in self.output.glob("*.json") if not p.name.startswith("receipt-")]
        self.assertEqual(len(paths), 1)
        return json.loads(paths[0].read_text())["evidence"]

    def test_complete_laps_raw_zero_and_abs(self):
        original = self.source.read_bytes()
        r = self.run_job()
        self.assertEqual(r["status"], "COMPLETE", r)
        a = self.artifact()
        self.assertEqual([x["complete"] for x in a["laps"]], [False, True, False])
        self.assertAlmostEqual(a["laps"][0]["abs_active_braking_seconds"], .1)
        self.assertAlmostEqual(a["laps"][1]["braking_seconds"], .1)
        self.assertEqual(a["channels"]["RPM"]["valid_zero"], 1)
        self.assertEqual(a["channels"]["RPM"]["mean"], 2000)
        self.assertEqual(a["channels"]["Clutch"]["missing"], 5)
        self.assertIsNone(a["channels"]["Clutch"]["mean"])
        self.assertFalse(a["physics_verified"])
        self.assertIsNone(a["control_advice"])
        self.assertEqual(self.source.read_bytes(), original)
        self.assertLessEqual(r["maximum_read_bytes"], 1024**2)
        self.assertLessEqual(r["maximum_decode_rows"], 4096)

    def test_duplicate_copy_case_repeat_and_version(self):
        first = self.run_job()
        target = self.output/first["inputs"][0]["artifact"]
        original = target.read_bytes()
        alias = self.source.with_name("copy.ibt")
        shutil.copyfile(self.source, alias)
        repeat = e.run([alias, Path(str(self.source).upper())], self.output, archived=True)
        self.assertEqual(repeat["status"], "ALREADY_COMPLETE", repeat)
        self.assertEqual(target.read_bytes(), original)
        changed = self.run_job(parser_version=e.PARSER_CONTRACT_VERSION + "-next")
        self.assertEqual(changed["status"], "COMPLETE", changed)
        self.assertNotEqual(first["inputs"][0]["derivation_id"], changed["inputs"][0]["derivation_id"])

    def test_corrupt_and_self_hashed_incompatible_artifact(self):
        r = self.run_job()
        target = self.output/r["inputs"][0]["artifact"]
        original = target.read_bytes()
        target.write_text('{"corrupt":true}')
        self.assertEqual(self.run_job()["status"], "CONFLICT")
        self.assertEqual(target.read_text(), '{"corrupt":true}')
        obj = json.loads(original)
        obj["evidence"]["channels"]["RPM"]["mean"] = 99
        obj["content_sha256"] = e.digest(obj["evidence"])
        target.write_bytes(e.canonical(obj))
        self.assertEqual(self.run_job()["status"], "CONFLICT")

    def test_corrupt_missing_required_fields_returns_conflict(self):
        r = self.run_job()
        target = self.output/r['inputs'][0]['artifact']
        original = target.read_bytes()
        obj = json.loads(original)
        del obj['evidence']['source_sha256']
        obj['content_sha256'] = e.digest(obj['evidence'])
        target.write_bytes(e.canonical(obj))
        self.assertEqual(self.run_job()['status'], 'CONFLICT')

    def test_rehashed_source_metadata_corruption_is_not_cache_hit(self):
        r = self.run_job()
        target = self.output/r['inputs'][0]['artifact']
        obj = json.loads(target.read_bytes())
        obj['evidence']['source']['record_count'] += 1
        obj['content_sha256'] = e.digest(obj['evidence'])
        target.write_bytes(e.canonical(obj))
        self.assertEqual(self.run_job()['status'], 'CONFLICT')

    def test_stale_lock_is_busy_and_preserved(self):
        self.output.mkdir()
        lock = self.output/".offline-ibt.lock"
        lock.write_text("old crash")
        self.assertEqual(self.run_job()["status"], "BUSY")
        self.assertEqual(lock.read_text(), "old crash")

    def test_actual_open_writer_denies_reader(self):
        with self.source.open("r+b"):
            r = self.run_job()
        self.assertEqual(r["status"], "BUSY", r)

    def test_guard_denies_append_and_same_size_replacement(self):
        replacement = self.source.with_name("replacement.ibt")
        shutil.copyfile(self.source, replacement)
        old = self.source.stat()
        os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
        observed = []
        def checkpoint(stage):
            if stage != "before_commit":
                return
            for operation in (lambda: self.source.open("ab"), lambda: os.replace(replacement, self.source)):
                with self.assertRaises(PermissionError):
                    operation()
                observed.append(True)
        self.assertEqual(self.run_job(checkpoint=checkpoint)["status"], "COMPLETE")
        self.assertEqual(len(observed), 2)
        self.assertEqual(self.source.stat().st_ino, old.st_ino)

    def test_preflight_replacement_same_size_mtime_detected(self):
        replacement = self.source.with_name("replacement.ibt")
        shutil.copyfile(self.source, replacement)
        old = self.source.stat()
        os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
        done = False
        def checkpoint(stage):
            nonlocal done
            if stage == "admission" and not done:
                done = True
                os.replace(replacement, self.source)
        self.assertEqual(self.run_job(checkpoint=checkpoint)["status"], "CHANGED")

    def test_preflight_append_detected(self):
        def checkpoint(stage):
            if stage == "admission":
                with self.source.open("ab") as f:
                    f.write(b"X")
        self.assertEqual(self.run_job(checkpoint=checkpoint)["status"], "CHANGED")

    def test_hardlink_rejected(self):
        link = self.source.with_name("link.ibt")
        os.link(self.source, link)
        self.assertEqual(self.run_job()["status"], "UNSAFE_PATH")

    def test_output_overlap(self):
        for out in (self.source.parent, self.source.parent/"child", self.root, Path(self.source.anchor)):
            with self.subTest(out=out):
                self.assertEqual(e.run([self.source], out, archived=True)["status"], "UNSAFE_PATH")

    def test_junction_source_and_output_ancestors(self):
        link = self.root/"junction"
        p = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.source.parent)], capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        try:
            self.assertEqual(e.run([link/self.source.name], self.output, archived=True)["status"], "UNSAFE_PATH")
            self.assertEqual(e.run([self.source], link/"nested", archived=True)["status"], "UNSAFE_PATH")
        finally:
            os.rmdir(link)

    def test_actual_symbolic_link_rejected(self):
        link = self.root/'source-link.ibt'
        try:
            os.symlink(self.source, link)
        except OSError as exc:
            if getattr(exc, 'winerror', None) == 1314:
                self.skipTest('OS symlink privilege unavailable; junction path test still exercises reparse guard')
            raise
        self.assertEqual(e.run([link], self.output, archived=True)['status'], 'UNSAFE_PATH')

    def test_artifact_alias_to_input_rejected(self):
        r = self.run_job()
        artifact = self.output/r["inputs"][0]["artifact"]
        artifact.unlink()
        os.link(self.source, artifact)
        self.assertEqual(self.run_job()["status"], "UNSAFE_PATH")

    def test_bad_layouts(self):
        original = self.source.read_bytes()
        cases = []
        cases.append(original[:50])
        cases.append(original[:200])
        cases.append(original[:-1])
        for offset, value in ((16, 5*1024**2), (24, 5000), (36, 2*1024**2),
                              (52, 144), (140, 77), (144+4, 100000), (144+8, 0)):
            raw = bytearray(original)
            struct.pack_into("<i", raw, offset, value)
            cases.append(raw)
        for i, raw in enumerate(cases):
            with self.subTest(case=i):
                self.source.write_bytes(raw)
                r = self.run_job()
                self.assertIn(r["status"], ("INVALID", "CAP", "INCOMPLETE"), r)
        self.assertFalse(any(p.name[0] != 'r' for p in self.output.glob("*.json")))

    def test_pathological_yaml(self):
        for metadata in (b"a: &a [*a]\n", b"a: ["*20+b"0"+b"]"*20,
                         b"WeekendInfo: [bad\n", b"WeekendInfo: {SessionID: 1, SessionID: 2}"):
            fixture(self.source, metadata=metadata)
            self.assertIn(self.run_job()["status"], ("INVALID", "CAP"))

    def test_arrays_and_count_as_time_explicitly_unsupported(self):
        for highrate in (False, True):
            fixture(self.source)
            raw = bytearray(self.source.read_bytes())
            # Remove final SessionNum variable to leave its bytes available for RPM[2].
            if not highrate:
                struct.pack_into("<i", raw, 24, 5)
                struct.pack_into("<i", raw, 144 + 4*144 + 8, 2)
            else:
                raw[144 + 4*144 + 12] = 1
            self.source.write_bytes(raw)
            r = self.run_job()
            self.assertEqual(r["status"], "COMPLETE", r)
            a = json.loads((self.output/r["inputs"][0]["artifact"]).read_text())["evidence"]
            self.assertEqual(a["channels"]["RPM"]["support_status"], "unsupported_array_or_highrate")
            self.assertEqual(a["channels"]["RPM"]["missing"], 5)

    def test_missing_abs_nonfinite_invalid_zero_unknown_units(self):
        fields = [(n,t,u) for n,t,u in FIELDS if n != "BrakeABSactive"]
        fixture(self.source, fields=fields, rows=[[0.,1,1.,0.,0], [.1,1,1.,float('nan'),0],
                                                 [.2,1,1.,float('inf'),0]])
        r = self.run_job()
        self.assertEqual(r["status"], "COMPLETE", r)
        a = self.artifact()
        self.assertEqual(a["channels"]["RPM"]["invalid"], 2)
        self.assertEqual(a["channels"]["RPM"]["valid_zero"], 1)
        self.assertAlmostEqual(a["laps"][0]["unknown_braking_seconds"], .2)
        self.assertEqual(a["laps"][0]["abs_known_braking_seconds"], 0)
        self.assertNotIn('NaN', e.canonical(a).decode())
        fixture(self.source, fields=[(n,t,'mystery' if n=='Brake' else u) for n,t,u in FIELDS])
        r = self.run_job()
        a = json.loads((self.output/r["inputs"][0]["artifact"]).read_text())["evidence"]
        self.assertIsNone(a["laps"][0]["braking_seconds"])

    def test_duplicate_reversed_gap_invalid_clocks_do_not_bridge(self):
        times = [0, .1, .1, .2, .05, .15, 1., 1.1, float('nan'), 1.2, 1.3]
        fixture(self.source, rows=[[t,1,1.,1,0.,0] for t in times])
        r = self.run_job()
        self.assertEqual(r["status"], "COMPLETE", r)
        a = self.artifact()
        self.assertEqual((a["time"]["duplicates"], a["time"]["reversals"], a["time"]["gaps"], a["time"]["invalid"]), (1,1,1,1))
        # Conservative exclusion of the first following interval after a broken row.
        self.assertAlmostEqual(a["laps"][0]["braking_seconds"], .2)

    def test_caps_and_deadline(self):
        for limits in (replace(e.LIMITS, inputs=1, file_bytes=100), replace(e.LIMITS, rows=2),
                       replace(e.LIMITS, memory_bytes=1), replace(e.LIMITS, laps=1),
                       replace(e.LIMITS, channels=2), replace(e.LIMITS, file_seconds=.001),
                       replace(e.LIMITS, job_seconds=.001)):
            with self.subTest(limits=limits):
                r = self.run_job(limits=limits)
                self.assertIn(r["status"], ("CAP", "DEADLINE"), r)
        self.assertEqual(e.run([self.source]*17, self.output, archived=True)["status"], "CAP")
        self.assertEqual(self.run_job(limits=replace(e.LIMITS, rows=6_000_000))["status"], "CAP")

    def test_deadline_before_publication_removes_staging(self):
        import time
        def checkpoint(stage):
            if stage == 'before_publish':
                time.sleep(.3)
        result = self.run_job(checkpoint=checkpoint, limits=replace(e.LIMITS, file_seconds=.7))
        self.assertEqual(result['status'], 'DEADLINE')
        self.assertFalse(list(self.output.glob('.stage-*')))
        self.assertFalse([p for p in self.output.glob('*.json') if not p.name.startswith('receipt-')])

    def test_cancel_hash_decode_finalize_and_before_commit(self):
        for target in ("hash", "decode", "finalize", "before_commit"):
            cancelled = False
            def checkpoint(stage):
                nonlocal cancelled
                if stage == target:
                    cancelled = True
            r = self.run_job(cancel=lambda: cancelled, checkpoint=checkpoint)
            self.assertEqual(r["status"], "CANCELLED", (target, r))
            self.assertFalse(list(self.output.glob(".stage-*")))
            self.assertFalse((self.output/".offline-ibt.lock").exists())
            self.assertFalse([p for p in self.output.glob("*.json") if not p.name.startswith("receipt-")])

    def test_cancel_preserves_prior_complete(self):
        r = self.run_job()
        target = self.output/r["inputs"][0]["artifact"]
        old = target.read_bytes()
        self.assertEqual(self.run_job(cancel=lambda: True)["status"], "CANCELLED")
        self.assertEqual(target.read_bytes(), old)

    def test_two_actual_publishers(self):
        # Two independent CLI processes race while the winner holds 500ms quiescence.
        script = Path(__file__).resolve().parents[1]/"scripts"/"enrich_ibt_offline.py"
        cmd = [sys.executable, '-B', str(script), '--input', str(self.source), '--output-dir', str(self.output), '--archived']
        p1 = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        p2 = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out1, err1 = p1.communicate(timeout=20)
        out2, err2 = p2.communicate(timeout=20)
        self.assertFalse(err1 or err2, (err1,err2))
        statuses = sorted((json.loads(out1)["status"], json.loads(out2)["status"]))
        self.assertEqual(statuses, ["BUSY", "COMPLETE"])
        self.assertEqual(sorted((p1.returncode, p2.returncode)), [0,2])
        self.artifact()

    def test_no_automatic_or_unsafe_inputs(self):
        self.assertEqual(e.run([self.source], self.output)["status"], "INVALID")
        for path in (r"\\server\share\file.ibt", r"\\.\C:", str(self.source.parent/'*.ibt')):
            self.assertEqual(e.run([path], self.output, archived=True)["status"], "UNSAFE_PATH")

    def test_adapter_existing_pure_parser_tiny_parity(self):
        # Imports only the parser's pure dependency graph; no backend_api lifecycle.
        from ibt_reader import IBTReader, decode_iracing_session_bytes
        for text in (b"hello\0", '한글'.encode(), b"caf\xe9\x81"):
            self.assertEqual(e.BoundedIBTAdapter.text(text), decode_iracing_session_bytes(text))
        with e.win_open(self.source) as f:
            adapter = e.BoundedIBTAdapter(f, self.source.stat().st_size, e.Budget())
            rows = list(adapter.records())
        reader = IBTReader(self.source)
        with self.source.open('rb') as f:
            headers = reader._read_variable_headers(f, len(FIELDS), 144)
        channels = reader._read_channels(headers, adapter.offset, adapter.stride, adapter.rows, e.CHANNELS)
        for i, row in rows:
            for name, value in row.items():
                self.assertEqual(value, channels[name][i])

    def test_staged_corruption_never_publishes(self):
        def checkpoint(stage):
            if stage == 'serialized':
                staged = list(self.output.glob('.stage-*'))
                self.assertEqual(len(staged), 1)
                staged[0].write_text('{}')
        self.assertEqual(self.run_job(checkpoint=checkpoint)['status'], 'CONFLICT')
        self.assertFalse(list(self.output.glob('.stage-*')))
        self.assertFalse([p for p in self.output.glob('*.json') if not p.name.startswith('receipt-')])

    def test_lock_cannot_be_deleted_during_job(self):
        observed = []
        def checkpoint(stage):
            if stage == 'before_commit':
                with self.assertRaises(PermissionError):
                    (self.output/'.offline-ibt.lock').unlink()
                observed.append(True)
                for directory in (self.output, self.source.parent):
                    with self.assertRaises(PermissionError):
                        directory.rename(directory.with_name(directory.name + '-renamed'))
        self.assertEqual(self.run_job(checkpoint=checkpoint)['status'], 'COMPLETE')
        self.assertEqual(observed, [True])

    def test_deep_corrupt_json_and_invalid_binary(self):
        fixture(self.source, rows=[[0.,1,1.,2,0.,0], [.1,1,1.,1,0.,0]])
        r = self.run_job()
        self.assertEqual(r['status'], 'COMPLETE')
        a = self.artifact()
        self.assertEqual(a['channels']['BrakeABSactive']['invalid'], 1)
        self.assertAlmostEqual(a['laps'][0]['unknown_braking_seconds'], .1)
        target = self.output/r['inputs'][0]['artifact']
        target.write_text('['*40 + '0' + ']'*40)
        self.assertEqual(self.run_job()['status'], 'CONFLICT')

    def test_admitted_object_survives_both_preopen_boundaries(self):
        for boundary in ('open', 'before_source_open'):
            for mutation in ('grow', 'replace'):
                with self.subTest(boundary=boundary, mutation=mutation):
                    source = self.source.with_name(boundary + mutation + '.ibt')
                    fixture(source)
                    old = source.stat()
                    replacement = source.with_suffix('.replacement')
                    shutil.copyfile(source, replacement)
                    os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
                    output = self.root/(boundary + mutation)
                    changed = []
                    def hook(stage):
                        if stage == boundary and not changed:
                            if mutation == 'grow':
                                fixture(source, rows=[[i*.01, 1, 1., 1, 0., 0] for i in range(100)])
                            else:
                                os.replace(replacement, source)
                            changed.append(True)
                    r = e.run([source], output, archived=True, checkpoint=hook,
                              limits=replace(e.LIMITS, file_bytes=old.st_size, total_bytes=old.st_size))
                    self.assertEqual(r['status'], 'CHANGED', r)
                    self.assertEqual(r['bytes_read'], 0)
                    self.assertFalse([p for p in output.glob('*.json') if not p.name.startswith('receipt-')])

    def test_held_input_total_caps_and_unchanged_control(self):
        second = self.source.with_name('second.ibt')
        shutil.copyfile(self.source, second)
        total = 2*self.source.stat().st_size
        r = e.run([self.source, second], self.output, archived=True,
                  limits=replace(e.LIMITS, total_bytes=total))
        self.assertEqual(r['status'], 'COMPLETE', r)
        self.assertEqual([x['status'] for x in r['inputs']], ['COMPLETE', 'ALREADY_COMPLETE'])
        out = self.root/'total-growth'
        opens = []
        def hook(stage):
            if stage == 'before_source_open':
                opens.append(True)
                if len(opens) == 2:
                    fixture(second, rows=[[i*.01, 1, 1., 1, 0., 0] for i in range(100)])
        r = e.run([self.source, second], out, archived=True, checkpoint=hook,
                  limits=replace(e.LIMITS, total_bytes=total))
        self.assertEqual(r['status'], 'CHANGED', r)
        self.assertEqual(r['inputs'][0]['status'], 'COMPLETE')
        self.assertEqual(r['inputs'][1]['status'], 'CHANGED')

    def test_validated_stage_denies_actual_write_and_replace_through_commit(self):
        observed = []
        foreign = self.output/'foreign.tmp'
        def hook(stage):
            if stage == 'before_publish':
                staged = next(self.output.glob('.stage-*'))
                old_id = staged.stat().st_ino
                foreign.write_bytes(b'{"foreign":true}')
                with self.assertRaises(PermissionError):
                    staged.write_bytes(b'{}')
                with self.assertRaises(PermissionError):
                    os.replace(foreign, staged)
                self.assertEqual(staged.stat().st_ino, old_id)
                observed.append(old_id)
        r = self.run_job(checkpoint=hook)
        self.assertEqual(r['status'], 'COMPLETE', r)
        target = self.output/r['inputs'][0]['artifact']
        e.validate_artifact(json.loads(target.read_bytes()), r['inputs'][0]['derivation_id'])
        self.assertEqual(target.stat().st_ino, observed[0])
        self.assertEqual(foreign.read_bytes(), b'{"foreign":true}')

    def test_late_foreign_target_conflict_keeps_foreign_bytes(self):
        source_hash = hashlib.sha256(self.source.read_bytes()).hexdigest()
        derivation = e.digest({'source_sha256':source_hash,'parser_contract_version':e.PARSER_CONTRACT_VERSION,
                              'schema_version':e.SCHEMA_VERSION,'tool_version':e.TOOL_VERSION,
                              'settings_sha256':e.digest({'settings':e.SETTINGS,'limits':e.asdict(e.LIMITS)})})
        target = self.output/(derivation + '.json')
        def hook(stage):
            if stage == 'before_publish':
                target.write_bytes(b'foreign final')
        self.assertEqual(self.run_job(checkpoint=hook)['status'], 'CONFLICT')
        self.assertEqual(target.read_bytes(), b'foreign final')
        self.assertFalse(list(self.output.glob('.stage-*')))

    def test_foreign_stage_before_guard_is_rejected_and_not_cleaned(self):
        foreign = self.root/'foreign.tmp'
        foreign.write_bytes(b'{"foreign":true}')
        def hook(stage):
            if stage == 'serialized':
                os.replace(foreign, next(self.output.glob('.stage-*')))
        self.assertEqual(self.run_job(checkpoint=hook)['status'], 'CONFLICT')
        remaining = list(self.output.glob('.stage-*'))
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].read_bytes(), b'{"foreign":true}')

    def test_before_publish_cancel_after_denied_stage_mutation(self):
        cancelled = []
        def hook(stage):
            if stage == 'before_publish':
                staged = next(self.output.glob('.stage-*'))
                with self.assertRaises(PermissionError):
                    staged.unlink()
                cancelled.append(True)
        r = self.run_job(checkpoint=hook, cancel=lambda: bool(cancelled))
        self.assertEqual(r['status'], 'CANCELLED')
        self.assertFalse(list(self.output.glob('.stage-*')))
        self.assertFalse([p for p in self.output.glob('*.json') if not p.name.startswith('receipt-')])

    def test_complete_schema_rejects_rehashed_invalid_nested_members(self):
        r = self.run_job()
        target = self.output/r['inputs'][0]['artifact']
        original = target.read_bytes()
        cases = {
            'identity_empty': lambda x: x['source'].__setitem__('captured_file_identity', {}),
            'identity_bool': lambda x: x['source']['captured_file_identity'].__setitem__('file_id', True),
            'identity_negative': lambda x: x['source']['captured_file_identity'].__setitem__('device', -1),
            'stat_empty': lambda x: x['source'].__setitem__('original_stat', {}),
            'stat_wrongtype': lambda x: x['source']['original_stat'].__setitem__('mtime_ns', []),
            'stat_size': lambda x: x['source']['original_stat'].__setitem__('size', 1),
            'stat_bool': lambda x: x['source']['original_stat'].__setitem__('mtime_ns', False),
            'coverage_absent': lambda x: x['limits_and_coverage'].pop('started_at'),
            'coverage_negative': lambda x: x['limits_and_coverage'].__setitem__('bytes_read', -1),
            'coverage_plausible_but_wrong': lambda x: x['limits_and_coverage'].__setitem__('bytes_read', x['limits_and_coverage']['bytes_read'] - 1),
            'coverage_bool': lambda x: x['limits_and_coverage'].__setitem__('rows_seen', True),
            'limits_empty': lambda x: x['limits_and_coverage'].__setitem__('configured_limits', {}),
            'limits_bool': lambda x: x['limits_and_coverage']['configured_limits'].__setitem__('rows', True),
            'limits_wrongtype': lambda x: x['limits_and_coverage']['configured_limits'].__setitem__('file_seconds', '120'),
            'limits_extra': lambda x: x['limits_and_coverage']['configured_limits'].__setitem__('raw_session_yaml', 'private'),
            'exclusions_negative': lambda x: x['limits_and_coverage']['excluded_counts'].__setitem__('non_allowlisted_headers', -1),
            'time_invalid': lambda x: x['limits_and_coverage'].__setitem__('finished_at', 'bad'),
            'time_reversed': lambda x: x['limits_and_coverage'].__setitem__('finished_at', '1970-01-01T00:00:00+00:00'),
            'raw_extra': lambda x: x.__setitem__('raw_session_yaml', 'DriverInfo: Synthetic Private'),
            'source_extra': lambda x: x['source'].__setitem__('driver_name', 'Synthetic Private'),
            'stat_extra': lambda x: x['source']['original_stat'].__setitem__('path', 'private'),
            'lap_extra': lambda x: x['laps'][0].__setitem__('driver', 'private'),
            'channel_extra': lambda x: x['channels']['RPM'].__setitem__('raw_session_yaml', 'private'),
            'channel_bool': lambda x: x['channels']['RPM'].__setitem__('observed', True),
            'channel_scalar': lambda x: x['channels'].__setitem__('RPM', 1),
            'segment_bad_type': lambda x: x['time']['segments'][0].__setitem__('reason', []),
            'lap_bad_type': lambda x: x['laps'][0].__setitem__('complete', 1),
            'duration_negative': lambda x: x['laps'][0].__setitem__('braking_seconds', -1),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                obj = json.loads(original)
                mutate(obj['evidence'])
                obj['content_sha256'] = e.digest(obj['evidence'])
                forged = e.canonical(obj)
                target.write_bytes(forged)
                self.assertEqual(self.run_job()['status'], 'CONFLICT')
                self.assertEqual(target.read_bytes(), forged)
        target.write_bytes(original)
        alias = self.source.with_name('renamed-copy.ibt')
        shutil.copyfile(self.source, alias)
        self.assertEqual(e.run([alias], self.output, archived=True)['status'], 'ALREADY_COMPLETE')
        self.assertEqual(target.read_bytes(), original)

    def test_duplicate_json_members_cannot_hide_private_payload(self):
        r = self.run_job()
        target = self.output/r['inputs'][0]['artifact']
        original = target.read_bytes()
        forged = original.replace(b'"source":', b'"source":{"raw_session_yaml":"Synthetic private"},"source":', 1)
        target.write_bytes(forged)
        self.assertEqual(self.run_job()['status'], 'CONFLICT')
        self.assertEqual(target.read_bytes(), forged)


class SessionContextTests(unittest.TestCase):
    def summarize_rows(self, rows):
        class Adapter:
            variables = {name: {'raw_name': name, 'raw_type': kind, 'raw_unit': unit,
                                'count': 1, 'count_as_time': False} for name, kind, unit in FIELDS}
            def records(self):
                return enumerate(rows)
        adapter = Adapter()
        adapter.rows = len(rows)
        return e.summarize(adapter, e.Budget())

    def test_reason_rows_do_not_erase_session_context(self):
        for fault, bad_time in [('duplicate_clock', .1), ('clock_gap', .5),
                                ('reversed_clock', .05), ('missing_or_invalid_clock', float('nan'))]:
            for reset in (False, True):
                for context in (0, None, float('nan')):
                    with self.subTest(fault=fault, reset=reset, context=context):
                        start = 0. if reset else (.55 if fault == 'clock_gap' else .15)
                        values = [(0., 0, 0), (.1, 0, 0), (bad_time, 0, context),
                                  (start, 1, 1), (start+.05, 1, 1), (start+.1, 1, 1),
                                  (start+.15, 2, 1)]
                        rows = [dict(SessionTime=t, Lap=lap, Brake=1., BrakeABSactive=1,
                                     **({'SessionNum': s} if s is not None else {})) for t, lap, s in values]
                        result = self.summarize_rows(rows)
                        changed = [s for s in result['time']['segments'] if s['index_start'] == 3]
                        self.assertTrue(changed, 'Session transition must start a segment')
                        self.assertEqual(changed[0]['reason'], 'session_number_change')
                        lap = next(l for l in result['laps'] if l['source_lap_id'] == 1)
                        self.assertFalse(lap['complete'])
                        self.assertIn('session_number_change', lap['quality_reasons'])
                        # The reason row and first row of the new session cannot form intervals.
                        self.assertAlmostEqual(lap['eligible_interval_seconds'], .05)

    def test_normal_session_and_float_interval_contract(self):
        rows = [dict(SessionTime=i*.05, Lap=i//3, SessionNum=0, Brake=1., BrakeABSactive=1)
                for i in range(9)]
        result = self.summarize_rows(rows)
        self.assertTrue(result['laps'][1]['complete'])
        self.assertNotIn('session_number_change', [s['reason'] for s in result['time']['segments']])
        for start, end, expected in [(0., .2, .2), (.1, .30000000000000004, 0.)]:
            rows = [dict(SessionTime=t, Lap=1, SessionNum=0, Brake=1., BrakeABSactive=1)
                    for t in (start, end)]
            self.assertEqual(self.summarize_rows(rows)['laps'][0]['eligible_interval_seconds'], expected)

    def test_missing_context_does_not_invent_a_known_session(self):
        rows = [dict(SessionTime=i*.05, Lap=i//3, Brake=1.) for i in range(9)]
        result = self.summarize_rows(rows)
        self.assertNotIn('session_number_change', [s['reason'] for s in result['time']['segments']])
        self.assertEqual(result['channels']['SessionNum']['missing'], 9)


class PlatformFailClosedTests(unittest.TestCase):
    def test_unsupported_platform(self):
        with patch.object(e.os, "name", "posix"):
            self.assertEqual(e.run([], "unused", archived=True)["status"], "UNSUPPORTED_PLATFORM")


if __name__ == "__main__":
    unittest.main()
