"""The formation lap briefing: only while rolling on a parade lap, a topic at a time, only what is known."""
import unittest

import radio_phrases
import tempfile
from pathlib import Path

from formation_text import FormationLapRecords

from live_formation import FormationBrief, RaceHistory, TOPICS, CLOSING, history_facts, strength_of_field
from live_telemetry import LiveTelemetry
from radio_audio import shown_text

FACTS = {'race_min': 45, 'race_laps': None, 'class_position': 7, 'class_cars': 23, 'fuel_l': 55., 'pit_speed_kph': 80, 'pit_transit_s': 24.6,
         'track_temp_c': 20.4, 'air_temp_c': 19., 'wet': False, 'dry': True, 'incident_limit': 17, 'multiclass': True}


def sample(pct, state=3, speed=30., **more):
    return {'session_state': state, 'speed_mps': speed, 'distance_pct': pct % 1, 'on_pit_road': False, 'on_track': True, 'is_replay': False, **more}


class ConfirmedLapTests(unittest.TestCase):
    def test_only_already_finished_clean_laps_survive_a_missing_lap_number(self):
        for accepted_at in (200, 201, 202):
            for problem in ('none', 'dirty', 'different_run', 'no_acceptance'):
                with self.subTest(accepted_at=accepted_at, problem=problem):
                    records = FormationLapRecords()
                    for i in range(-1, 204):
                        lap = 1 if i < 0 else 2 if i < 200 else 3
                        s = sample(i/200, 4, session_time=100.+i/2, lap_number=None if i == 201 else lap,
                                   incidents=0, fuel_l=40.-i/100, track_temp_c=25., track_wetness=1,
                                   tire_compound=0, lmu_count_lap_flag=2, lmu_lap_invalidated=False)
                        if problem == 'dirty' and i == 100:
                            s['on_track'] = False
                        run = 'new' if problem == 'different_run' and i >= 201 else 'old'
                        accepted = [{'lap': 2, 'time': 100.}] if i >= accepted_at and problem != 'no_acceptance' else []
                        records.ingest(s, run, 'lmu', accepted)
                        if i >= 200 and problem == 'none':
                            self.assertEqual(len(records.records), int(i >= accepted_at))
                    self.assertEqual([r['lap'] for r in records.records], [2] if problem == 'none' else [])
                    self.assertFalse(records.current['clean'])
                    self.assertNotIn(None, records.completed)

    @staticmethod
    def _pass(records, lap, at, fuel, accepted, *, run='run', dirty=False):
        for i in range(5):
            row = sample(i * .24, 4, session_time=at + i * .25, lap_number=lap,
                         incidents=0, fuel_l=fuel, track_temp_c=25., track_wetness=1,
                         tire_compound=0, lmu_count_lap_flag=2, lmu_lap_invalidated=False)
            if dirty and i == 2:
                row['on_track'] = False
            records.ingest(row, run, 'lmu', list(accepted))

    def test_lap_number_rollback_does_not_reuse_a_confirmation(self):
        for missing in (False, True):
            for retained, dirty in ((True, False), (False, False), (True, True)):
                with self.subTest(missing=missing, retained=retained, dirty=dirty):
                    records = FormationLapRecords()
                    old = {'lap': 2, 'time': 101.1}
                    fresh = {'lap': 2, 'time': 95.5}
                    self._pass(records, 1, 0., 42., [])
                    self._pass(records, 2, 1.25, 40., [], dirty=dirty)
                    self._pass(records, 3, 2.5, 39., [old])
                    history = [old] if retained else []
                    if missing:
                        self._pass(records, None, 3.75, 25., history)
                    t = 5. if missing else 3.75
                    self._pass(records, 1, t, 20., history)
                    self.assertFalse(records.completed)
                    self._pass(records, 2, t + 1.25, 10., history)
                    self._pass(records, 3, t + 2.5, 9., history + [fresh])
                    self._pass(records, 4, t + 3.75, 8., history + [fresh, {'lap': 3, 'time': 99.}])
                    result = [(v['lap'], v['time'], v['fuel_range']) for v in records.records]
                    first = [] if dirty else [(2, 101.1, [40., 40.])]
                    self.assertEqual(result, first + [(3, 99., [9., 9.])])

    def test_old_unconfirmed_lap_cannot_be_consumed_at_or_after_rollback(self):
        records = FormationLapRecords()
        self._pass(records, 1, 0., 42., [])
        self._pass(records, 2, 1.25, 40., [])
        self._pass(records, 3, 2.5, 39., [])
        self.assertIn(2, records.completed)
        self._pass(records, 1, 3.75, 20., [{'lap': 2, 'time': 101.1}])
        self.assertFalse(records.completed)
        self.assertFalse(records.records)
        self._pass(records, 2, 5., 10., [], run='new')
        self._pass(records, 3, 6.25, 9., [{'lap': 2, 'time': 95.5}], run='new')
        self.assertFalse(records.records)

    def test_new_run_can_confirm_the_same_lap_number_and_time(self):
        records = FormationLapRecords()
        for run, fuel in [('first', 40.), ('second', 10.)]:
            self._pass(records, 1, 0., fuel + 2, [], run=run)
            self._pass(records, 2, 1.25, fuel, [], run=run)
            self._pass(records, 3, 2.5, fuel - 1, [{'lap': 2, 'time': 101.1}], run=run)
            self.assertEqual([(r['lap'], r['fuel_range']) for r in records.records], [(2, [fuel, fuel])])

    def test_live_scoring_history_cannot_relabel_a_second_pass_through_lap_two(self):
        # The iRacing radio keeps the previous times. LMU can revoke the
        # latest one but still keep an older entry in the scoring history.
        for game, top in (('iracing', 3), ('lmu', 4)):
            with self.subTest(game=game):
                now = [0.]
                live = LiveTelemetry(clock=lambda: now[0])
                identity = {'game': game, 'car_id': '7', 'track_id': '9'}
                laps = [(1, None, 42., 50), (2, 25., 40., 52), (3, 26., 39., 53)]
                if top == 4:
                    laps.append((4, 26.5, 38., 4))
                laps += [(1, None, 20., 49), (2, 24.5, 10., 48), (3, 24., 8., 4)]
                runs = set()
                for number, last, fuel, ticks in laps:
                    for i in range(ticks):
                        now[0] += .5
                        row = sample(i/50 if ticks < 5 else i/ticks, 4, session_num=0, session_time=now[0],
                                     lap_number=number, lap_completed=number-1, lap_last_s=last,
                                     lap_current_s=i*.5, incidents=0, session_flags=0,
                                     brake=0., throttle=.4, steering_rad=0., fuel_l=fuel,
                                     track_temp_c=25., track_wetness=1, tire_compound=0,
                                     lmu_count_lap_flag=2, lmu_lap_invalidated=False)
                        live.ingest(identity, row)
                        runs.add(live.run_id)
                self.assertEqual(len(runs), 1)
                self.assertEqual([r['time'] for r in live.radio.laps if r['lap'] == 2], [26., 24.])
                self.assertEqual([(r['time'], r['fuel_range']) for r in live.formation_records.records
                                  if r['lap'] == 2], [(26., [40., 40.])])


