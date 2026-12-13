"""Real delivery/native contracts using source-shaped synthetic observations."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

from slip_hud_bridge import SlipHudBridge
from slip_practical import build_practical_feedback
from test_slip_practical import observations
from scripts.overlay_slip_live import NativeSlipLive


def publication(rows, *, kind='outcome', serial=1, generation=3):
    current = deepcopy(rows[-1])
    if kind == 'exit':
        current.update(observation_kind='exit', outcome_ready=False,
                       corner_complete=True, phase_complete=True, lap_valid_so_far=True)
        for key in ('time_s', 'time_error_s', 'end_speed', 'corrections', 'relifts', 'settling_s'):
            current['metrics'][key] = None
    return dict(run_id='live-run', generation=generation, serial=serial, kind=kind,
                rows=(current,) if kind == 'outcome' else (),
                exit_rows=(current,) if kind == 'exit' else (),
                history=tuple(rows[:-1]), exit_at=2000., corner_label='T1')


def view(rows, now=2001.1, **changes):
    safety = dict(practical_observed_at=now, practical_clear_s=5., practical_no_flags=True,
        practical_no_overlap=True, practical_no_question=True, practical_no_radio=True,
        practical_no_urgent=True, no_warning=True, quiet_inputs=True, outside_corner=True,
        quiet_s=1.1, since_corner_s=1.1, reference_covered=False, no_flags=False,
        no_question=False, no_radio=False, no_urgent=False)
    safety.update(changes)
    return dict(connected=True, run_id='live-run', _observed_at=now, _slip_safety=safety,
        _slip_generation=3, _slip_publication=publication(rows), studio_session='practice',
        snapshot=dict(on_track=True, on_pit_road=False, is_replay=False, session_flags=4,
                      lap_number=rows[-1]['lap'], session_time=now, speed_mps=50.))


def packet(rows, *, kind='outcome'):
    bridge=SlipHudBridge(practical=True, clock=lambda:2001.1)
    live=view(rows);live['_slip_publication']=publication(rows,kind=kind)
    slip=bridge.sync(live,dict(card=True,border=True))
    return dict(mode='live',visible=True,run_id='live-run',snapshot=live['snapshot'],
                studio=dict(slip=dict(card=True,border=True)),studio_session='practice',slip=slip)


class PracticalHudTests(unittest.TestCase):
    def setUp(self):
        self.now=2001.1
        self.bridge=SlipHudBridge(practical=True,clock=lambda:self.now)
        self.preferences=dict(card=True,border=True)

    def test_first_real_source_shaped_corner_displays_without_physical_or_reference_permission(self):
        rows=observations(1)
        active=self.bridge.sync(view(rows),self.preferences)['active']['presentation']
        self.assertEqual(active['reference_state'],'observation')
        self.assertFalse(active['checks']['origin_verified'])
        self.assertFalse(active['checks']['geometry_verified'])
        self.assertFalse(active['checks']['full_window'])
        self.assertFalse(active['learning_eligible'])
        self.assertFalse(active['replay_only'])
        self.assertIsNone(self.bridge.validation)

    def test_exit_border_requires_three_prior_and_has_no_outcome(self):
        for count in (1,2,3,4):
            with self.subTest(count=count):
                value=packet(observations(count),kind='exit')
                active=value['slip']['active']
                self.assertEqual(active is not None,count>=4)
                if active:
                    self.assertEqual(active['presentation']['kind'],'border')
                    self.assertIsNone(active['presentation']['delta_s'])
                    self.assertFalse(active['presentation']['outcome_ready'])

    def test_priority_and_stale_safety_cancel_without_reappearance(self):
        for key in ('practical_no_flags','practical_no_overlap','practical_no_question',
                    'practical_no_radio','practical_no_urgent','no_warning','quiet_inputs'):
            with self.subTest(key=key):
                self.setUp();rows=observations(1)
                self.assertIsNotNone(self.bridge.sync(view(rows),self.preferences)['active'])
                self.now+=.1
                self.assertIsNone(self.bridge.sync(view(rows,self.now,**{key:False}),self.preferences)['active'])
                self.now+=.1
                self.assertIsNone(self.bridge.sync(view(rows,self.now),self.preferences)['active'])
        self.setUp();rows=observations(1)
        live=view(rows,practical_observed_at=self.now-1.01)
        self.assertIsNone(self.bridge.sync(live,self.preferences)['active'])

    def test_waits_for_short_measured_clearance_and_expires_without_safe_window(self):
        rows=observations(1)
        self.assertIsNone(self.bridge.sync(view(rows,practical_clear_s=2.),self.preferences)['active'])
        self.now+=.3
        self.assertIsNotNone(self.bridge.sync(view(rows,self.now),self.preferences)['active'])
        self.setUp();self.bridge.sync(view(rows,practical_clear_s=None),self.preferences)
        self.now=2030.1
        self.assertIsNone(self.bridge.sync(view(rows,self.now),self.preferences)['active'])

    def test_card_immediately_uses_measured_two_to_three_second_window(self):
        for clear,duration in ((2.5,2.),(3.,2.5),(3.5,3.),(8.,3.)):
            with self.subTest(clear=clear):
                self.setUp();rows=observations(1)
                active=self.bridge.sync(view(rows,practical_clear_s=clear,
                    quiet_s=.5,since_corner_s=.5),self.preferences)['active']
                self.assertIsNotNone(active)
                self.assertAlmostEqual(active['presentation']['until']-self.now,duration)

    def test_card_waits_until_all_start_thresholds_are_satisfied(self):
        for key,value in (('practical_clear_s',2.499),('quiet_s',.499),('since_corner_s',.499)):
            with self.subTest(key=key):
                self.setUp();rows=observations(1)
                values=dict(practical_clear_s=2.5,quiet_s=.5,since_corner_s=.5)
                values[key]=value
                self.assertIsNone(self.bridge.sync(view(rows,**values),self.preferences)['active'])
                self.now+=.1
                active=self.bridge.sync(view(rows,self.now,practical_clear_s=2.5,
                    quiet_s=.5,since_corner_s=.5),self.preferences)['active']
                self.assertIsNotNone(active)
                self.assertAlmostEqual(active['presentation']['until'],self.now+2.)

    def test_card_survives_natural_clearance_countdown_without_deadline_extension(self):
        rows=observations(1);started=self.now
        active=self.bridge.sync(view(rows,practical_clear_s=2.5,
            quiet_s=.5,since_corner_s=.5),self.preferences)['active']
        self.assertIsNotNone(active)
        deadline=active['presentation']['until']
        for elapsed,clear in ((.25,2.25),(.5,2.),(1.,1.5),(1.5,5.),(1.75,.75)):
            self.now=started+elapsed
            active=self.bridge.sync(view(rows,self.now,practical_clear_s=clear,
                quiet_s=.5+elapsed,since_corner_s=.5+elapsed),self.preferences)['active']
            self.assertIsNotNone(active)
            self.assertEqual(active['presentation']['until'],deadline)
        self.now=deadline
        self.assertIsNone(self.bridge.sync(view(rows,self.now),self.preferences)['active'])
        self.now+=.1
        newer=view(rows,self.now);newer['_slip_publication']['serial']+=1
        self.assertIsNone(self.bridge.sync(newer,self.preferences)['active'])

    def test_exhausted_or_missing_active_clearance_and_corner_entry_cancel_permanently(self):
        for changes in (dict(practical_clear_s=.5),dict(practical_clear_s=None),
                        dict(outside_corner=False),dict(practical_observed_at=1990.)):
            with self.subTest(changes=changes):
                self.setUp();rows=observations(1)
                self.assertIsNotNone(self.bridge.sync(view(rows,practical_clear_s=2.5,
                    quiet_s=.5,since_corner_s=.5),self.preferences)['active'])
                self.now+=.2
                self.assertIsNone(self.bridge.sync(view(rows,self.now,**changes),self.preferences)['active'])
                self.now+=.1
                newer=view(rows,self.now);newer['_slip_publication']['serial']+=1
                self.assertIsNone(self.bridge.sync(newer,self.preferences)['active'])

    def test_measured_acceleration_does_not_flash_card_after_one_source_frame(self):
        # Stored-input C2 replay: clearance loses 0.000542 s more than wall
        # time in one frame. That prediction change must not cancel the card.
        rows=observations(1);started=self.now
        first=self.bridge.sync(view(rows,practical_clear_s=2.686562,
            quiet_s=.5,since_corner_s=.5),self.preferences)['active']
        self.assertIsNotNone(first)
        self.now=started+.033333
        active=self.bridge.sync(view(rows,self.now,practical_clear_s=2.652687,
            quiet_s=.533333,since_corner_s=.533333),self.preferences)['active']
        self.assertIsNotNone(active)
        self.assertEqual(active['presentation']['until'],first['presentation']['until'])

    def test_shortening_deadline_survives_json_display_patch_and_never_extends(self):
        import json
        from overlay_control import display_patch
        from scripts.overlay_commands import merge_display_patch
        class Hud:
            celebration_started=None
        rows=observations(1);started=self.now
        hud=Hud();hud.draw=Mock();native=NativeSlipLive(hud)
        previous=None
        for elapsed,clear,expected in ((0.,5.,3.),(.2,1.7,1.65),(.4,5.,1.65),(.8,.8,1.35)):
            self.now=started+elapsed
            live=view(rows,self.now,practical_clear_s=clear)
            slip=self.bridge.sync(live,self.preferences)
            self.assertIsNotNone(slip['active'])
            value=dict(mode='live',visible=True,run_id='live-run',snapshot=live['snapshot'],
                studio=dict(slip=self.preferences),studio_session='practice',slip=slip,
                points=[],comparison=None)
            if previous is None:
                wire=json.loads(json.dumps(value))
            else:
                wire=merge_display_patch(previous,json.loads(json.dumps(display_patch(previous,value))))
            native.receive(wire,100.+elapsed)
            self.assertTrue(native.card_active)
            self.assertNotIn('until',native.active)
            self.assertAlmostEqual(native.deadline,100.+expected)
            self.assertAlmostEqual(slip['active']['presentation']['until'],started+expected)
            previous=wire
        native.tick(native.deadline);native.commit()
        self.assertIsNone(native.active);hud.draw.assert_called_once()
        self.now=started+1.5
        newer=view(rows,self.now);newer['_slip_publication']['serial']+=1
        self.assertIsNone(self.bridge.sync(newer,self.preferences)['active'])

    def test_pending_same_corner_reentry_cancels_but_next_corner_keeps_prior_card(self):
        for entered,allowed in (('T1',False),('T2',True)):
            with self.subTest(entered=entered):
                self.setUp();rows=observations(1)
                self.assertIsNone(self.bridge.sync(view(rows,practical_clear_s=None),self.preferences)['active'])
                self.now+=.1
                self.assertIsNone(self.bridge.sync(view(rows,self.now,entered_corner=entered,
                    outside_corner=False),self.preferences)['active'])
                self.now+=.1
                active=self.bridge.sync(view(rows,self.now),self.preferences)['active']
                self.assertEqual(active is not None,allowed)
                if allowed:
                    self.assertEqual(active['presentation']['corner_label'],'T1')
                else:
                    self.now+=.1
                    newer=view(rows,self.now);newer['_slip_publication']['serial']+=1
                    self.assertIsNone(self.bridge.sync(newer,self.preferences)['active'])

    def test_pending_exit_border_then_most_recent_card_take_precedence(self):
        for with_border in (False,True):
            with self.subTest(with_border=with_border):
                self.setUp();rows=None
                kinds=('outcome','outcome','exit') if with_border else ('outcome','outcome')
                for index,kind in enumerate(kinds):
                    rows=observations(4)
                    for row in rows:
                        row['corner']='abc'[index]*64
                    self.now=2001.1+index*.05
                    live=view(rows,self.now,practical_clear_s=None)
                    live['_slip_publication']=publication(rows,kind=kind,serial=index+1)
                    live['_slip_publication'].update(exit_at=2000.+index*.1,corner_label=f'T{index+1}')
                    self.assertIsNone(self.bridge.sync(live,self.preferences)['active'])
                self.now=2001.3
                latest=view(rows,self.now);latest['_slip_publication']=None
                active=self.bridge.sync(latest,self.preferences)['active']
                self.assertIsNotNone(active)
                if with_border:
                    self.assertEqual(active['presentation']['kind'],'border')
                    self.assertEqual(active['presentation']['corner_label'],'T3')
                    self.now+=1.5
                    latest=view(rows,self.now);latest['_slip_publication']=None
                    active=self.bridge.sync(latest,self.preferences)['active']
                    self.assertIsNotNone(active)
                self.assertEqual(active['presentation']['kind'],'card')
                self.assertEqual(active['presentation']['corner_label'],'T2')

    def test_card_requires_two_seconds_before_maximum_age_and_never_reappears(self):
        for at,allowed in ((2027.5,True),(2028.,True),(2028.001,False),(2029.9,False),(2030.,False)):
            with self.subTest(at=at):
                self.setUp();rows=observations(1)
                self.bridge.sync(view(rows,practical_clear_s=None),self.preferences)
                self.now=at
                active=self.bridge.sync(view(rows,self.now),self.preferences)['active']
                self.assertEqual(active is not None,allowed)
                if active:
                    self.assertEqual(active['presentation']['until'],2030.)
                    self.assertGreaterEqual(active['presentation']['until']-self.now,2.)
                self.now=2030.1
                self.assertIsNone(self.bridge.sync(view(rows,self.now),self.preferences)['active'])
                self.now+=.1
                newer=view(rows,self.now);newer['_slip_publication']['serial']+=1
                newer['_slip_publication']['exit_at']=self.now
                self.assertIsNone(self.bridge.sync(newer,self.preferences)['active'])

    def test_first_late_publication_is_consumed_without_short_flash(self):
        rows=observations(1);self.now=2028.001
        self.assertIsNone(self.bridge.sync(view(rows,self.now),self.preferences)['active'])
        self.now+=.1
        newer=view(rows,self.now);newer['_slip_publication']['serial']+=1
        newer['_slip_publication']['exit_at']=self.now
        self.assertIsNone(self.bridge.sync(newer,self.preferences)['active'])

    def test_exit_border_continues_during_natural_clearance_countdown(self):
        rows=observations(4);started=self.now
        for elapsed in (0.,.5,1.,1.4):
            self.now=started+elapsed
            live=view(rows,self.now,practical_clear_s=2.-elapsed)
            live['_slip_publication']=publication(rows,kind='exit')
            active=self.bridge.sync(live,self.preferences)['active']
            self.assertIsNotNone(active)
            self.assertEqual(active['presentation']['kind'],'border')
            self.assertEqual(active['presentation']['until'],started+1.5)
        self.now=started+1.5
        live=view(rows,self.now);live['_slip_publication']=publication(rows,kind='exit')
        self.assertIsNone(self.bridge.sync(live,self.preferences)['active'])

    def test_native_uses_short_card_deadline_without_reappearance(self):
        class Hud:
            celebration_started=None
        for clear,duration in ((2.5,2.),(3.,2.5)):
            with self.subTest(clear=clear):
                self.setUp();rows=observations(1)
                hud=Hud();hud.draw=Mock();native=NativeSlipLive(hud)
                live=view(rows,practical_clear_s=clear,quiet_s=.5,since_corner_s=.5)
                slip=self.bridge.sync(live,self.preferences)
                value=dict(mode='live',visible=True,run_id='live-run',snapshot=live['snapshot'],
                    studio=dict(slip=self.preferences),studio_session='practice',slip=slip)
                native.receive(value,100.)
                self.assertTrue(native.card_active)
                self.assertEqual(native.deadline,100.+duration)
                value['slip']['sequence']+=1;native.receive(value,101.)
                self.assertEqual(native.deadline,100.+duration)
                native.tick(100.+duration);native.commit()
                self.assertIsNone(native.active);hud.draw.assert_called_once()
                value['slip']['sequence']+=1;native.receive(value,100.+duration+.1)
                self.assertIsNone(native.active)

    def test_invalidation_of_current_or_reference_cancels_active(self):
        for reference in (False,True):
            self.setUp();rows=observations(4);live=view(rows)
            self.assertIsNotNone(self.bridge.sync(live,self.preferences)['active'])
            row=rows[0] if reference else rows[-1]
            live['_slip_invalidated']=('live-run',3,((row['session'],row['lap']),))
            self.assertIsNone(self.bridge.sync(live,self.preferences)['active'])
            live.pop('_slip_invalidated')
            self.assertIsNone(self.bridge.sync(live,self.preferences)['active'])

    def test_invalidation_read_after_publication_blocks_first_offer_and_later_serial(self):
        # live_views reads publication before its independent invalidation
        # snapshot. Invalidation can win between those two owner reads.
        for reference in (False,True):
            self.setUp();rows=observations(4);live=view(rows)
            row=rows[0] if reference else rows[-1]
            live['_slip_invalidated']=('live-run',3,((row['session'],row['lap']),))
            self.assertIsNone(self.bridge.sync(live,self.preferences)['active'])
            live.pop('_slip_invalidated')
            live['_slip_publication']['serial']+=1
            self.assertIsNone(self.bridge.sync(live,self.preferences)['active'])

    def test_source_generation_regression_and_run_change(self):
        rows=observations(1);live=view(rows)
        self.bridge.sync(live,self.preferences)
        old=deepcopy(live);old['_slip_generation']=2;old['_slip_publication']['generation']=2
        self.assertIsNone(self.bridge.sync(old,self.preferences)['active'])
        self.assertIsNone(self.bridge.sync(live,self.preferences)['active'])
        self.assertEqual(self.bridge.blocked_run,'live-run')
        new=deepcopy(live);new['run_id']='another-run';new['_slip_generation']=1
        new['_slip_publication']=None
        self.bridge.sync(new,self.preferences)
        self.assertEqual(self.bridge.source_generation,1)

    def test_direct_offer_and_sample_or_file_publications_do_not_authorize_practical_output(self):
        rows=observations(1);self.bridge.sync(view(rows),dict(card=False,border=False))
        self.assertFalse(self.bridge.offer_pass(rows[-1],[],run_id='live-run',epoch=self.bridge.epoch,exit_at=2000.))
        for source in ('IRACING_IBT','SYNTHETIC','LMU_PYTHON'):
            self.setUp();changed=deepcopy(rows);changed[-1]['source']=source
            self.assertIsNone(self.bridge.sync(view(changed),self.preferences)['active'])

    def test_old_publication_and_other_game_do_not_open_new_display(self):
        rows=observations(1);live=view(rows)
        live['_slip_publication']['serial']=9
        self.bridge.sync(live,self.preferences)
        self.now+=.1
        self.bridge.sync(view(rows,self.now,practical_no_radio=False),self.preferences)
        old=view(rows,self.now)
        old['_slip_publication']['rows'][0]['corner']='a'*64
        self.assertIsNone(self.bridge.sync(old,self.preferences)['active'])
        self.assertEqual(self.bridge.last_offer_reason,'STALE_PUBLICATION')
        self.setUp();other=view(rows);other['identity']=dict(game='lmu')
        self.assertIsNone(self.bridge.sync(other,self.preferences)['active'])
        self.assertTrue(self.bridge.status()['source_supported'])
        self.assertEqual(self.bridge.last_offer_reason,'SOURCE_PAIR_MISMATCH')
        for key in ('sample','replay_only'):
            self.setUp();changed=deepcopy(rows);changed[-1][key]=True
            self.assertIsNone(self.bridge.sync(view(changed),self.preferences)['active'])

    def test_native_expiry_duplicate_and_malformed_source_restore(self):
        class Hud:
            celebration_started=None
        hud=Hud();hud.draw=Mock();native=NativeSlipLive(hud)
        value=packet(observations(1));native.receive(value,100.)
        self.assertTrue(native.card_active)
        for at in (100.5,101.,101.5,102.,102.5):
            value['slip']['sequence']+=1;native.receive(value,at)
            self.assertEqual(native.deadline,103.)
        native.tick(103.);native.commit()
        self.assertIsNone(native.active);hud.draw.assert_called_once()
        value['slip']['sequence']+=1;native.receive(value,103.1)
        self.assertIsNone(native.active)
        for source in ('SYNTHETIC','IRACING_IBT'):
            native=NativeSlipLive(hud);bad=deepcopy(value)
            bad['slip']['active']['presentation']['source']=source
            native.receive(bad,100.);self.assertIsNone(native.active)


@unittest.skipUnless(sys.platform=='win32','Native text metrics')
class PracticalNativeCanvasTests(unittest.TestCase):
    def test_native_time_meaning_units_missing_values_and_text_fit(self):
        from overlay_studio import normalize
        from scripts.overlay_preview import PreviewHud,sample_packet
        cases = ((-.12,'0.12초 빨라짐'),(.12,'0.12초 느려짐'),
                 (.02,'차이 작음'),(None,'시간 비교 자료 없음'))
        for delta,expected in cases:
            config=normalize({},'iracing');config['slip']=dict(card=True,border=True)
            initial=sample_packet(config,'practice','after','personal','iracing')
            hud=PreviewHud(initial,dict(width=100,height=100,content_opacity=100),1.)
            try:
                rows=observations(4)
                for row in rows:
                    row['phase']='exit';row['metrics']['time_s']=10.
                    row['metrics']['end_speed']=45.;row['metrics']['corrections']=0
                    row['metrics']['relifts']=None
                rows[-1]['metrics']['time_s']=None if delta is None else 10.+delta
                rows[-1]['metrics']['end_speed']=45.+1.2/3.6
                rows[-1]['metrics']['corrections']=2
                hud.draw();native=NativeSlipLive(hud)
                native.receive(packet(rows),100.);native.paint()
                text_items=[item for item in hud.canvas.find_withtag('slip') if hud.canvas.type(item)=='text']
                rendered='\n'.join(hud.canvas.itemcget(item,'text') for item in text_items)
                self.assertIn(expected,rendered)
                self.assertIn('구간 끝 속도 +1.2km/h · 조향 수정 +2회',rendered)
                self.assertNotIn('재리프트',rendered)
                self.assertNotIn('0.3초',rendered)
                bounds=[hud.canvas.bbox(item) for item in text_items]
                self.assertTrue(all(box[0]>=0 and box[2]<=hud.x(390) and box[3]<=hud.y(129) for box in bounds))
                self.assertTrue(all(first[3]<=second[1] for first,second in zip(bounds,bounds[1:])))
            finally:
                hud.fonts.clear()
                hud.root.destroy()

    def test_brake_difference_is_percentage_points_and_partial_metric_count_is_visible(self):
        from scripts.overlay_slip import _practical_metrics
        rows=observations(4)
        for row in rows:row['phase']='entry'
        rows[-1]['metrics']['brake_at_turnin']=.07
        for row in rows[:2]:row['metrics']['entry_speed']=None
        rows[-1]['metrics']['entry_speed']=41.
        active=packet(rows)['slip']['active']['presentation']
        detail=_practical_metrics(active)
        self.assertIn('턴인 제동 -3.0%p',detail)
        self.assertIn('진입 속도 +3.6km/h (1회 기준)',detail)

    def test_native_card_border_and_base_restoration_with_actual_canvas(self):
        from overlay_studio import normalize
        from scripts.overlay_preview import PreviewHud,sample_packet,canvas_svg
        from scripts.overlay_slip import draw_slip
        for kind,count in (('outcome',1),('outcome',2),('outcome',4),('exit',4)):
            config=normalize({},'iracing');config['slip']=dict(card=True,border=True)
            config['modes']['practice']='inputs'
            initial=sample_packet(config,'practice','after','personal','iracing')
            hud=PreviewHud(initial,dict(width=100,height=100,content_opacity=100),1.)
            try:
                hud.draw();baseline=canvas_svg(hud,hud.canvas)[0]
                native=NativeSlipLive(hud);wire=packet(observations(count),kind=kind)
                native.receive(wire,100.);self.assertIsNotNone(native.active)
                native.paint();painted=canvas_svg(hud,hud.canvas)[0]
                if kind=='outcome':
                    self.assertIn('현재 추정 관측',painted)
                    self.assertNotIn('내 빠른 통과',painted)
                else:
                    lines=[item for item in hud.canvas.find_withtag('slip') if hud.canvas.type(item)=='line']
                    self.assertEqual(len(lines),1)
                    points=hud.canvas.coords(lines[0]);self.assertEqual(points[:2],points[-2:])
                self.assertFalse(draw_slip(hud,native.active))
                native.tick(104.);hud.draw();native.paint()
                self.assertEqual(canvas_svg(hud,hud.canvas)[0],baseline)
            finally:
                hud.fonts.clear()
                hud.root.destroy()


if __name__=='__main__':unittest.main()
