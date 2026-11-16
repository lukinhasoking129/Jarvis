import importlib.util
import io
import queue
import sys
import types
import unittest
import wave
from unittest.mock import MagicMock, patch

from audio import (AdaptiveSpeechGate, CaptureJob, Speaker, UtteranceDetector, VoiceInput, input_rate,
                   resolve_device, resample_audio, spoken_text)
from core import UserError


class AudioTests(unittest.TestCase):
    def test_finish_is_only_available_while_listening(self):
        voice = VoiceInput(queue.Queue())
        self.assertFalse(voice.finish())
        voice.job = CaptureJob(7)
        self.assertFalse(voice.finish())
        self.assertFalse(voice.job.stop.is_set())
        voice.job.listening.set()
        self.assertTrue(voice.finish())
        self.assertTrue(voice.job.stop.is_set())
        self.assertFalse(voice.job.cancelled.is_set())

    def test_cancel_marks_current_capture_without_affecting_future_job(self):
        voice = VoiceInput(queue.Queue())
        old = CaptureJob(1)
        voice.job = old
        voice.cancel()
        self.assertTrue(old.cancelled.is_set())
        new = CaptureJob(2)
        voice.job = new
        self.assertFalse(new.cancelled.is_set())

    def test_speech_and_silence_produce_valid_16khz_wav(self):
        detector = UtteranceDetector(silence_seconds=.9)
        silence = b"\x00\x00" * 480
        speech = b"\x10\x00" * 480
        for _ in range(5):
            self.assertFalse(detector.feed(silence, False))
        for _ in range(12):
            self.assertFalse(detector.feed(speech, True))
        for _ in range(29):
            self.assertFalse(detector.feed(silence, False))
        self.assertTrue(detector.feed(silence, False))
        data, seconds = detector.wav()
        with wave.open(io.BytesIO(data), "rb") as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, 16000))
            self.assertEqual(wav.getnframes() / 16000, seconds)
        self.assertLessEqual(len(data), 1_000_000)

    def test_noise_without_enough_speech_is_not_sent(self):
        detector = UtteranceDetector(.8)
        frame = b"\x10\x00" * 480
        for _ in range(3):
            detector.feed(frame, True)
        with self.assertRaisesRegex(UserError, "Nenhum áudio foi enviado"):
            detector.wav()

    def test_native_sample_rate_fallback(self):
        sd = MagicMock()
        sd.PortAudioError = RuntimeError
        sd.query_devices.return_value = {"default_samplerate": 48000}
        sd.check_input_settings.side_effect = [RuntimeError(), None]
        self.assertEqual(input_rate(sd, 2), 48000)
        self.assertEqual(sd.check_input_settings.call_args.kwargs["device"], 2)

    def test_missing_selected_device_does_not_record_another_input(self):
        sd = MagicMock()
        sd.query_hostapis.return_value = [{"name": "WASAPI"}]
        sd.query_devices.return_value = [{"name": "Outro", "hostapi": 0, "max_input_channels": 1}]
        with self.assertRaises(UserError):
            resolve_device(sd, {"name": "Headset", "hostapi": "WASAPI"})

    def test_saved_device_resolves_after_index_changes(self):
        sd = MagicMock()
        sd.query_hostapis.return_value = [{"name": "WASAPI"}]
        sd.query_devices.return_value = [
            {"name": "Saída", "hostapi": 0, "max_input_channels": 0},
            {"name": "Headset", "hostapi": 0, "max_input_channels": 1}]
        self.assertEqual(resolve_device(sd, {"name": "Headset", "hostapi": "WASAPI"}), 1)

    def test_spoken_text_omits_code_and_url_but_keeps_prose(self):
        text = spoken_text("**Olá**, Lucas. [Ajuda](https://example.com).\n```python\nprint('segredo')\n```")
        self.assertIn("Olá, Lucas. Ajuda.", text)
        self.assertNotIn("print", text)
        self.assertNotIn("https", text)

    def test_empty_spoken_text_completes_without_starting_a_process(self):
        events = queue.Queue()
        token = Speaker(events).say("   ")
        self.assertIsInstance(token, int)
        self.assertIn(("speech_done", (token, True)), list(events.queue))

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "Instale numpy")
    def test_adaptive_gate_uses_calibrated_noise_floor(self):
        import numpy as np
        gate = AdaptiveSpeechGate([.002] * 10)
        self.assertFalse(gate.is_speech(np.full(480, .002, dtype=np.float32)))
        signal = np.tile(np.array([-.03, .03], dtype=np.float32), 240)
        self.assertTrue(gate.is_speech(signal))

    @unittest.skipUnless(importlib.util.find_spec("scipy"), "Instale scipy")
    def test_resampling_preserves_duration_and_filters_aliasing(self):
        import numpy as np
        rate = 48000
        t = np.arange(rate) / rate
        original = np.sin(2 * np.pi * 1000 * t).astype("float32")
        result = resample_audio(original, rate)
        self.assertEqual(len(result), 16000)
        self.assertEqual(result.dtype, np.float32)
        expected = np.sin(2 * np.pi * 1000 * np.arange(16000) / 16000)
        self.assertLess(np.max(np.abs(result[100:-100] - expected[100:-100])), .01)
        high = resample_audio(np.sin(2 * np.pi * 12000 * t).astype("float32"), rate)
        self.assertLess(float(np.sqrt(np.mean(high[100:-100] ** 2))), .01)


