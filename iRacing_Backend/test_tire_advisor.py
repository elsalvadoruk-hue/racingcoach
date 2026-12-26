from dataclasses import replace
import unittest
from tire_reader.snapshot import TireSnapshot, WheelState, WHEELS
from tire_reader.advisor import GROUP_PHRASES, TireAdvisor, PHRASES


def snapshot(t=0., state='high', **patch):
    return TireSnapshot(game='iracing',car='mclaren720sgt3',track='track-layout',session_key='session',
        t=t,observed_at=t,lap=3,active=True,
        wheels={w:WheelState(pressure_kpa=170.,temp_c=90.,temp_kind='carcass',
            pressure_state=state,temp_state='ok') for w in WHEELS},
        steering=0.,throttle=1.,brake=0.,speed_mps=30.,on_pit_road=False,**patch)


class AdvisorTests(unittest.TestCase):
    def setUp(self):
        self.now=0.;self.advisor=TireAdvisor(clock=lambda:self.now)

    def observe(self, s):
        self.now=s.observed_at;self.advisor.observe(s.to_dict(),enabled=True)

    def test_three_fresh_consistent_states_required_and_wrong_wheel_never_named(self):
        for t in (0.,1.):self.observe(snapshot(t));self.assertIsNone(self.advisor.current(t))
        s=snapshot(2.)
        self.observe(replace(s,wheels={**s.wheels,'FL':replace(s.wheels['FL'],pressure_state='ok')}))
        event=self.advisor.current(2.)
        self.assertEqual(event['key'],'pressure_high_FR')
        self.assertEqual(event['text'],'오른쪽 앞 타이어 압력이 높습니다.')
        self.assertTrue(event['quiet'])

    def test_old_missing_disagreeing_or_recovered_samples_cancel_warning(self):
        for t in (0.,1.,2.):self.observe(snapshot(t))
        self.assertIsNotNone(self.advisor.current(2.))
        self.assertIsNone(self.advisor.current(8.))
        self.observe(snapshot(9.));self.assertIsNone(self.advisor.current(9.))
        for t in (10.,11.):self.observe(snapshot(t))
        self.assertIsNotNone(self.advisor.current(11.))
        self.observe(snapshot(12.,state='ok'))
        self.assertNotEqual((self.advisor.current(12.) or {}).get('key'),'pressure_high_FL')

    def test_unknown_values_no_recommendation_and_no_pressure_from_temperature(self):
        for t in range(10):
            s=snapshot(float(t),state=None)
            self.observe(replace(s,wheels={w:replace(v,pressure_kpa=None) for w,v in s.wheels.items()}))
        self.assertIsNone(self.advisor.current(9.))
        self.assertFalse(any('추천' in text for text in PHRASES.values()))

    def test_corner_pit_and_unknown_controls_defer_ack_and_context_change_discards(self):
        for t in (0.,1.,2.):self.observe(snapshot(t))
        event=self.advisor.current(2.)
        for patch in ({'steering':.2},{'brake':.5},{'throttle':None},{'on_pit_road':True},{'speed_mps':0.}):
            self.observe(replace(snapshot(3.),**patch))
            self.assertFalse(self.advisor.current(3.)['quiet'])
            self.assertFalse(self.advisor.ack(event['id'],3.))
        self.observe(replace(snapshot(4.),car='bmwm4gt3'))
        self.assertIsNone(self.advisor.current(4.))

    def test_repeat_waits_for_both_three_laps_and_three_minutes(self):
        for t in (0.,1.,2.):self.observe(snapshot(t))
        event=self.advisor.current(2.);self.assertTrue(self.advisor.ack(event['id'],2.))
        # Other wheels cannot hide a repeat of the tested wheel.
        for t in (3.,4.,5.):
            s=snapshot(t);s=replace(s,wheels={w:replace(v,pressure_state='high' if w=='FL' else None,temp_state=None) for w,v in s.wheels.items()})
            self.observe(s)
        self.assertIsNone(self.advisor.current(5.))
        for t in (183.,184.,185.):self.observe(replace(s,observed_at=t,t=t,lap=5))
        self.assertIsNone(self.advisor.current(185.))
        self.observe(replace(s,observed_at=186.,t=186.,lap=6))
        self.assertEqual(self.advisor.current(186.)['key'],'pressure_high_FL')

    def test_disabled_replay_rewind_and_session_changes_remove_pending(self):
        for patch in ({'active':False},{'session_key':'new'},{'t':0.}):
            self.advisor.reset()
            for t in (1.,2.,3.):self.observe(snapshot(t))
            self.observe(replace(snapshot(4.),**patch))
            self.assertIsNone(self.advisor.current(4.))
        self.advisor.observe(snapshot().to_dict(),enabled=False)
        self.assertIsNone(self.advisor.current(4.))

    def test_new_unknown_color_does_not_reuse_previous_confirmed_color(self):
        for t in (0.,1.,2.):self.observe(snapshot(t))
        self.assertIsNotNone(self.advisor.current(2.))
        self.observe(snapshot(3.,state=None))
        self.assertIsNone(self.advisor.current(3.))


