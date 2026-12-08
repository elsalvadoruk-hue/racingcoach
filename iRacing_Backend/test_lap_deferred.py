"""Missed factual lap calls get one fresh, preemptible information opportunity."""
import unittest

import test_race_radio as fixtures


class DeferredLapTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.RaceRadioTests()
        self.f.setUp()

    def complete(self, **values):
        self.f.tick(lap_completed=3,lap_last_s=103.,**values)
        return next(e for e in self.f.events() if e['key']=='lap_time')

    def deferred(self):
        return [e for e in self.f.events() if e.get('deferred_lap')]

    def test_missed_lap_has_separate_low_priority_prepared_opportunity(self):
        original=self.complete()
        self.f.wait(2.2)
        items=self.deferred()
        self.assertEqual(len(items),1)
        event=items[0]
        self.assertEqual(event['key'],'lap_time_deferred')
        self.assertEqual(event['original_event_id'],original['id'])
        self.assertEqual(event['lap_delivery_key'],original['lap_delivery_key'])
        self.assertEqual(event['priority'],1)
        self.assertTrue(event['prepared_only'])
        self.assertFalse(event.get('immediate'))

    def test_started_or_late_started_original_is_never_repeated(self):
        for late in (False,True):
            with self.subTest(late=late):
                self.setUp()
                original=self.complete()
                if late:self.f.wait(2.2)
                self.f.radio.delivery(original['id'],'started')
                self.f.wait(2.2)
                self.assertEqual(self.deferred(),[])

    def test_next_lap_correction_pits_or_red_invalidates_the_old_information(self):
        for change in ({'lap_completed':4,'lap_last_s':104.}, {'lap_last_s':102.},
                       {'on_pit_road':True},{'session_flags':0x10}):
            with self.subTest(change=change):
                self.setUp();self.complete();self.f.wait(2.2)
                identifier=self.deferred()[0]['id']
                self.f.tick(**change)
                self.assertIsNone(self.f.radio.get(identifier,self.f.now))

    def test_same_run_reconnect_keeps_unheard_candidate_but_new_run_clears_it(self):
        self.complete()
        self.f.tick(advance=2.2)
        self.assertEqual(len(self.deferred()),1)
        self.f.tick(run='other')
        self.assertEqual(self.deferred(),[])

    def test_opportunity_expires_and_never_regenerates(self):
        self.complete();self.f.wait(2.2)
        self.assertEqual(len(self.deferred()),1)
        self.f.wait(42.)
        self.assertEqual(self.deferred(),[])

    def test_pit_entry_permanently_cancels_the_old_lap(self):
        self.complete();self.f.wait(2.2)
        identifier=self.deferred()[0]['id']
        self.f.tick(on_pit_road=True)
        self.f.tick(on_pit_road=False)
        self.assertIsNone(self.f.radio.get(identifier,self.f.now))
        self.assertEqual(self.deferred(),[])

    def test_lone_and_open_qualifying_keep_factual_lap_opportunities(self):
        for kind in ('Lone Qualify','Open Qualify'):
            with self.subTest(kind=kind):
                self.setUp();self.f.meta['session_type']=kind
                self.complete();self.f.wait(2.2)
                self.assertEqual(len(self.deferred()),1)


if __name__=='__main__':unittest.main()
