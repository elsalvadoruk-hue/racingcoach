"""Regression checks using fuel readings at eight consecutive 60 Hz IBT lap boundaries."""
import unittest
from types import SimpleNamespace as NS
import numpy as np
from corner_controls import CornerControls
from driving_learning import paired, repeated_setting_order, evaluate
from setup_advisor import SetupAdvisor
from tc_exit_coach import _loss
from race_corner_cost import CornerCosts
from setup_analysis import extract_setup_summary,setup_exploration_candidate
from setup_capabilities import profile_for
from driving_service import DrivingLearningService
from live_drill import drill_plan
from practice_live import LapPractice,presentation
from tire_reader.coaching import TireCoaching, WHEELS
from closed_loop_coach import build_closed_loop_coach,session_objective_items
from analysis_models import SessionMode
from analysis_corners import CornerAnalysis
from drive_summary import compact
from handling_traces import groups
from pathlib import Path
from unittest.mock import patch
from copy import deepcopy
import json, tempfile
from test_driving_learning import passes,DrivingHistory
from handling import HandlingHistory
from test_slip_practical_coaching import prepared,clean_pass
from test_slip_practical import observations
from slip_hud_bridge import SlipHudBridge
from slip_learning import personal_band

import test_slip_live_passes as ir
import test_slip_lmu_passes as lmu
from slip_practical import build_practical_exit_feedback,build_practical_feedback
from slip_hud_bridge import PracticalSlipDelivery

FUEL = [52.59,48.48,44.31,40.09,35.91,31.73,27.54,23.35,19.14]