class WarmupTests(unittest.TestCase):
    """Cold tires read low at the start and after a pit stop; that is not a warning."""
    def setUp(self):
        self.now=0.;self.advisor=TireAdvisor(clock=lambda:self.now)

    def drive(self, start, lap, state, **patch):
        for t in (start, start+1., start+2.):
            self.now=t;self.advisor.observe(replace(snapshot(t,state=state),lap=lap,**patch).to_dict(),enabled=True)
        return (self.advisor.current(self.now) or {}).get('key')

    def test_low_pressure_waits_through_the_out_lap_but_not_forever(self):
        self.assertIsNone(self.drive(0.,0,'low'))
        self.assertIsNone(self.drive(10.,1,'low'))
        self.assertEqual(self.drive(20.,2,'low'),'pressure_low_FL')   # still low after two laps: really low

    def test_a_wheel_that_warmed_up_and_then_drops_is_warned_at_once(self):
        self.drive(0.,0,'ok')                                          # warmed up (says the tires are fine)
        self.advisor.pending=None
        self.assertEqual(self.drive(10.,0,'low'),'pressure_low_FL')

    def test_leaving_the_pit_lane_starts_the_warm_up_again(self):
        self.drive(0.,5,'ok')
        self.drive(10.,6,'ok',on_pit_road=True)
        self.assertIsNone(self.drive(20.,6,'low'))
        self.assertIsNone(self.drive(30.,7,'low'))
        self.assertEqual(self.drive(40.,8,'low'),'pressure_low_FL')

    def lap(self, lap, start, end, state='low', only=None, **patch):
        """Read the dash across one 100-second lap; return the calls that were spoken."""
        spoken=[]
        for i in range(21):
            self.now=lap*100.+i*4;s=snapshot(self.now)
            wheels={w:replace(v,pressure_kpa=start+(end-start)*i/20 if only is None or w in only else 170.,pressure_state=state)
                    for w,v in s.wheels.items()}
            self.advisor.observe(replace(s,lap=lap,wheels=wheels,**patch).to_dict(),enabled=True)
            event=self.advisor.current(self.now)
            if event and self.advisor.ack(event['id'],self.now):spoken.append(event['key'])
        return spoken

    LOW=[f'pressure_low_{w}' for w in WHEELS]

    def test_low_waits_while_every_lap_still_gains_pressure(self):
        for lap,start,end in ((0,163,163),(1,163,166),(2,166,172),(3,172,175)):  # a recorded race start
            self.assertEqual(self.lap(lap,start,end),[],lap)
        self.assertEqual(self.lap(4,173,173.5),self.LOW)               # no longer rising and still low

    def test_low_never_waits_past_the_fifth_lap(self):
        for lap in range(5):self.assertEqual(self.lap(lap,150+4*lap,154+4*lap),[],lap)
        self.assertEqual(self.lap(5,170,174),self.LOW)

    def test_only_the_wheel_that_still_gains_pressure_waits(self):
        for lap in (0,1):self.lap(lap,160+3*lap,163+3*lap,only=('FL',))
        self.assertEqual(self.lap(2,166,169,only=('FL',)),self.LOW[1:])

    def test_tires_that_came_up_to_pressure_do_not_wait_again(self):
        self.lap(0,170,173,'ok');self.lap(1,173,176,'ok')
        self.assertEqual(self.lap(2,176,170),self.LOW)

    def test_new_tires_are_not_compared_with_the_old_ones(self):
        for lap in range(4):self.lap(lap,180,180,'ok')
        self.lap(4,150,150,on_pit_road=True)
        for lap,start,end in ((5,160,164),(6,164,168),(7,168,172)):self.assertEqual(self.lap(lap,start,end),[],lap)
        self.assertEqual(self.lap(8,169,169),self.LOW)

    def test_a_dash_covered_at_the_line_is_still_the_same_climb(self):
        self.lap(0,161,164);self.lap(1,164,167)                        # Paul Ricard, 2026-12-25: RR unread as lap 3 began
        for i in range(4):
            self.now=184.+i;s=snapshot(self.now)
            wheels={w:replace(v,pressure_kpa=167.,pressure_state='low') for w,v in s.wheels.items()}
            if i==3:wheels['RR']=replace(wheels['RR'],pressure_kpa=None,pressure_state=None)
            self.advisor.observe(replace(s,lap=2 if i==3 else 1,wheels=wheels).to_dict(),enabled=True)
        self.assertIsNone(self.advisor.current(self.now))

    def test_high_pressure_and_overheating_are_not_held_back(self):
        self.assertEqual(self.drive(0.,0,'high'),'pressure_high_FL')


