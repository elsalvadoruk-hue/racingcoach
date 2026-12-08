"""Capture/PTT cancellation uses temporary storage, synthetic contexts and no SDK."""
import asyncio
from collections import OrderedDict
from copy import deepcopy
from types import MethodType
import threading
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from local_speech import DialogueEvent, LocalQuestion
from voice_coach import VoiceCoach
import test_local_speech as fixtures


class CaptureDialogueLifecycleTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.QuestionTests.setUp

    async def prompt(self, identifier='first'):
        reply = await self.service.ask(LocalQuestion(owner=self.runtime.owner, capture_id=identifier,
                                                    text='얼마나 남았어'))
        token = reply['dialogue']['id']
        await self.service.dialogue_event('ready', DialogueEvent(owner=self.runtime.owner,
            dialogue_id=token, capture_id=identifier))
        return token

    async def event(self, action, token, **extra):
        return await self.service.dialogue_event(action, DialogueEvent(owner=self.runtime.owner,
            dialogue_id=token, **extra))

    def real_capture(self):
        self.coach.lock = threading.RLock()
        self.coach.captures = OrderedDict()
        self.coach.capture = MethodType(VoiceCoach.capture, self.coach)
        self.coach.capture_context = MethodType(VoiceCoach.capture_context, self.coach)
        return self.coach.capture()

    async def test_cancelled_reservation_cannot_be_revived_by_late_capture_or_begin(self):
        token = await self.prompt()
        self.assertTrue((await self.event('begin', token))['accepted'])
        self.assertEqual(self.service.dialogue.state['reservation'], '@starting')
        self.assertTrue((await self.event('cancel', token, reason='recording_failed'))['cancelled'])
        self.assertIsNone(self.service.dialogue.state)
        capture = self.real_capture()
        self.assertIsNone(self.service.dialogue.state)
        bound = await self.event('begin', token, capture_id=capture['capture_id'])
        self.assertFalse(bound['accepted'])
        reply = await self.service.ask(LocalQuestion(owner=self.runtime.owner,
            capture_id=capture['capture_id'], text='응', dialogue_id=token))
        self.assertIsNone(reply['note']['context']['local_question']['topic'])
        self.assertFalse(reply['audio_parts'])

    async def test_abandoned_capture_only_retains_bounded_position_and_does_not_claim_dialogue(self):
        token = await self.prompt()
        before = deepcopy(self.service.dialogue.state)
        for _ in range(70):
            self.real_capture() if not hasattr(self.coach, 'captures') else self.coach.capture()
        self.assertEqual(len(self.coach.captures), 64)
        self.assertEqual(self.service.dialogue.state, before)
        self.assertIsNone(self.service.dialogue.state['reservation'])
        self.assertTrue((await self.event('begin', token))['accepted'])

    async def test_late_begin_after_cancellation_cannot_claim_a_new_question(self):
        old = await self.prompt()
        await self.event('begin', old)
        await self.event('cancel', old, reason='recording_failed')
        new = await self.prompt('new-question')
        self.assertFalse((await self.event('begin', old, capture_id='old-capture'))['accepted'])
        self.assertEqual(self.service.dialogue.state['id'], new)
        self.assertIsNone(self.service.dialogue.state['reservation'])
        self.assertTrue((await self.event('begin', new, capture_id='new-capture'))['accepted'])
        reply = await self.service.ask(LocalQuestion(owner=self.runtime.owner,
            capture_id='new-capture', text='응', dialogue_id=new))
        self.assertEqual(reply['note']['context']['local_question']['topic'], 'race_time')

    async def test_reservation_ttl_rejects_confirmation_and_standalone_question_still_works(self):
        now = [100.]
        self.service.dialogue.clock = lambda: now[0]
        token = await self.prompt()
        await self.event('begin', token)
        now[0] += 25
        self.assertFalse((await self.event('begin', token, capture_id='expired'))['accepted'])
        self.assertIsNone(self.service.dialogue.state)
        reply = await self.service.ask(LocalQuestion(owner=self.runtime.owner,
            capture_id='standalone', text='현재 연료'))
        self.assertEqual(reply['note']['context']['local_question']['topic'], 'fuel')

    async def test_old_dialogue_event_after_session_transition_preserves_new_prompt(self):
        for action in ('ready', 'begin', 'cancel'):
            with self.subTest(action=action):
                old = await self.prompt('old-'+action)
                reached, release = asyncio.Event(), asyncio.Event()
                real_to_thread = asyncio.to_thread
                delayed = False

                async def delay_context(function, *args, **kwargs):
                    nonlocal delayed
                    if function == self.coach.live.context and not delayed:
                        delayed = True
                        previous = deepcopy(self.context)
                        reached.set()
                        await release.wait()
                        return previous
                    return await real_to_thread(function, *args, **kwargs)

                with patch('local_speech.asyncio.to_thread', side_effect=delay_context):
                    pending = asyncio.create_task(self.event(action, old, capture_id='old-'+action))
                    await reached.wait()
                    self.context['snapshot']['run_id'] += '-next'
                    new_scope = self.service.scope(self.runtime.owner, self.context, 1000.)
                    current = self.service.dialogue.offer(new_scope, 'new-'+action, 'fuel', context=self.context)
                    release.set()
                    await pending
                self.assertEqual(self.service.dialogue.state['id'] if self.service.dialogue.state else None,
                                 current['id'])

    async def test_old_owner_begin_finishing_after_new_owner_offer_cannot_clear_it(self):
        old = await self.prompt()
        reached, release = asyncio.Event(), asyncio.Event()
        real_to_thread = asyncio.to_thread

        async def delay_context(function, *args, **kwargs):
            if function == self.coach.live.context:
                previous = deepcopy(self.context); reached.set(); await release.wait(); return previous
            return await real_to_thread(function, *args, **kwargs)

        with patch('local_speech.asyncio.to_thread', side_effect=delay_context):
            pending = asyncio.create_task(self.event('begin', old))
            await reached.wait()
            self.runtime.owner = 'new-owner'
            scope = self.service.scope(self.runtime.owner, self.context, 1000.)
            new = self.service.dialogue.offer(scope, 'new-owner-question', 'fuel', context=self.context)
            release.set()
            try:
                await pending
            except HTTPException as error:
                self.assertEqual(error.status_code, 409)
        self.assertEqual(self.service.dialogue.state['id'] if self.service.dialogue.state else None, new['id'])

    async def test_old_owner_after_capture_lookup_cannot_claim_new_owner_prompt(self):
        old = await self.prompt()
        await self.event('begin', old)
        reached, release = asyncio.Event(), asyncio.Event()
        real_to_thread = asyncio.to_thread

        async def delay_capture(function, *args, **kwargs):
            if function == self.coach.capture_context:
                previous = deepcopy(self.context); reached.set(); await release.wait(); return previous
            return await real_to_thread(function, *args, **kwargs)

        with patch('local_speech.asyncio.to_thread', side_effect=delay_capture):
            pending = asyncio.create_task(self.event('begin', old, capture_id='old-recording'))
            await reached.wait()
            self.runtime.owner = 'new-owner'
            scope = self.service.scope(self.runtime.owner, self.context, 1000.)
            new = self.service.dialogue.offer(scope, 'new-owner-question', 'fuel', context=self.context)
            release.set()
            with self.assertRaises(HTTPException) as raised:
                await pending
            self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(self.service.dialogue.state['id'], new['id'])
        self.assertIsNone(self.service.dialogue.state['reservation'])

    async def test_changed_consent_while_metadata_waits_cannot_claim_new_consent_prompt(self):
        old = await self.prompt()
        reached, release = asyncio.Event(), asyncio.Event()
        real_to_thread = asyncio.to_thread
        consent = [1000.]

        async def delay_context(function, *args, **kwargs):
            if function == self.coach.live.context:
                previous = deepcopy(self.context); reached.set(); await release.wait(); return previous
            return await real_to_thread(function, *args, **kwargs)

        with patch('local_speech.require_logs', side_effect=lambda: consent[0]), \
                patch('local_speech.asyncio.to_thread', side_effect=delay_context):
            pending = asyncio.create_task(self.event('begin', old))
            await reached.wait(); consent[0] = 1001.
            scope = self.service.scope(self.runtime.owner, self.context, consent[0])
            new = self.service.dialogue.offer(scope, 'renewed-consent', 'fuel', context=self.context)
            release.set()
            with self.assertRaises(HTTPException) as raised:
                await pending
            self.assertEqual(raised.exception.status_code, 403)
        self.assertEqual(self.service.dialogue.state['id'], new['id'])

    async def test_question_storage_wait_cannot_offer_old_scope_or_return_stale_audio(self):
        original_context = deepcopy(self.context)
        for boundary in ('save', 'update'):
            for change in ('owner', 'run', 'game', 'consent'):
                with self.subTest(boundary=boundary, change=change):
                    self.context = deepcopy(original_context)
                    self.live.game = original_context['game']
                    self.runtime.owner = 'test-owner'
                    self.service.dialogue.clear()
                    consent = [1000.]
                    original = getattr(self.store, boundary)
                    changed = False

                    def delayed_storage(*args, **kwargs):
                        nonlocal changed
                        result = original(*args, **kwargs)
                        if not changed:
                            changed = True
                            if change == 'owner':
                                self.runtime.owner = 'new-owner'
                                with self.service.dialogue_lock:
                                    self.service.dialogue.clear()
                            elif change == 'run':
                                self.context['snapshot']['run_id'] = 'next-run'
                            elif change == 'game':
                                self.context['game'] = 'iracing'
                                self.live.game = 'iracing'
                            else:
                                consent[0] = 1001.
                        return result

                    with patch.object(self.store, boundary, side_effect=delayed_storage), \
                            patch('local_speech.require_logs', side_effect=lambda: consent[0]):
                        reply = await self.service.ask(LocalQuestion(owner='test-owner',
                            capture_id=f'late-{boundary}-{change}', text='현재 연료'))
                    self.assertTrue(changed)
                    self.assertIsNone(reply['dialogue'])
                    self.assertEqual(reply['audio_parts'], [])
                    self.assertTrue(reply['warning'])
                    self.assertIsNone(self.service.dialogue.state)
                    self.live.game = original_context['game']