class FormationBriefTests(unittest.TestCase):
    def lap(self, facts=FACTS, seconds=240, calls=5, run='run', **more):
        brief, said = FormationBrief(calls), []
        for t in range(seconds):
            driven = t / seconds * .97
            found = brief.step(sample(.03 + driven, **more), facts, run, float(t))
            if found:
                said.append((round(driven, 2), *found))
        return said

    def test_the_chosen_number_of_calls_is_spread_over_the_lap_and_the_send_off_is_last(self):
        said = self.lap()
        names = [name for _, name, _, _ in said]
        self.assertEqual(len(names), 5)
        self.assertEqual((names[0], names[-1]), ('race', 'closing'))
        self.assertEqual(len(names), len(set(names)))                                  # nothing twice
        places = [place for place, *_ in said]
        self.assertLess(places[0], .05)
        self.assertAlmostEqual(places[-1], .78 * .97, delta=.02)                       # 78% of observed start-to-line segment
        gaps = [later - earlier for earlier, later in zip(places, places[1:])]
        self.assertTrue(all(abs(gap - .19) < .03 for gap in gaps), gaps)               # evenly, with quiet in between
        self.assertEqual(dict(said[0][3]), {'form_hello': {}, 'form_length_min': {'min': 45}, 'form_grid': {'pos': 7}, 'form_field': {'count': 23}})
        self.assertEqual(dict(said[-1][3]), {'form_ready': {}, 'form_good_luck': {}})

    def test_the_number_is_the_drivers_choice(self):
        self.assertEqual(self.lap(calls=0), [])
        self.assertEqual([name for _, name, _, _ in self.lap(calls=1)], ['race'])
        self.assertEqual([name for _, name, _, _ in self.lap(calls=2)], ['race', 'closing'])
        self.assertEqual(len(self.lap(calls=8)), 8)                                    # every topic and the send-off
        # With fewer calls than topics the middle ones differ from race to race; the first and last never do.
        middles = {tuple(name for _, name, _, _ in self.lap(calls=4, run=f'race {n}'))[1:-1] for n in range(12)}
        self.assertGreater(len(middles), 2)
        for n in range(12):
            names = [name for _, name, _, _ in self.lap(calls=4, run=f'race {n}')]
            self.assertEqual((len(names), names[0], names[-1]), (4, 'race', 'closing'))
        # A short formation lap still gets its calls, each after the one before has had time to end.
        short = self.lap(seconds=80)
        self.assertEqual(short[-1][1], 'closing')

    def test_only_what_is_known_is_said(self):
        bare = {**{name: None for name in FACTS}, 'wet': False, 'dry': False, 'multiclass': False}
        said = {name: dict(sentences) for _, name, _, sentences in self.lap(bare, calls=8)}
        for topic in ('race', 'fuel', 'weather', 'rules'):
            self.assertNotIn(topic, said)       # no measured fact for it: the opening words alone are not said
        self.assertEqual(set(said['start']), {'form_rolling', 'form_hold_station', 'form_first_corner'})
        self.assertIn('closing', said)
        wet = {name: dict(sentences) for _, name, _, sentences in self.lap({**FACTS, 'wet': True, 'dry': False}, calls=8)}
        self.assertIn('form_wet', wet['weather'])
        self.assertNotIn('form_dry', wet['weather'])
        laps = dict(self.lap({**FACTS, 'race_min': None, 'race_laps': 30})[0][3])
        self.assertEqual(laps['form_length_laps'], {'laps': 30})
        self.assertNotIn('form_length_min', laps)

    def test_nothing_without_a_formation_lap(self):
        self.assertEqual(self.lap(speed=0.), [])                     # waiting on the grid
        self.assertEqual(self.lap(state=4), [])                      # racing
        self.assertEqual(self.lap(state=2), [])                      # warm-up of a standing start
        self.assertEqual(self.lap(on_pit_road=True), [])
        self.assertEqual(self.lap(is_replay=True), [])

    def test_every_sentence_builds_is_prepared_and_reads_cleanly_on_screen(self):
        prepared = {text for _, text in radio_phrases.catalog()}
        values = {'min': 45, 'laps': 30, 'pos': 7, 'count': 23, 'liters': 55, 'kph': 80, 'sec': 25, 'temp': 20, 'points': 17, 'nth': 3,
                  'lap': 239.6, 'turn': '5번 코너', 'rating': 2200}
        for name, role, sentences in [*TOPICS, CLOSING]:
            for key, _ in sentences:
                owner, wordings = radio_phrases.PHRASES[key]
                self.assertEqual(owner, role, key)                                   # one voice for one topic
                self.assertGreaterEqual(len(wordings), 1 if key in radio_phrases.SINGLE_WORDING else 3, key)
                for seed in range(len(wordings)):
                    text = radio_phrases.build(key, seed, **values)['text']
                    self.assertIn(text, prepared, key)
                    self.assertNotIn('[', shown_text(text))
                    self.assertNotIn('  ', shown_text(text))


