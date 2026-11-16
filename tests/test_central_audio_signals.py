"""Digital playback signals only: fake streams/processes, no hardware/network/UI."""
from contextlib import nullcontext
import io
import queue
import sys
import threading
import types
import unittest
import wave
from unittest.mock import patch

import numpy as np

import audio
import device_audio
import live_audio


def pcm_wav(values):
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(24000)
        writer.writeframes(np.asarray(values, dtype="<i2").tobytes())
    return output.getvalue()


class OutputBackend:
    """Only the explicit fake output can be selected; records real write order."""
    def __init__(self):
        self.default = types.SimpleNamespace(device=(0, 0))
        self.streams = []
        self.fail = None
        self.on_construct = None
        self.after_write = None

    def query_hostapis(self):
        return [{"name": "Fake API"}]

    def query_devices(self):
        return [{"name": "Fake output", "hostapi": 0, "max_output_channels": 1,
                 "default_samplerate": 24000}]

    def check_output_settings(self, **kwargs):
        pass

    def OutputStream(self, **kwargs):
        backend = self

        class Stream:
            started = False
            closed = False

            def __init__(self):
                self.writes = []

            def start(self):
                if backend.fail == "start":
                    raise RuntimeError("driver failure")
                self.started = True

            def write(self, samples):
                if backend.fail == "write":
                    raise RuntimeError("write failure")
                self.writes.append(samples.copy())
                if backend.after_write:
                    backend.after_write()
                return False

            def stop(self):
                pass

            def abort(self):
                pass

            def close(self):
                self.closed = True
                if backend.fail == "close":
                    raise RuntimeError("close failure")

        stream = Stream()
        self.streams.append(stream)
        if self.on_construct:
            self.on_construct()
        return stream


class WavSignalTests(unittest.TestCase):
    def test_meter_matches_each_written_chunk_then_zero_after_close(self):
        backend = OutputBackend()
        # Three separate writes: quiet, loud/clamped, actual silence.
        wav = pcm_wav([2048] * 960 + [16000] * 960 + [0] * 120)
        levels = []
        started = []

        def meter(level):
            stream = backend.streams[0]
            self.assertTrue(stream.started)
            if stream.closed:
                self.assertEqual(level, 0)
            else:
                self.assertGreater(len(stream.writes), len(levels))
                expected = min(1, float(np.sqrt(np.mean(
                    stream.writes[-1].astype("float64") ** 2))) * 6)
                self.assertAlmostEqual(level, expected)
            levels.append(level)

        receipt = device_audio.play_wav(wav, None, threading.Event(), sd=backend,
                                       on_started=lambda: started.append(True), on_level=meter)
        self.assertEqual(started, [True])
        self.assertEqual(levels, [.375, 1, 0, 0])
        self.assertEqual(receipt["frames_written"], 2040)

    def test_callback_failure_does_not_disrupt_writes_or_cleanup(self):
        backend = OutputBackend()
        calls = []

        def broken(level):
            calls.append(level)
            raise RuntimeError("observer failure")

        receipt = device_audio.play_wav(pcm_wav([1024] * 2000), None, None,
                                       sd=backend, on_level=broken)
        self.assertEqual(receipt["frames_written"], 2000)
        self.assertEqual(len(backend.streams[0].writes), 3)
        self.assertTrue(backend.streams[0].closed)
        self.assertEqual(calls[-1], 0)

    def test_precancel_and_cancel_on_construct_emit_only_reset(self):
        for before in (True, False):
            with self.subTest(before=before):
                backend = OutputBackend()
                stop = threading.Event()
                if before:
                    stop.set()
                else:
                    backend.on_construct = stop.set
                levels = []
                receipt = device_audio.play_wav(pcm_wav([8000] * 1000), None, stop,
                                               sd=backend, on_level=levels.append)
                self.assertTrue(receipt["cancelled"])
                self.assertEqual(receipt["frames_written"], 0)
                self.assertEqual(levels, [0])
                self.assertFalse(any(s.started or s.writes for s in backend.streams))

    def test_cancel_after_first_write_reports_only_that_pcm_then_reset(self):
        backend = OutputBackend()
        stop = threading.Event()
        backend.after_write = stop.set
        levels = []
        receipt = device_audio.play_wav(pcm_wav([2048] * 2000), None, stop,
                                       sd=backend, on_level=levels.append)
        self.assertEqual(levels, [.375, 0])
        self.assertTrue(receipt["cancelled"])
        self.assertEqual(receipt["frames_written"], 960)

    def test_failed_start_or_write_cannot_emit_nonzero(self):
        for failure in ("start", "write"):
            backend = OutputBackend()
            backend.fail = failure
            levels = []
            with self.subTest(failure=failure), self.assertRaises(device_audio.DeviceAudioError):
                device_audio.play_wav(pcm_wav([8000] * 1000), None, None,
                                      sd=backend, on_level=levels.append)
            self.assertEqual(levels, [0])
            self.assertTrue(backend.streams[0].closed)

    def test_format_and_cleanup_errors_always_reset(self):
        levels = []
        with self.assertRaises(device_audio.DeviceAudioError):
            device_audio.play_wav(b"invalid", None, None, sd=OutputBackend(),
                                  on_level=levels.append)
        self.assertEqual(levels, [0])
        backend = OutputBackend()
        backend.fail = "close"
        levels.clear()
        with self.assertRaises(device_audio.DeviceAudioError):
            device_audio.play_wav(pcm_wav([2048] * 100), None, None,
                                  sd=backend, on_level=levels.append)
        self.assertEqual(levels, [.375, 0])


