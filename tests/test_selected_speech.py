"""Selected remote-route speech contracts, using no network, model or audio HW.

The real manager loop runs on the test loop so cancellation barriers are explicit.
Only the injected synchronous player uses a thread, with cooperative stop/drain
controlled by Events. Cleanup is asserted before unittest cancels leftover tasks.
"""
from __future__ import annotations

import asyncio
from contextlib import aclosing
import queue
import threading
import unittest
from unittest.mock import patch

from selected_speech import SelectedSpeech


CONFIG = {"profile_id": "synthetic-profile", "timeout_seconds": 2}


class FakeProvider:
    def __init__(self, *, blocked=False, failure=None, chunks=(b"synthetic-wav",),
                 shutdown_failure=None, delays=(), shutdown_blocked=False):
        self.blocked = blocked
        self.failure = failure
        self.chunks = chunks
        self.delays = delays
        self.shutdown_failure = shutdown_failure
        self.shutdown_blocked = shutdown_blocked
        self.shutdown_release = asyncio.Event()
        self.shutdown_cancelled = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = asyncio.Event()
        self.shutdown_entered = asyncio.Event()
        self.shutdown_finished = asyncio.Event()
        self.texts = []
        self.source = None
        self.stream_task = None
        self.close_task = None
        self.shutdown_task = None
        self.shutdown_calls = 0
        self.source_closed_at_shutdown = False

    async def stream(self, source):
        self.source = source
        self.stream_task = asyncio.current_task()
        try:
            # Deliberately leave the one-item source suspended at its yield.
            # The provider must close it, even on playback/synthesis cancellation.
            self.texts.append(await anext(source))
            self.entered.set()
            if self.blocked:
                await self.release.wait()
            if self.failure is not None:
                raise self.failure
            for index, chunk in enumerate(self.chunks):
                if index < len(self.delays):
                    await asyncio.sleep(self.delays[index])
                yield chunk
        finally:
            await source.aclose()
            self.close_task = asyncio.current_task()
            self.closed.set()

    async def shutdown(self):
        self.shutdown_calls += 1
        self.shutdown_task = asyncio.current_task()
        self.source_closed_at_shutdown = self.source is None or self.source.ag_frame is None
        self.shutdown_entered.set()
        try:
            if self.shutdown_blocked:
                await self.shutdown_release.wait()
            if self.shutdown_failure is not None:
                raise self.shutdown_failure
        except asyncio.CancelledError:
            self.shutdown_cancelled = True
            raise
        finally:
            self.shutdown_finished.set()


class FakeSignals:
    def __init__(self):
        self.playbacks = []
        self.levels = []

    def playback(self, key, playing):
        self.playbacks.append((key, playing))

    def output(self, level):
        self.levels.append(level)


class CooperativePlayer:
    """A player which sees stop but does not return until the test permits drain."""
    def __init__(self):
        self.entered = threading.Event()
        self.stop_seen = threading.Event()
        self.allow_drain = threading.Event()
        self.finished = threading.Event()
        self.calls = []
        self.callback = None
        self.level_callback = None
        self.stop_event = None

    def __call__(self, wav, preference, stop_event, *, on_started, on_level, gain=1.0):
        self.calls.append((wav, preference))
        if len(self.calls) > 1:
            on_started()
            return {"cancelled": False}
        self.callback = on_started
        self.level_callback = on_level
        self.stop_event = stop_event
        on_started()
        if on_level is not None:
            on_level(.25)
        self.entered.set()
        try:
            if not stop_event.wait(3):
                raise AssertionError("manager never signalled cooperative audio stop")
            self.stop_seen.set()
            if not self.allow_drain.wait(3):
                raise AssertionError("test did not permit audio drain")
            return {"cancelled": True}
        finally:
            self.finished.set()


class SelectedSpeechTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.managers = []
        self.players = []
        self.runners = []
        self.calls = []
        self.providers = []
        self.before = asyncio.all_tasks()

    async def asyncTearDown(self):
        for speech in self.managers:
            speech.close()
        for player in self.players:
            player.allow_drain.set()
        for provider in self.providers:
            if isinstance(provider, FakeProvider):
                provider.shutdown_release.set()
        if self.runners:
            await asyncio.wait_for(asyncio.gather(*self.runners, return_exceptions=True), 3)
        for speech in self.managers:
            thread = speech._thread
            if thread is not None and thread is not threading.current_thread():
                await asyncio.to_thread(thread.join, 3)
                self.assertFalse(thread.is_alive(), "selected-speech worker survived close")
        self.assertEqual({task for task in asyncio.all_tasks() - self.before
                          if task is not asyncio.current_task() and not task.done()}, set(),
                         "speech task survived explicit manager cleanup")

    def manager(self, providers, *, player=None, signals=None, config=None, real_thread=False):
        self.providers.extend(providers)
        iterator = iter(providers)

        def factory(snapshot):
            self.calls.append((snapshot, threading.get_ident()))
            return next(iterator)

        if player is None:
            def player(wav, preference, stop_event, *, on_started, on_level, gain=1.0):
                on_started()
                return {"cancelled": False}
        speech = SelectedSpeech(queue.Queue(), config or CONFIG,
                                {"device": {"index": 7}}, provider_factory=factory,
                                player=player, signals=signals)
        self.managers.append(speech)
        if not real_thread:
            # Keep say() from starting a second worker; exercise the real _run
            # state machine on this controlled test loop instead.
            speech._thread = threading.current_thread()
            self.runners.append(asyncio.create_task(speech._run()))
        return speech

    async def wait(self, event):
        await asyncio.wait_for(event.wait(), 2)

    async def wait_thread(self, event):
        self.assertTrue(await asyncio.to_thread(event.wait, 2), "thread barrier timed out")

    async def wait_cancelling(self, provider):
        # stop_event is set by say() synchronously, before _run observes it.
        # Waiting for Task.cancelling() proves _run reached its awaited drain.
        async with asyncio.timeout(2):
            while not provider.stream_task.cancelling():
                await asyncio.sleep(0)

    async def events_until_done(self, speech, token):
        result = []
        async with asyncio.timeout(3):
            while True:
                try:
                    event = speech.events.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(.001)
                    continue
                result.append(event)
                owner, emitted_token, kind, value = self.unpack(event)
                self.assertIs(owner, speech)
                if kind == "speech_done" and emitted_token == token:
                    return result

    def unpack(self, event):
        self.assertEqual(event[0], "selected_speech_event")
        owner, token, kind, value = event[1]
        self.assertIsInstance(token, int)
        return owner, token, kind, value

    def drain(self, speech):
        events = []
        while not speech.events.empty():
            events.append(speech.events.get_nowait())
        return events

    def assert_provider_closed(self, provider):
        self.assertTrue(provider.closed.is_set(), "stream not deterministically closed")
        self.assertIsNone(provider.source.ag_frame, "source not deterministically closed")
        self.assertIs(provider.close_task, provider.stream_task,
                      "stream cleanup escaped into async-generator finalization")
        self.assertEqual(provider.shutdown_calls, 1)
        self.assertTrue(provider.shutdown_finished.is_set())
        self.assertTrue(provider.source_closed_at_shutdown,
                        "provider shutdown preceded source/stream cleanup")

    async def test_success_sanitizes_text_preserves_order_and_closes_source_before_shutdown(self):
        provider = FakeProvider(chunks=(b"first", b"second"))
        signals = FakeSignals()
        played = []

        def player(wav, preference, stop_event, *, on_started, on_level, gain=1.0):
            played.append((wav, preference, stop_event))
            on_started()
            on_level(.5)
            return {"cancelled": False}

        speech = self.manager([provider], player=player, signals=signals)
        token = speech.say('<think>private reasoning</think> **Olá** [amigo](https://example.invalid).')
        events = await self.events_until_done(speech, token)
        self.assertEqual(provider.texts, ["Olá amigo."])
        self.assertEqual([call[0] for call in played], [b"first", b"second"])
        self.assertTrue(all(call[1] == {"device": {"index": 7}} for call in played))
        self.assertEqual(signals.levels, [.5, .5])
        self.assertEqual([playing for _, playing in signals.playbacks], [True, False, True, False])
        self.assertEqual(len({key for key, _ in signals.playbacks}), 1)
        self.assertEqual(self.unpack(events[-1])[2:], ("speech_done", (token, True)))
        self.assert_provider_closed(provider)

    async def test_multi_sentence_progress_preserves_all_chunks(self):
        provider = FakeProvider(chunks=(b'one', b'two', b'three'))
        played = []

        def player(wav, preference, stop_event, *, on_started, on_level, gain=1.0):
            played.append(wav)
            on_started()
            return {'cancelled': False}

        speech = self.manager([provider], player=player)
        token = speech.say('Primeira frase. Segunda frase. Terceira frase.')
        events = await self.events_until_done(speech, token)
        statuses = [self.unpack(event)[3] for event in events
                    if self.unpack(event)[2] == 'speech_status']
        self.assertEqual(played, [b'one', b'two', b'three'])
        self.assertTrue(any('aguardando trecho 2/3' in status for status in statuses))
        self.assertTrue(any('falando trecho 3/3' in status for status in statuses))
        self.assertEqual(provider.texts, ['Primeira frase. Segunda frase. Terceira frase.'])
        self.assertEqual(self.unpack(events[-1])[3], (token, True))
        self.assert_provider_closed(provider)

    async def test_partial_timeout_reports_played_count_and_preserves_full_source(self):
        provider = FakeProvider(chunks=(b'one', b'two'), delays=(0, 1.3))
        speech = self.manager([provider], config={**CONFIG, 'timeout_seconds': 1})
        token = speech.say('Primeira frase. Segunda frase.')
        events = await self.events_until_done(speech, token)
        statuses = [self.unpack(event)[3] for event in events
                    if self.unpack(event)[2] == 'speech_status']
        self.assertTrue(any('aguardando trecho 2/2' in status for status in statuses))
        self.assertTrue(any('limite de espera atingido; 1/2 trechos reproduzidos' in status
                            for status in statuses))
        self.assertTrue(any('texto integral preservado' in status for status in statuses))
        self.assertEqual(provider.texts, ['Primeira frase. Segunda frase.'])
        self.assertEqual(self.unpack(events[-1])[3], (token, False))
        self.assert_provider_closed(provider)

    async def test_empty_speech_completes_without_provider_or_player(self):
        speech = self.manager([])
        token = speech.say("  \n\t")
        events = await self.events_until_done(speech, token)
        self.assertEqual(len(events), 1)
        self.assertEqual(self.unpack(events[0])[2:], ("speech_done", (token, True)))
        self.assertEqual(self.calls, [])

    async def test_config_and_output_preference_are_snapshots(self):
        config = dict(CONFIG)
        preference = {"device": {"index": 7}}
        provider = FakeProvider()
        speech = self.manager([provider], config=config)
        config["profile_id"] = "changed-outside"
        # The actual constructor, independent of the helper's default preference.
        other = SelectedSpeech(queue.Queue(), CONFIG, preference,
                               provider_factory=lambda config: None, player=lambda *a: None)
        self.managers.append(other)
        preference["device"]["index"] = 100
        self.assertEqual(other.output_preference, {"device": {"index": 7}})
        token = speech.say("Resposta.")
        await self.events_until_done(speech, token)
        self.assertEqual(self.calls[0][0]["profile_id"], "synthetic-profile")

    async def test_synthesis_failure_is_reported_once_without_retry_or_fallback(self):
        provider = FakeProvider(failure=RuntimeError("synthetic secret response body"))
        played = []
        speech = self.manager([provider], player=lambda *args, **kwargs: played.append(args))
        with patch("local_providers.tts_voicestudio.VoiceStudioTTS",
                   side_effect=AssertionError("implicit fallback provider")):
            token = speech.say("Texto preservado.")
            events = await self.events_until_done(speech, token)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(played, [])
        self.assertEqual(self.unpack(events[-1])[3], (token, False))
        self.assertNotIn("synthetic secret", repr(events))
        self.assertEqual(sum("falha de síntese ou reprodução" in str(event) for event in events), 1)
        self.assert_provider_closed(provider)

    async def test_provider_factory_failure_emits_failure_done_without_retry(self):
        speech = self.manager([])
        token = speech.say("Sem servidor.")
        events = await self.events_until_done(speech, token)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.unpack(events[-1])[3], (token, False))

    async def test_playback_failure_closes_suspended_stream_and_balances_signals(self):
        provider = FakeProvider(chunks=(b"first", b"must-not-play"))
        signals = FakeSignals()
        played = []

        def player(wav, preference, stop_event, *, on_started, on_level, gain=1.0):
            played.append(wav)
            on_started()
            raise RuntimeError("synthetic audio failure")

        speech = self.manager([provider], player=player, signals=signals)
        token = speech.say("Duas frases.")
        events = await self.events_until_done(speech, token)
        self.assertEqual(played, [b"first"])
        self.assertEqual([flag for _, flag in signals.playbacks], [True, False])
        self.assertEqual(self.unpack(events[-1])[3], (token, False))
        self.assert_provider_closed(provider)

    async def test_synthesis_timeout_has_no_retry_and_closes_waiting_source(self):
        provider = FakeProvider(blocked=True)
        speech = self.manager([provider], config={**CONFIG, "timeout_seconds": 1})
        token = speech.say("Prazo limitado.")
        await self.wait(provider.entered)
        events = await self.events_until_done(speech, token)
        self.assertFalse(provider.release.is_set())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.unpack(events[-1])[3], (token, False))
        self.assert_provider_closed(provider)

    async def test_timeout_budget_covers_entire_utterance_not_each_chunk(self):
        provider = FakeProvider(chunks=(b"first", b"late"), delays=(.6, .6))
        played = []
        speech = self.manager([provider], config={**CONFIG, "timeout_seconds": 1},
                              player=lambda wav, *args, **kwargs: played.append(wav))
        token = speech.say("Duas frases no mesmo orçamento.")
        events = await self.events_until_done(speech, token)
        self.assertEqual(played, [b"first"])
        self.assertEqual(self.unpack(events[-1])[3], (token, False))
        self.assert_provider_closed(provider)

    async def check_stop_during_synthesis(self, *, close):
        provider = FakeProvider(blocked=True)
        speech = self.manager([provider])
        old_token = speech.say("Síntese bloqueada.")
        await self.wait(provider.entered)
        self.drain(speech)
        speech.close() if close else speech.stop()
        await self.wait(provider.shutdown_finished)
        if close:
            await asyncio.wait_for(self.runners[-1], 2)
        self.assertGreater(speech.generation, old_token)
        self.assertEqual(self.drain(speech), [], "cancelled generation emitted fresh UI events")
        self.assertFalse(provider.release.is_set())
        self.assert_provider_closed(provider)
        if close:
            self.assertIsNone(speech.say("Não pode reabrir."))
            self.assertIsNone(speech._loop)
            self.assertIsNone(speech._wake)

    async def test_stop_during_synthesis_cancels_and_closes_without_late_done(self):
        await self.check_stop_during_synthesis(close=False)

    async def test_close_during_synthesis_drains_and_rejects_future_say(self):
        await self.check_stop_during_synthesis(close=True)

    async def check_stop_during_audio(self, *, close):
        provider = FakeProvider()
        player = CooperativePlayer()
        self.players.append(player)
        signals = FakeSignals()
        speech = self.manager([provider], player=player, signals=signals)
        speech.say("Áudio bloqueado.")
        await self.wait_thread(player.entered)
        self.drain(speech)
        speech.close() if close else speech.stop()
        await self.wait_thread(player.stop_seen)
        self.assertFalse(provider.shutdown_entered.is_set(), "provider closed before player drained")
        self.assertFalse(provider.closed.is_set(), "stream closed before player drained")
        self.assertFalse(player.finished.is_set())
        if close:
            self.assertFalse(self.runners[-1].done(), "close abandoned an active audio thread")
        # Late callbacks must not publish UI events or reactivate output signals.
        old_playbacks, old_levels = list(signals.playbacks), list(signals.levels)
        player.callback()
        player.level_callback(.99)
        self.assertEqual(signals.playbacks, old_playbacks)
        self.assertEqual(signals.levels, old_levels)
        self.assertEqual(self.drain(speech), [])
        player.allow_drain.set()
        await self.wait(provider.shutdown_finished)
        self.assertTrue(player.finished.is_set())
        self.assert_provider_closed(provider)
        self.assertFalse(signals.playbacks[-1][1])
        self.assertEqual(self.drain(speech), [])

    async def test_stop_during_audio_signals_then_waits_for_cooperative_player_drain(self):
        await self.check_stop_during_audio(close=False)

    async def test_close_during_audio_does_not_abandon_player_or_stream(self):
        await self.check_stop_during_audio(close=True)

    async def test_latest_pending_is_bounded_while_previous_audio_drains(self):
        first, latest = FakeProvider(), FakeProvider()
        player = CooperativePlayer()
        self.players.append(player)
        speech = self.manager([first, latest], player=player)
        speech.say("Primeiro.")
        await self.wait_thread(player.entered)
        speech.say("Descartar inicial.")
        await self.wait_thread(player.stop_seen)
        await self.wait_cancelling(first)
        # _run has captured pending and awaits old task's cooperative drain.
        for index in range(100):
            speech.say(f"Descartar {index}.")
        newest_token = speech.say("Somente a última.")
        self.assertEqual(speech._pending, (newest_token, "Somente a última."))
        self.assertEqual(len(self.calls), 1, "synthesis overlapped an undrained player")
        self.drain(speech)
        player.allow_drain.set()
        await self.wait(latest.entered)
        self.assertEqual(latest.texts, ["Somente a última."], "stale captured pending started synthesis")
        await self.events_until_done(speech, newest_token)
        self.assertEqual(len(self.calls), 2)
        self.assert_provider_closed(first)
        self.assert_provider_closed(latest)

    async def test_stop_discards_captured_pending_and_manager_can_speak_again(self):
        first, resumed = FakeProvider(), FakeProvider()
        player = CooperativePlayer()
        self.players.append(player)
        speech = self.manager([first, resumed], player=player)
        speech.say("Primeiro áudio.")
        await self.wait_thread(player.entered)
        speech.say("Pedido pendente descartado.")
        await self.wait_cancelling(first)
        speech.stop()
        self.assertIsNone(speech._pending)
        player.allow_drain.set()
        await self.wait(first.shutdown_finished)
        self.assertEqual(len(self.calls), 1)
        token = speech.say("Retomada explícita.")
        await self.events_until_done(speech, token)
        self.assertEqual(resumed.texts, ["Retomada explícita."])
        self.assertEqual(len(self.calls), 2)
        self.assert_provider_closed(first)
        self.assert_provider_closed(resumed)

    async def test_close_discards_already_captured_pending_while_audio_drains(self):
        provider = FakeProvider()
        player = CooperativePlayer()
        self.players.append(player)
        speech = self.manager([provider], player=player)
        speech.say("Ainda tocando.")
        await self.wait_thread(player.entered)
        speech.say("Não deve iniciar depois do encerramento.")
        await self.wait_cancelling(provider)
        speech.close()
        self.assertIsNone(speech._pending)
        player.allow_drain.set()
        await asyncio.wait_for(self.runners[-1], 2)
        self.assertEqual(len(self.calls), 1, "closed manager started captured pending synthesis")
        self.assert_provider_closed(provider)

    async def test_queued_events_carry_owner_and_token_for_consumer_freshness(self):
        provider = FakeProvider(blocked=True)
        speech = self.manager([provider])
        token = speech.say("Primeiro token.")
        await self.wait(provider.entered)
        queued = self.drain(speech)
        self.assertTrue(queued)
        speech.stop()
        speech._emit(token, "speech_done", (token, True))
        self.assertEqual(self.drain(speech), [])
        for event in queued:
            owner, queued_token, _, _ = self.unpack(event)
            self.assertIs(owner, speech)
            self.assertEqual(queued_token, token)
            self.assertNotEqual(queued_token, owner.generation,
                                "already queued events cannot be recognized as stale")
        await self.wait(provider.shutdown_finished)

    async def test_replacement_instances_have_distinct_token_domains(self):
        first = self.manager([])
        second = self.manager([])
        first_token = first.say("")
        second_token = second.say("")
        self.assertNotEqual(first_token, second_token)
        await self.events_until_done(first, first_token)
        await self.events_until_done(second, second_token)

    async def test_shutdown_failure_still_emits_one_failed_done(self):
        provider = FakeProvider(shutdown_failure=RuntimeError("synthetic shutdown failure"))
        speech = self.manager([provider])
        token = speech.say("Fechar provider.")
        events = await self.events_until_done(speech, token)
        self.assertEqual(self.unpack(events[-1])[3], (token, False))
        self.assertEqual(sum(self.unpack(event)[2] == "speech_done" for event in events), 1)
        self.assert_provider_closed(provider)

    async def test_playback_timeout_signals_stop_and_waits_for_audio_drain(self):
        provider = FakeProvider()
        player = CooperativePlayer()
        self.players.append(player)
        speech = self.manager([provider], player=player,
                              config={**CONFIG, "timeout_seconds": 1})
        token = speech.say("Limite durante áudio.")
        await self.wait_thread(player.entered)
        await self.wait_thread(player.stop_seen)
        self.assertFalse(provider.closed.is_set())
        self.assertFalse(provider.shutdown_entered.is_set())
        self.assertFalse(player.finished.is_set())
        self.assertFalse(any(self.unpack(event)[2] == "speech_done"
                             for event in self.drain(speech)))
        player.allow_drain.set()
        events = await self.events_until_done(speech, token)
        self.assertEqual(self.unpack(events[-1])[3], (token, False))
        self.assertTrue(player.finished.is_set())
        self.assertEqual(len(self.calls), 1)
        self.assert_provider_closed(provider)

    async def test_close_during_provider_shutdown_drains_cleanup_without_cancelling_it(self):
        provider = FakeProvider(shutdown_blocked=True)
        speech = self.manager([provider])
        speech.say("Encerramento cooperativo.")
        await self.wait(provider.shutdown_entered)
        self.drain(speech)
        speech.close()
        # Ensure manager observed close, rather than just racing teardown.
        async with asyncio.timeout(2):
            while not provider.stream_task.cancelling() and not self.runners[-1].done():
                await asyncio.sleep(0)
        self.assertFalse(provider.shutdown_cancelled, "close cancelled provider cleanup")
        self.assertFalse(provider.shutdown_finished.is_set(), "shutdown was not drained")
        self.assertFalse(self.runners[-1].done(), "worker exited before shutdown drained")
        provider.shutdown_release.set()
        await asyncio.wait_for(self.runners[-1], 2)
        self.assertTrue(provider.shutdown_finished.is_set())
        self.assertFalse(provider.shutdown_cancelled)
        self.assertEqual(self.drain(speech), [])
        self.assert_provider_closed(provider)

    async def test_real_worker_owns_provider_and_close_releases_its_loop(self):
        # Thread-safe provider variant: use only threading events across loops.
        entered, closed = threading.Event(), threading.Event()
        ownership = []

        class ThreadProvider:
            async def stream(self, source):
                ownership.append((threading.get_ident(), asyncio.get_running_loop()))
                try:
                    async with aclosing(source):
                        async for text in source:
                            entered.set()
                            await asyncio.Event().wait()
                            yield b"unreachable"
                finally:
                    closed.set()

            async def shutdown(self):
                ownership.append((threading.get_ident(), asyncio.get_running_loop()))

        speech = self.manager([ThreadProvider()], real_thread=True)
        speech.say("Worker real, áudio falso.")
        await self.wait_thread(entered)
        speech.close()
        await asyncio.to_thread(speech._thread.join, 2)
        self.assertFalse(speech._thread.is_alive())
        self.assertTrue(closed.is_set())
        self.assertEqual(len(ownership), 2)
        self.assertEqual(ownership[0], ownership[1])
        self.assertNotEqual(ownership[0][0], threading.get_ident())
        self.assertEqual(self.calls[0][1], ownership[0][0])
        self.assertIsNone(speech._loop)
        self.assertIsNone(speech._wake)