class IncidentRuleTests(unittest.TestCase):
    def said(self, **metadata):
        from live_formation import usable
        from race_result import incident_rules
        known = {key: value for key, value in incident_rules(metadata).items() if value is not None}
        rules = next(topic for topic in TOPICS if topic[0] == 'rules')
        return [radio_phrases.build(key, 0, **values)['text'] for key, values in usable(rules, known)]

    def test_the_first_penalty_is_never_called_a_disqualification(self):
        both = ['인시던트 한도는 17점입니다.', '인시던트 25점이면 실격입니다.']
        self.assertEqual(self.said(incident_penalty=17, incident_limit=25), both)
        self.assertEqual(self.said(incident_penalty=20, incident_limit=None), ['인시던트 한도는 20점입니다.'])
        for penalty in (None, 25, 30):
            self.assertEqual(self.said(incident_penalty=penalty, incident_limit=25), ['인시던트 한도는 25점입니다.'])
        self.assertEqual(self.said(), [])
        self.assertEqual(self.said(incident_penalty=17.5, incident_limit=25), ['인시던트 한도는 25점입니다.'])
        self.assertEqual(self.said(incident_penalty=17, incident_limit=25.5), ['인시던트 한도는 17점입니다.'])
        self.assertEqual({radio_phrases.build('form_incident_penalty', seed, points=17)['text'] for seed in range(9)}, {both[0]})