class StintRegression(unittest.TestCase):
    def test_01_hud_clock(self):
        def clock():
            return now+next(steps)*.001
        n=3
        bridge=SlipHudBridge(practical=True,clock=clock)
        result=[]
        for i in range(1,n+1):
         now=2001.1+100*i
         steps=iter(range(10))
         rows=observations(i)
         safety=dict(practical_observed_at=now,practical_clear_s=5.,practical_no_flags=True,
            practical_no_overlap=True,practical_no_question=True,practical_no_radio=True,practical_no_urgent=True,
            no_warning=True,quiet_inputs=True,outside_corner=True,quiet_s=1.1,since_corner_s=1.1)
         pub=dict(run_id='live-run',generation=3,serial=i,kind='outcome',rows=(rows[-1],),history=tuple(rows[:-1]),exit_at=now-1.1,corner_label='T1')
         view=dict(connected=True,run_id='live-run',_observed_at=now,_slip_safety=safety,
            _slip_generation=3,_slip_publication=pub,studio_session='practice',
            snapshot=dict(on_track=True,on_pit_road=False,is_replay=False,session_flags=4,lap_number=i,session_time=100.*i,speed_mps=50.))
         packet=bridge.sync(view,dict(card=True,border=True))
         result.append((bool(packet['active']),bridge.status()['reason']))
        self.assertEqual([a for a,_ in result], [True]*3)
        now-=1
        self.assertIsNone(bridge.sync(view,dict(card=True,border=True))['active'])
        self.assertEqual(bridge.status()['reason'],'CLOCK_GENERATION_BLOCKED')

    def test_02_border(self):
        checked=[]
        for mod in (ir,lmu):
         p=mod.producer()
         corners=[dict(id="T1",entry_pct=.25,apex_pct=.28,exit_pct=.31)]
         if mod is ir:
          p.configure(ir.IDENTITY,"run-live",corners,5000.,setup=ir.SETUP,boundaries_verified=True)
         else:
          p.configure(lmu.IDENTITY,"run-lmu",corners,5000.,source_key=lmu.SOURCE,player_id=77)
         complete=set()
         history=[]
         for i in range(4*3000+1300):
          lap=i//3000+1
          pct=(i%3000)/3000
          t=100+i/30
          s=mod.sample(i,lap=lap,pct=pct)
          s.update(session_time=t,speed_mps=50.,brake=.3 if .24<=pct<=.268 else 0.,throttle=.8 if pct>.285 else 0.)
          obs=s["slip_observation"]
          obs.update(timestamp_s=t,received_monotonic_s=t+1000,vx_mps=50.)
          if mod is lmu:
           obs.update(telemetry_lap_start_s=100*lap,scoring_lap_start_s=100*lap,channel_timestamps_s=dict(telemetry=t,scoring=t-.1,warning=t,wheel=t))
           for w in obs['wheels']:w['timestamp_s']=t
          res=p.ingest(s,now=t+1000,occurred_at=t+1700000000)
          complete.update(res["completed_laps"])
          self.assertFalse(res["invalidate_laps"])
          for job in res["jobs"]:
           r=(ir.analyze_live_pass if mod is ir else lmu.analyze_lmu_pass)(job)
           if lap<5:
            history.extend(r["rows"])
            continue
           prior=[dict(row,validity="VALID") for row in history if (row["session"],row["lap"]) in complete]
           options=dict(epoch=1,exit_at=job.exit_at,run_id=p.run_id,trusted_live=True)
           for row in r["exit_rows"]+r["rows"]:
            f=build_practical_exit_feedback if job.kind=="exit" else build_practical_feedback
            result=f(row,prior,**options)
            shifted=[dict(a,calibration="a"*64) for a in prior]
            self.assertEqual(f(row,shifted,**options)["sample_count"],0)
            policy=PracticalSlipDelivery()
            policy.reset(1)
            context=dict(epoch=1,lap=lap,enabled=True,on_track=True,not_replay=True,source_fresh=True,no_warning=True,practical_no_flags=True,practical_no_overlap=True,practical_no_question=True,practical_no_radio=True,practical_no_urgent=True)
            accepted=policy.offer(result,job.exit_at+1,context,dict(card=True,border=True))
            checked.append((job.kind,result["sample_count"],accepted))
        self.assertEqual(len(checked),12)
        self.assertTrue(all(n==3 and ok for kind,n,ok in checked),checked)

    def test_03_cup(self):
        s=extract_setup_summary(dict(Chassis=dict(Rear=dict(ArbBlades="6"))))
        req=NS(setup_mode="EXPLORE",feedback_phase="MID_CORNER",feedback_symptom="OVERSTEER",feedback_speed="LOW")
        feedback=dict(status="MATCHED",observations=[dict(corner_id="C1")])
        for current,target in ((6,7),(7,5)):
         s["rear_arb_blades"]=current
         unknown=setup_exploration_candidate(req,s,feedback,1,set())['candidate']
         self.assertIsNone(unknown["value"])
         item=setup_exploration_candidate(req,s,feedback,1,set(),identity=dict(game="iracing",car_path="porsche9922cup"))['candidate']
         self.assertEqual(item['value'],target)
         self.assertTrue(item['validator']['passed'])

    def test_03_pattern(self):
        from analysis_setup import SetupAnalysis
        analyzer=SetupAnalysis()
        analyzer.telemetry=NS(setup=dict(Chassis=dict(Rear=dict(ArbBlades="5"))),
                              metadata=dict(game="iracing",car_path="porsche9922cup"))
        analyzer.valid_laps=[1,2]
        analyzer._external_setup_candidates=lambda *args:[]
        for name in ("repeated_setup_patterns","candidate_setup_patterns"):
            with self.subTest(name=name):
                result=analyzer._setup_recommendation(SessionMode.ENDURANCE,dict(label="TEST"),[],{},
                    {name:[dict(corner_id="T1",mean_loss_s=.2)]})
                self.assertEqual(result["test_candidates"][0]["value"],7)

    def test_04_tc(self):
        fuel=FUEL
        obj=CornerControls()
        rows=obj.rows["C1"]
        for i,level in enumerate([4,3,4,3,4,3,4,3]):
         fast=level==3
         rows.append(dict(id=str(i),lap=i+1,ordinal=i+1,scope="stint",run="stint",window="C1",kind="corner",source="LIVE",
           traffic="SOLO",measured={"tc"},engaged={"tc"},unchanged=True,mechanical=obj._mechanical({}),
           controls=dict(brake_bias=51.,abs=3,tc=level),condition=(fuel[i],25,0,1),
           conditions=dict(fuel=fuel[i],temp=25,compound=0,wet=1),power_input=(2000.,30.,3,.6),
           metrics=dict(time_s=4.-.3*fast,entry_speed=135,end_speed=145+2*fast,corrections=0,lift=0,spin_s=0)))
        s=dict(fuel_l=fuel[8],track_temp_c=25,tire_compound=0,track_wetness=1,tc_setting=4,abs_setting=3,brake_bias=51.,setup_fixed=False)
        from control_maps import adjacent
        meta=dict(car_rule_set_known=True,car_rule_set='IMSA')
        car="bmwm4gt3"
        p=paired(list(rows)[::2],list(rows)[1::2],control="tc")
        self.assertEqual(len(p),4)
        self.assertTrue(repeated_setting_order(p) and evaluate(p))
        self.assertEqual(obj._recommend(dict(id="C1"),s,False,lambda k:True,lambda k,v:adjacent(car,meta,s,k,v,previously_used=True),car,meta), ('tc',3,None))

        rows.append(dict(rows[-1],lap=9,ordinal=9,id='8',controls=dict(brake_bias=51.,abs=3,tc=2),condition=(fuel[8],25,0,1)))
        s.update(fuel_l=15.)
        self.assertIsNone(obj._recommend(dict(id="C1"),s,False,lambda k:True,lambda k,v:v==3,car,meta))

    def test_04_abs(self):
        from test_corner_controls import CornerControlTests
        driver=CornerControlTests()
        driver.setUp()
        for i,fuel in enumerate(FUEL[:-1]):
            driver.s.update(fuel_l=fuel,abs_setting=3+i%2,session_flags=0x10040000)
            driver.pass_corner(i+1,0,seconds=4. if i%2 else 3.65,
                               alter=lambda s,j:s.update(speed_mps=41. if not i%2 and j>50 else 40.))
            driver.controls.rows['C7'][-1]['profile']=driver.profile()
        choice=driver.approach(9,0,abs_setting=4,fuel_l=FUEL[-1])
        self.assertIsNotNone(choice)
        self.assertEqual(choice['target'],3)

    def test_05_arb(self):
        fuel=FUEL
        car="bmwm4gt3"
        s=dict(setup_fixed=False)
        a=SetupAdvisor()
        a.profile=profile_for(dict(game='iracing',car_path=car))
        for i in range(5):
         a.laps.append(dict(lap=i+1,conditions=(fuel[i],25,0,1),sites=[],cells={j:(30,.4,.012,.4) if i<3 else (30,.6,.008,.4) for j in (20,60)}))
        self.assertEqual([k['control'] for k in a.view(s)['advice']],['front_arb'])

        a.laps[2]['conditions']=(51.,25,0,1)
        self.assertFalse(a.view(s)['advice'])

    def test_05_exit(self):
        fuel=FUEL
        self.assertTrue(_loss([dict(lap=i+1,tc=3,gear=2,entry_kph=90,temp=25,fuel=fuel[i],measured_pct=10,lift_pct=35,elapsed_s=2+.25*(i>=2),exit_kph=130-5*(i>=2)) for i in range(4)]))

    def test_06_tire(self):
        fuel=FUEL
        c=TireCoaching()
        for sec in range(601):
         l=sec//100
         s=NS(identity="one",game='iracing',active=True,on_pit_road=False,session_type="Race",t=sec+.99,lap=l+1,air_temp_c=25,track_temp_c=30,fuel_l=fuel[l]+(fuel[l+1]-fuel[l])*(sec%100)/100,tire_compound_index=0,track_wetness_iracing=1,lap_last_s=100,wheels={w:NS(temp_kind="surface",temp_c=98 if l>=4 and w in ("FL","FR") else 90) for w in WHEELS})
         c.observe(s,dict(run="run",samples=[dict(session_time=sec+i/30,lap_number=l+1,distance_pct=(sec%100+i/30)/100,speed_mps=40.,steering_rad=.1,yaw_rate=.21,throttle=.7,brake=0.,incidents=0,session_flags=0x10040000,car_left_right=1,on_track=True,is_replay=False,on_pit_road=False) for i in range(30)]))
        self.assertEqual(c.candidate,"trend_front")
        self.assertIsNone(c.view["pace_change_s"])

    def test_07_practice(self):
        fuel=FUEL
        p=LapPractice()
        plan=drill_plan([dict(label="C",entry_pct=.225,apex_pct=.25,exit_pct=.30)],"C","THROTTLE_RETURN_LATE",dict(full_throttle_pct=.29,exit_speed_kph=150,throttle_relifts=2),4000)
        p.start(plan,warmup=False)
        for i in range(4*3000+1010):
         l=i//3000
         d=i%3000/3000
         p.ingest(dict(distance_pct=d,speed_mps=40 if d<.25 else 50,lap_number=l+1,session_time=i/30,brake=.8 if .225<=d<.25 else 0.,throttle=1. if d>=.285 or d<.225 else .4,steering_rad=.1,yaw_rate=.2,abs_active=False,on_track=True,is_replay=False,on_pit_road=False,incidents=0,session_state=4,session_flags=0x10040000,session_num=0,fuel_l=fuel[l]+d*(fuel[l+1]-fuel[l]),track_temp_c=25,tire_compound=0,track_wetness=1,tc_setting=4,abs_setting=3,brake_bias=51.),4000)
        h=presentation(plan,p.view(),"run",i/30)
        self.assertTrue(h['five_successes'], h)

    def test_08_assess(self):
        f=FUEL
        coach,shadow,p,rows,safety,current=prepared()
        for i,row in enumerate(rows):
         row['conditions']['fuel']=f[i]
        coach.process(shadow,p,p.definitions,now=1230)
        model=coach._published['models'][0]
        model.update(_lap=3,_delivered_at=1230)
        assessment=dict(state='OBSERVING',_model=model,_seen=set(),_deltas=[],_followed=[],_safe=[],_errors=[],compared_passes=0,excluded_passes=0)
        for i in range(2,6):
         row=deepcopy(rows[0])
         row.update(lap=i+1,start_s=1100.+100*i,end_s=1120.+100*i)
         row['conditions']['fuel']=f[i]
         row=clean_pass(row)
         shadow.rows[row['id']]=row
         shadow.processed+=1
         coach.process(shadow,p,p.definitions,now=row['end_s']+1)
         coach.assess(assessment)
        self.assertEqual(assessment["compared_passes"],3)
        self.assertEqual(assessment["state"],"INSUFFICIENT_COMPARISONS")
        self.assertNotIn("delta_s",assessment)

    def test_08_band(self):
        f=FUEL
        b=[dict(scope='s',id=str(i),lap=i+1,ordinal=i,eligible=True,entry_speed=40,end_speed=45,controls=dict(bb=50),temp=25,compound=0,wet=1,fuel=f[i],peak_deg=4.,time_s=10) for i in range(9)]
        band=personal_band(b[-1],b[:-1])
        self.assertEqual(band["sample_count"],8)
        self.assertEqual(band["status"],"within")
        self.assertIsNone(band['delta_s'])
        b[4]['fuel']+=10
        self.assertEqual(personal_band(b[-1],b[:-1])['status'],'unavailable')

        for r in b:
            r.update(fuel=40.,time_s=None)
        self.assertEqual(personal_band(b[-1],b[:-1])['status'],'unavailable')

    def test_09_coast(self):
        f=FUEL
        a=CornerCosts()
        a.layout([dict(id='A',entry_pct=.1,apex_pct=.12,exit_pct=.14)],5000)
        for i in range(8):
         a.records['A'].append(dict(lap=i+1,clear=True,off=False,penalty=False,points=0,braking=True,coast=.5*(i%2),entry_speed=50,exit_speed=40,used=.23-.03*(i%2),time=10.+.1*(i%2),wet=1,temp=25,compound=0,fuel=f[i]))
        a.evaluate(dict(fuel_l=f[8],track_wetness=1,track_temp_c=25,tire_compound=0))
        self.assertEqual([row["cue"] for group in a.costs for row in group],["coast_half"])
        a.records['A'][4]['used']=.19
        a.evaluate(dict(fuel_l=f[8],track_wetness=1,track_temp_c=25,tire_compound=0))
        self.assertFalse(a.costs)

        a.records['A'][4]['used']=.23
        a.records['A'][-1]['fuel']=60.
        a.evaluate(dict(fuel_l=56.,track_wetness=1,track_temp_c=25,tire_compound=0))
        self.assertFalse(a.costs)

    def test_10_shared(self):
        for second in (True,False):
         z=CornerCosts()
         defs=[dict(id="A",entry_pct=.1,apex_pct=.12,exit_pct=.14),dict(id="B",entry_pct=.17,apex_pct=.19,exit_pct=.21)]
         z.layout(defs if second else defs[1:],5000)
         for i in range(6000):
          t=i/60
          z.observe(dict(session_time=t,distance_pct=(i+.25)/6000,fuel_l=75-t*.04,speed_mps=50,lap_number=1,on_track=True,is_replay=False,on_pit_road=False,incidents=0,track_surface=0 if .181<i/6000<.19 else 3,brake=0,throttle=1),True)
         self.assertEqual([v['off'] for v in z.records['B']],[True])

    def test_11_lap_boundary(self):
        for ep in (.94,.96):
         svc=DrivingLearningService()
         self.addCleanup(svc.close)
         seen=[]
         svc._submit=lambda job:seen.append(job[2])
         for i in range(2*6000+1):
          svc.ingest(dict(game='iracing'),dict(lap_number=1+i//6000,distance_pct=(i%6000+.25)/6000,session_time=i/60,on_track=True,is_replay=False),'run',[dict(id='C1',entry_pct=.89,apex_pct=.92,exit_pct=ep)],5000,i/60)
         self.assertEqual(seen,[1,2])

    def test_12_overlap(self):
        x=np.linspace(0,1,1001)
        g=dict(distance_pct=x,time_s=x*100,speed_kph=x*0+180)
        h=dict(g,time_s=x*100+np.clip((x-.8)*10,0,1))
        r=CornerAnalysis()._corner_phases(h,g,dict(entry_pct=.2,exit_pct=.3,reference=dict(brake_start_pct=.21,brake_release_pct=.23,throttle_first_pct=.25)),dict(entry_pct=.31,reference=dict(brake_start_pct=.299)))
        self.assertIsNone(r['straight_after'])

    def test_13_bias(self):
        from test_slip_pass_adapter import fixture, convert
        from dataclasses import replace
        for value, expected in [(55.98747,55.98747),(.56,None)]:
            telemetry,corners=fixture()
            telemetry.channels['dcBrakeBias'][:]=value
            telemetry.variables['dcBrakeBias']=replace(telemetry.variables['dcBrakeBias'],unit='')
            self.assertEqual(convert(telemetry,corners)['rows'][0]['controls']['bb'],expected)
            def frames():
                for i in range(401):
                    row=ir.sample(i)
                    row['slip_observation']['channel_units']['dcBrakeBias']=''
                    row['brake_bias']=value
                    yield row
            jobs,_,_=ir.feed(ir.producer(),frames())
            self.assertEqual(ir.analyze_live_pass(jobs[-1])['rows'][0]['controls']['bb'],expected)

    def test_14_repeat(self):
        laps=[1,2,1,2]
        rows=[dict(lap=l,sample_range=[i*100,i*100+99],time_s=6+i,conditions=dict(fuel_l=30-i*5)) for i,l in enumerate(laps)]
        observations=[dict(row,corner_id='C1',phase='drive',observed=True) for row in rows]
        summary=compact(dict(performance=dict(corners=[dict(id='C1',entry_pct=.2,exit_pct=.4)],
            corner_consistency=dict(corners=[dict(id='C1',passes=rows)]))),{},dict(observations=observations))
        import handling_traces as ht
        ch={k:np.ones(400) for k in ht.CORE}
        ch.update(SessionTime=np.arange(400)/60,LapDistPct=np.tile(np.arange(100)/100,4))
        a=NS(valid_laps=[NS(start_idx=i*100,end_idx=i*100+99,lap_number=l,lap_time_s=100+i) for i,l in enumerate(laps)],channels=ch,telemetry=NS(tick_rate=60,metadata={},channels=ch),track_length_m=2000)
        self.assertEqual([[obs['time_s'] for obs in r['observations']] for r in next(groups(a,summary,1))['passes']],[[6],[7],[8],[9]])
        self.assertEqual([(r["lap"],r["conditions"]["fuel_l"],r["measurement"]["time_s"]) for r in next(groups(a,summary,1))["passes"]],[(1,30,6),(2,25,7),(1,20,8),(2,15,9)])

    def test_15_io(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path=Path(folder.name)
        old=Path.open
        for name in ('driving','handling'):
         file=path/(name+'.json')
         def update(i):
          if name=='driving':DrivingHistory(file).update([passes()[i]])
          else:HandlingHistory(file).update(dict(car_path='a',track_path='b'),i,dict(corners=[dict(kind='under',phase='entry',apex_pct=.3,time_cost_s=.2)]))
         def guarded(self,mode='r',*args,**kwargs):
          if self==file and mode.startswith('r'):raise PermissionError("temporary read failure")
          return old(self,mode,*args,**kwargs)
         update(0)
         update(1)
         key='rows' if name=='driving' else 'files'
         before=json.loads(file.read_text(encoding='utf8'))[key]
         with patch.object(Path,'open',guarded):update(2)
         after=json.loads(file.read_text(encoding='utf8'))[key]
         with self.subTest(name=name): self.assertEqual(after,before)

    def test_16_coach(self):
        req=NS(setup_mode="EXPLORE",feedback_phase="ENTRY",feedback_symptom="UNDERSTEER",feedback_speed="LOW")
        r=setup_exploration_candidate(req,dict(diff_preload_nm=80),dict(status="MATCHED",observations=[dict(corner_id="C1")]),1,set())['candidate']
        a=build_closed_loop_coach(dict(laps=[dict(lap_time_s=100.,status='VALID')],setup_recommendation=dict(test_candidates=[r])),{}, {})
        with self.subTest("title"): self.assertIn(r["step_text"],a["next_run"]["title"])
        with self.subTest("pressure"): self.assertNotIn("+0.00",session_objective_items(NS(session_mode=SessionMode.ENDURANCE,pit_rule=None),dict(tires=dict(surface_temp_slope_c_per_lap=1.,hot_pressure_slope_kpa_per_lap=None)))[-1])
        for key in ("natural_variability_s","consistency_score","stdev_s"):
         with self.subTest(key=key): self.assertIsNone(a['natural_variability'][key])
