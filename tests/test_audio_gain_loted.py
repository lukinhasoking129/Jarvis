"""Volume (gain) de reprodução, medição de microfone e preferência de voz Piper.

Fake PortAudio e fake de provedor apenas: nenhum teste abre hardware, rede ou Tk.
"""
import asyncio
import io
import queue
import threading
import types
import unittest
import wave
from pathlib import Path

import numpy as np

import device_audio as audio
from selected_speech import SelectedSpeech
from voice_policy import InstalledVoice, choose_language


SPEAKER = {"name": "Named speaker", "hostapi": "Windows WASAPI"}
CONFIG = {"profile_id": "synthetic-profile", "timeout_seconds": 2}


def wav_bytes(rate=24000, duration=0.1):
    frames = int(rate * duration)
    samples = (np.sin(np.arange(frames) * 2 * np.pi * 440 / rate) * 0.5 * 32767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(samples.tobytes())
    return buffer.getvalue()


class FakeOutputStream:
    def __init__(self, sink, kwargs):
        self.sink = sink
        self.kwargs = kwargs
        self.closed = False

    def start(self):
        pass

    def write(self, pcm):
        self.sink.append(pcm.copy())
        return False

    def stop(self):
        pass

    def abort(self):
        pass

    def close(self):
        self.closed = True


class FakeOutputSD:
    def __init__(self):
        self.writes = []

    def query_hostapis(self):
        return [{"name": "Windows WASAPI"}]

    def query_devices(self):
        return [{"name": "Named speaker", "hostapi": 0, "max_output_channels": 2,
                 "max_input_channels": 0, "default_samplerate": 24000.0}]

    def check_output_settings(self, **kwargs):
        return None

    def OutputStream(self, **kwargs):  # noqa: N802 - mesma grafia do sounddevice
        return FakeOutputStream(self.writes, kwargs)


class FakeInputStream:
    """Entrega silêncio, exceto um pico negativo de -0.6 no terceiro bloco."""
    samplerate = 16000

    def __init__(self, owner, kwargs):
        self.owner = owner
        self.kwargs = kwargs
        self.reads = 0
        self.requested = 0
        self.closed = False

    def start(self):
        pass

    def read(self, count):
        self.reads += 1
        self.requested += count
        data = np.zeros((count, 1), dtype="float32")
        if self.reads == 3:
            data[0, 0] = -0.6
        return data, False

    def close(self):
        self.closed = True


class FakeInputSD:
    def __init__(self, fail=False):
        self.fail = fail
        self.streams = []

    def InputStream(self, **kwargs):  # noqa: N802
        if self.fail:
            raise RuntimeError("PRIVATE driver path C:\\secret")
        stream = FakeInputStream(self, kwargs)
        self.streams.append(stream)
        return stream


class GainTests(unittest.TestCase):
    def test_apply_gain_identity_and_clamp(self):
        pcm = np.array([[0.25], [-0.5]], dtype="float32")
        self.assertIs(audio._apply_gain(pcm, 1.0), pcm)
        np.testing.assert_array_equal(audio._apply_gain(pcm, 1.7), pcm)  # acima de 1 vira 1
        np.testing.assert_array_equal(audio._apply_gain(pcm, -3), np.zeros_like(pcm))  # abaixo de 0 vira 0
        for invalid in ("alto", None, float("nan"), True, float("inf")):
            np.testing.assert_array_equal(audio._apply_gain(pcm, invalid), pcm)  # inválido vira 1.0

    def test_gain_halves_samples_and_clips_to_unit_range(self):
        pcm = np.array([[0.5], [-0.8]], dtype="float32")
        np.testing.assert_allclose(audio._apply_gain(pcm, 0.5), [[0.25], [-0.4]], atol=1e-6)
        loud = np.array([2.0, -2.0], dtype="float32")
        np.testing.assert_allclose(audio._apply_gain(loud, 0.8), [1.0, -1.0], atol=1e-6)

    def test_play_wav_gain_one_is_identical_and_half_halves_written_pcm(self):
        wav = wav_bytes()
        decoded, _rate = audio._decode_wav(wav)
        sd_default = FakeOutputSD()
        audio.play_wav(wav, SPEAKER, threading.Event(), sd=sd_default)
        np.testing.assert_array_equal(np.concatenate(sd_default.writes), decoded)

        sd_half = FakeOutputSD()
        audio.play_wav(wav, SPEAKER, threading.Event(), sd=sd_half, gain=0.5)
        np.testing.assert_allclose(np.concatenate(sd_half.writes), decoded * 0.5, atol=1e-6)


class MeasureInputTests(unittest.TestCase):
    def test_returns_peak_of_short_read(self):
        sd = FakeInputSD()
        peak = audio.measure_input_level(2, 0.2, sd=sd)
        self.assertAlmostEqual(peak, 0.6, places=5)
        self.assertEqual(sd.streams[0].kwargs["device"], 2)
        self.assertTrue(sd.streams[0].closed)

    def test_duration_is_capped_at_five_seconds(self):
        sd = FakeInputSD()
        audio.measure_input_level(None, 60.0, sd=sd)
        self.assertEqual(sd.streams[0].requested, 5 * 16000)
        self.assertIsNone(sd.streams[0].kwargs["device"])

    def test_stop_event_set_before_start_reads_nothing(self):
        sd = FakeInputSD()
        stop = threading.Event()
        stop.set()
        self.assertEqual(audio.measure_input_level(None, 3.0, stop, sd=sd), 0.0)
        self.assertEqual(sd.streams[0].reads, 0)
        self.assertTrue(sd.streams[0].closed)

    def test_open_failure_is_device_error_without_path(self):
        with self.assertRaises(audio.DeviceAudioError) as caught:
            audio.measure_input_level(1, 1.0, sd=FakeInputSD(fail=True))
        self.assertNotIn("secret", str(caught.exception))
        self.assertNotIn("C:", str(caught.exception))

    def test_invalid_device_or_duration_refused(self):
        for device in (-1, "1", 1.5):
            with self.assertRaises(audio.DeviceAudioError):
                audio.measure_input_level(device, 1.0, sd=FakeInputSD())
        with self.assertRaises(audio.DeviceAudioError):
            audio.measure_input_level(None, 0, sd=FakeInputSD())


class FakeProvider:
    async def stream(self, source):
        await anext(source)
        yield wav_bytes(duration=0.02)

    async def shutdown(self):
        return None


class SelectedSpeechGainTests(unittest.TestCase):
    def test_player_receives_current_gain_for_each_chunk(self):
        volume = [0.4]
        seen = []

        def player(wav, preference, stop_event, *, on_started, on_level, gain=1.0):
            seen.append(gain)
            return {"cancelled": False}

        speech = SelectedSpeech(queue.Queue(), CONFIG, SPEAKER, provider_factory=lambda config: FakeProvider(),
                                player=player, gain=lambda: volume[0])
        asyncio.run(speech._speak(speech.generation, "Oi.", threading.Event()))
        volume[0] = 0.9
        asyncio.run(speech._speak(speech.generation, "Tudo bem.", threading.Event()))
        self.assertEqual(seen, [0.4, 0.9])

    def test_missing_gain_means_unity(self):
        seen = []

        def player(wav, preference, stop_event, *, on_started, on_level, gain=1.0):
            seen.append(gain)
            return {"cancelled": False}

        speech = SelectedSpeech(queue.Queue(), CONFIG, SPEAKER, provider_factory=lambda config: FakeProvider(),
                                player=player)
        asyncio.run(speech._speak(speech.generation, "Oi.", threading.Event()))
        self.assertEqual(seen, [1.0])


def voice(voice_id, language):
    return InstalledVoice(voice_id, language, Path(f"{voice_id}.onnx"), Path(f"{voice_id}.onnx.json"), 22050)


class PreferredVoiceTests(unittest.TestCase):
    def setUp(self):
        self.pt_br = voice("pt_BR-faber", "pt-BR")
        self.pt_pt = voice("pt_PT-tete", "pt-PT")
        self.en = voice("en_US-amy", "en-US")

    def test_existing_preferred_same_family_wins_over_automatic_choice(self):
        choice = choose_language("pt-BR", (self.pt_br, self.pt_pt), preferred_id="pt_PT-tete")
        self.assertEqual(choice.tts_voice, self.pt_pt)
        self.assertEqual(choice.reason, "installed_preferred")

    def test_missing_preferred_keeps_automatic_choice(self):
        choice = choose_language("pt-BR", (self.pt_br, self.pt_pt), preferred_id="nao-instalada")
        self.assertEqual(choice.tts_voice, self.pt_br)
        self.assertEqual(choice.reason, "installed_exact")

    def test_preferred_of_other_language_is_never_used(self):
        choice = choose_language("pt-BR", (self.pt_br, self.en), preferred_id="en_US-amy")
        self.assertEqual(choice.tts_voice, self.pt_br)

    def test_no_preferred_is_unchanged(self):
        self.assertEqual(choose_language("pt-BR", (self.pt_br,)).tts_voice, self.pt_br)
        self.assertIsNone(choose_language("de", (self.pt_br,), preferred_id="pt_BR-faber").tts_voice)


if __name__ == "__main__":
    unittest.main()