class StrengthOfFieldTests(unittest.TestCase):
    def test_the_field_is_rated_as_iracing_does_and_said_to_the_nearest_hundred(self):
        self.assertAlmostEqual(strength_of_field([2000, 2000, 2000]), 2000, places=6)     # an even field is its rating
        # The formula leans to the weaker drivers: below the plain average.
        self.assertAlmostEqual(strength_of_field([1000, 3000]), 1789.8, places=1)
        self.assertLess(strength_of_field([1000, 3000]), 2000)
        # Unrated entries (the pace car, AI) are left out, and one rated driver is no field.
        self.assertAlmostEqual(strength_of_field([None, 0, 2500, 2500]), 2500, places=6)
        self.assertIsNone(strength_of_field([2500, None]))
        self.assertIsNone(strength_of_field([]))
        said = radio_phrases.build('form_sof', 0, rating=2347)['text']
        self.assertEqual(said, '이번 경기 SOF는 약 2300입니다.')
        self.assertEqual(radio_phrases.build('form_sof_class', 1, rating=1651)['text'], '클래스 SOF는 약 1700입니다.')
        from radio_audio import spoken_form
        self.assertEqual(spoken_form(said), '이번 경기 에스오에프는 약 2300입니다.')

    def field_call(self, facts, calls=5):
        said = {name: dict(sentences) for _, name, _, sentences in FormationBriefTests().lap(facts, calls=calls)}
        return said.get('field')

    def test_the_field_is_the_second_call_and_one_class_says_the_grid(self):
        said = FormationBriefTests().lap({**FACTS, 'multiclass': False, 'sof': 2347., 'rating_rank': 7, 'rating_target': 9})
        self.assertEqual([name for _, name, _, _ in said][:2], ['race', 'field'])      # by then every car is rolling
        self.assertGreater(said[1][0], .15)
        self.assertEqual(dict(said[1][3]), {'form_sof': {'rating': 2347.}, 'form_rating_rank': {'pos': 7}, 'form_rating_target': {'pos': 9}})
        self.assertNotIn('form_sof', dict(said[0][3]))
        several = self.field_call({**FACTS, 'class_sof': 1880.})
        self.assertEqual(several, {'form_sof_class': {'rating': 1880.}})
        self.assertIsNone(self.field_call(FACTS))                                     # nothing known: no call
        self.assertEqual(self.field_call({**FACTS, 'class_sof': 1880., 'rating_rank': 1, 'rating_win': True}),
                         {'form_sof_class': {'rating': 1880.}, 'form_rating_rank': {'pos': 1}, 'form_rating_win': {}})
        self.assertIsNone(self.field_call({**FACTS, 'sof': 2347.}, calls=2))          # only the race and the send-off
        # Always there with three calls or more; the other middle topics are still drawn.
        for n in range(6):
            names = [name for _, name, _, _ in FormationBriefTests().lap({**FACTS, 'sof': 2000.}, calls=3, run=f'race {n}')]
            self.assertEqual(names, ['race', 'field', 'closing'])

    def test_the_rating_goal_is_the_lowest_place_that_still_gains(self):
        from live_formation import rating_goal, win_chance
        self.assertAlmostEqual(win_chance(2000, 2000), .5)
        self.assertAlmostEqual(win_chance(3000, 1500), .745, places=3)   # the stronger driver, not a sure thing
        # An even field of nine others: half of them expected beaten, so 5th still gains and 6th does not.
        self.assertEqual(rating_goal(2000, [2000] * 9), (1, 5))
        # The strongest driver must finish near the front to gain; the weakest gains well down the order.
        self.assertEqual(rating_goal(4000, [1500] * 15 + [2500] * 4), (1, 4))
        self.assertEqual(rating_goal(1200, [2500] * 19), (20, 15))
        self.assertEqual(rating_goal(2400, [1800, 2100, 2600, 3000, 1500, 2200, 2900, 1900, 2500]), (5, 5))
        # Unknown ratings say nothing.
        self.assertEqual(rating_goal(None, [2000] * 5), (None, None))
        self.assertEqual(rating_goal(2000, [None, 0]), (None, None))
        self.assertEqual(radio_phrases.build('form_rating_target', 0, pos=9)['text'], '클래스 9위 안에 들면 레이팅이 오릅니다.')


