"""Offline regressions for interrupted and delayed calls, prepared driver answers."""
from types import SimpleNamespace
import unittest

import test_race_radio as fixtures
import local_question_answers as questions
from local_question_intents import classify
from instant_answers import instant_answer
from radio_buttons import ButtonRadio
from radio_audio import texts
from radio_phrases import build


class RadioRegressionTests(unittest.TestCase):
    def driver(self):
        t = fixtures.RaceRadioTests()
        t.setUp()
        t.tick(session_flags=0x10040000)
        return t

    def test_02_delay_until_next_straight(self):
        for threshold in (60,120):
            t = self.driver()
            t.tick(session_time_remaining_s=threshold+1)
            t.tick(session_time_remaining_s=threshold)
            original = next(e for e in t.events() if e['group']=='time_remaining')
            for i in range(1,221):
                t.tick(session_time_remaining_s=threshold-i/10)
            with self.subTest(threshold=threshold):
                self.assertIsNone(t.radio.get(original['id'],t.now))
                timers = [e for e in t.events() if e['group']=='time_remaining']
                self.assertEqual(len(timers),1)
                self.assertNotIn(f'{threshold//60}분 남았습니다',timers[0]['spoken_text'])
                if threshold == 60:
                    self.assertEqual(timers[0]['spoken_text'],'1분 미만 남았습니다.')
                t.tick(session_time_remaining_s=threshold+3)
                self.assertFalse(any(e['group']=='time_remaining' for e in t.events()))
        t = self.driver()
        t.tick(session_laps_remaining=6)
        t.meta['incident_limit'] = 17
        t.tick(session_laps_remaining=5,incidents=12)
        t.wait(65)
        with self.subTest(laps=5):
            self.assertIn('laps_5',t.keys())
            t.tick(session_laps_remaining=4)
            self.assertNotIn('laps_5',t.keys())
            self.assertIn('4랩',[e['spoken_text'][:2] for e in t.events() if e['group']=='laps_remaining'])
        with self.subTest(limit=17):
            self.assertIn('incident_limit',t.keys())
            t.tick(incidents=14)
            self.assertEqual(next(e['priority'] for e in t.events() if e['key']=='incident_limit'),2)
            t.meta['incident_limit']=20
            t.tick()
            self.assertNotIn('incident_limit',t.keys())

    def test_02_no_repeat_after_ack_or_finish(self):
        t = self.driver()
        t.tick(session_time_remaining_s=61)
        t.tick(session_time_remaining_s=60)
        e = next(e for e in t.events() if e['key']=='time_60')
        t.radio.ack(e['id'],t.now)
        t.tick(session_time_remaining_s=42)
        self.assertFalse(any(e['group']=='time_remaining' for e in t.events()))
        t.tick(session_time_remaining_s=0,session_state=5)
        self.assertFalse(any(e['group']=='time_remaining' for e in t.events()))

    def test_03_short_gap_across_change(self):
        for setup, changes, key in (
                ({},dict(engine_warnings=0x80),'mandatory_repair'),
                ({},dict(incidents=4),'incident'),
                (dict(session_time_remaining_s=121),dict(session_time_remaining_s=119),'time_120'),
                (dict(session_laps_remaining=6),dict(session_laps_remaining=5),'laps_5'),
                ({},dict(lap_completed=3,lap_last_s=99.5,lap_best_s=99.5),'personal_best')):
            with self.subTest(key=key):
                t = self.driver()
                t.tick(**setup)
                t.tick(advance=.8,**changes)
                self.assertIn(key,t.keys())
                t.tick(advance=.8,run='next')
                self.assertNotIn(key,t.keys())

    def test_03_pending_warning_and_result(self):
        for key in ('water_temp','race_result'):
            t = self.driver()
            if key=='water_temp':
                t.tick(engine_warnings=1)
            else:
                t.tick(session_flags=1,lap_completed=19)
                t.tick(session_flags=1,lap_completed=20,session_state=5)
            event = next(e for e in t.radio.pending if e['key']==key)
            t.tick(advance=.8)
            t.wait(3)
            with self.subTest(key=key):
                self.assertIsNotNone(t.radio.get(event['id'],t.now))
                self.assertTrue(t.radio.ack(event['id'],t.now))
                t.tick(advance=.8)
                self.assertNotIn(key,t.keys())

    def test_03_gap_without_new_scoring(self):
        t = self.driver()
        t.meta['incident_limit']=17
        t.tick(incidents=9)
        t.now += .8
        t.sample.update(session_time=t.now-1000,incidents=13)
        t.radio.ingest(t.sample,'run',t.now)
        self.assertIn('incident_limit',t.keys())
        self.assertNotIn('cars',t.radio.metadata)
        t.tick(advance=.8,engine_warnings=1)
        t.tick(advance=.8,engine_warnings=0)
        self.assertNotIn('water_temp',t.keys())

    def test_04_slip_language(self):
        for game in ('iracing','lmu'):
            for question in ('방금 코너 슬립 어땠어','방금 코너 어땠어'):
                with self.subTest(game=game,question=question):
                    self.assertEqual(classify(question,game)['topic'],'slip_recent')
            self.assertIsNone(classify('방금 코너 슬립 알려주지 마',game)['topic'])

    def test_05_less_than_minute(self):
        for value in (1,45,59.9):
            with self.subTest(value=value):
                self.assertEqual(instant_answer('남은 시간',{'snapshot':{'session_time_remaining_s':value}}),
                                 ('spotter',['1분 미만 남았습니다.']))
        for value in (None,-1,0):
            self.assertIsNone(instant_answer('남은 시간',{'snapshot':{'session_time_remaining_s':value}}))

    def test_01_prepared_range_audio_is_measurable(self):
        from radio_audio import RadioAudioCache
        from speech_timing import prepared_audio_timing
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            cache = RadioAudioCache(None,folder)
            for role,text in [('spotter','1분 미만 남았습니다.'),('coach','지난 랩에 한 코너에서 1초 넘게 잃었습니다.'),
                              ('strategy','현재 연료는 5리터 미만입니다.'),('strategy','추가 급유량은 0리터입니다.'),
                              ('strategy','추가 급유량이 120리터를 넘습니다.'),('strategy','피트 통과 손실은 10초 미만입니다.'),
                              ('strategy','피트 통과 손실은 90초를 넘습니다.'),('race','3초 넘게 빠릅니다.'),('race','3초 넘게 느립니다.')]:
                with self.subTest(text=text):
                    self.assertTrue(cache.cached(role,text))
                    audio = cache.phrase(role,text)
                    self.assertGreater(prepared_audio_timing(audio)['duration_s'],.5)

    def test_01_short_time_is_said_by_the_chosen_spotter(self):
        import base64, os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch
        from builtin_radio import PACKS, VOICES
        from radio_audio import RadioAudioCache, SHORT_TIME
        files = Path(__file__).with_name('radio_fallbacks')
        def said(voice, pack=None):
            cache.custom_packs = SimpleNamespace(selections={'spotter': pack} if pack else {},
                                                 has=lambda *_: False, has_binding=lambda *_: False,
                                                 has_selection=lambda _: bool(pack))
            with patch.dict(os.environ, {'IRACING_TTS_SPOTTER_VOICE': 'ko-KR-Chirp3-HD-' + voice}):
                self.assertTrue(cache.cached('spotter', SHORT_TIME))
                return base64.b64decode(cache.phrase('spotter', SHORT_TIME).split(',')[1])
        with TemporaryDirectory() as folder:
            cache = RadioAudioCache(None, folder)
            clips = {voice: (files / ('less_minute' + ('' if voice == 'Fenrir' else '_' + voice.lower()) + '.ogg')).read_bytes()
                     for voice in VOICES['spotter']}
            self.assertEqual(len(set(clips.values())), 4)
            for voice in clips:
                with self.subTest(voice=voice):
                    self.assertEqual(said(voice), clips[voice])
                    pack = next(key for key, value in PACKS.items() if value == ('spotter', voice))
                    self.assertEqual(said('Fenrir', pack), clips[voice])
            self.assertEqual(said('Schedar', 'my-own-pack@1'), clips['Schedar'])
            self.assertEqual(said('Kore'), clips['Fenrir'])

    def test_01_straight_brief_missing_number(self):
        from test_straight_brief import StraightBriefTests
        t = StraightBriefTests()
        t.setUp()
        self.addCleanup(t.live.driving_learning.close)
        t.live.corners.review = dict(lap=3,compared=9,losses=[dict(id='C5',call='5번 코너',delta_s=1.4)])
        t.live.brief_audio_ready = lambda role,parts: role == 'coach' and '1.4초' not in parts[0]
        event = t.brief()
        self.assertIsNotNone(event)
        self.assertIn('1초 넘게',event['spoken_text'])

    def test_01_missing_recorded_values(self):
        # Installed fallback recordings. No audio device, synthesis or network.
        available = {('spotter',text) for key in ('time_remaining','laps_remaining') for text in texts(key)}
        for key,values in [('form_incident_limit',dict(points=17)), ('by_slower',dict(loss=1.4)),
                           ('by_slower',dict(loss=.4)), ('rival_ahead_faster_at',dict(place='4번 코너 부근'))]:
            clip = build(key,**values)
            available.add((clip['engineer'],clip['text']))
        from radio_audio import RadioAudioCache
        from tempfile import TemporaryDirectory
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cache = RadioAudioCache(None,folder.name)
        def read(role,text):
            if (role,text) not in available:
                return cache.read_prepared(role,text)
            return 'cached'
        b = ButtonRadio.__new__(ButtonRadio)
        b.coach = SimpleNamespace(fixed_audio=SimpleNamespace(read_prepared=read),custom_packs=None)
        b.spotter_audio = None
        for topic,ctx in [
            ('race_time',dict(snapshot=dict(session_time_remaining_s=1500))),
            ('race_time',dict(snapshot=dict(session_time_remaining_s=45))),
            ('incidents',dict(snapshot=dict(incidents=3))),
            ('incidents',dict(snapshot=dict(incidents=17))),
            ('fuel',dict(snapshot=dict(fuel_l=4.4))),
            ('laps',dict(pit_wall=dict(finish_laps_to_go=75))),
            ('fuel_add',dict(pit_wall=dict(fuel_next_stop_l=0))),
            ('fuel_add',dict(pit_wall=dict(fuel_next_stop_l=121))),
            ('corner_loss',dict(corner_coach=dict(last_lap=dict(lap=8,losses=[dict(call='3번 코너',delta_s=1.4)])))),
            ('corner_loss',dict(corner_coach=dict(last_lap=dict(lap=8,losses=[dict(call='카루셀',delta_s=.4)])))),
            ('sector_delta',dict(sector_delta=dict(lap=9,delta_s=3.1))),
            ('sector_delta',dict(sector_delta=dict(lap=9,delta_s=-3.1))),
            ('corner_loss',dict(corner_coach=dict(last_lap=dict(lap=8,losses=[dict(call='3번 코너',delta_s=3.5)])))),
            ('ahead_gain',dict(question_rival_sections=[dict(place='4번 코너 부근',delta_s=-3.1)])),
            ('pit_transit',dict(pit_wall=dict(pit_transit_loss_s=95))),
            ('pit_transit',dict(pit_wall=dict(pit_transit_loss_s=9)))]:
            data = dict(game='iracing',connected=True,question_incident_limit=17,**ctx)
            data.setdefault('snapshot',{}).update(session_state=4,lap_number=9,on_track=True)
            data.setdefault('pit_wall',{}).update(active=True,ahead=dict(idx=1,track_surface=3,on_pit_road=False))
            with self.subTest(topic=topic,ctx=ctx):
                result = questions.render(topic,data,b)
                self.assertTrue(result['display'])
                self.assertTrue(result['parts'])
                self.assertEqual(len(result['parts']),len(result['spoken']))
                if topic=='sector_delta':
                    self.assertIn('빠릅니다' if ctx['sector_delta']['delta_s']<0 else '느립니다',result['spoken'][0])
                if topic=='incidents':
                    self.assertIn('17점',result['spoken'][0])
                    self.assertIn(str(ctx['snapshot']['incidents'])+'점',result['display'][0])
                if topic=='fuel_add':
                    self.assertIn('120리터를 넘습니다' if ctx['pit_wall']['fuel_next_stop_l'] else '0리터입니다',result['spoken'][0])
                if topic in questions.BUTTON_TOPICS:
                    button = b.render([topic],data,driving=True)
                    self.assertEqual(button['spoken'],result['spoken'])
                    self.assertTrue(button['parts'])