class SpeakerSignalTests(unittest.TestCase):
    def setUp(self):
        self.events = queue.Queue()
        self.speaker = audio.Speaker(self.events)
        self.workers = []

        def thread(*, target, daemon):
            return types.SimpleNamespace(start=lambda: self.workers.append(target))

        self.thread_patch = patch("audio.threading.Thread", side_effect=thread)
        self.thread_patch.start()
        self.addCleanup(self.thread_patch.stop)

    def central(self):
        return [value for kind, value in self.events.queue if kind == "central_speech"]

    def process(self, before_playing=None, code=0):
        class Output:
            def __iter__(self):
                if before_playing:
                    before_playing()
                yield b"playing\n"

            def close(self):
                pass

        return types.SimpleNamespace(stdin=io.BytesIO(), stdout=Output(),
                                     wait=lambda: code, poll=lambda: code,
                                     terminate=lambda: None)

    def run_worker(self, index=0, proc=None):
        with patch("audio.os", types.SimpleNamespace(name="nt")), \
             patch("audio.tempfile.TemporaryDirectory", return_value=nullcontext("fake-voice")), \
             patch("audio.subprocess.Popen", return_value=proc or self.process()):
            self.workers[index]()

    def test_playing_is_actual_child_signal_then_done_resets_same_generation(self):
        generation = self.speaker.say("Olá")
        self.assertEqual(self.central(), [(generation, False)])
        self.run_worker()
        self.assertEqual(self.central(), [(generation, False), (generation, True),
                                          (generation, False)])
        emitted = list(self.events.queue)
        self.assertIn(("speech_done", (generation, True)), emitted)
        self.assertTrue(any(kind == "speech_status" and "está falando" in value
                            for kind, value in emitted))
        self.assertFalse(any("level" in kind for kind, _ in emitted))

    def test_stale_worker_cannot_start_process_or_speech(self):
        old = self.speaker.say("antiga")
        current = self.speaker.say("nova")
        with patch("audio.os", types.SimpleNamespace(name="nt")), \
             patch("audio.tempfile.TemporaryDirectory", return_value=nullcontext("fake-voice")), \
             patch("audio.subprocess.Popen") as popen:
            self.workers[0]()
            popen.assert_not_called()
        self.assertEqual(self.central(), [(old, False), (current, False)])
        self.run_worker(1)
        self.assertEqual(self.central()[-2:], [(current, True), (current, False)])

    def test_superseded_stdout_and_done_do_not_target_new_generation(self):
        old = self.speaker.say("antiga")
        self.run_worker(proc=self.process(before_playing=lambda: self.speaker.say("nova")))
        current = self.speaker.generation
        self.assertGreater(current, old)
        self.assertEqual(self.central(), [(old, False), (current, False)])
        self.assertNotIn(("speech_done", (old, True)), list(self.events.queue))
        self.run_worker(1)
        self.assertEqual(self.central()[-2:], [(current, True), (current, False)])

    def test_empty_and_stop_reset_current_generation_without_true(self):
        generation = self.speaker.say(" ")
        self.assertEqual(self.central(), [(generation, False), (generation, False)])
        self.assertEqual(self.workers, [])
        self.speaker.stop()
        self.assertEqual(self.central()[-1], (generation + 1, False))


