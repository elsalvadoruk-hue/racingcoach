"""Synthetic races only: no SDK, personal database, credentials or cloud calls."""
import asyncio
import base64
from collections import deque
import copy
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from live_telemetry import LiveTelemetry
from race_engineer import RaceEngineer, ROLES, choose_role, role_voice, read_race, measured_answer
from voice_coach import VoiceCoach, ReportRequest, Utterance, register_voice_routes
from voice_notes import VoiceNoteStore, recording_key, review_notes
from voice_context import recent_conversation


def race_fixture():
    def car(idx, position, distance, pace, class_id=10):
        return {'idx': idx, 'name': f'Driver {idx}', 'class_id': class_id, 'position': position,
                'class_position': position, 'lap_completed': 3, 'distance_pct': distance,
                'last_lap_s': pace, 'on_pit_road': False, 'track_surface': 3}
    return {'session_type': 'Race', 'state': 4, 'flags': 0, 'total_laps': 10,
            'time_remaining_s': None, 'player_idx': 1, 'tank_capacity_l': 30,
            'cars': [car(0, 1, .8, 99), car(1, 2, .5, 100), car(2, 3, .48, 98)]}


class RaceTests(unittest.TestCase):
    def setUp(self):
        self.race = race_fixture()
        self.wall = RaceEngineer()
        self.wall.ingest(self.race, 'run', 100)
        self.wall.paces = {0: deque([99, 99, 99]), 1: deque([100, 100, 100]), 2: deque([98, 98, 98])}
        self.snapshot = {'session_time': 100, 'run_id': 'run', 'lap_number': 4, 'distance_pct': .5,
                         'fuel_l': 10, 'speed_mps': 50, 'brake': 0, 'steering_rad': 0, 'on_pit_road': False}

    def view(self, **kwargs):
        return self.wall.view(self.snapshot, 2, 3, **kwargs)

    def test_hud_skips_only_the_class_table_and_rechecks_order(self):
        self.snapshot.update(class_position=2, lap_completed=3, track_surface=3,
                             is_replay=False, on_track=True)
        for game in ('iracing', 'lmu'):
            self.race['game'] = game
            for front, rear in ((.8, .48), (.5, .5), (.1, .51), (None, .1), (.8, .48)):
                self.race['cars'][0]['distance_pct'] = front
                self.race['cars'][2]['distance_pct'] = rear
                expected = self.view(pit_loss_s=24.)
                self.assertEqual(len(expected.pop('class_cars')), 3)
                slim = self.view(pit_loss_s=24., include_class_cars=False)
                self.assertEqual(slim.pop('class_cars'), [])
                self.assertEqual(expected, slim)
                if game == 'iracing' and front == .1:
                    self.assertIsNone(slim['ahead'])
                if front == .8:
                    self.assertEqual(slim['ahead']['idx'], 0)
                    self.assertEqual(slim['behind']['idx'], 2)

    def test_actual_race_fuel_and_reserve(self):
        view = self.view()
        self.assertEqual(view['remaining_laps'], 6.5)
        self.assertEqual(view['fuel_to_add_l'], 4)
        self.assertIn('4.0', measured_answer('strategy', '연료 끝까지 돼?', view))
        self.assertEqual(self.view(reserve_laps=1)['fuel_to_add_l'], 5)
        self.race['tank_capacity_l'] = 12
        self.assertFalse(self.view()['multiple_stops_needed'])

    def test_timed_race_includes_leader_and_final_player_crossing(self):
        self.race.update(total_laps=None, time_remaining_s=120)
        view = self.view()
        self.assertEqual(view['finish_method'], 'TIMED_ESTIMATE')
        self.assertEqual(view['remaining_laps'], 2.5)
        self.assertIsNone(self.wall.view(self.snapshot, 2, 3)['rejoin_class_position_estimate'])
        self.wall.paces.pop(0)
        self.assertIsNone(self.view()['remaining_laps'])

    def test_lapped_driver_finishes_after_overall_leader(self):
        self.race['cars'][0]['lap_completed'] = 8
        view = self.view()
        self.assertEqual(view['finish_method'], 'LEADER_FINISH_ESTIMATE')
        self.assertEqual(view['remaining_laps'], 1.5)

    def test_class_neighbors_and_distance_estimate(self):
        view = self.view()
        self.assertEqual(view['behind']['idx'], 2)
        self.assertEqual(view['behind']['gap_estimate_s'], 2)
        self.assertEqual(view['behind']['pace_advantage_s'], 2)
        self.race['cars'][2]['class_id'] = 20
        self.assertIsNone(self.view()['behind'])

    def test_rejoin_requires_configured_total_loss_and_all_rival_paces(self):
        self.assertIsNone(self.view()['rejoin_class_position_estimate'])
        self.assertEqual(self.view(pit_loss_s=25)['rejoin_class_position_estimate'], 3)
        self.wall.paces.pop(2)
        self.assertIsNone(self.view(pit_loss_s=25)['rejoin_class_position_estimate'])

    def test_missing_fuel_or_finish_information_never_invents_strategy(self):
        self.assertIsNone(self.wall.view(self.snapshot)['fuel_to_add_l'])
        self.race.update(total_laps=None, time_remaining_s=1e9)
        self.assertIsNone(self.view()['remaining_laps'])
        self.snapshot['fuel_l'] = None
        self.assertIsNone(self.view()['fuel_laps'])

    def test_practice_grid_and_finished_session_disable_race_reports(self):
        for session, state in [('Practice', 4), ('Race', 3), ('Race', 6)]:
            self.race.update(session_type=session, state=state)
            view = self.view()
            self.assertFalse(view['active'])
            self.assertEqual(self.wall.candidates(view, self.snapshot, {'snapshot': self.snapshot}), [])

    def test_pit_laps_missing_intervals_and_session_changes_do_not_supply_pace(self):
        wall = RaceEngineer()
        race = copy.deepcopy(self.race)
        wall.ingest(race, 'a', 1)
        race = copy.deepcopy(race); race['cars'][1]['on_pit_road'] = True
        wall.ingest(race, 'a', 2)
        race = copy.deepcopy(race); race['cars'][1]['on_pit_road'] = False
        wall.ingest(race, 'a', 3)
        race = copy.deepcopy(race); race['cars'][1]['lap_completed'] += 1
        wall.ingest(race, 'a', 4)
        self.assertNotIn(1, wall.paces)
        race = copy.deepcopy(race); race['cars'][1]['lap_completed'] += 1
        race['cars'][1]['last_lap_s'] = 101
        wall.ingest(race, 'a', 5)
        self.assertEqual(list(wall.paces[1]), [101])
        race = copy.deepcopy(race); race['cars'][1]['lap_completed'] += 1
        wall.ingest(race, 'a', 50)
        self.assertEqual(list(wall.paces[1]), [101])
        wall.ingest(race, 'b', 1)
        self.assertEqual(wall.paces, {})

    def test_priorities_corner_deferral_duplicate_suppression_and_off(self):
        self.wall.SAVE_LIMIT_PCT = 30   # a shortage the driver is told he could save
        reports = self.wall.candidates(self.view(), self.snapshot, {'snapshot': self.snapshot})
        self.assertEqual(reports[0]['engineer'], 'strategy')
        selected = self.wall.select(reports, self.snapshot, 'important')
        self.assertEqual(selected['key'], 'fuel_short')
        self.wall.delivered(selected, 100)
        self.assertIsNone(self.wall.select(reports, {**self.snapshot, 'session_time': 101}, 'all'))
        self.assertIsNone(self.wall.select(reports, {**self.snapshot, 'session_time': 130, 'brake': .5}, 'important'))
        self.assertIsNone(self.wall.select(reports, self.snapshot, 'off'))
        self.snapshot['fuel_l'] = 1
        urgent = self.wall.candidates(self.view(), self.snapshot, {'snapshot': self.snapshot})
        self.assertEqual(self.wall.select(urgent, {**self.snapshot, 'session_time': 106, 'brake': .5}, 'important')['key'], 'fuel_critical')

    def test_voice_roles_and_follow_up(self):
        self.assertEqual(choose_role('앞차랑 간격 얼마야?'), 'race')
        self.assertEqual(choose_role('끝까지 갈 수 있어?'), 'strategy')
        self.assertEqual(choose_role('몇 리터 넣어?'), 'strategy')
        self.assertEqual(choose_role('왜 그래?', [{'engineer': 'race'}]), 'race')
        self.assertEqual(choose_role('이 코너에서 앞이 밀려'), 'coach')
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(len({role_voice(k) for k in ROLES}), 3)

    def test_optional_sdk_metadata_and_missing_arrays(self):
        sdk = {'DriverInfo': {'DriverCarIdx': 1, 'Drivers': [{'CarIdx': 1, 'CarClassID': 10}]}}
        result = read_race(sdk, [], 0)
        self.assertIsNone(result['session_type'])
        self.assertIsNone(result['cars'][0]['last_lap_s'])
        self.assertIsNone(result['cars'][0]['on_pit_road'])

    def test_sporting_rules_read_from_weekend_asset_tag(self):
        weekend = {'AltAssetTag': 'NoAbsTc', 'DCRuleSet': 'None'}
        driver = {'CarIdx': 0, 'CarPath': 'mercedesamgevogt3'}
        sdk = {'WeekendInfo': weekend, 'DriverInfo': {'DriverCarIdx': 0, 'Drivers': [driver]}}
        self.assertEqual(read_race(sdk, [], 0)['car_rule_set'], 'NOABSTC')
        driver['CarPath'] = 'unknown'
        self.assertEqual(read_race(sdk, [], 0)['car_rule_set'], '')
        self.assertEqual(read_race({}, [], 0)['car_rule_set'], '')

    def test_explicit_blank_is_a_rule_only_with_stable_irsdk_source_evidence(self):
        from game_sdk import AutoGameSdk
        class Sim(dict):
            game='iracing'
            is_connected=is_initialized=True
            session_info_update=last_session_info_update=7
            parse_yaml_async=False
            binary=b'WeekendInfo:\n Encoding: UTF-8\n AltAssetTag: \n TrackID: 1'
            def _get_session_info_binary(self,key):
                if key!='WeekendInfo': raise AssertionError(key)
                return self.binary
        active=Sim(WeekendInfo=dict(AltAssetTag=None),SessionInfo={},LmuScoringHeld=False,
                   DriverInfo=dict(DriverCarIdx=0,Drivers=[dict(CarIdx=0,CarPath='bmwm4gt3')]))
        sdk=AutoGameSdk([])
        sdk.active=active
        result=read_race(sdk,[],0)
        self.assertTrue(result['car_rule_set_known'])
        self.assertEqual(result['car_rule_set'],'')
        self.assertIsNone(active['WeekendInfo']['AltAssetTag'])
        for binary in (None,b'',b'WeekendInfo:\n TrackID: 1',b'WeekendInfo:\n AltAssetTag: null',
                       b'WeekendInfo:\n AltAssetTag: ~',b'WeekendInfo:\n AltAssetTag: NOABSTC',
                       b'WeekendInfo:\n  AltAssetTag: ',Sim.binary+b'\n AltAssetTag: NOTC'):
            active.binary=binary
            self.assertFalse(read_race(sdk,[],0)['car_rule_set_known'])
        active.binary=Sim.binary
        for attribute,value in (('session_info_update',8),('is_connected',False),('parse_yaml_async',True),
                                ('game','lmu'),('is_initialized',False)):
            with patch.object(active,attribute,value):
                self.assertFalse(read_race(sdk,[],0)['car_rule_set_known'])
        with patch.object(active,'_get_session_info_binary',side_effect=ValueError()):
            self.assertFalse(read_race(sdk,[],0)['car_rule_set_known'])
        def refresh(key):
            active.session_info_update += 1
            return Sim.binary
        with patch.object(active,'_get_session_info_binary',side_effect=refresh):
            self.assertFalse(read_race(sdk,[],0)['car_rule_set_known'])
        active.session_info_update=7
        active['WeekendInfo'].clear()
        self.assertFalse(read_race(sdk,[],0)['car_rule_set_known'])

    def test_each_driver_brings_a_rating_and_the_pace_car_none(self):
        sdk = {'DriverInfo': {'DriverCarIdx': 1, 'Drivers': [
            {'CarIdx': 0, 'CarIsPaceCar': 1, 'IRating': 0}, {'CarIdx': 1, 'CarClassID': 10, 'IRating': 2412},
            {'CarIdx': 2, 'CarClassID': 10, 'IRating': 1350}, {'CarIdx': 3, 'CarClassID': 10}]}}
        self.assertEqual([car['irating'] for car in read_race(sdk, [], 0)['cars']], [None, 2412., 1350., None])