class RaceHistoryTests(unittest.TestCase):
    IDENTITY = {'car_id': '188', 'track_id': '268', 'track_config': '', 'car_path': 'mclaren720sgt3', 'track_name': 'Le Mans'}

    def test_a_finished_race_is_kept_per_car_and_track_and_read_back_after_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'race-history.json'
            history = RaceHistory(path)
            self.assertIsNone(history.last(self.IDENTITY))
            self.assertTrue(history.add(self.IDENTITY, {'class_position': 6, 'class_cars': 23, 'best_lap_s': 241.2, 'track_temp_c': 28., 'at': 100.}))
            self.assertTrue(history.add(self.IDENTITY, {'class_position': 4, 'class_cars': 21, 'best_lap_s': 239.6, 'track_temp_c': 25., 'at': 200.}))
            self.assertFalse(history.add({'car_id': '', 'track_id': ''}, {'class_position': 1}))          # nothing to file it under
            again = RaceHistory(path)
            self.assertEqual(again.last(self.IDENTITY), {'class_position': 4., 'class_cars': 21., 'best_lap_s': 239.6, 'track_temp_c': 25., 'at': 200.})
            self.assertIsNone(again.last({**self.IDENTITY, 'car_id': '132'}))                               # another car is another history

    def test_last_time_is_told_from_the_newer_record_and_only_what_it_holds(self):
        race = {'class_position': 4, 'best_lap_s': 239.6, 'track_temp_c': 25., 'at': 200.}
        analysed = {'best_lap_s': 240.4, 'track_temp_c': 31., 'at': 150., 'losses': ['5번 코너', '13번 코너']}
        facts = history_facts(race, analysed, 20.)
        self.assertEqual((facts['hist_lap'], facts['hist_pos'], facts['hist_temp_lower'], facts['hist_temp_higher']), (239.6, 4, 5, None))
        self.assertEqual((facts['hist_loss_turn'], facts['hist_loss_turn2']), ('5번 코너', '13번 코너'))
        # Analysed after that race (a practice since): its lap and temperature, and no place to go with them.
        newer = history_facts(race, {**analysed, 'at': 300.}, 32.)
        self.assertEqual((newer['hist_lap'], newer['hist_pos'], newer['hist_temp_same'], newer['hist_temp_lower']), (240.4, None, True, None))
        # Never here before: nothing, and the topics are skipped.
        nothing = history_facts(None, None, 20.)
        self.assertEqual([name for name, value in nothing.items() if value], ['hist_first'])   # only that there is no record
        self.assertFalse(any(history_facts(None, None, 20., known=False).values()))             # records unreadable: say nothing
        # The second to the tenth time are counted; from the eleventh on it is a track he knows well.
        told = lambda races, sessions: (lambda f: (f['hist_nth'], f['hist_familiar']))(history_facts(race, {**analysed, 'sessions': sessions}, 20., races=races))
        self.assertEqual([told(1, 0), told(1, 1), told(2, 1), told(1, 4), told(9, 2), told(10, 2), told(0, 25)],
                         [(2, False), (2, False), (3, False), (5, False), (10, False), (None, True), (None, True)])
        brief = FormationBrief(8)
        names = [topic[0] for topic in brief.planned({**FACTS, **{k: v for k, v in nothing.items() if v}}, 'run')]
        self.assertNotIn('history', [topic[0] for topic in brief.planned(FACTS, 'run')])        # nothing known about the past at all
        self.assertIn('history', names)                                                        # "no record yet" is worth saying once
        self.assertNotIn('history_race', names)

    def test_the_history_topics_say_the_lap_the_place_the_track_and_the_corners(self):
        facts = {**FACTS, **history_facts({'class_position': 4, 'best_lap_s': 239.6, 'track_temp_c': 25., 'at': 200.},
                                          {'best_lap_s': 240.4, 'at': 150., 'losses': ['5번 코너', '13번 코너'], 'sessions': 7}, 20., races=3)}
        known = {name: value for name, value in facts.items() if value is not None and value is not False}
        plan = {topic[0]: topic for topic in FormationBrief(10).planned(known, 'run')}
        from live_formation import usable
        said = [radio_phrases.build(key, 0, **values)['text'] for key, values in usable(plan['history'], known)]
        self.assertEqual(said, ['이 트랙은 이번이 여덟 번째네요.', '이 트랙의 지난번 베스트입니다.', '3분 59초 6입니다.', '오늘 노면은 그때보다 5도 낮습니다.'])
        loss = [radio_phrases.build(key, 0, **values)['text'] for key, values in usable(plan['history_race'], known)]
        self.assertEqual(loss, ['지난번에는 클래스 4위로 마쳤습니다.', '지난번에는 5번 코너에서 가장 많이 잃었습니다.', '13번 코너에서도 잃었습니다.'])


