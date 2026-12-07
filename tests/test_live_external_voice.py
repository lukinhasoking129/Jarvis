"""External Live speech contract: fakes only, no SDK/network/audio/Tk/config."""
import asyncio
from contextlib import nullcontext
import queue
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from core import UserError
from live_audio import (ExternalSpeechDispatch, LiveConversation, LiveJob,
                        MAX_EXTERNAL_SPEECH_PENDING, MAX_LIVE_OUTPUT_CHARS)


def message(text=None, *, complete=False, interrupted=False, data=None, **extra):
    return NS(usage_metadata=None, data=data, tool_call=None,
              server_content=NS(interrupted=interrupted, turn_complete=complete,
                                output_transcription=NS(text=text) if text is not None else None,
                                input_transcription=None,
                                model_turn=NS(parts=[NS(text=text)])), **extra)


class Speech:
    def __init__(self):
        self.texts = []
        self.stops = 0
        self.called = threading.Event()
        self.stopped = threading.Event()
        self.thread_ids = []

    def say(self, text):
        self.texts.append(text)
        self.thread_ids.append(threading.get_ident())
        self.called.set()
        return len(self.texts)

    def stop(self):
        self.stops += 1
        self.stopped.set()


class ExternalVoiceTests(unittest.TestCase):
    def setUp(self):
        self.events = queue.Queue()
        self.live = LiveConversation(self.events, object())
        self.speech = Speech()
        self.job = LiveJob(12, external_speech=self.speech)
        self.live.job = self.job
        self.addCleanup(self.live.stop)

    def kinds(self):
        return [value[1] for kind, value in self.events.queue if kind == "live_event"]

    async def wait_event(self, event):
        self.assertTrue(await asyncio.wait_for(asyncio.to_thread(event.wait, 1), 2))

    def receive(self, messages, after=None):
        async def exercise():
            async def receive():
                for item in messages:
                    yield item
                if after:
                    await after()
                self.job.stop.set()
            await asyncio.wait_for(self.live._receive_audio(self.job, NS(receive=receive)), 3)
        asyncio.run(exercise())

    def test_start_snapshots_optional_independent_manager_and_rejects_bad_contract(self):
        with patch("live_audio.threading.Thread"):
            self.live.start(object(), external_speech=self.speech)
        self.assertIs(self.live.job.external_speech, self.speech)
        self.assertIsNone(self.live.job.external_dispatch)  # Lazy, never a Tk callback.
        with self.assertRaises(UserError):
            self.live.start(object(), external_speech=lambda text: None)
        with patch("live_audio.threading.Thread"):
            self.live.start(object())
        self.assertIsNone(self.live.job.external_speech)

    def test_completed_transcript_only_once_no_parts_or_native_pcm_and_provenance(self):
        owner = threading.get_ident()
        completed = threading.Event()
        original = self.live._emit
        def emit(job, kind, value=None):
            original(job, kind, value)
            if kind == "external_speech" and value["status"] == "queued":
                completed.set()
        self.live._emit = emit
        async def after():
            await self.wait_event(completed)
        self.receive([message("Olá ", data=b"1111"),
                      message("mundo.", data=b"22"),
                      message(complete=True), message(complete=True)], after)
        self.assertEqual(self.speech.texts, ["Olá mundo."])
        self.assertNotEqual(self.speech.thread_ids, [owner])
        self.assertEqual(len(self.job.playback), 0)
        self.assertEqual(self.job.output_bytes_received, 6)  # Still billed!
        self.assertNotIn("speaking", self.kinds())
        self.assertNotIn("output_level", self.kinds())
        queued = next(value[2] for kind, value in self.events.queue
                      if value[1] == "external_speech" and value[2]["status"] == "queued")
        self.assertEqual(queued["session_id"], self.job.session_id)
        self.assertTrue(queued["turn_id"])
        self.assertEqual(queued["token"], 1)
        self.assertEqual(self.job.turns, 2)

    def test_equal_transcription_deltas_preserve_legitimate_repeated_words(self):
        async def after():
            await self.wait_event(self.speech.called)
        self.receive([message("Sim, "), message("sim, "),
                      message("sim, ", complete=True)], after)
        self.assertEqual(self.speech.texts, ["Sim, sim, sim,"])

    def test_interrupted_payload_is_not_spoken_and_next_turn_is_independent(self):
        async def after():
            await self.wait_event(self.speech.called)
        self.receive([message("Antigo"),
                      message("Não falar", interrupted=True, complete=True, data=b"bad"),
                      message("Novo turno.", complete=True)], after)
        self.assertEqual(self.speech.texts, ["Novo turno."])
        self.assertIn("interrupted", self.kinds())
        self.assertEqual(len(self.job.playback), 0)

    def test_interruption_rejects_late_output_until_boundary_or_new_input(self):
        async def after():
            await self.wait_event(self.speech.called)
        fresh = message("New input response", complete=True)
        fresh.server_content.input_transcription = NS(text="Novo pedido")
        self.receive([message("Old partial"), message(interrupted=True),
                      message("Old trailing", complete=True),
                      message(interrupted=True), fresh], after)
        self.assertEqual(self.speech.texts, ["New input response"])

    def test_tool_cancellation_does_not_submit_cancelled_turn(self):
        self.receive([message("Não falar"),
                      message(" nem depois", complete=True, tool_call_cancellation=object())])
        self.assertEqual(self.speech.texts, [])

    def test_expired_turn_does_not_submit_speech(self):
        self.job.expired.set()
        self.receive([message("Não falar", complete=True)])
        self.assertEqual(self.speech.texts, [])

    def test_only_bounded_complete_transcripts_are_spoken(self):
        self.receive([message("a" * (MAX_LIVE_OUTPUT_CHARS + 200), complete=True)])
        self.assertEqual(self.speech.texts, [])  # Do not speak a truncated answer.
        text = next(value[2] for kind, value in self.events.queue if value[1] == "turn")
        self.assertEqual(len(text), MAX_LIVE_OUTPUT_CHARS)
        self.assertTrue(any(value[1] == "external_speech" and value[2]["status"] == "error"
                            for kind, value in self.events.queue))

    def test_unspoken_turn_is_flagged_before_turn(self):
        cases = (
            # A server interruption clears the text, so only a cancelled turn keeps text to flag.
            ("cancelado", [message("Parcial"), message(complete=True, tool_call_cancellation=object())]),
            ("longo", [message("a" * (MAX_LIVE_OUTPUT_CHARS + 200), complete=True)]),
        )
        for name, messages in cases:
            with self.subTest(name):
                self.events.queue.clear()
                self.job = LiveJob(13, external_speech=Speech())
                self.speech = self.job.external_speech
                self.live.job = self.job
                self.receive(messages)
                self.assertEqual(self.speech.texts, [])
                kinds = self.kinds()
                self.assertIn("turn", kinds)
                self.assertEqual(kinds[kinds.index("turn") - 1], "turn_unspoken")

    def test_spoken_turn_has_no_unspoken_flag(self):
        async def after():
            await self.wait_event(self.speech.called)
        self.receive([message("Resposta completa.", complete=True)], after)
        self.assertEqual(self.speech.texts, ["Resposta completa."])
        self.assertIn("turn", self.kinds())
        self.assertNotIn("turn_unspoken", self.kinds())

    def test_partial_transcript_at_disconnect_is_never_submitted(self):
        self.receive([message("Resposta incompleta")])
        self.assertEqual(self.speech.texts, [])

    def test_reconnect_retires_partial_text_and_new_turn_has_new_provenance(self):
        old_context = self.live._turn_context(self.job)
        self.job.session_handle = "fake-resume"
        async def first():
            async def receive():
                yield message("Private partial old")
                yield message(go_away=object())
            result = await self.live._receive_audio(self.job, NS(receive=receive))
            self.assertEqual(result, "resume")
        asyncio.run(first())
        self.assertFalse(self.job.stop.is_set())
        self.assertEqual(self.speech.texts, [])
        queued = threading.Event()
        original = self.live._emit
        def emit(job, kind, value=None):
            original(job, kind, value)
            if kind == "external_speech" and value["status"] == "queued":
                queued.set()
        self.live._emit = emit
        async def after():
            await self.wait_event(queued)
        self.receive([message("New response", complete=True)], after)
        self.assertEqual(self.speech.texts, ["New response"])
        provenance = next(value[2] for kind, value in self.events.queue
                          if value[1] == "external_speech" and value[2]["status"] == "queued")
        self.assertNotEqual(provenance["turn_id"], old_context.turn_id)
        self.assertEqual(provenance["session_id"], old_context.session_id)

    def test_external_failure_is_safe_status_and_never_native_fallback(self):
        finished = threading.Event()
        key = "AIza" + "A" * 35
        def fail(text):
            raise RuntimeError("Secret " + key)
        self.speech.say = fail
        original = self.live._emit
        def emit(job, kind, value=None):
            original(job, kind, value)
            if kind == "external_speech" and value["status"] == "error":
                finished.set()
        self.live._emit = emit
        async def after():
            await self.wait_event(finished)
        self.receive([message("Uma resposta", complete=True, data=b"pcm")], after)
        self.assertNotIn(key, repr(list(self.events.queue)))
        self.assertNotIn("speaking", self.kinds())
        self.assertEqual(len(self.job.playback), 0)

    def test_receiver_interruption_and_stop_continue_even_when_say_is_blocked(self):
        entered, release = threading.Event(), threading.Event()
        def blocked(text):
            self.speech.texts.append(text)
            entered.set()
            release.wait(3)
            return 42
        self.speech.say = blocked
        async def exercise():
            async def receive():
                yield message("Premier", complete=True)
                await self.wait_event(entered)
                yield message("Stale queued", complete=True)
                yield message(interrupted=True)
                self.assertIn("interrupted", self.kinds())
                self.live.stop()  # Must return without waiting for synthesis/worker.
                self.assertTrue(self.job.stop.is_set())
            try:
                await asyncio.wait_for(self.live._receive_audio(self.job, NS(receive=receive)), 2)
            finally:
                release.set()
        asyncio.run(exercise())
        self.assertTrue(self.speech.stopped.wait(1))
        self.assertEqual(self.speech.texts, ["Premier"])
        self.assertFalse(any(value[1] == "external_speech" and value[2]["status"] == "queued"
                             for kind, value in self.events.queue))

    def test_stop_and_ptt_cancel_external_without_synthetic_meter(self):
        self.live.set_ptt(True, held=True)
        self.assertTrue(self.speech.stopped.wait(1))
        self.speech.stopped.clear()
        self.live.stop()
        self.assertTrue(self.speech.stopped.wait(1))
        self.assertNotIn("output_level", self.kinds())

    def test_native_default_still_plays_pcm(self):
        self.job.external_speech = None
        self.receive([message("Nativa", complete=True, data=b"pcm")])
        self.assertEqual(self.job.playback.read(3), b"pcm")
        self.assertIn("speaking", self.kinds())
        self.assertEqual(self.speech.texts, [])

    def test_external_work_creates_input_only_no_native_output_settings_or_stream(self):
        # Import before patch.dict snapshots sys.modules: NumPy's extension must
        # not be unloaded by that mock and imported twice in the same process.
        import numpy  # noqa: F401
        fake_sd = NS(InputStream=Mock(return_value=nullcontext()),
                     OutputStream=Mock(side_effect=AssertionError("native output forbidden")),
                     check_output_settings=Mock(side_effect=AssertionError("native check forbidden")))
        ledger = NS(reserve=Mock(return_value="reservation"), release=Mock())
        self.live.ledger = ledger
        connection = NS(mode="vertex", validate=Mock(), load_auth=Mock())
        async def run(*args):
            self.job.stop.set()
        self.live._run = run
        with patch.dict("sys.modules", {"sounddevice": fake_sd, "google": NS(genai=NS(types=object())),
                                        "google.genai": NS(types=object())}), \
             patch("live_audio.resolve_device", return_value=0), \
             patch("live_audio.input_rate", return_value=16000):
            self.live._work(self.job, connection, None, "Gacrux", .9, False, False, False)
        fake_sd.InputStream.assert_called_once()
        fake_sd.OutputStream.assert_not_called()
        fake_sd.check_output_settings.assert_not_called()
        ledger.release.assert_called_once_with("reservation")
        self.assertNotIn("output_level", self.kinds())
        self.assertTrue(any(value[1] == "state" and "cobrança" in value[2]
                            for kind, value in self.events.queue))

    def test_external_config_keeps_native_audio_model_and_output_transcription(self):
        class Value:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        types = NS(**{name: Value for name in (
            "HttpOptions", "LiveConnectConfig", "SpeechConfig", "VoiceConfig", "PrebuiltVoiceConfig",
            "AudioTranscriptionConfig", "RealtimeInputConfig", "AutomaticActivityDetection",
            "SessionResumptionConfig", "ContextWindowCompressionConfig", "SlidingWindow")},
            Modality=NS(AUDIO="AUDIO"))
        seen = {}
        class Connect:
            async def __aenter__(self):
                return object()
            async def __aexit__(self, *args):
                return False
        def connect(**kwargs):
            seen.update(kwargs)
            return Connect()
        async def close():
            pass
        genai = NS(Client=lambda **kwargs: NS(aio=NS(live=NS(connect=connect), aclose=close)))
        async def drive(*args):
            self.job.stop.set()
        self.live._drive_session = drive
        asyncio.run(self.live._run(self.job, NS(project="fake", credentials=object()),
                                  queue.Queue(), 16000, threading.Event(), threading.Event(),
                                  "Gacrux", .9, False, False, False, "reservation", genai, types))
        self.assertEqual(seen["config"].response_modalities, ["AUDIO"])
        self.assertIsInstance(seen["config"].output_audio_transcription, Value)
        self.assertIn("native-audio", seen["model"])


