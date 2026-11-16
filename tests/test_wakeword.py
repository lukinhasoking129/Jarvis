import queue
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from wakeword import (WakeWordEngine, WAKE_COOLDOWN_SECONDS, _match_score,
                      fingerprint, similarity, utterances)


def word_signal(frequency=420, rate=16000):
    time = np.arange(int(rate * .75)) / rate
    envelope = np.sin(np.pi / 2 * np.minimum(1, time / .12))
    envelope *= np.sin(np.pi / 2 * np.minimum(1, (.75 - time) / .12))
    modulation = .55 + .45 * np.sin(2 * np.pi * 4.2 * time) ** 2
    sweep = np.sin(2 * np.pi * (frequency * time + 90 * time ** 2))
    harmonic = .35 * np.sin(2 * np.pi * frequency * 2.1 * time)
    return ((sweep + harmonic) * envelope * modulation * .25).astype("float32")


class WakeWordTests(unittest.TestCase):
    def test_fingerprint_matches_same_acoustic_pattern(self):
        first = fingerprint(word_signal())
        second = fingerprint(word_signal() * .7)
        other = fingerprint(word_signal(900))
        self.assertGreater(similarity(first, second), .95)
        self.assertGreater(similarity(first, second), similarity(first, other))

    def test_three_spoken_segments_are_detected_without_transcription(self):
        silence = np.zeros(8000, dtype="float32")
        recording = np.concatenate((silence, word_signal(), silence,
                                    word_signal(), silence, word_signal(), silence))
        found = utterances(recording, 16000)
        self.assertEqual(len(found), 3)
        self.assertTrue(all(.2 <= len(item) / 16000 <= 2.5 for item in found))


class WakeQualityTests(unittest.TestCase):
    def test_invalid_saturated_and_click_audio_rejected(self):
        for value in (np.full(16000, np.nan), np.full(16000, np.inf),
                      np.tile([1., -1.], 8000),
                      np.concatenate(([.5], np.zeros(15999)))):
            with self.assertRaises(ValueError):
                fingerprint(value)
        self.assertEqual(utterances(np.full(16000, np.nan), 16000), [])
        self.assertEqual(utterances(np.tile([1., -1.], 8000), 16000), [])

    def test_normal_existing_template_and_quiet_scaling_preserved(self):
        original = fingerprint(word_signal())
        quiet = fingerprint(word_signal() * .08)
        self.assertEqual(original.shape, (3720,))
        self.assertGreater(similarity(original, quiet), .95)
        self.assertAlmostEqual(float(np.linalg.norm(original)), 1, places=5)

    def test_one_outlier_match_is_insufficient(self):
        candidate = fingerprint(word_signal())
        other = fingerprint(word_signal(900))
        self.assertLess(_match_score(candidate, [candidate, other, other]), .78)
        self.assertGreater(_match_score(candidate, [candidate, candidate, other]), .95)
        self.assertEqual(_match_score(candidate, [candidate, candidate * np.nan]), -1)


class WakeEngineGuardTests(unittest.TestCase):
    def engine(self, **kwargs):
        return WakeWordEngine(Path("never-load-model.npz"), queue.Queue(), **kwargs)

    def test_cooldown_survives_stop_and_rearm_without_sleep(self):
        engine = self.engine()
        self.assertTrue(engine._accept_trigger(.9, 100))
        engine.stop()
        self.assertFalse(engine._accept_trigger(.99, 100.1))
        self.assertFalse(engine._accept_trigger(.99, 100 + WAKE_COOLDOWN_SECONDS - .001))
        self.assertTrue(engine._accept_trigger(.9, 100 + WAKE_COOLDOWN_SECONDS))
        self.assertFalse(engine._accept_trigger(.77, 200))
        self.assertFalse(engine._accept_trigger(float("nan"), 200))
        self.assertFalse(engine._accept_trigger(.99, float("nan")))

    def test_npz_schema_kept_but_corrupt_templates_rejected(self):
        template = fingerprint(word_signal())
        with tempfile.TemporaryDirectory() as folder:
            engine = WakeWordEngine(Path(folder) / "wake.npz", queue.Queue())
            valid = np.vstack([template] * 3)
            np.savez_compressed(engine.model_path, templates=valid)
            np.testing.assert_array_equal(engine._templates(), valid)
            for matrix in (np.zeros((3, 3720)), np.ones((3, 2)),
                           np.full((3, 3720), np.nan), valid[:2],
                           np.ones((3, 3720), dtype="U1")):
                np.savez_compressed(engine.model_path, templates=matrix)
                self.assertIsNone(engine._templates())

    def test_mock_stream_one_shot_and_cooldown_discards_stale_buffer(self):
        now = [100.]
        engine = self.engine(clock=lambda: now[0])
        template = fingerprint(word_signal())
        templates = np.vstack([template] * 3)
        engine._cooldown_until = 101.
        checks = []

        class Stream:
            def __init__(self, *, callback, **kwargs):
                self.callback = callback

            def __enter__(self):
                self.callback(np.ones((480, 1), dtype="float32"), 480, None, None)
                return self

            def __exit__(self, *args):
                return False

        def clock():
            value = now[0]
            now[0] += 2
            # The next block is queued deterministically, not via a device.
            if value == 100:
                stream.callback(np.full((480, 1), 2, dtype="float32"), 480, None, None)
            return value

        def make_stream(**kwargs):
            nonlocal stream
            stream = Stream(**kwargs)
            return stream

        def find_segments(buffer, rate):
            checks.append(buffer.copy())
            return [word_signal()]

        stream = None
        engine._clock = clock
        with patch.object(engine, "_templates", return_value=templates), \
             patch("wakeword.resolve_device", return_value=None), \
             patch("wakeword.input_rate", return_value=16000), \
             patch("wakeword.utterances", side_effect=find_segments), \
             patch.dict(sys.modules, {"sounddevice": SimpleNamespace(InputStream=make_stream)}):
            self.assertTrue(engine.start())
            engine.thread.join(2)
            self.assertFalse(engine.thread.is_alive())
        events = []
        while not engine.events.empty():
            events.append(engine.events.get_nowait())
        self.assertEqual([kind for kind, _ in events], ["wake_state", "wake_detected"])
        self.assertEqual(len(checks), 1)
        np.testing.assert_array_equal(checks[0], np.full(480, 2, dtype="float32"))
        self.assertTrue(engine.stop_event.is_set())


if __name__ == "__main__":
    unittest.main()
