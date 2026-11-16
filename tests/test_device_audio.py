"""Fake PortAudio only: these tests never enumerate or play on actual hardware."""
import io
import math
import struct
import sys
import threading
import types
import unittest
import wave
from unittest.mock import patch

import numpy as np
import device_audio as audio


MIC = {"name": "Named microphone", "hostapi": "Windows WASAPI"}
SPEAKER = {"name": "Named speaker", "hostapi": "Windows WASAPI"}


def wav_bytes(*, rate=24000, channels=1, duration=0.1, width=2):
    frames = int(rate * duration)
    samples = (np.sin(np.arange(frames) * 2 * np.pi * 440 / rate) * 0.2 * 32767).astype("<i2")
    if channels == 2:
        samples = np.column_stack((samples, samples // 2))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width)
        writer.setframerate(rate)
        writer.writeframes(samples.tobytes() if width == 2 else b"\x80" * frames * channels)
    return buffer.getvalue()


class FakeStream:
    def __init__(self, backend, kwargs):
        self.backend = backend
        self.kwargs = kwargs
        self.writes = []
        self.started = False
        self.stopped = False
        self.aborted = False
        self.closed = False

    def start(self):
        self.started = True
        if self.backend.fail_start:
            raise RuntimeError("PRIVATE driver path")

    def write(self, pcm):
        if self.backend.fail_write:
            raise RuntimeError("PRIVATE driver path")
        self.writes.append(pcm.copy())
        if self.backend.cancel_event:
            self.backend.cancel_event.set()
        return self.backend.underflow

    def stop(self):
        self.stopped = True

    def abort(self):
        self.aborted = True

    def close(self):
        self.closed = True
        if self.backend.fail_close:
            raise RuntimeError("PRIVATE closing error")


class FakeSD:
    def __init__(self):
        self.hosts = [{"name": "Windows WASAPI"}, {"name": "MME"}]
        self.devices = [
            {"name": MIC["name"], "hostapi": 0, "max_input_channels": 2,
             "max_output_channels": 0, "default_samplerate": 48000.0},
            {"name": SPEAKER["name"], "hostapi": 0, "max_input_channels": 0,
             "max_output_channels": 2, "default_samplerate": 48000.0},
            {"name": "Other speaker", "hostapi": 1, "max_input_channels": 0,
             "max_output_channels": 1, "default_samplerate": 44100.0},
        ]
        self.default = types.SimpleNamespace(device=(0, 2))
        self.queries = 0
        self.checks = []
        self.streams = []
        self.reject_rates = set()
        self.reject_all = False
        self.fail_construct = False
        self.fail_start = False
        self.fail_write = False
        self.fail_close = False
        self.cancel_event = None
        self.on_construct = None
        self.underflow = False

    def query_hostapis(self):
        self.queries += 1
        return self.hosts

    def query_devices(self):
        self.queries += 1
        return self.devices

    def _check(self, kind, kwargs):
        self.checks.append((kind, kwargs))
        if self.reject_all or kwargs["samplerate"] in self.reject_rates:
            raise ValueError("Unsupported settings")

    def check_input_settings(self, **kwargs):
        self._check("input", kwargs)

    def check_output_settings(self, **kwargs):
        self._check("output", kwargs)

    def OutputStream(self, **kwargs):
        if self.fail_construct:
            raise RuntimeError("PRIVATE constructor error")
        stream = FakeStream(self, kwargs)
        self.streams.append(stream)
        if self.on_construct:
            self.on_construct()
        return stream


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.sd = FakeSD()

    def test_named_input_and_output_metadata_without_stream(self):
        inputs = audio.input_devices(sd=self.sd)
        outputs = audio.output_devices(sd=self.sd)
        self.assertEqual(len(inputs), 1)
        self.assertEqual(len(outputs), 2)
        self.assertEqual(inputs[0]["identity"], MIC)
        self.assertEqual(outputs[0]["identity"], SPEAKER)
        self.assertEqual(outputs[0]["max_channels"], 2)
        self.assertEqual(outputs[0]["default_samplerate"], 48000)
        self.assertEqual(self.sd.streams, [])
        self.assertEqual(self.sd.checks, [])

    def test_name_and_hostapi_identity_survives_index_change(self):
        self.sd.devices.reverse()
        self.assertEqual(audio.resolve_device(SPEAKER, sd=self.sd), 1)
        self.assertEqual(audio.resolve_device(MIC, "input", sd=self.sd), 2)

    def test_saved_identity_missing_never_falls_back_to_default(self):
        missing = {"name": "Disconnected", "hostapi": "Windows WASAPI"}
        with self.assertRaisesRegex(audio.DeviceAudioError, "escolhido indisponível"):
            audio.resolve_device(missing, sd=self.sd)
        self.assertEqual(self.sd.streams, [])

    def test_wrong_kind_rejected_instead_of_routing_microphone_as_speaker(self):
        with self.assertRaises(audio.DeviceAudioError):
            audio.resolve_device(MIC, "output", sd=self.sd)
        with self.assertRaises(audio.DeviceAudioError):
            audio.resolve_device(SPEAKER, "input", sd=self.sd)
        with self.assertRaises(audio.DeviceAudioError):
            audio.list_devices("both", sd=self.sd)

    def test_default_only_when_explicit_empty_preference(self):
        self.assertEqual(audio.resolve_device(None, sd=self.sd), 2)
        self.assertEqual(audio.resolve_device({}, "input", sd=self.sd), 0)
        for bad in ("", 1, {"index": 1}, {**SPEAKER, "index": 1}):
            with self.subTest(bad=bad), self.assertRaises(audio.DeviceAudioError):
                audio.resolve_device(bad, sd=self.sd)

    def test_unavailable_default_does_not_pick_first_device(self):
        self.sd.default.device = (-1, -1)
        with self.assertRaises(audio.DeviceAudioError):
            audio.resolve_device(None, sd=self.sd)

    def test_duplicate_name_same_hostapi_rejected(self):
        self.sd.devices.append(dict(self.sd.devices[1]))
        with self.assertRaisesRegex(audio.DeviceAudioError, "duplicada"):
            audio.resolve_device(SPEAKER, sd=self.sd)

    def test_duplicate_name_different_hostapi_is_exact_match(self):
        self.sd.devices[2]["name"] = SPEAKER["name"]
        self.assertEqual(audio.resolve_device(SPEAKER, sd=self.sd), 1)
        self.assertEqual(audio.resolve_device({**SPEAKER, "hostapi": "MME"}, sd=self.sd), 2)

    def test_check_input_and_output_settings_no_stream(self):
        result = audio.check_device(MIC, "input", samplerate=16000, sd=self.sd)
        self.assertEqual(result["samplerate"], 16000)
        self.assertEqual(self.sd.checks[-1], ("input", {
            "device": 0, "samplerate": 16000, "channels": 1, "dtype": "float32"}))
        audio.check_device(SPEAKER, "output", samplerate=24000, channels=2, sd=self.sd)
        self.assertEqual(self.sd.checks[-1][0], "output")
        self.assertEqual(self.sd.streams, [])

    def test_native_rate_negotiation_is_same_device_only(self):
        self.sd.reject_rates = {24000}
        result = audio.check_device(SPEAKER, samplerate=24000, sd=self.sd)
        self.assertEqual(result["samplerate"], 48000)
        self.assertTrue(result["resampled"])
        self.assertEqual([check[1]["device"] for check in self.sd.checks], [1, 1])
        self.sd.reject_all = True
        with self.assertRaisesRegex(audio.DeviceAudioError, "não houve redirecionamento"):
            audio.check_device(SPEAKER, sd=self.sd)
        self.assertEqual(self.sd.streams, [])

    def test_optional_dependency_missing_is_explicit_graceful_error(self):
        with patch.dict(sys.modules, {"sounddevice": None}):
            with self.assertRaisesRegex(audio.DeviceAudioError, "sounddevice"):
                audio.list_devices("output")

    def test_bad_rate_channel_inputs_are_bounded_before_device_access(self):
        for rate in (0, 7999, 192001, 24000.5, True, "24000", math.inf, math.nan):
            with self.subTest(rate=rate), self.assertRaises(audio.DeviceAudioError):
                audio.check_device(SPEAKER, samplerate=rate, sd=self.sd)
        for channels in (0, 3, True, "1"):
            with self.subTest(channels=channels), self.assertRaises(audio.DeviceAudioError):
                audio.check_device(SPEAKER, channels=channels, sd=self.sd)
        self.assertEqual(self.sd.queries, 0)


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.sd = FakeSD()
        self.event = threading.Event()

    def test_pcm16_named_output_rms_duration_and_stream_lifecycle(self):
        receipt = audio.play_wav(wav_bytes(), SPEAKER, self.event, sd=self.sd)
        self.assertEqual(len(self.sd.streams), 1)
        stream = self.sd.streams[0]
        self.assertEqual(stream.kwargs, {"device": 1, "samplerate": 24000, "channels": 1, "dtype": "float32"})
        self.assertTrue(stream.started)
        self.assertTrue(stream.stopped)
        self.assertTrue(stream.closed)
        self.assertFalse(stream.aborted)
        pcm = np.concatenate(stream.writes)
        self.assertEqual(pcm.dtype, np.float32)
        self.assertEqual(len(pcm), 2400)
        self.assertEqual(receipt["frames_written"], 2400)
        self.assertAlmostEqual(receipt["duration_seconds"], 0.1)
        self.assertAlmostEqual(receipt["rms"], 0.2 / math.sqrt(2), places=4)
        self.assertEqual(receipt["identity"], SPEAKER)
        self.assertFalse(receipt["cancelled"])
        self.assertIn("not measured", receipt["measurement_scope"])

    def test_stereo_supported_on_selected_stereo_output(self):
        receipt = audio.play_wav(wav_bytes(channels=2), SPEAKER, self.event, sd=self.sd)
        pcm = np.concatenate(self.sd.streams[0].writes)
        self.assertEqual(pcm.shape, (2400, 2))
        self.assertEqual(receipt["channels"], 2)
        self.assertFalse(receipt["downmixed"])
        self.assertLess(np.max(np.abs(pcm[:, 1])), np.max(np.abs(pcm[:, 0])))

    def test_stereo_explicitly_downmixed_for_same_mono_device(self):
        mono = {"name": "Other speaker", "hostapi": "MME"}
        receipt = audio.play_wav(wav_bytes(channels=2), mono, self.event, sd=self.sd)
        self.assertTrue(receipt["downmixed"])
        self.assertEqual(receipt["channels"], 1)
        self.assertEqual(self.sd.streams[0].kwargs["device"], 2)

    def test_unsupported_rate_resampled_to_same_device_native_rate(self):
        self.sd.reject_rates = {24000}
        receipt = audio.play_wav(wav_bytes(), SPEAKER, self.event, sd=self.sd)
        self.assertTrue(receipt["resampled"])
        self.assertEqual(receipt["samplerate"], 48000)
        self.assertEqual(receipt["frames_written"], 4800)
        self.assertAlmostEqual(receipt["duration_seconds"], 0.1)
        pcm = np.concatenate(self.sd.streams[0].writes)
        self.assertTrue(np.isfinite(pcm).all())
        self.assertLessEqual(np.max(np.abs(pcm)), 1)

    def test_pre_cancelled_does_not_discover_or_construct_stream(self):
        self.event.set()
        receipt = audio.play_wav(wav_bytes(), SPEAKER, self.event, sd=self.sd)
        self.assertTrue(receipt["cancelled"])
        self.assertEqual(receipt["frames_written"], 0)
        self.assertEqual(self.sd.queries, 0)
        self.assertEqual(self.sd.streams, [])

    def test_cancel_after_construction_closes_without_start_or_write(self):
        self.sd.on_construct = self.event.set
        receipt = audio.play_wav(wav_bytes(), SPEAKER, self.event, sd=self.sd)
        stream = self.sd.streams[0]
        self.assertTrue(receipt["cancelled"])
        self.assertFalse(stream.started)
        self.assertTrue(stream.closed)
        self.assertEqual(stream.writes, [])

    def test_mid_play_cancel_aborts_queued_audio_and_closes(self):
        self.sd.cancel_event = self.event
        receipt = audio.play_wav(wav_bytes(duration=0.2), SPEAKER, self.event, sd=self.sd)
        stream = self.sd.streams[0]
        self.assertTrue(receipt["cancelled"])
        self.assertTrue(stream.aborted)
        self.assertFalse(stream.stopped)
        self.assertTrue(stream.closed)
        self.assertEqual(receipt["frames_written"], 960)
        self.assertAlmostEqual(receipt["duration_seconds"], 0.04)

    def test_underflow_reported_not_claimed_as_physical_success(self):
        self.sd.underflow = True
        receipt = audio.play_wav(wav_bytes(), SPEAKER, self.event, sd=self.sd)
        self.assertTrue(receipt["underflow"])

    def test_driver_failures_close_without_default_retry_or_private_error_echo(self):
        for field in ("fail_construct", "fail_start", "fail_write"):
            sd = FakeSD()
            setattr(sd, field, True)
            with self.subTest(field=field), self.assertRaises(audio.DeviceAudioError) as error:
                audio.play_wav(wav_bytes(), SPEAKER, self.event, sd=sd)
            self.assertNotIn("PRIVATE", str(error.exception))
            self.assertLessEqual(len(sd.streams), 1)
            for stream in sd.streams:
                self.assertTrue(stream.closed)
                self.assertEqual(stream.kwargs["device"], 1)

    def test_cleanup_failure_is_generic_and_never_retries_another_output(self):
        self.sd.fail_close = True
        with self.assertRaises(audio.DeviceAudioError) as error:
            audio.play_wav(wav_bytes(), SPEAKER, self.event, sd=self.sd)
        self.assertNotIn("PRIVATE", str(error.exception))
        self.assertEqual(len(self.sd.streams), 1)
        self.assertTrue(self.sd.streams[0].closed)

    def test_invalid_or_truncated_wav_rejected_before_hardware(self):
        normal = wav_bytes()
        for bad in (b"", "string", b"not wav" * 10, normal[:-10], wav_bytes(width=1)):
            with self.subTest(bad_type=type(bad)), self.assertRaises(audio.DeviceAudioError):
                audio.play_wav(bad, SPEAKER, self.event, sd=self.sd)
        self.assertEqual(self.sd.queries, 0)
        self.assertEqual(self.sd.streams, [])

    def test_duration_rate_and_size_boundaries_before_hardware(self):
        normal = bytearray(wav_bytes())
        # RIFF PCM data chunk claims >180s without allocating the claimed audio.
        struct.pack_into("<I", normal, 40, int(181 * 24000 * 2))
        with self.assertRaises(audio.DeviceAudioError):
            audio.play_wav(bytes(normal), SPEAKER, self.event, sd=self.sd)
        with self.assertRaises(audio.DeviceAudioError):
            audio.play_wav(wav_bytes(rate=4000), SPEAKER, self.event, sd=self.sd)
        with patch("device_audio.MAX_WAV_BYTES", 45):
            with self.assertRaises(audio.DeviceAudioError):
                audio.play_wav(wav_bytes(), SPEAKER, self.event, sd=self.sd)
        self.assertEqual(self.sd.queries, 0)

    def test_missing_output_device_fails_instead_of_using_default(self):
        with self.assertRaises(audio.DeviceAudioError):
            audio.play_wav(wav_bytes(), {"name": "Disconnected", "hostapi": "MME"}, self.event, sd=self.sd)
        self.assertEqual(self.sd.streams, [])


class PreviewTests(unittest.TestCase):
    def test_explicit_human_confirmation_required_before_any_audio_io(self):
        sd = FakeSD()
        for confirmed in (False, None, 1, "yes"):
            with self.subTest(confirmed=confirmed), self.assertRaises(audio.DeviceAudioError):
                audio.preview_output(SPEAKER, confirmed=confirmed, sd=sd)
        self.assertEqual(sd.queries, 0)
        self.assertEqual(sd.streams, [])

    def test_confirmed_quiet_short_tone_named_output_and_measured_rms(self):
        sd = FakeSD()
        receipt = audio.preview_output(SPEAKER, confirmed=True, sd=sd)
        self.assertEqual(receipt["identity"], SPEAKER)
        self.assertAlmostEqual(receipt["duration_seconds"], 0.35)
        self.assertGreater(receipt["rms"], 0.02)
        self.assertLess(receipt["rms"], 0.03)
        pcm = np.concatenate(sd.streams[0].writes)
        self.assertLessEqual(np.max(np.abs(pcm)), 0.04)
        self.assertAlmostEqual(float(pcm[0, 0]), 0)
        self.assertAlmostEqual(float(pcm[-1, 0]), 0)


if __name__ == "__main__":
    unittest.main()