class PiperEngineTests(unittest.TestCase):
    """engine='piper' with a fake provider and a fake player: no voice, audio or model."""
    CONFIG = {"voice": "pt_BR-faber-medium", "model_dir": "unused", "sample_rate": 22050,
              "timeout_seconds": 5}

    def make(self, calls, output=None, gain=None):
        class FakePiper:
            def __init__(self, config):
                calls["config"] = config

            async def stream(self, source):
                async for text in source:
                    calls["texts"].append(text)
                    yield b"synthetic-wav"

            async def shutdown(self):
                calls["shutdown"] = True

        def player(wav, output_preference, stop_event, on_started=None, on_level=None, gain=None):
            calls["played"].append((wav, output_preference, gain))
            if on_started is not None:
                on_started()
            return {}

        self.events = queue.Queue()
        return SelectedSpeech(self.events, self.CONFIG, output, provider_factory=FakePiper,
                              player=player, gain=gain, engine="piper")

    def wait_done(self, token):
        statuses = []
        while True:
            _, (_, emitted, kind, value) = self.events.get(timeout=5)
            if kind == "speech_status":
                statuses.append(value)
            if kind == "speech_done" and emitted == token:
                return statuses, value

    def test_piper_plays_on_chosen_output_with_volume_and_piper_wording(self):
        calls = {"texts": [], "played": []}
        output = {"name": "Alto-falante X", "hostapi": "MME"}
        speech = self.make(calls, output, gain=lambda: 0.3)
        try:
            token = speech.say("Olá, tudo bem?")
            statuses, done = self.wait_done(token)
        finally:
            speech.close()
        self.assertEqual(done, (token, True))
        self.assertTrue(calls["texts"])
        self.assertEqual(calls["played"][0][1:], (output, 0.3))
        self.assertTrue(any("Piper" in text for text in statuses))
        for text in statuses:
            self.assertNotIn("VoiceStudio", text)
            self.assertNotIn("OmniVoice", text)
            self.assertNotIn("servidor", text)

    def test_piper_needs_only_a_sane_timeout_and_no_profile(self):
        for bad in (0, 601, "120", True):
            with self.subTest(timeout=bad):
                with self.assertRaises(ValueError):
                    SelectedSpeech(queue.Queue(), dict(self.CONFIG, timeout_seconds=bad), engine="piper")
        SelectedSpeech(queue.Queue(), dict(self.CONFIG, timeout_seconds=1), engine="piper").close()


if __name__ == "__main__":
    unittest.main()