class PitWallIntegrationTests(unittest.TestCase):
    def current_decision(self, key, **overrides):
        """Real inert candidate creation supplies owner/UUID/current source proof."""
        self.sample.update(game='iracing',session_state=4,lap_completed=9 if key=='last_lap' else 3,
                           session_flags=2 if key=='last_lap' else 0)
        self.sample['session_time'] += .01
        self.race.update(game='iracing',position_source='OBSERVED',position_age_s=0.,
                         sample_time=self.sample['session_time'],scoring_sample_time=self.sample['session_time'])
        own=next(car for car in self.race['cars'] if car['idx']==1)
        own.update(lap_completed=self.sample['lap_completed'])
        self.sample.update(class_position=own['class_position'],position=own['position'])
        if key=='last_lap':
            self.sample['lap_number']=10
            for car in self.race['cars']: car['lap_completed']=9
        if key=='class_traffic' and not any(car['idx']==5 for car in self.race['cars']):
            self.race['cars'].append(dict(idx=5,class_id=20,class_position=1,position=4,lap_completed=3,
                distance_pct=.49,last_lap_s=99.,on_pit_road=False,track_surface=3))
        if key=='battle_ahead':
            self.race['cars'][0]['distance_pct']=.52
        self.live.ingest(self.live.identity,self.sample,self.race)
        wall=self.live.pit_wall
        wall.paces={0:deque([99.]*3),1:deque([100.]*3),2:deque([98.]*3)}
        snapshot=self.live.context()['snapshot']
        if key=='battle_ahead':
            wall.gap_history[(0,'ahead',2,1,10)]=deque([
                {'lap':lap,'at':snapshot['session_time']-3+lap,'gap_s':3.5-.5*lap} for lap in (1,2,3)])
        view=wall.view(snapshot,2.,3)
        if key=='battle_ahead':
            rival=view['ahead']
            self.assertIsNotNone(rival)
            self.assertTrue(rival['gap_evidence_valid'])
            self.assertEqual(rival['gap_change_s_per_lap'],-.5)
        if key=='last_lap':
            # Explicit counted race distance, player on its own final lap.
            self.assertEqual(snapshot['lap_completed'],9)
            self.assertEqual(view['finish_crossing_lap'],10)
            self.assertFalse(view['finish_may_extend'])
        decisions=RaceEngineer.candidates(wall,view,snapshot,{'snapshot':snapshot})
        self.assertIn(key,[item['key'] for item in decisions],(view,snapshot))
        decision=next(item for item in decisions if item['key']==key)
        decision.update(overrides)
        self.assertEqual(wall.report_validity(decision,snapshot)['status'],'CURRENT')
        return decision

    def test_class_traffic_shares_only_heard_car_and_direction_across_both_channels(self):
        radio = self.live.radio
        radio.run_id = self.live.run_id
        decision = self.current_decision('class_traffic', token='5', class_notice=(5, 'behind'), priority=2,
                        cooldown=120, engineer='race', text='뒤에 다른 클래스 차량이 있습니다.',
                        speech_key='class_traffic_behind')
        # A text-only ACK releases the report without silencing the spotter.
        with patch.object(self.live.pit_wall, 'candidates', return_value=[decision]):
            report = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
            self.coach.acknowledge_report(report['note']['id'])
            self.assertFalse(radio.class_notice_recent(5, 'behind', 100))
            self.live.pit_wall.reported.clear()
            self.live.pit_wall.last_report = -100
            report = asyncio.run(self.coach.report(ReportRequest()))['report']
            self.assertTrue(report['audio_base64'])
            self.coach.acknowledge_report(report['note']['id'], audio_completed=True)
            self.assertTrue(radio.class_notice_recent(5, 'behind', 102))
            self.assertFalse(radio.class_notice_recent(5, 'ahead', 102))
            self.assertFalse(radio.class_notice_recent(6, 'behind', 102))

        event = radio.emit('catch_train', 101, '두 대 접근')
        radio.track_delivery(event, class_notice=((5, 6), 'behind'))
        for outcome, dropped in [('interrupted', 0), ('muted', 0), ('completed', 1)]:
            radio.delivery(event['id'], outcome, dropped_parts=dropped, session_time=111)
            self.assertFalse(radio.class_notice_recent(6, 'behind', 111))
        radio.delivery(event['id'], 'completed', session_time=111)
        candidates = [{**decision, 'class_notice': (idx, 'behind')} for idx in (5, 6, 7)]
        self.assertEqual(self.coach.available_reports(candidates, ReportRequest(), radio.run_id, 122), candidates[2:])
        self.assertEqual(self.coach.available_reports(candidates, ReportRequest(), radio.run_id, 124), candidates)

    def test_prepared_report_cache_is_bounded_and_does_not_cross_runs(self):
        decision = self.current_decision('last_lap', token='lap-4', text='마지막 랩입니다.',
                        engineer='race', priority=3, cooldown=1000)
        with patch.object(self.live.pit_wall, 'candidates') as candidates:
            for index in range(10):
                candidates.return_value = [{**decision, 'token': str(index), 'text': f'상황 보고 {index}'}]
                old = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
            self.assertEqual(len(self.coach.prepared_reports), 8)
            self.live.ingest({'track_id': '99', 'car_id': '2'}, {**self.sample, 'session_time': 1}, self.race)
            self.sample['session_time']=1.
            candidates.return_value=[self.current_decision('last_lap')]
            current = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
            self.assertNotEqual(old['note']['id'], current['note']['id'])
            self.assertEqual(len(self.coach.prepared_reports), 1)
            self.assertFalse(self.coach.acknowledge_report(old['note']['id'])['accepted'])

    def test_undelivered_decision_is_reused_after_long_wait_and_workload_gap(self):
        decision = self.current_decision('last_lap', token='lap-4', text='마지막 랩입니다.',
                        engineer='race', priority=3, cooldown=1000)
        with patch.object(self.live.pit_wall, 'candidates', return_value=[decision]) as candidates:
            first = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
            previous=0
            for elapsed in (20, 60, 300, 453):
                # Polls may be far apart while the scoring source stays current.
                # A real source gap would revoke the original owner instead.
                for second in range(previous+1,elapsed+1):
                    race={**self.race,'sample_time':100.+second,'scoring_sample_time':100.+second}
                    self.live.ingest(self.live.identity,{**self.sample,'session_time':100.+second},race)
                previous=elapsed
                candidates.return_value = []
                self.assertIsNone(asyncio.run(self.coach.report(ReportRequest(speak=False)))['report'])
                candidates.return_value = [decision]
                again = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
                self.assertEqual(first['note']['id'], again['note']['id'])
            self.assertEqual(len(self.store.list()), 1)
            self.assertEqual(again['note']['context']['report_delivery'], 'PREPARED')
            self.assertTrue(self.coach.acknowledge_report(first['note']['id'])['accepted'])
            self.assertIsNone(asyncio.run(self.coach.report(ReportRequest(speak=False)))['report'])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.store = VoiceNoteStore(Path(self.temp.name) / 'voice.sqlite3')
        self.live = LiveTelemetry(clock=lambda: 1000)
        self.sample = {'session_time': 100., 'session_num': 0, 'lap_number': 4, 'distance_pct': .5,
                       'speed_mps': 50., 'fuel_l': 10., 'brake': 0., 'steering_rad': 0., 'on_track': True,
                       'on_pit_road': False, 'is_replay': False}
        self.race = race_fixture()
        self.live.ingest({'track_id': '1', 'car_id': '2'}, self.sample, self.race)
        self.live.fuel_history.extend([2, 2, 2])
        self.live.pit_wall.paces = {0: deque([99, 99, 99]), 1: deque([100, 100, 100]), 2: deque([98, 98, 98])}
        self.speech = MagicMock(); self.speech.synthesize.return_value = base64.b64encode(b'ID3' + b'x' * 500).decode()
        audio_env = patch.dict('os.environ', {'IRACING_RADIO_AUDIO_DIR': ''})
        audio_env.start(); self.addCleanup(audio_env.stop)
        self.coach = VoiceCoach(self.live, self.store, speech=self.speech)
        self.addCleanup(self.coach.audio_preparation.close)

    def test_questions_auto_route_and_use_distinct_synthesis(self):
        for text, role in [('뒤차가 더 빨라?', 'race'), ('끝까지 연료 돼?', 'strategy'), ('이 코너가 어려워', 'coach')]:
            result = asyncio.run(self.coach.utterance(Utterance(text=text)))
            self.assertEqual(result['note']['context']['engineer'], role)
            if role != 'coach':
                self.assertEqual(self.speech.synthesize.call_args.kwargs['role'], role)
                self.assertEqual(result['note']['reply_source'], 'MEASURED')

    def test_unsolicited_report_is_persisted_once_without_llm(self):
        report = asyncio.run(self.coach.report(ReportRequest()))
        self.assertEqual(report['report']['engineer'], 'strategy')
        self.assertEqual(report['report']['note']['source'], 'AUTO_REPORT')
        self.assertEqual(self.speech.synthesize.call_args.kwargs['role'], 'strategy')
        again = asyncio.run(self.coach.report(ReportRequest()))
        self.assertEqual(again['report']['note']['id'], report['report']['note']['id'])
        self.speech.synthesize.assert_called_once()
        self.assertTrue(self.coach.acknowledge_report(report['report']['note']['id'])['accepted'])
        self.assertIsNone(asyncio.run(self.coach.report(ReportRequest()))['report'])
        self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(recent_conversation(self.store, self.live.context()), [])

    def test_individual_choices_filter_reports_and_do_not_keep_the_old_priority_gate(self):
        first = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
        key = first['note']['context']['report_key']
        from voice_alerts import IDS
        choices = dict.fromkeys(IDS['pitwall'], False)
        self.assertIsNone(asyncio.run(self.coach.report(ReportRequest(alerts=choices, speak=False)))['report'])
        self.assertIsNone(self.coach.pending_report)
        # A normal report explicitly enabled must pass even if an old client retained "important".
        report = self.current_decision('battle_ahead', token='synthetic', text='합성 간격 안내', spoken_text='합성 간격 안내',
                      speech_text='합성 간격 안내', engineer='race', priority=1, cooldown=1)
        with patch.object(self.live.pit_wall, 'candidates', return_value=[report]):
            selected = asyncio.run(self.coach.report(ReportRequest(level='important', alerts={'battle': True}, speak=False)))['report']
        self.assertEqual('battle_ahead', selected['note']['context']['report_key'])
        self.assertNotEqual(key, 'battle_ahead')
        with patch.object(self.live.pit_wall, 'candidates', return_value=[self.current_decision('class_traffic')]):
            selected = asyncio.run(self.coach.report(ReportRequest(level='important', alerts={'class_traffic': True}, basic_spotter=True, speak=False)))['report']
        self.assertEqual('class_traffic', selected['note']['context']['report_key'])
        self.speech.synthesize.assert_not_called()

    def test_text_only_off_and_busy_do_not_call_cloud(self):
        self.assertIsNone(asyncio.run(self.coach.report(ReportRequest(level='off')))['report'])
        result = asyncio.run(self.coach.report(ReportRequest(speak=False)))
        self.assertIsNotNone(result['report'])
        self.speech.synthesize.assert_not_called()
        async def busy():
            async with self.coach.cloud_lock:
                self.assertIsNone((await self.coach.report(ReportRequest()))['report'])
        asyncio.run(busy())

    def test_a_report_already_on_disk_is_not_held_back_by_a_question(self):
        # A question (speech -> AI -> speech) holds the cloud lock for several seconds. A report whose clip is
        # already cached needs no cloud and goes out; one that still needs synthesis waits for the next poll.
        first = asyncio.run(self.coach.report(ReportRequest()))['report']          # synthesizes and caches the clip
        self.assertIsNotNone(first)
        self.coach.pending_report = None
        self.live.pit_wall.reported.clear(); self.live.pit_wall.last_report = -999
        self.speech.synthesize.reset_mock()
        async def during_question():
            async with self.coach.cloud_lock:
                return await self.coach.report(ReportRequest())
        again = asyncio.run(during_question())['report']
        self.assertIsNotNone(again)
        self.assertEqual(again['note']['reply'], first['note']['reply'])
        self.speech.synthesize.assert_not_called()

    def test_audio_on_disk_needs_the_first_multipart_clip(self):
        cache = self.coach.fixed_audio
        cache.directory.mkdir(parents=True, exist_ok=True)
        cache.path('race', '앞차 0.7초. 줄고 있습니다.').write_bytes(b'ID3' + b'x' * 200)
        self.assertTrue(self.coach.audio_on_disk({'engineer': 'race', 'speech_text': '앞차 0.7초. 줄고 있습니다.'}))
        self.assertTrue(self.coach.audio_on_disk({'engineer': 'race', 'speech_parts': ['앞차 0.7초. 줄고 있습니다.', '없는 문장입니다.']}))
        self.assertFalse(self.coach.audio_on_disk({'engineer': 'race', 'text': '합성해야 하는 답변'}))
        self.assertFalse(self.coach.audio_on_disk({'engineer': 'race', 'speech_key': 'no_such_call'}))

    def test_late_cloud_reply_does_not_announce_old_session(self):
        def change_session(*args, **kwargs):
            self.live.ingest({'track_id': '99'}, {**self.sample, 'session_time': 1}, self.race)
            return 'audio'
        self.speech.synthesize.side_effect = change_session
        result = asyncio.run(self.coach.report(ReportRequest()))
        self.assertIsNone(result['report'])
        self.assertEqual(self.store.list(), [])

    def test_report_rechecks_refueling_and_corner_workload_after_synthesis(self):
        def refuel(*args, **kwargs):
            self.live.ingest({'track_id': '1', 'car_id': '2'}, {**self.sample, 'session_time': 101, 'fuel_l': 30}, self.race)
            return 'audio'
        self.speech.synthesize.side_effect = refuel
        self.assertIsNone(asyncio.run(self.coach.report(ReportRequest()))['report'])
        self.assertEqual(self.store.list(), [])

    def test_report_has_delivery_state_and_ibt_review_keeps_strategy_out_of_setup_hypotheses(self):
        import test_partial_coaching as fixture
        report = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
        self.assertEqual(report['note']['context']['report_delivery'], 'PREPARED')
        acknowledged = self.coach.acknowledge_report(report['note']['id'])
        self.assertEqual(acknowledged['note']['context']['report_delivery'], 'DELIVERED')
        telemetry = fixture.PartialCoachingTests.telemetry(SimpleNamespace(root=Path(self.temp.name)))
        lap = telemetry.laps[0].lap_number
        self.store.link(report['note']['id'], telemetry.path.name, recording_key(telemetry), 'MANUAL', lap, .5)
        reviewed = review_notes(self.store, SimpleNamespace(telemetry=telemetry), {}, None)['notes'][0]
        self.assertTrue(reviewed['is_engineer_report'])
        self.assertEqual(reviewed['report_context']['fuel_to_add_l'], 4)
        self.assertEqual(reviewed['setup_candidates'], [])

    def test_unacknowledged_report_is_replaced_when_conditions_change(self):
        first = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
        self.live.ingest({'track_id': '1', 'car_id': '2'}, {**self.sample, 'session_time': 101, 'fuel_l': 1}, self.race)
        second = asyncio.run(self.coach.report(ReportRequest(speak=False)))['report']
        self.assertNotEqual(first['note']['id'], second['note']['id'])
        self.assertEqual(second['engineer'], 'strategy')
        self.assertEqual(second['note']['context']['report_key'], 'fuel_critical')
        self.assertFalse(self.coach.acknowledge_report(first['note']['id'])['accepted'])
        self.assertTrue(self.coach.acknowledge_report(second['note']['id'])['accepted'])

    def test_api_settings_validation_and_three_voice_samples(self):
        app = FastAPI()
        register_voice_routes(app, self.coach, lambda _: None, MagicMock(), MagicMock(), MagicMock())
        with TestClient(app) as client:
            self.assertEqual(len(client.get('/api/live-coach/status').json()['engineers']), 3)
            for role in ROLES:
                self.assertEqual(client.post(f'/api/live-coach/voices/{role}/test', json={}).status_code, 200)
                self.assertEqual(self.speech.synthesize.call_args.kwargs['role'], role)
            self.assertEqual(client.post('/api/live-coach/reports', json={'pit_loss_s': -1}).status_code, 422)
            self.assertEqual(client.post('/api/live-coach/reports', json={'level': 'spam'}).status_code, 422)
            result = client.post('/api/live-coach/reports', json={'level': 'off', 'reserve_laps': 1, 'pit_loss_s': 25}).json()
            self.assertEqual(result['pit_wall']['fuel_to_add_l'], 5)
            self.assertEqual(result['pit_wall']['rejoin_class_position_estimate'], 3)
            capture = client.post('/api/live-coach/captures', json={}).json()
            self.assertEqual(capture['context']['pit_wall']['reserve_laps'], 1)


if __name__ == '__main__':
    unittest.main()
