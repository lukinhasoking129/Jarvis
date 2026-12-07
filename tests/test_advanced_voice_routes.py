"""Headless voice routing contracts; fake streams/transport, no physical audio."""
import asyncio
import io
import queue
import sys
import threading
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import wave

import numpy as np
from audio import CaptureJob, VoiceInput
from live_audio import LiveConversation, LiveJob


class HoldCaptureTests(unittest.TestCase):
    def test_keyup_before_worker_opens_device_prevents_any_stream_or_probe(self):
        events = queue.Queue()
        voice = VoiceInput(events)
        voice.job = job = CaptureJob(1, hold_mode=True)
        self.assertFalse(job.listening.is_set())
        self.assertTrue(voice.finish())
        sd = ModuleType("sounddevice")
        sd.InputStream = Mock(side_effect=AssertionError("No physical stream"))
        with patch.dict(sys.modules, {"sounddevice": sd}), patch("audio.resolve_device") as resolve:
            voice._work(job, None, False, .1)
        resolve.assert_not_called()
        sd.InputStream.assert_not_called()
        self.assertFalse(any(value[1] == "voice_audio" for _, value in list(events.queue)))
        self.assertFalse(job.cancelled.is_set())  # finish is not cancellation

    def test_record_hold_allocates_fresh_token_cancels_old_and_only_schedules_worker(self):
        voice = VoiceInput(queue.Queue())
        voice.job = old = CaptureJob(4)
        with patch("audio.threading.Thread") as thread:
            identifier = voice.record({"name": "Mic", "hostapi": "Fake"}, silence_seconds=.5, hold_mode=True)
        self.assertTrue(old.stop.is_set())
        self.assertTrue(old.cancelled.is_set())
        self.assertEqual(identifier, voice.job.id)
        self.assertTrue(voice.job.hold_mode)
        self.assertFalse(voice.job.cancelled.is_set())
        self.assertFalse(voice.job.stop.is_set())
        self.assertIs(thread.call_args.kwargs["args"][0], voice.job)
        thread.return_value.start.assert_called_once()

    def test_hold_ignores_silence_until_release_and_emits_bounded_pcm(self):
        events = queue.Queue()
        voice = VoiceInput(events)
        voice.job = job = CaptureJob(3, hold_mode=True)
        queue_type = queue.Queue
        total_blocks = 72
        class ReleaseQueue(queue_type):
            consumed = 0
            def get(self, *args, **kwargs):
                value = super().get(*args, **kwargs)
                self.consumed += 1
                if self.consumed == total_blocks:
                    job.stop.set()  # human key-up, not VAD / worker termination
                return value
        sd = ModuleType("sounddevice")
        sd.PortAudioError = RuntimeError
        sd.query_devices = Mock(return_value={"default_samplerate": 16000})
        sd.check_input_settings = Mock()
        stream = Mock()
        class Stream:
            def __init__(self, **kwargs):
                self.callback = kwargs["callback"]
                stream.construct(**kwargs)
            def __enter__(self):
                for index in range(total_blocks):
                    data = np.full((480, 1), .03 if index < 12 else 0, dtype=np.float32)
                    self.callback(data, 480, None, False)
                stream.enter()
                return self
            def __exit__(self, *args):
                stream.exit()
        sd.InputStream = Stream
        with patch.dict(sys.modules, {"sounddevice": sd}), patch("audio.queue.Queue", ReleaseQueue):
            voice._work(job, None, False, .1)
        audio = [value for _, (_, kind, value) in list(events.queue) if kind == "voice_audio"]
        self.assertEqual(len(audio), 1)
        wav, seconds = audio[0]
        self.assertAlmostEqual(seconds, total_blocks * .03)
        with wave.open(io.BytesIO(wav), "rb") as reader:
            self.assertEqual((reader.getnchannels(), reader.getsampwidth(), reader.getframerate()), (1, 2, 16000))
            self.assertEqual(reader.getnframes(), total_blocks * 480)
        self.assertFalse(job.listening.is_set())
        self.assertFalse(job.cancelled.is_set())
        stream.enter.assert_called_once()
        stream.exit.assert_called_once()

    def test_cancelled_hold_never_publishes_captured_audio(self):
        events = queue.Queue()
        voice = VoiceInput(events)
        voice.job = job = CaptureJob(4, hold_mode=True)
        voice.cancel()
        sd = ModuleType("sounddevice")
        sd.InputStream = Mock(side_effect=AssertionError("Cancelled capture must not open"))
        with patch.dict(sys.modules, {"sounddevice": sd}):
            voice._work(job, None, False, .1)
        self.assertTrue(events.empty())
        sd.InputStream.assert_not_called()


class LivePttUploadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.live = LiveConversation(queue.Queue(), object())
        self.live.job = self.job = LiveJob(8)
        self.blocks = queue.Queue()
        self.session = SimpleNamespace(send_realtime_input=AsyncMock())
        self.types = SimpleNamespace(Blob=lambda **values: SimpleNamespace(**values))

    async def send_media(self):
        await self.live._send_media(self.job, self.session, self.blocks, 16000,
            threading.Event(), threading.Event(), False, self.types)

    async def test_released_ptt_discards_queued_microphone_data_without_upload(self):
        self.live.set_ptt(True, held=False)
        self.blocks.put(np.full(640, .05, dtype=np.float32))
        async def stop(_delay):
            self.job.stop.set()
        with patch("live_audio.asyncio.sleep", side_effect=stop):
            await self.send_media()
        self.session.send_realtime_input.assert_not_awaited()
        self.assertEqual(self.job.audio_bytes_sent, 0)
        self.assertFalse(self.job.sent_audio.is_set())

    async def test_held_ptt_uploads_voice_and_release_sends_end_once_not_session_close(self):
        self.job.playback.append(b"old response")
        self.live.set_ptt(True, held=True)
        self.assertEqual(len(self.job.playback), 0)
        for _ in range(6):
            self.blocks.put(np.full(640, .05, dtype=np.float32))
        async def sent(**kwargs):
            if "audio" in kwargs:
                self.live.set_ptt(True, held=False)
            elif kwargs.get("audio_stream_end"):
                self.job.stop.set()
        self.session.send_realtime_input.side_effect = sent
        await self.send_media()
        calls = self.session.send_realtime_input.await_args_list
        self.assertTrue(any("audio" in call.kwargs for call in calls))
        ends = [call for call in calls if call.kwargs.get("audio_stream_end")]
        self.assertEqual(len(ends), 1)
        self.assertFalse(self.job.ptt_end_pending.is_set())
        self.assertGreater(self.job.audio_bytes_sent, 0)
        self.assertTrue(self.job.sent_audio.is_set())
        self.assertIs(self.live.job, self.job)

    async def test_release_during_multiple_filtered_chunks_stops_remaining_upload(self):
        self.live.set_ptt(True, held=True)
        self.blocks.put(np.full(640, .05, dtype=np.float32))
        gate = SimpleNamespace(feed=Mock(return_value=[np.ones(640, dtype=np.float32)] * 3))
        async def sent(**kwargs):
            if "audio" in kwargs:
                self.live.set_ptt(True, held=False)
            elif kwargs.get("audio_stream_end"):
                self.job.stop.set()
        self.session.send_realtime_input.side_effect = sent
        with patch("live_audio.LiveNoiseGate", return_value=gate):
            await self.send_media()
        audio = [call for call in self.session.send_realtime_input.await_args_list if "audio" in call.kwargs]
        self.assertEqual(len(audio), 1)
        self.assertEqual(self.job.audio_bytes_sent, 1280)


TEXT = "Agora vou conferir os detalhes da configuração antes de explicar os próximos passos com cuidado."