class DispatchTests(unittest.TestCase):
    def test_handoff_is_bounded_and_stale_queue_is_cleared_on_cancel(self):
        entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
        texts, statuses = [], []
        def say(text):
            texts.append(text)
            entered.set()
            release.wait(3)
            return 1
        dispatch = ExternalSpeechDispatch(NS(say=say, stop=stopped.set),
                                          lambda ctx, status, **info: statuses.append((status, info)))
        context = NS(turn_id="turn")
        try:
            self.assertTrue(dispatch.submit("running", context, lambda: False))
            self.assertTrue(entered.wait(1))
            for index in range(MAX_EXTERNAL_SPEECH_PENDING):
                self.assertTrue(dispatch.submit(str(index), context, lambda: False))
            self.assertFalse(dispatch.submit("overflow", context, lambda: False))
            self.assertEqual(len(dispatch.pending), MAX_EXTERNAL_SPEECH_PENDING)
            dispatch.stop(close=True)
        finally:
            dispatch.stop(close=True)
            release.set()
        self.assertTrue(stopped.wait(1))
        self.assertEqual(texts, ["running"])
        self.assertEqual([status for status, _ in statuses], ["error"])

    def test_captured_turn_cancel_prevents_late_enqueue(self):
        speech = Speech()
        dispatch = ExternalSpeechDispatch(speech, lambda *args, **kwargs: None)
        cancelled = threading.Event()
        cancelled.set()
        try:
            self.assertFalse(dispatch.submit("stale", NS(turn_id="old"), cancelled.is_set))
        finally:
            dispatch.stop(close=True)
        self.assertEqual(speech.texts, [])


if __name__ == "__main__":
    unittest.main()
