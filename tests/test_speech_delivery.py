"""Pipeline delivery cleanup with async fakes; no providers/model/audio/OS/network.

Assertions run before IsolatedAsyncioTestCase's shutdown cancellation can hide an
orphan. The fake TTS uses the real bounded prefetch primitive and a blocked next
item to reproduce consumer playback failure/cancellation deterministically.
"""
from __future__ import annotations

import asyncio
from contextlib import aclosing
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from local_providers.base import Msg
from local_providers.engine_pipeline import PipelineEngine, PipelineSession
from speech_flow import prefetch_one


class PrefetchTTS:
    def __init__(self, *, block_first=False, complete=False):
        self.block_first, self.complete = block_first, complete
        self.next_started, self.source_closed, self.stream_closed = (
            asyncio.Event(), asyncio.Event(), asyncio.Event())
        self.release = asyncio.Event()
        self.source_tasks, self.texts = [], []
        self.close_task = None

    async def source(self):
        try:
            self.source_tasks.append(asyncio.current_task())
            if self.block_first:
                self.next_started.set()
                await self.release.wait()
            yield b"first-synthetic-wav"
            self.source_tasks.append(asyncio.current_task())
            self.next_started.set()
            if not self.complete:
                await self.release.wait()
            yield b"second-synthetic-wav"
        finally:
            self.source_closed.set()

    async def stream(self, text_iter):
        try:
            async for text in text_iter:
                self.texts.append(text)
            async with aclosing(prefetch_one(self.source())) as audio:
                async for chunk in audio:
                    yield chunk
        finally:
            await text_iter.aclose()
            self.close_task = asyncio.current_task()
            self.stream_closed.set()


class SpeechDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setup_delivery(self, tts, on_audio):
        engine = PipelineEngine({})  # Constructs configuration only, no warmup.
        session = PipelineSession("synthetic", "", [], None, False,
            tts=tts, on_audio=on_audio, on_response=AsyncMock())
        session._handle = SimpleNamespace(on_audio=on_audio)
        return engine, session

    def assert_closed_without_orphans(self, tts, before, delivery_task):
        self.assertTrue(tts.source_closed.is_set(), "source generator not closed synchronously")
        self.assertTrue(tts.stream_closed.is_set(), "outer TTS stream not closed synchronously")
        self.assertIs(tts.close_task, delivery_task, "cleanup escaped into async-generator finalization")
        self.assertTrue(all(task.done() for task in tts.source_tasks), "prefetch task survived delivery")
        self.assertEqual({task for task in asyncio.all_tasks() - before
                          if task is not asyncio.current_task() and not task.done()}, set(),
                         "orphan task exists before test runner cancellation")

    async def test_on_audio_error_closes_stream_and_blocked_prefetch_before_propagating(self):
        tts = PrefetchTTS()
        audio = []

        async def fail_playback(chunk):
            audio.append(chunk)
            await asyncio.wait_for(tts.next_started.wait(), 1)
            raise RuntimeError("synthetic playback failure")

        engine, session = self.setup_delivery(tts, fail_playback)
        before = asyncio.all_tasks()
        with self.assertRaisesRegex(RuntimeError, "synthetic playback failure"):
            await engine._deliver_response(session, Msg(role="model", text="Resposta sintética."))
        self.assert_closed_without_orphans(tts, before, asyncio.current_task())
        self.assertEqual(audio, [b"first-synthetic-wav"])
        self.assertEqual(tts.texts, ["Resposta sintética."])
        session.on_response.assert_awaited_once_with(Msg(role="model", text="Resposta sintética."))

    async def test_cancel_during_audio_callback_closes_pending_prefetch_before_task_ends(self):
        tts = PrefetchTTS()
        callback_entered = asyncio.Event()
        audio = []

        async def blocked_playback(chunk):
            audio.append(chunk)
            callback_entered.set()
            await asyncio.Event().wait()

        engine, session = self.setup_delivery(tts, blocked_playback)
        before = asyncio.all_tasks()
        delivery = asyncio.create_task(engine._deliver_response(session,
            Msg(role="model", text="Resposta cancelada.")), name="synthetic-speech-delivery")
        try:
            await asyncio.wait_for(callback_entered.wait(), 1)
            await asyncio.wait_for(tts.next_started.wait(), 1)
            self.assertFalse(tts.source_closed.is_set())
            delivery.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await delivery
            self.assert_closed_without_orphans(tts, before, delivery)
            self.assertEqual(audio, [b"first-synthetic-wav"])
            self.assertFalse(tts.release.is_set())  # No producer unblock needed.
        finally:
            if not delivery.done():
                delivery.cancel()
                await asyncio.gather(delivery, return_exceptions=True)

    async def test_cancel_before_first_audio_closes_waiting_source_and_stream(self):
        tts = PrefetchTTS(block_first=True)
        audio = AsyncMock()
        engine, session = self.setup_delivery(tts, audio)
        before = asyncio.all_tasks()
        delivery = asyncio.create_task(engine._deliver_response(session,
            Msg(role="model", text="Ainda sem áudio.")))
        try:
            await asyncio.wait_for(tts.next_started.wait(), 1)
            delivery.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await delivery
            self.assert_closed_without_orphans(tts, before, delivery)
            audio.assert_not_awaited()
            session.on_response.assert_awaited_once()
        finally:
            if not delivery.done():
                delivery.cancel()
                await asyncio.gather(delivery, return_exceptions=True)

    async def test_complete_delivery_keeps_audio_order_and_closes_stream_normally(self):
        tts = PrefetchTTS(complete=True)
        audio = AsyncMock()
        engine, session = self.setup_delivery(tts, audio)
        before = asyncio.all_tasks()
        await engine._deliver_response(session, Msg(role="model", text="Duas frases."))
        self.assert_closed_without_orphans(tts, before, asyncio.current_task())
        self.assertEqual([call.args[0] for call in audio.await_args_list],
                         [b"first-synthetic-wav", b"second-synthetic-wav"])
        self.assertEqual(tts.texts, ["Duas frases."])


if __name__ == "__main__":
    unittest.main()
