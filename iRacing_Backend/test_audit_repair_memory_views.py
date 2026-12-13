"""Populated scratch evidence stays raw while current read views are qualified."""
import json
from pathlib import Path
import tempfile
import unittest
import test_analysis_state as fixtures
from memory_store import LongTermMemoryStore


class MemoryViewsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'memory.sqlite3'
        self.store=LongTermMemoryStore(self.path)

    def test_mixed_unit_historical_event_is_grouped_by_rederived_direction_without_rewrite(self):
        diff={'Chassis.LeftFront.RideHeight':{'baseline':'50.8 mm','candidate':'2.1 in'}}
        comparison={'verdict':'KEEP','conditions_quality':{'status':'MATCHED'},
                    'effect_confirmed':True,'median_delta_s':-.2}
        with self.store._connect() as db:
            db.execute('INSERT INTO experiment_results(result_id,created_at,session_mode,verdict,setup_diff_json,result_json) VALUES(?,?,?,?,?,?)',
                       ('result',11.,'BASELINE_3LAP','KEEP',json.dumps({'full_setup':diff}),json.dumps(comparison)))
            db.execute('''INSERT INTO setup_sensitivity_events(event_id,result_id,created_at,car_name,setting,direction,
                       baseline_value,candidate_value,delta_value,unit,session_mode,verdict,confidence,confounded)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                       ('event','result',12.,'car','front_ride_height',-1,50.8,2.1,-48.7,'mm','BASELINE_3LAP','KEEP',.8,0))
        before=self.path.read_bytes()
        result=self.store.setup_sensitivity_profile('car')
        self.assertEqual(result['settings'][0]['direction'],1)
        self.assertAlmostEqual(result['settings'][0]['recent'][0]['delta_value'],2.54)
        self.assertEqual(self.path.read_bytes(),before)
        with self.store._connect() as db:
            row=db.execute('SELECT event_id,created_at,direction,baseline_value,candidate_value,unit FROM setup_sensitivity_events').fetchone()
        self.assertEqual(tuple(row),('event',12.,-1,50.8,2.1,'mm'))

    def test_saved_legacy_views_withhold_unknown_controls_preserve_thermal_and_raw_json(self):
        fixture=fixtures.AnalysisStateTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        source=fixture.sources['baseline.ibt']
        analyzer=fixtures.api.TelemetryAnalyzer(source)
        request=fixtures.api.AnalyzeRequest(filename=source.path.name)
        result=analyzer.analyze(request)
        snapshot=analyzer.build_memory_snapshot(result,request)
        snapshot['session']['analysis_version']='old-version'
        snapshot['out_lap']={'aggregate':{'brake_events_median':0,'steering_work_deg_median':0,
                                        'tire_temp_c':81.2}}
        snapshot['memory_summary']={'corner':{'issue_type':'DATA_GAP','phases':{'braking':{'delta_s':1.2}},'first_deviation':{'kind':'brake'}}}
        snapshot['analysis']={'corner':snapshot['memory_summary']['corner']}
        self.store.save_analysis(snapshot)
        before=self.path.read_bytes()
        view=self.store.get_session(snapshot['session']['session_id'])
        self.assertIsNone(view['out_lap']['aggregate']['brake_events_median'])
        self.assertEqual(view['out_lap']['aggregate']['tire_temp_c'],81.2)
        self.assertIsNone(view['analysis']['corner']['phases']['braking'])
        self.assertIsNone(view['memory_summary']['corner']['first_deviation'])
        self.assertEqual(view['analysis_version'],'old-version')
        self.assertEqual(self.path.read_bytes(),before)
        with self.store._connect() as db:
            row=db.execute('SELECT out_lap_json,analysis_json,analysis_version FROM sessions').fetchone()
        self.assertEqual(json.loads(row[0]),snapshot['out_lap'])
        self.assertEqual(json.loads(row[1]),snapshot['analysis'])
        self.assertEqual(row[2],'old-version')

    def test_bounded_persistence_positive_and_repeated_segment_refusal_preserve_populated_store(self):
        from dataclasses import replace
        from unittest.mock import patch
        fixture=fixtures.AnalysisStateTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        source=fixture.sources['baseline.ibt']
        body={'filename':'baseline.ibt','persist_memory':True}
        with patch.object(fixtures.api,'memory_store',self.store):
            response=fixture.client.post('/api/analyze',json=body)
            self.assertEqual(response.status_code,200,response.text)
            self.assertTrue(response.json()['memory']['saved_this_request'])
            before=self.path.read_bytes()
            source.laps[1]=replace(source.laps[1],lap_number=source.laps[0].lap_number)
            body.update(target_lap=source.laps[0].lap_number,
                        target_sample_range=[source.laps[0].start_idx,source.laps[0].end_idx])
            response=fixture.client.post('/api/analyze',json=body)
            self.assertEqual(response.status_code,422,response.text)
            self.assertEqual(self.path.read_bytes(),before)
            with self.store._connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM sessions').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM laps').fetchone()[0],3)