class SeveralTiresTests(unittest.TestCase):
    """Several wheels in the same state are one call, as long as its recording is there."""
    def setUp(self):
        self.now=0.;self.clips=set(GROUP_PHRASES.values())
        self.advisor=TireAdvisor(clock=lambda:self.now,prepared=self.clips.__contains__)

    def read(self, t, lap=5, **states):
        """Three readings of the dash; wheels not named are fine."""
        for i in range(3):
            self.now=t+i;s=snapshot(self.now,state='ok')
            wheels={w:replace(v,pressure_state=states.get(w,'ok')) for w,v in s.wheels.items()}
            self.advisor.observe(replace(s,lap=lap,wheels=wheels).to_dict(),enabled=True)
        return self.advisor.current(self.now)

    def say(self, t, lap=5, **states):
        """Every call the dash leads to, spoken as soon as it comes."""
        said=[]
        for i in range(6):
            event=self.read(t+3*i,lap,**states)
            if event and event['key']!='tires_ok':said.append(event['text'])
            if event:self.assertTrue(self.advisor.ack(event['id'],self.now))
        return said

    def test_four_wheels_are_one_call(self):
        for state in ('low','high'):
            self.advisor.reset();self.say(0.)
            self.assertEqual(self.say(20.,**dict.fromkeys(WHEELS,state)),[GROUP_PHRASES[state]])

    def test_one_wheel_is_still_named(self):
        self.say(0.)
        self.assertEqual(self.say(20.,RL='low'),[PHRASES['pressure_low_RL']])

    def test_low_and_high_are_not_mixed(self):
        self.say(0.)
        self.assertEqual(self.say(20.,FL='low',FR='high',RL='low'),[GROUP_PHRASES['low'],PHRASES['pressure_high_FR']])
        self.advisor.reset();self.say(100.)
        self.assertEqual(self.say(120.,FL='low',FR='high'),[PHRASES['pressure_low_FL'],PHRASES['pressure_high_FR']])

    def test_without_the_recording_every_wheel_is_named(self):
        self.clips.clear();self.say(0.)
        self.assertEqual(self.say(20.,**dict.fromkeys(WHEELS,'low')),[PHRASES[f'pressure_low_{w}'] for w in WHEELS])

    def test_a_wheel_that_joins_later_is_named_and_the_others_are_not_repeated(self):
        self.say(0.);self.say(20.,FL='low',FR='low')
        self.assertEqual(self.say(50.,FL='low',FR='low',RR='low'),[PHRASES['pressure_low_RR']])

    def test_a_waiting_call_stays_while_two_wheels_are_left(self):
        self.say(0.);first=self.read(20.,FL='low',FR='low',RL='low')
        self.assertEqual(first['text'],GROUP_PHRASES['low'])
        self.assertEqual(self.read(24.,FL='low',RL='low')['id'],first['id'])   # not held up by the one that recovered
        self.assertTrue(self.advisor.ack(first['id'],self.now))
        self.assertEqual(self.say(30.,FL='low',FR='low',RL='low'),[PHRASES['pressure_low_FR']])   # it was not among them

    def test_a_waiting_call_names_the_only_wheel_left(self):
        self.say(0.);first=self.read(20.,FL='low',FR='low')
        last=self.read(24.,FL='low')
        self.assertEqual((last['key'],last['text']),('pressure_low_FL',PHRASES['pressure_low_FL']))
        self.assertNotEqual(last['id'],first['id'])                    # the group's clip may be on its way
        self.assertFalse(self.advisor.ack(first['id'],self.now))
        self.assertTrue(self.advisor.ack(last['id'],self.now))
        self.assertIsNone(self.read(28.,FL='low'))

    def test_the_wheel_that_is_left_keeps_its_place(self):
        self.say(0.);first=self.read(20.,RL='high',RR='high')
        self.assertEqual(self.read(23.,RL='high',FL='low')['text'],PHRASES['pressure_high_RL'])
        self.assertEqual(self.advisor.pending['expires_at'],22.+12)

    def test_when_its_own_wheel_recovers_the_most_urgent_call_is_next(self):
        self.say(0.);self.read(20.,FL='high',FR='high')
        for i in range(4):                                             # the other front tire is overheating by now
            self.now=23.+i;s=snapshot(self.now,state='ok')
            wheels={**s.wheels,'FL':replace(s.wheels['FL'],pressure_state='high' if i<3 else 'ok'),
                    'FR':replace(s.wheels['FR'],pressure_state='high',temp_state='hot')}
            self.advisor.observe(replace(s,lap=5,wheels=wheels).to_dict(),enabled=True)
        self.assertEqual(self.advisor.current(self.now)['key'],'temperature_hot_FR')

    def test_wheels_that_join_a_waiting_call_are_part_of_it(self):
        self.say(0.);self.read(20.,FL='high',FR='high')
        self.assertEqual(self.say(23.,**dict.fromkeys(WHEELS,'high')),[GROUP_PHRASES['high']])

    def test_a_wheel_still_warming_up_is_not_counted_as_told(self):
        said=[]
        for lap,front_left in enumerate((160,163,166,166)):
            for i in range(9):
                self.now=lap*100.+i;s=snapshot(self.now)
                wheels={w:replace(v,pressure_kpa=front_left if w=='FL' else 165.,pressure_state='low') for w,v in s.wheels.items()}
                self.advisor.observe(replace(s,lap=lap,wheels=wheels).to_dict(),enabled=True)
                event=self.advisor.current(self.now)
                if event and self.advisor.ack(event['id'],self.now):said.append((lap,event['text']))
        self.assertEqual(said,[(2,GROUP_PHRASES['low']),(3,PHRASES['pressure_low_FL'])])

    def test_it_comes_again_only_after_three_laps(self):
        self.say(0.);low=dict.fromkeys(WHEELS,'low');self.say(20.,**low)
        self.assertEqual(self.say(220.,7,**low),[])
        self.assertEqual(self.say(320.,8,**low),[GROUP_PHRASES['low']])