class FormationRadioTests(unittest.TestCase):
    META = {'session_type': 'Race', 'session_duration_s': 2700., 'pit_speed_limit_kph': 80., 'incident_limit': 17,
            'official_grid': {'class_position': 7, 'overall': 7, 'source': 'SDK_PRESTART'}}

    def test_a_topic_reaches_the_radio_with_its_sentences_and_is_gone_at_the_green(self):
        now = [0.]
        live = LiveTelemetry(clock=lambda: now[0])
        identity = {'car_id': '7', 'track_id': '9', 'track_config': '', 'car_path': 'car', 'track_path': 'track'}
        base = {'session_num': 0, 'lap_number': 0, 'brake': 0., 'throttle': .4, 'steering_rad': 0., 'incidents': 0, 'session_flags': 0,
                'fuel_l': 55., 'class_position': 7, 'track_temp_c': 20., 'air_temp_c': 19., 'track_wetness': 1, 'declared_wet': False}
        heard = []
        for tick in range(0, 80):
            now[0] = tick / 3
            live.radio.metadata.update(self.META)
            live.ingest(identity, {**sample(.03 + tick / 600), **base, 'session_time': now[0]})
            live.radio.metadata.update(self.META)
            for event in live.radio.view(now[0])['events']:
                if event['key'] == 'formation_brief' and event['id'] not in [e['id'] for e in heard]:
                    heard.append(event)
                    live.radio.ack(event['id'], now[0])
        self.assertGreaterEqual(len(heard), 1)
        first = heard[0]
        self.assertIs(first.get('formation_opening'), True)
        self.assertFalse(any(e.get('formation_opening') for e in heard[1:]))
        self.assertEqual(first['engineer'], 'race')
        self.assertIn('45분', first['speech_text'])
        self.assertIn('클래스 7위', first['speech_text'])
        # The wording is drawn for the race, not counted up from the first one.
        opening = {radio_phrases.build('form_hello', __import__('random').Random(f'race {n}:form_hello').randrange(1000))['text'] for n in range(20)}
        self.assertEqual(len(opening), 3)
        self.assertNotIn('[pause', first['text'])                    # the screen text has no marks
        self.assertGreaterEqual(len(first['speech_parts']), 3)
        self.assertTrue(live.radio.view(now[0])['quiet'])            # the formation lap counts as a calm stretch
        # A topic still waiting when the green comes is withdrawn.
        live.formation.next_at, live.formation.said, live.formation.driven = 0., 1, .5
        now[0] += .3
        live.radio.metadata.update(self.META)
        live.ingest(identity, {**sample(.2), **base, 'session_time': now[0]})
        waiting = [e for e in live.radio.pending if e['key'] == 'formation_brief']
        self.assertTrue(waiting)
        self.assertFalse(any(e.get('formation_opening') for e in waiting))
        now[0] += .3
        live.ingest(identity, {**sample(.21, state=4), **base, 'session_time': now[0]})
        self.assertFalse(any(live.radio.valid(e, now[0]) for e in waiting))


if __name__ == '__main__':
    unittest.main()