class AppVoiceRoutesTests(unittest.TestCase):
    def setUp(self):
        from assistente import App, CONVERSATION_MODES
        from local_runtime import LocalPipelineRuntime
        from voice_integration import VoiceSessionPolicy
        self.app = app = App.__new__(App)
        app.closed = False
        app._ptt_mode = app._ptt_held = False
        app.conversation = True
        app.rearm_epoch = 0
        app.wake = SimpleNamespace(stop=Mock())
        app.speaker = SimpleNamespace(stop=Mock())
        app.live_active = False
        app.live = SimpleNamespace(set_ptt=Mock())
        app.conversation_mode = SimpleNamespace(get=lambda: CONVERSATION_MODES[2])
        app._pipeline_running = True
        app._pipeline_working = False
        app._pipeline_result_queue = queue.Queue()
        app._approval_lock = threading.Lock()
        app._pending_local_approvals = {}
        self.runtime = app._pipeline_runtime = LocalPipelineRuntime(None, "", [], app._pipeline_result_queue,
            on_turn_cancel=app._revoke_local_approvals)
        self.runtime.ready.set()
        app.recording = False
        app.busy = False
        app.voice = SimpleNamespace(record=Mock(return_value=19), finish=Mock(return_value=True))
        app.audio_preference = {"name": "Selected mic", "hostapi": "Fake API"}
        app.output_preference = {"name": "Selected speaker", "hostapi": "Fake API"}
        app.silence_seconds = SimpleNamespace(get=lambda: 1.25)
        app.mic_button = Mock()
        app.status = Mock()
        app.start_local_pipeline = Mock()
        app._update_pipeline_controls = Mock()
        app.root = SimpleNamespace(after=Mock())
        app._audio_explicit_user = threading.Event()
        self.now = 100.0
        app._voice_session = VoiceSessionPolicy(voices=(), clock=lambda: self.now)

    def active_turn(self):
        self.runtime._active_cancel_event = threading.Event()
        self.runtime.turn_task = Mock()
        self.runtime.turn_task.done.return_value = False
        self.runtime.loop = SimpleNamespace(call_soon_threadsafe=Mock())
        self.app._pipeline_working = True
        return self.runtime._active_cancel_event

    def test_held_interrupt_revokes_consent_without_stopping_session_or_starting_second_mic(self):
        old_event = self.active_turn()
        old_worker_cancelled = self.runtime.turn_cancellation_predicate()
        pending = SimpleNamespace(decide=Mock())
        self.app._pending_local_approvals["old-call"] = pending
        self.app._ptt_press()
        self.assertTrue(old_event.is_set())
        self.assertTrue(old_worker_cancelled())
        self.assertFalse(self.runtime.stop_event.is_set())
        self.assertTrue(self.runtime.ready.is_set())
        self.runtime.loop.call_soon_threadsafe.assert_called_once_with(self.runtime.turn_task.cancel)
        self.assertTrue(pending.decide.call_args_list)
        self.assertTrue(all(call.args == (False,) for call in pending.decide.call_args_list))
        self.app.voice.record.assert_not_called()
        self.app._ptt_press()  # keyboard auto-repeat does not repeat cancellation
        self.runtime.loop.call_soon_threadsafe.assert_called_once()
        self.app._pending_local_approvals.clear()  # worker acknowledges rejected request
        self.app._pipeline_result_queue.put(("turn_done", None))
        self.app._poll_pipeline()
        self.assertFalse(self.app._pipeline_working)
        delay, resume = self.app.root.after.call_args.args
        self.assertEqual(delay, 400)
        resume()
        self.app.voice.record.assert_called_once_with(self.app.audio_preference,
            silence_seconds=1.25, hold_mode=True)
        self.assertTrue(self.app._audio_explicit_user.is_set())
        # A new turn must not rehabilitate old worker approval/cancellation tokens.
        self.runtime._active_cancel_event = threading.Event()
        self.assertFalse(self.runtime.turn_cancellation_predicate()())
        self.assertTrue(old_worker_cancelled())
        self.assertTrue(old_event.is_set())

    def test_quick_release_during_interruption_does_not_record_when_old_turn_finishes(self):
        self.active_turn()
        self.app._ptt_press()
        self.app._ptt_release()
        self.app._pipeline_result_queue.put(("turn_done", None))
        self.app._poll_pipeline()
        self.app.root.after.call_args.args[1]()
        self.app.voice.record.assert_not_called()
        self.app.voice.finish.assert_not_called()
        self.assertFalse(self.runtime.stop_event.is_set())

    def test_deferred_capture_cannot_cross_session_replacement(self):
        self.active_turn()
        self.app._ptt_press()
        self.app._pipeline_result_queue.put(("turn_done", None))
        self.app._poll_pipeline()
        self.app._pipeline_runtime = SimpleNamespace(ready=threading.Event())
        self.app.root.after.call_args.args[1]()
        self.app.voice.record.assert_not_called()

    def test_capture_sets_echo_bypass_and_timestamp_before_record_call(self):
        self.app._voice_session.playback_started(TEXT, started_at=100, duration_seconds=1)
        self.app._ptt_mode = self.app._ptt_held = True
        def record(*args, **kwargs):
            self.assertTrue(self.app._audio_explicit_user.is_set())
            self.assertEqual(self.app._audio_captured_at, 100.25)
            return 20
        self.app.voice.record.side_effect = record
        with patch("assistente.time.monotonic", return_value=100.25):
            self.app._start_pipeline_audio_capture()
        self.now = 500  # recognition delay must use original capture time
        policy = self.app._voice_session
        self.assertIsNone(policy.filter_transcript(TEXT, captured_at=self.app._audio_captured_at))
        self.assertEqual(policy.filter_transcript(TEXT, explicit_user=self.app._audio_explicit_user.is_set(),
            captured_at=self.app._audio_captured_at), TEXT)
        self.app.recording = False
        self.app._ptt_mode = False
        self.app.voice.record.side_effect = None
        with patch("assistente.time.monotonic", return_value=501):
            self.app._start_pipeline_audio_capture()
        self.assertFalse(self.app._audio_explicit_user.is_set())
        self.assertEqual(self.app._audio_captured_at, 501)
        self.assertEqual(self.app.voice.record.call_args.kwargs, {"silence_seconds": 1.25})