@unittest.skipUnless(importlib.util.find_spec("numpy"), "Instale numpy")
class CaptureTests(unittest.TestCase):
    def modules(self, stream_error=False):
        import numpy as np
        sd = types.ModuleType("sounddevice")
        sd.PortAudioError = RuntimeError
        sd.query_devices = lambda *args: {"default_samplerate": 16000}
        sd.check_input_settings = lambda **kwargs: None

        class Stream:
            def __init__(self, **kwargs):
                self.callback = kwargs["callback"]
            def __enter__(self):
                if stream_error:
                    raise RuntimeError("private driver detail")
                for value, count in ((0, 12), (.03, 12), (0, 50)):
                    for _ in range(count):
                        self.callback(np.full((480, 1), value, dtype=np.float32), 480, None, False)
                return self
            def __exit__(self, *args):
                return False
        sd.InputStream = Stream

        return {"sounddevice": sd}

    def test_capture_emits_wav_not_transcript(self):
        events = queue.Queue()
        voice = VoiceInput(events)
        job = CaptureJob(9)
        voice.job = job
        with patch.dict(sys.modules, self.modules()):
            voice._work(job, None, False, .8)
        emitted = list(events.queue)
        audio = [value for kind, (job_id, inner, value) in emitted
                 if kind == "voice_event" and inner == "voice_audio"]
        self.assertEqual(len(audio), 1)
        wav, seconds = audio[0]
        self.assertGreater(seconds, .3)
        self.assertTrue(wav.startswith(b"RIFF"))
        self.assertNotIn("voice_text", str(emitted))
        self.assertFalse(job.listening.is_set())

    def test_stream_failure_never_claims_it_is_listening(self):
        events = queue.Queue()
        voice = VoiceInput(events)
        job = CaptureJob(10)
        voice.job = job
        with patch.dict(sys.modules, self.modules(stream_error=True)):
            voice._work(job, None, False, .8)
        emitted = list(events.queue)
        self.assertNotIn("private driver detail", str(emitted))
        self.assertFalse(any(inner == "voice_state" and value[0] == "listening"
                             for kind, (job_id, inner, value) in emitted if kind == "voice_event"))
        self.assertTrue(any(inner == "voice_error"
                            for kind, (job_id, inner, value) in emitted if kind == "voice_event"))


if __name__ == "__main__":
    unittest.main()