class LiveOutputSignalTests(unittest.TestCase):
    def run_live(self, exercise, *, broken_meter=False, fail_open=False):
        events = queue.Queue()
        live = live_audio.LiveConversation(events, types.SimpleNamespace(
            reserve=lambda *args, **kwargs: "reservation", release=lambda identifier: None))
        job = live_audio.LiveJob(17)
        callbacks = {}
        clock = [1.0]
        fault_seen = []
        sd = types.ModuleType("sounddevice")
        sd.check_output_settings = lambda **kwargs: None

        class Stream:
            def __init__(self, kind, **kwargs):
                callbacks[kind] = kwargs["callback"]

            def __enter__(self):
                if fail_open:
                    raise RuntimeError("fake stream unavailable")
                return self

            def __exit__(self, *args):
                return False

        sd.InputStream = lambda **kwargs: Stream("input", **kwargs)
        sd.OutputStream = lambda **kwargs: Stream("output", **kwargs)
        google = types.ModuleType("google")
        genai = types.ModuleType("google.genai")
        sdk_types = types.ModuleType("google.genai.types")
        google.genai = genai
        genai.types = sdk_types
        connection = types.SimpleNamespace(mode="vertex", validate=lambda: None,
                                           load_auth=lambda: None)
        original_emit = live._emit

        def emit(job, kind, value=None):
            if broken_meter and kind == "output_level":
                raise RuntimeError("observer unavailable")
            original_emit(job, kind, value)

        live._emit = emit

        async def run(job, connection, blocks, rate, input_fault, output_fault, *args):
            exercise(job, callbacks, clock, events)
            fault_seen.append(output_fault.is_set())

        live._run = run
        with patch.dict(sys.modules, {"sounddevice": sd, "google": google,
                                     "google.genai": genai, "google.genai.types": sdk_types}), \
             patch("live_audio.resolve_device", return_value=None), \
             patch("live_audio.input_rate", return_value=24000), \
             patch("live_audio.time", types.SimpleNamespace(monotonic=lambda: clock[0])):
            live._work(job, connection, None, "Gacrux", .9, False, False, False)
        return list(events.queue), fault_seen

    def test_actual_pcm_output_independent_of_input_meter_includes_silence_and_throttle(self):
        def exercise(job, callbacks, clock, events):
            callbacks["input"](np.full((4, 1), .03, dtype="float32"), 4, None, False)
            job.playback.append(np.array([2048, -2048, 2048, -2048], dtype="<i2").tobytes())
            self.assertFalse(any(inner == "output_level" for _, (_, inner, _) in events.queue))
            output = np.zeros((4, 1), dtype="int16")
            callbacks["output"](output, 4, None, False)
            np.testing.assert_array_equal(output[:, 0], [2048, -2048, 2048, -2048])
            self.assertIn(("live_event", (17, "output_level", .375)), list(events.queue))
            clock[0] = 1.05
            job.playback.append(np.full(4, 16000, dtype="<i2").tobytes())
            callbacks["output"](output, 4, None, False)
            clock[0] = 1.2
            callbacks["output"](output, 4, None, False)
            np.testing.assert_array_equal(output, np.zeros_like(output))
            clock[0] = 1.4
            job.playback.append(np.full(4, -32768, dtype="<i2").tobytes())
            callbacks["output"](output, 4, None, False)

        events, faults = self.run_live(exercise)
        levels = [value for _, (_, kind, value) in events if kind == "output_level"]
        self.assertEqual(levels, [.375, 0, 1, 0])
        self.assertEqual(faults, [False])
        self.assertTrue(any(kind == "stopped" for _, (_, kind, _) in events))

    def test_observer_exception_never_marks_output_fault_or_disrupts_pcm(self):
        def exercise(job, callbacks, clock, events):
            job.playback.append(np.full(4, 2048, dtype="<i2").tobytes())
            output = np.zeros((4, 1), dtype="int16")
            callbacks["output"](output, 4, None, False)
            np.testing.assert_array_equal(output[:, 0], [2048] * 4)

        events, faults = self.run_live(exercise, broken_meter=True)
        self.assertEqual(faults, [False])
        self.assertTrue(any(kind == "stopped" for _, (_, kind, _) in events))
        self.assertFalse(any(kind == "error" for _, (_, kind, _) in events))

    def test_failure_before_output_still_resets_without_nonzero(self):
        events, faults = self.run_live(lambda *args: self.fail("run must not start"), fail_open=True)
        levels = [value for _, (_, kind, value) in events if kind == "output_level"]
        self.assertEqual(levels, [0])
        self.assertEqual(faults, [])


if __name__ == "__main__":
    unittest.main()