class SelectedOutputAppTests(unittest.TestCase):
    def setUp(self):
        from assistente import App
        from voice_integration import VoiceSessionPolicy
        self.app = App.__new__(App)
        self.app.output_preference = {"name": "Selected speaker", "hostapi": "Fake API"}
        self.app._voice_session = self.policy = VoiceSessionPolicy(voices=(), clock=lambda: 100)
        self.stop = threading.Event()
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(16000)
            writer.writeframes(b"\x01\x00" * 1600)
        self.wav = buffer.getvalue()

    def test_selected_output_identity_cancel_event_and_actual_start_guard_order(self):
        receipt = {"identity": self.app.output_preference, "cancelled": False}
        def play(wav, preference, stop, *, on_started=None, on_level=None, gain=None):
            self.assertIs(wav, self.wav)
            self.assertIs(preference, self.app.output_preference)
            self.assertIs(stop, self.stop)
            self.assertEqual(gain, 1.0)  # no voice_volume set: the app default reaches the driver
            self.assertFalse(self.policy.playback_active)
            self.assertEqual(self.policy.filter_transcript(TEXT, captured_at=100), TEXT)
            self.assertTrue(callable(on_started))
            on_started()  # fake driver has now actually started its selected stream
            self.assertTrue(self.policy.playback_active)
            self.assertIsNone(self.policy.filter_transcript(TEXT, captured_at=100))
            self.assertEqual(self.policy.filter_transcript(TEXT, explicit_user=True, captured_at=100), TEXT)
            return receipt
        with patch("device_audio.play_wav", side_effect=play) as output:
            self.assertIs(self.app._play_wav_bytes(self.wav, self.stop, text=TEXT), receipt)
        output.assert_called_once()
        self.assertFalse(self.policy.playback_active)
        self.assertIsNone(self.policy.filter_transcript(TEXT, captured_at=100))  # bounded tail remains

    def test_device_failure_before_start_never_registers_unplayed_text(self):
        from device_audio import DeviceAudioError
        with patch("device_audio.play_wav", side_effect=DeviceAudioError("Selected output missing")) as output:
            with self.assertRaises(DeviceAudioError):
                self.app._play_wav_bytes(self.wav, self.stop, text=TEXT)
        output.assert_called_once()
        self.assertFalse(self.policy.playback_active)
        self.assertEqual(self.policy.filter_transcript(TEXT, captured_at=100), TEXT)

    def test_error_after_actual_start_finishes_guard_but_never_retries_or_redirects(self):
        from device_audio import DeviceAudioError
        def play(wav, preference, stop, *, on_started=None, on_level=None, gain=None):
            on_started()
            self.assertTrue(self.policy.playback_active)
            raise DeviceAudioError("Chosen stream write failed")
        with patch("device_audio.play_wav", side_effect=play) as output:
            with self.assertRaises(DeviceAudioError):
                self.app._play_wav_bytes(self.wav, self.stop, text=TEXT)
        output.assert_called_once()
        self.assertFalse(self.policy.playback_active)

    def test_no_text_chunk_does_not_finish_unrelated_guard_or_guess_whole_response(self):
        token = self.policy.playback_started(TEXT)
        def play(wav, preference, stop, *, on_started=None, on_level=None, gain=None):
            if on_started is not None:
                on_started()
            return {"cancelled": False}
        with patch("device_audio.play_wav", side_effect=play):
            self.app._play_wav_bytes(self.wav, self.stop)
        self.assertTrue(self.policy.playback_active)
        self.policy.playback_finished(token)
        self.assertFalse(self.policy.playback_active)

    def test_real_device_adapter_registers_only_after_fake_stream_started_and_finishes(self):
        from tests import test_device_audio as fixtures
        sd = fixtures.FakeSD()
        self.app.output_preference = dict(fixtures.SPEAKER)
        original_start = fixtures.FakeStream.start
        original_write = fixtures.FakeStream.write
        def start(stream):
            self.assertFalse(self.policy.playback_active)
            original_start(stream)
        def write(stream, pcm):
            self.assertTrue(stream.started)
            self.assertTrue(self.policy.playback_active)
            return original_write(stream, pcm)
        with patch.dict(sys.modules, {"sounddevice": sd}), patch.object(fixtures.FakeStream, "start", start), \
                patch.object(fixtures.FakeStream, "write", write):
            receipt = self.app._play_wav_bytes(self.wav, self.stop, text=TEXT)
        self.assertEqual(receipt["identity"], fixtures.SPEAKER)
        self.assertEqual(receipt["frames_written"], 1600)
        self.assertEqual(sd.streams[0].kwargs["device"], 1)
        self.assertTrue(sd.streams[0].closed)
        self.assertFalse(self.policy.playback_active)

    def test_real_device_adapter_start_failure_never_registers_echo_and_closes(self):
        from tests import test_device_audio as fixtures
        from device_audio import DeviceAudioError
        sd = fixtures.FakeSD()
        sd.fail_start = True
        self.app.output_preference = dict(fixtures.SPEAKER)
        with patch.dict(sys.modules, {"sounddevice": sd}):
            with self.assertRaises(DeviceAudioError):
                self.app._play_wav_bytes(self.wav, self.stop, text=TEXT)
        self.assertEqual(len(sd.streams), 1)
        self.assertTrue(sd.streams[0].closed)
        self.assertEqual(sd.streams[0].writes, [])
        self.assertFalse(self.policy.playback_active)
        self.assertEqual(self.policy.filter_transcript(TEXT, captured_at=100), TEXT)

    def test_pre_cancelled_output_never_calls_driver_or_registers_guard(self):
        self.stop.set()
        with patch("device_audio.play_wav") as output:
            self.app._play_wav_bytes(self.wav, self.stop, text=TEXT)
        output.assert_not_called()
        self.assertFalse(self.policy.playback_active)
        self.assertEqual(self.policy.filter_transcript(TEXT, captured_at=100), TEXT)


