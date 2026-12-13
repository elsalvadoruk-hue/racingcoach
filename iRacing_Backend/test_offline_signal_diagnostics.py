"""B4 finite-file tests: synthetic boundaries, no SDK or application imports."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import offline_signal_diagnostics as diagnostics

from offline_signal_diagnostics import (Analyzer, Limits, diagnose, normalize, protected_source,
                                        protected_directory, scan_stream, publish_new)


def snapshot(t=1, **values):
    return {'type': 'SNAPSHOT', 'schema_version': 3, 'snapshot': {
        'session_key': 'archived-run', 'telemetry_et': t, **values}}


def pair(**signals):
    boundary = {'run_id': 'run-a', 'source_tick': 10, 'clock_id': 'sdk-time', 'source_time_s': 2,
                'signals': signals}
    return {'schema': 'paired-boundary-v1', 'provenance': 'synthetic',
            'raw': boundary, 'status': copy.deepcopy(boundary)}


def scan(rows, **limits):
    blob = b''.join(json.dumps(r).encode() + b'\n' for r in rows)
    return scan_stream(io.BytesIO(blob), size=len(blob), limits=Limits(**limits))


class SignalTests(unittest.TestCase):
    def test_absent_raw_has_no_invented_unit_fault_but_present_raw_does(self):
        for value in (0, 3000, None, 'invalid'):
            with self.subTest(value=value):
                p = pair(engine_rpm={'value': value, 'unit': 'rpm'})
                p['raw']['signals'] = {}
                result = scan([p])
                signal = result['samples'][0]['signals']['engine_rpm']
                self.assertEqual(signal['state'], 'missing')
                self.assertEqual(signal['recorded_status']['raw_value'], None if value == 'invalid' else value)
                self.assertEqual(signal['comparison_result'], 'unavailable')
                self.assertNotIn('unit_missing', result['findings'])
                self.assertNotIn('unit_missing', signal['findings'])
                self.assertIn('raw_field_missing', result['findings'])
                p['raw']['signals']['engine_rpm'] = {'value': value}
                result = scan([p])
                signal = result['samples'][0]['signals']['engine_rpm']
                self.assertIn('unit_missing', signal['findings'])
                self.assertEqual(result['findings']['unit_missing'], 1)

    def test_status_only_channels_preserved_for_all_identity_cases(self):
        for field,unit,value in [('LF.rotation_radps','rad/s',-10),('abs_active','bool',False),('load_n','N',0)]:
            for identity,replacement in [(None,None),('run_id','other'),('source_tick',11),('clock_id','wall'),('source_time_s',3)]:
                with self.subTest(field=field,identity=identity):
                    p=pair(engine_rpm={'value':0,'unit':'rpm'})
                    p['status']['signals'][field]={'value':value,'unit':unit}
                    if identity:p['status'][identity]=replacement
                    r=scan([p]); s=r['samples'][0]['signals'][field]
                    self.assertEqual(s['state'],'missing')
                    self.assertIsNone(s['raw_value']);self.assertIsNone(s['normalized_value'])
                    self.assertEqual(s['recorded_status']['raw_value'],value)
                    self.assertEqual(s['recorded_status']['raw_unit'],unit)
                    self.assertEqual(s['recorded_status']['field'],field)
                    self.assertEqual(s['comparison_result'],'unavailable')
                    self.assertEqual(r['channels'][field]['missing'],1)
                    self.assertIn('raw_field_missing',r['findings'])
                    self.assertEqual(r['samples'][0]['source_kind'],'synthetic')

    def test_combined_boundary_channel_limit_precedes_statistics(self):
        p=pair(**{f'raw{i}':{'value':1,'unit':'ratio'} for i in range(40)})
        p['status']['signals']={f'status{i}':{'value':1,'unit':'ratio'} for i in range(40)}
        r=scan([p])
        self.assertEqual(r['coverage']['errors'],{'signal_count_limit':1})
        self.assertEqual(r['channels'],{})

    def test_exact_tick_range_and_large_mismatch_survive_json(self):
        for tick in (0,17,2**53-1,2**53+1,2**64-1):
            with self.subTest(tick=tick):
                p=pair();p['raw']['source_tick']=p['status']['source_tick']=tick
                r=json.loads(json.dumps(scan([p]),allow_nan=False))
                self.assertIs(type(r['samples'][0]['source_tick']),int)
                self.assertEqual(r['samples'][0]['source_tick'],tick)
                self.assertEqual(r['samples'][0]['recorded_status_boundary']['source_tick'],tick)
                self.assertEqual(r['comparison_kinds'],{'synthetic_paired_fixture':1})
        p=pair();p['raw']['source_tick']=2**53+1;p['status']['source_tick']=2**53
        r=scan([p])
        self.assertEqual(r['comparison_kinds'],{'unavailable':1})
        self.assertEqual(r['samples'][0]['source_tick'],2**53+1)
        self.assertEqual(r['samples'][0]['recorded_status_boundary']['source_tick'],2**53)

    def test_invalid_tick_range_never_pairs_or_serializes_false_identity(self):
        for tick in (-1,True,1.0,2**64,10**500):
            with self.subTest(tick_type=type(tick),tick_bits=tick.bit_length() if type(tick)is int else None):
                p=pair();p['raw']['source_tick']=p['status']['source_tick']=tick
                r=scan([p])
                self.assertEqual(r['comparison_kinds'],{'unavailable':1})
                self.assertIn('source_tick_missing_or_invalid',r['findings'])
                self.assertIsNone(r['samples'][0]['source_tick'])
                self.assertIsNone(r['samples'][0]['recorded_status_boundary']['source_tick'])
        r=scan([pair(engine_rpm={'value':10**500,'unit':'rpm'})])
        self.assertEqual(r['channels']['engine_rpm']['invalid'],1)
        self.assertIsNone(r['samples'][0]['signals']['engine_rpm']['raw_value'])

    def test_boolean_four_states_and_valid_rpm_zero(self):
        rows = [snapshot(i, engine_rpm=rpm, tc_active=flag, abs_active=flag, clutch_ratio=clutch)
                for i, (rpm, flag, clutch) in enumerate([(0, True, 0), (3000, False, .5),
                                                        (None, None, None), (-1, 'false', 2)])]
        r = scan(rows)
        self.assertEqual([r['channels']['tc_active'][s] for s in ('true', 'false', 'missing', 'invalid')], [1]*4)
        self.assertEqual(r['channels']['engine_rpm']['valid_zero'], 1)
        self.assertEqual(r['channels']['clutch_ratio']['invalid'], 1)
        self.assertFalse(r['physics_verified'])
        self.assertIsNone(r['incidents'])
        self.assertIsNone(r['setup_fixed'])

    def test_standard_legacy_and_v2_archive_schemas(self):
        for header in ({'type': 'LIFECYCLE', 'reason_code': 'STARTED'},
                       {'type': 'LIFECYCLE', 'reason_code': 'STARTED', 'capture_profile': 'slip-test'},
                       {'type': 'LIFECYCLE', 'reason_code': 'STARTED', 'capture_profile': 'slip-test', 'capture_payload': 'slip-source-v2'}):
            with self.subTest(header=header):
                r = scan([header, snapshot(engine_rpm=0)])
                self.assertTrue(r['coverage']['diagnostic_complete'])
                self.assertEqual(r['comparison_kinds'], {'synthetic_normalization_of_archived_raw': 1})
                self.assertIn('recorded_status_boundary_missing', r['findings'])
                self.assertFalse(r['native_abi_verified'])

    def test_rejected_header_cannot_contaminate_later_sample_metadata(self):
        r = scan([{'type':'LIFECYCLE','reason_code':'STARTED','capture_profile':'bad'*1000},snapshot()])
        self.assertEqual(r['coverage']['malformed_records'],1)
        self.assertEqual(r['samples'][0]['profile'],'standard')

    def test_old_abi_no_rotation_and_zero_load_not_contact_truth(self):
        wheels = [{'position': p, 'load_n': 0, 'sliding_patch_fraction': 0} for p in ('LF','RF','LR','RR')]
        r = scan([snapshot(slip_observation={'wheels': wheels})])
        self.assertEqual(r['channels']['LF.rotation_radps']['missing'], 1)
        self.assertEqual(r['channels']['LF.load_n']['valid_zero'], 1)
        self.assertEqual(r['findings']['zero_contact_or_load_unconfirmed'], 8)
        self.assertIn('rotation_sign_unverified', r['findings'])
        self.assertEqual(r['channels']['LF.contact']['missing'], 1)

    def test_clocks_duplicate_reversal_gap_and_run_segmentation(self):
        rows = [snapshot(t) for t in (1, 1, .5, 2)]
        rows += [snapshot(100, session_key='other'), snapshot(None), snapshot(0)]
        r = scan(rows)
        self.assertEqual([r['clocks'][k] for k in ('duplicates', 'reversals', 'gaps', 'missing')], [1]*4)
        self.assertEqual(r['clocks']['max_positive_gap_s'], 1.5)

    def test_known_units_and_unknown_units_distinct(self):
        self.assertAlmostEqual(normalize('speed_mps', 36, 'km/h')['normalized_value'], 10)
        self.assertAlmostEqual(normalize('rotation_radps', 60, 'rpm')['normalized_value'], 2*3.141592653589793)
        self.assertEqual(normalize('clutch_ratio', 50, 'percent')['normalized_value'], .5)
        self.assertEqual(normalize('speed_mps', 10, None)['state'], 'unit_unverified')
        self.assertIn('unit_unknown_or_incompatible', normalize('speed_mps', 10, 'seconds')['findings'])
        self.assertIn('clutch_polarity_unverified', normalize('clutch_ratio', 0, 'ratio')['findings'])

    def test_explicit_unit_and_sign_injection_detected(self):
        p = pair(speed_mps={'value':36,'unit':'km/h'}, rotation_radps={'value':-2,'unit':'rad/s'})
        p['status']['signals']['speed_mps'] = {'value':36,'unit':'m/s'}
        p['status']['signals']['rotation_radps']['value'] = 2
        r = scan([p])
        self.assertEqual(r['findings']['boundary_value_mismatch'], 2)
        self.assertEqual(r['comparison_kinds'], {'synthetic_paired_fixture':1})
        self.assertFalse(r['physical_verified'])

    def test_observed_import_pair_requires_every_boundary_identity(self):
        p = pair(engine_rpm={'value':0,'unit':'rpm'})
        p['provenance'] = 'archived_capture'
        r = scan([p])
        self.assertEqual(r['comparison_kinds'], {'observed_paired_import':1})
        self.assertEqual(r['samples'][0]['signals']['engine_rpm']['recorded_status']['raw_value'], 0)
        for key, value in (('run_id','other'),('source_tick',11),('source_time_s',3),('clock_id','wall')):
            q = copy.deepcopy(p)
            q['status'][key] = value
            r = scan([q])
            self.assertEqual(r['comparison_kinds'], {'unavailable':1})
            self.assertIn(key+'_mismatch', r['findings'])
            self.assertEqual(r['samples'][0]['signals']['engine_rpm']['comparison_result'],'unavailable')
            self.assertEqual(r['samples'][0]['recorded_status_boundary'][key],value)
            self.assertEqual(r['samples'][0]['signals']['engine_rpm']['recorded_status']['raw_value'],0)

    def test_missing_boundary_and_missing_tick_never_paired(self):
        p = pair()
        p['status'] = None
        r = scan([p])
        self.assertIn('recorded_status_boundary_missing',r['findings'])
        self.assertEqual(r['comparison_kinds'], {'unavailable':1})
        p = pair()
        del p['raw']['source_tick']
        self.assertIn('source_tick_missing_or_invalid',scan([p])['findings'])

    def test_unnamed_wheels_never_guessed(self):
        r = scan([pair(value1={'value':42,'unit':'m/s'})])
        self.assertEqual(r['findings']['unnamed_or_unknown_channel_mapping'],1)
        self.assertNotIn('LF.speed_mps',r['channels'])
        r = scan([snapshot(wheels=[{'value1':1}]*4)])
        self.assertIn('wheel_mapping_incomplete',r['findings'])

    def test_invalid_raw_not_coerced(self):
        for value in (True, '0', [], {}, -1, 30001):
            self.assertEqual(normalize('engine_rpm',value,'rpm')['state'],'invalid')
        for value in (1.0, '1', 2):
            self.assertEqual(normalize('tc_active',value,'bool')['state'],'invalid')

    def test_malformed_pair_cannot_contribute_partial_statistics(self):
        p = pair(engine_rpm={'value':1000,'unit':'rpm'}, speed_mps=['invalid'])
        r = scan([p])
        self.assertEqual(r['coverage']['malformed_records'],1)
        self.assertEqual(r['channels'],{})
        self.assertEqual(r['comparison_kinds'],{})

    def test_unbounded_channel_aliases_not_admitted(self):
        p = pair(**{'LF.arbitrary.rotation_radps':{'value':5,'unit':'rad/s'}})
        r = scan([p])
        self.assertNotIn('LF.arbitrary.rotation_radps',r['channels'])

    def test_unknown_snapshot_schema_does_not_invent_units(self):
        s = snapshot(engine_rpm=5)
        s['schema_version'] = 999
        r = scan([s])
        self.assertEqual(r['channels'],{})
        self.assertFalse(r['coverage']['diagnostic_complete'])

    def test_archived_wheel_source_clocks_preserved_without_pairing(self):
        row = snapshot(slip_observation={'source':'LMU_PYTHON','source_contract_version':1,
            'source_session_key':'separate-slip-key','telemetry_timestamp_s':1.1,
            'wheels':[{'position':'LF','timestamp_s':1.05,'load_n':0}]})
        r = scan([row])
        s = r['samples'][0]['signals']['LF.load_n']
        self.assertEqual(s['archived_boundary']['run_id'],'separate-slip-key')
        self.assertEqual(s['archived_boundary']['source_time_s'],1.05)
        self.assertEqual(s['raw_field'],'slip_observation.wheels[position=LF].load_n')
        self.assertEqual(r['comparison_kinds'],{'synthetic_normalization_of_archived_raw':1})


class LimitTests(unittest.TestCase):
    def test_all_non_snapshot_records_count_toward_row_cap(self):
        r = scan([{'type':'garbage'}]*20,max_rows=3)
        c = r['coverage']
        self.assertEqual(c['records_seen'],3)
        self.assertEqual(c['counts']['ignored'],3)
        self.assertEqual(c['terminal_reason'],'row_limit')
        self.assertIsNone(c['total_source_records'])
        self.assertTrue(c['partial'])

    def test_exact_row_cap_at_eof_is_complete(self):
        self.assertTrue(scan([snapshot()],max_rows=1)['coverage']['diagnostic_complete'])

    def test_byte_cap_and_exact_consumed_prefix(self):
        blob = b'{"type":"ignored"}\n'*20
        r = scan_stream(io.BytesIO(blob),size=len(blob),limits=Limits(max_bytes=25))
        self.assertEqual(r['coverage']['bytes_consumed'],25)
        self.assertEqual(r['consumed_sha256'],hashlib.sha256(blob[:25]).hexdigest())
        self.assertEqual(r['coverage']['terminal_reason'],'byte_limit')

    def test_overlong_record_stops_without_unbounded_discard(self):
        blob = b' '*(1024*1024+5)+b'\n'
        r = scan_stream(io.BytesIO(blob),size=len(blob))
        self.assertEqual(r['coverage']['bytes_consumed'],1024*1024)
        self.assertEqual(r['coverage']['errors'],{'overlong_record':1})
        self.assertTrue(r['coverage']['partial'])

    def test_malformed_blank_duplicate_key_and_deep_non_snapshot(self):
        blob = b'bad\n\n{"type":"x","type":"y"}\n'+b'['*40+b'0'+b']'*40+b'\n'
        r = scan_stream(io.BytesIO(blob),size=len(blob))
        self.assertEqual(r['coverage']['malformed_records'],4)
        self.assertEqual(r['coverage']['errors']['depth_limit'],1)
        self.assertEqual(r['coverage']['errors']['duplicate_json_key'],1)
        self.assertEqual(r['coverage']['terminal_reason'],'malformed_input')
        self.assertFalse(r['coverage']['diagnostic_complete'])

    def test_json_single_object_and_preparse_depth(self):
        blob = json.dumps(pair(engine_rpm={'value':5,'unit':'rpm'}),indent=2).encode()
        r = scan_stream(io.BytesIO(blob),size=len(blob),format='json')
        self.assertTrue(r['coverage']['diagnostic_complete'])
        self.assertEqual(r['coverage']['records_seen'],1)
        blob = b'[{}]'
        r = scan_stream(io.BytesIO(blob),size=len(blob),format='json')
        self.assertEqual(r['coverage']['malformed_records'],1)

    def test_cancel_and_cooperative_deadline(self):
        blob = b'{"type":"ignored"}\n'*10
        r = scan_stream(io.BytesIO(blob),size=len(blob),cancel=lambda:True)
        self.assertEqual(r['coverage']['terminal_reason'],'cancelled')
        self.assertEqual(r['coverage']['bytes_consumed'],0)
        ticks = iter(range(100))
        r = scan_stream(io.BytesIO(blob),size=len(blob),limits=Limits(deadline_seconds=2),clock=lambda:next(ticks))
        self.assertEqual(r['coverage']['terminal_reason'],'deadline')
        self.assertTrue(r['coverage']['partial'])

    def test_cancel_after_read_does_not_complete_row_denominator(self):
        blob = b'{"type":"ignored"}\n'
        calls = 0
        def cancel():
            nonlocal calls
            calls += 1
            return calls == 3
        r = scan_stream(io.BytesIO(blob),size=len(blob),cancel=cancel)
        self.assertEqual(r['coverage']['physical_bytes_read'],len(blob))
        self.assertIsNone(r['coverage']['total_source_records'])
        self.assertFalse(r['coverage']['row_coverage_complete'])

    def test_nonfinite_literal_and_invalid_utf8_rejected(self):
        blob = b'{"x":NaN}\n\xff\n'
        r = scan_stream(io.BytesIO(blob),size=len(blob))
        self.assertEqual(r['coverage']['malformed_records'],2)
        self.assertEqual(r['coverage']['terminal_reason'],'malformed_input')

    def test_limits_cannot_be_disabled(self):
        for kwargs in ({'max_rows':0},{'max_line_bytes':1048577},{'max_depth':100},{'deadline_seconds':float('inf')}):
            with self.assertRaises(ValueError):Limits(**kwargs)

    def test_empty_input_is_not_complete_diagnostic(self):
        r = scan_stream(io.BytesIO(b''),size=0)
        self.assertFalse(r['coverage']['diagnostic_complete'])


@unittest.skipUnless(os.name == 'nt', 'real Windows sharing-mode acceptance')
class FileTests(unittest.TestCase):
    def test_expired_earlier_budget_stops_before_next_source_open(self):
        for count, elapsed, deadline, expected in [(2, 1., 1., 1), (4, 6., 10., 2),
                                                   (16, 10., 120., 12), (3, 2., 10., 3)]:
            with self.subTest(count=count, elapsed=elapsed):
                paths = []
                for i in range(count):
                    source = self.source_dir / f'{count}-{i}.jsonl'
                    source.write_text(json.dumps(snapshot(t=i+1, engine_rpm=i))+'\n', encoding='utf-8')
                    paths.append(source)
                now = [0.]
                opened, scanned = [], []
                actual_scan, actual_source = diagnostics.scan_stream, diagnostics.protected_source
                # Advance after validation, between completed files and next source open.
                actual_signature = diagnostics._signature
                def signature(st):
                    result = actual_signature(st)
                    if scanned and st.st_ino == paths[len(scanned)-1].stat().st_ino:
                        signature.calls += 1
                        if signature.calls == 2:
                            now[0] += elapsed
                    return result
                signature.calls = 0
                def scan_source(*args, **kwargs):
                    scanned.append(len(scanned))
                    signature.calls = 0
                    return actual_scan(*args, **kwargs)
                def open_source(path):
                    opened.append(path)
                    return actual_source(path)
                output = self.root / f'early-{count}'
                with patch.object(diagnostics, 'scan_stream', scan_source), \
                     patch.object(diagnostics, 'protected_source', open_source), \
                     patch.object(diagnostics, '_signature', signature):
                    target, result = diagnose(paths, output, archived=True,
                        limits=Limits(deadline_seconds=deadline), clock=lambda: now[0])
                self.assertEqual(len(opened), expected)
                self.assertEqual(len(scanned), expected)
                self.assertEqual(result['inputs_processed'], expected)
                self.assertEqual(result['input_count'], count)
                self.assertEqual(result['complete'], expected == count)
                if expected < count:
                    self.assertEqual(result['publication_kind'], 'terminal_receipt')
                    self.assertEqual(result['job_terminal_reason'], 'deadline')
                    for report in result['reports']:
                        self.assertTrue(report['coverage']['scan_complete'])
                        self.assertFalse(report['coverage']['diagnostic_complete'])
                        self.assertEqual(report['coverage']['scan_terminal_reason_before_publication'], 'complete')
                before = target.read_bytes()
                with self.assertRaises(FileExistsError):
                    diagnose(paths, output, archived=True)
                self.assertEqual(target.read_bytes(), before)

    def test_cancel_at_fsync_preserves_foreign_stage_and_prior_success(self):
        prior,_=diagnose([self.source],self.root/'prior',archived=True)
        prior_bytes=prior.read_bytes();cancelled=False;fsync=os.fsync
        def cancel_on_flush(fd):
            nonlocal cancelled
            fsync(fd)
            (self.root/'output'/'.stage-foreign').write_bytes(b'foreign')
            cancelled=True
        with patch.object(diagnostics.os,'fsync',cancel_on_flush):
            path,r=self.run_job(cancel=lambda:cancelled)
        self.assertFalse(r['complete']);self.assertEqual(r['job_terminal_reason'],'cancelled')
        self.assertFalse(r['reports'][0]['coverage']['diagnostic_complete'])
        self.assertTrue(r['reports'][0]['coverage']['scan_complete'])
        self.assertFalse(json.loads(path.read_text('utf-8'))['complete'])
        self.assertEqual(list(path.parent.glob('.stage-*')),[path.parent/'.stage-foreign'])
        self.assertEqual((path.parent/'.stage-foreign').read_bytes(),b'foreign')
        self.assertEqual(prior.read_bytes(),prior_bytes)

    def test_publication_deadline_applies_to_job_and_each_source_budget(self):
        for deadline_seconds,advance in [(1,2),(600,601)]:
            with self.subTest(deadline_seconds=deadline_seconds):
                now=[0.0];fsync=os.fsync
                def expire_on_flush(fd):
                    fsync(fd);now[0]=advance
                with patch.object(diagnostics.os,'fsync',expire_on_flush):
                    path,r=diagnose([self.source],self.root/str(advance),archived=True,
                                    limits=Limits(deadline_seconds=deadline_seconds),clock=lambda:now[0])
                self.assertFalse(r['complete']);self.assertEqual(r['job_terminal_reason'],'deadline')
                self.assertFalse(json.loads(path.read_text('utf-8'))['complete'])
                self.assertEqual(list(path.parent.glob('.stage-*')),[])

    def test_cancel_during_serialization_and_final_validation(self):
        for boundary in ('serialization','validation'):
            with self.subTest(boundary=boundary):
                cancelled=[False]
                if boundary=='serialization':
                    actual=diagnostics.json.dumps
                    def injected(*args,**kwargs):
                        result=actual(*args,**kwargs);cancelled[0]=True;return result
                    patched=patch.object(diagnostics.json,'dumps',injected)
                else:
                    actual=diagnostics.hashlib.sha256
                    def injected(*args,**kwargs):
                        # Validation uses the complete serialized byte blob.
                        if args and isinstance(args[0],bytes) and b'"invocation_id"' in args[0]:cancelled[0]=True
                        return actual(*args,**kwargs)
                    patched=patch.object(diagnostics.hashlib,'sha256',injected)
                with patched:
                    path,r=diagnose([self.source],self.root/boundary,archived=True,cancel=lambda:cancelled[0])
                self.assertFalse(r['complete']);self.assertEqual(r['job_terminal_reason'],'cancelled')
                self.assertTrue(path.exists())

    def test_foreign_stage_collision_is_never_cleaned(self):
        output=self.root/'collision';output.mkdir();foreign=output/'.stage-fixed';foreign.write_bytes(b'foreign')
        with patch.object(diagnostics.uuid,'uuid4') as uid:
            uid.return_value.hex='fixed'
            with self.assertRaises(FileExistsError):publish_new(output,{'complete':True})
        self.assertEqual(foreign.read_bytes(),b'foreign')

    def test_signal_after_successful_commit_does_not_reclassify_success(self):
        cancelled=[False];commit=diagnostics._commit_verified_stage
        def after_commit(*args,**kwargs):
            result=commit(*args,**kwargs);cancelled[0]=True;return result
        with patch.object(diagnostics,'_commit_verified_stage',after_commit):path,r=self.run_job(cancel=lambda:cancelled[0])
        self.assertTrue(r['complete']);self.assertTrue(json.loads(path.read_text('utf-8'))['complete'])

    def test_actual_commit_boundary_denies_stage_substitution_and_commits_exact_bytes(self):
        output=self.root/'held-commit';output.mkdir()
        intended={'complete':True,'proof':'intended verified bytes'}
        attempts=[]
        commit=getattr(diagnostics,'_commit_verified_stage',None)
        original=commit if commit is not None else os.link
        def substitute(held,target):
            source=next(output.glob('.stage-*'))
            foreign=output/'foreign.tmp';foreign.write_bytes(b'{"foreign":true}')
            try:
                os.replace(foreign,source)
                attempts.append('substituted')
            except OSError:
                attempts.append('denied')
            return original(held,target)
        boundary=patch.object(diagnostics,'_commit_verified_stage',substitute) if commit is not None else patch.object(diagnostics.os,'link',substitute)
        with boundary: target=publish_new(output,intended)
        self.assertEqual(attempts,['denied'])
        self.assertEqual(json.loads(target.read_text('utf-8')),intended)
        self.assertFalse(list(output.glob('.stage-*')))

    def test_stage_write_and_delete_exclusion_also_holds_before_verification(self):
        output=self.root/'held-verify';output.mkdir()
        attempted=[]
        def checkpoint():
            stages=list(output.glob('.stage-*'))
            if stages and not attempted:
                stage=stages[0]
                for operation in (lambda:stage.write_bytes(b'foreign'),stage.unlink):
                    with self.assertRaises(OSError):operation()
                attempted.append(True)
        target=publish_new(output,{'complete':True},checkpoint=checkpoint)
        self.assertEqual(attempted,[True])
        self.assertEqual(json.loads(target.read_text('utf-8')),{'complete':True})

    def test_short_write_and_held_byte_corruption_refuse_without_output_or_abandoned_owned_stage(self):
        from contextlib import contextmanager
        original_stage=diagnostics._publication_stage
        class ShortWrite:
            def __init__(self,held):self.held=held
            def __getattr__(self,name):return getattr(self.held,name)
            def write(self,data):return self.held.write(data[:-1])
        @contextmanager
        def short_stage(path):
            with original_stage(path) as held:yield ShortWrite(held)
        output=self.root/'short-write';output.mkdir()
        with patch.object(diagnostics,'_publication_stage',short_stage):
            with self.assertRaisesRegex(OSError,'short_output_write'):publish_new(output,{'complete':True})
        self.assertFalse(list(output.iterdir()))
        output=self.root/'corrupted-write';output.mkdir()
        fsync=os.fsync
        def corrupt(fd):
            fsync(fd);os.lseek(fd,0,os.SEEK_SET);os.write(fd,b'!')
        with patch.object(diagnostics.os,'fsync',corrupt):
            with self.assertRaisesRegex(OSError,'staged_output_changed'):publish_new(output,{'complete':True})
        self.assertFalse(list(output.iterdir()))

    def test_publication_without_windows_writer_exclusion_has_defined_refusal(self):
        from types import SimpleNamespace
        output=self.root/'unsupported';output.mkdir()
        with patch.object(diagnostics,'os',SimpleNamespace(name='posix')):
            with self.assertRaisesRegex(ValueError,'protected_publication_unsupported_platform'):
                publish_new(output,{'complete':True})
        self.assertFalse(list(output.iterdir()))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source_dir = self.root/'archives'
        self.source_dir.mkdir()
        self.source = self.source_dir/'original.jsonl'
        self.source.write_text(json.dumps(snapshot(engine_rpm=0))+'\n',encoding='utf-8')

    def run_job(self, **kwargs):
        return diagnose([self.source],self.root/'output',archived=True,**kwargs)

    def test_original_hash_held_read_handle_denies_write_delete(self):
        before = hashlib.sha256(self.source.read_bytes()).hexdigest()
        with protected_source(self.source):
            with self.assertRaises(OSError):
                with self.source.open('ab') as f:f.write(b'x')
            with self.assertRaises(OSError):self.source.unlink()
            with self.assertRaises(OSError):self.source.rename(self.source.with_name('new.jsonl'))
        _, r = self.run_job()
        self.assertTrue(r['complete'])
        self.assertTrue(r['reports'][0]['before_after_hash_match'])
        self.assertEqual(before,hashlib.sha256(self.source.read_bytes()).hexdigest())

    def test_open_writer_fails_closed(self):
        with self.source.open('ab'):
            with self.assertRaises(OSError):self.run_job()
        self.assertFalse((self.root/'output').exists())

    def test_directory_guard_denies_ancestor_replacement(self):
        with protected_directory(self.source_dir):
            with self.assertRaises(OSError):self.source_dir.rename(self.root/'replacement')
            (self.source_dir/'unrelated-write.txt').write_text('allowed',encoding='utf-8')

    def test_repeat_import_deduplicates_identity_and_content(self):
        second = self.source.with_name('copy.jsonl')
        second.write_bytes(self.source.read_bytes())
        _, r = diagnose([self.source,self.source,second],self.root/'output',archived=True)
        self.assertEqual(r['unique_full_content_count'],1)
        self.assertEqual(r['reports'][1]['duplicate_kind'],'same_file_identity')
        self.assertEqual(r['reports'][2]['duplicate_kind'],'same_full_content')
        self.assertEqual(r['reports'][2]['duplicate_of'],0)

    def test_hardlink_alias_and_existing_output_not_overwritten(self):
        alias = self.source.with_name('hardlink.jsonl')
        os.link(self.source,alias)
        path, r = diagnose([self.source,alias],self.root/'output',archived=True)
        self.assertEqual(r['reports'][1]['duplicate_of'],0)
        before = path.read_bytes()
        with self.assertRaises(FileExistsError):self.run_job()
        self.assertEqual(path.read_bytes(),before)
        with self.assertRaises(FileExistsError):publish_new(path.parent,{'different':True})
        self.assertEqual(path.read_bytes(),before)
        self.assertFalse(list(path.parent.glob('.stage-*')))

    def test_source_adjacent_ancestor_and_product_output_rejected(self):
        for path in (self.source_dir/'results',self.root,Path(__file__).parent/'b4-should-not-exist'):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):diagnose([self.source],path,archived=True)

    def test_unsupported_and_unqualified_input(self):
        with self.assertRaises(ValueError):diagnose([self.source],self.root/'output')
        source = self.source.with_suffix('.duckdb')
        source.write_bytes(b'no database opened')
        with self.assertRaises(ValueError):diagnose([source],self.root/'output',archived=True)

    def test_cli_real_process_and_partial_exit(self):
        script = Path(__file__).resolve().parents[1]/'scripts/diagnose_signals_offline.py'
        command = [sys.executable,'-B',str(script),'--input',str(self.source),'--output-dir',str(self.root/'cli'),'--archived']
        process = subprocess.run(command,capture_output=True,text=True,timeout=15)
        self.assertEqual(process.returncode,0,process.stderr)
        self.assertFalse(json.loads(process.stdout)['physics_verified'])
        command[command.index(str(self.root/'cli'))] = str(self.root/'partial')
        process = subprocess.run(command+['--max-bytes','10'],capture_output=True,text=True,timeout=15)
        self.assertEqual(process.returncode,2,process.stderr)

    def test_junction_in_output_ancestor_rejected(self):
        link = self.root/'junction'
        process = subprocess.run(['cmd','/c','mklink','/J',str(link),str(self.source_dir)],capture_output=True,timeout=10)
        self.assertEqual(process.returncode,0,process.stderr)
        try:
            with self.assertRaises(ValueError):diagnose([self.source],link/'out',archived=True)
        finally:
            link.rmdir()

    def test_cancel_before_first_read_publishes_partial_receipt(self):
        path, r = self.run_job(cancel=lambda:True)
        self.assertFalse(r['complete'])
        self.assertTrue(path.exists())
        self.assertEqual(r['job_terminal_reason'],'cancelled')


if __name__ == '__main__':
    unittest.main()