class TextAndReplaySpeechRouteTests(unittest.TestCase):
    """Real App (temp store, fake speakers) through the text route and replay; no audio device."""
    def setUp(self):
        from tests import test_advanced_app_startup as fixtures
        self.fixtures = fixtures

    def answer(self, h, text="Resposta sintética para a rota de texto."):
        app = h.app
        app.request_cancel = threading.Event()
        app.request_inflight = True
        app.events.put(("answer", ("Pergunta sintética", text, 0.25, 0.0, None, 0)))
        app.poll()
        return text

    def test_text_route_antonio_speaks_with_app_speaker(self):
        with self.fixtures.AdvancedAppStartupTests().host(audio={"tts_backend": "antonio"}) as h:
            h.app.speak_enabled.set(True)
            text = self.answer(h)
            h.app.speaker.say.assert_called_once_with(text)

    def test_text_route_piper_speaks_with_text_speech_worker(self):
        worker = Mock()
        with self.fixtures.AdvancedAppStartupTests().host(audio={"tts_backend": "piper"}) as h:
            h.app.speak_enabled.set(True)
            with patch("voicestudio_host.text_speech", return_value=worker) as route:
                text = self.answer(h)
            route.assert_called_once_with(h.app, force=False)
            worker.say.assert_called_once_with(text)
            h.app.speaker.say.assert_not_called()

    def test_text_route_voice_error_shows_its_message_without_fallback(self):
        from voicestudio_host import VoicePreferencesError
        message = "Nenhuma voz Piper instalada para este idioma. Escolha outra voz em Configurações › Voz e áudio."
        with self.fixtures.AdvancedAppStartupTests().host(audio={"tts_backend": "piper"}) as h:
            h.app.speak_enabled.set(True)
            with patch("voicestudio_host.text_speech", side_effect=VoicePreferencesError(message)):
                text = self.answer(h)
            h.app.speaker.say.assert_not_called()
            self.assertEqual(h.app.speech_status.get(), message)
            self.assertEqual(h.app.last_answer, text)

    def test_replay_antonio_speaks_with_app_speaker(self):
        with self.fixtures.AdvancedAppStartupTests().host(audio={"tts_backend": "antonio"}) as h:
            h.app.last_answer = "Repetição sintética"
            h.app.replay()
            h.app.speaker.say.assert_called_once_with("Repetição sintética")

    def test_replay_piper_speaks_with_text_speech_worker(self):
        worker = Mock()
        with self.fixtures.AdvancedAppStartupTests().host(audio={"tts_backend": "piper"}) as h:
            h.app.last_answer = "Repetição sintética"
            with patch("voicestudio_host.text_speech", return_value=worker) as route:
                h.app.replay()
            route.assert_called_once_with(h.app, force=True)
            worker.say.assert_called_once_with("Repetição sintética")
            h.app.speaker.say.assert_not_called()

    def test_replay_voice_error_shows_its_message_without_fallback(self):
        from voicestudio_host import VoicePreferencesError
        message = "Nenhuma voz Piper instalada para este idioma. Escolha outra voz em Configurações › Voz e áudio."
        with self.fixtures.AdvancedAppStartupTests().host(audio={"tts_backend": "piper"}) as h:
            h.app.last_answer = "Repetição sintética"
            with patch("voicestudio_host.text_speech", side_effect=VoicePreferencesError(message)):
                h.app.replay()
            h.app.speaker.say.assert_not_called()
            self.assertEqual(h.app.speech_status.get(), message)


if __name__ == "__main__":
    unittest.main()
