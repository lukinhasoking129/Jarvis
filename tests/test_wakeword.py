import queue
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

import wakeword
from wakeword import (WakeWordEngine, WAKE_COOLDOWN_SECONDS, _match_score,
                      fingerprint, similarity, utterances)


def drain(events):
    items = []
    while not events.empty():
        items.append(events.get_nowait())
    return items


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


class OneBlockStream:
    """Entrega um único bloco de silêncio ao laço, sem dispositivo real."""

    def __init__(self, *, callback, **kwargs):
        self.callback = callback

    def __enter__(self):
        self.callback(np.ones((480, 1), dtype="float32"), 480, None, None)
        return self

    def __exit__(self, *args):
        return False


class EmptyStream:
    def __init__(self, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class WakeCacheRegressionTests(unittest.TestCase):
    def test_cache_does_not_bypass_threshold_after_accepted_trigger(self):
        # Antes da correção: a segunda escuta, dentro de 1 hora, disparava
        # wake_detected pelo cache sem conferir a pontuação (.10 < limiar).
        times = iter([100., 200.])
        calls = []
        second_scored = threading.Event()

        def score(candidate, templates):
            calls.append(None)
            if len(calls) == 1:
                return .95
            second_scored.set()
            return .10

        engine = WakeWordEngine(Path("never-load-model.npz"), queue.Queue(),
                                clock=lambda: next(times))
        templates = np.vstack([fingerprint(word_signal())] * 3)
        with patch.object(engine, "_templates", return_value=templates), \
             patch("wakeword.resolve_device", return_value=None), \
             patch("wakeword.input_rate", return_value=16000), \
             patch("wakeword.utterances", return_value=[word_signal()]), \
             patch("wakeword._match_score", side_effect=score), \
             patch.dict(sys.modules, {"sounddevice": SimpleNamespace(InputStream=OneBlockStream)}):
            self.assertTrue(engine.start())
            engine.thread.join(2)
            first = drain(engine.events)
            self.assertTrue(engine.start())
            self.assertTrue(second_scored.wait(2), "a segunda escuta não chegou à pontuação")
            engine.stop()
            engine.thread.join(2)
            second = drain(engine.events)
        self.assertEqual([value for kind, value in first if kind == "wake_detected"], [.95])
        self.assertEqual([kind for kind, _ in second if kind == "wake_detected"], [])

    def test_wake_cache_helpers_removed(self):
        for name in ("_WAKE_CACHE", "_WAKE_CACHE_TTL", "_WAKE_CACHE_LOCK", "_wake_cache_key",
                     "_wake_cache_get", "_wake_cache_set"):
            self.assertNotIn(name, dir(wakeword))


class WakeTrainingNameTests(unittest.TestCase):
    def run_train(self, engine, name, segments):
        seen = []

        def rec(frames, **kwargs):
            seen.append(engine.training)
            return np.zeros((frames, 1), dtype="float32")

        fake = SimpleNamespace(rec=rec, wait=lambda: None)
        with patch("wakeword.resolve_device", return_value=None), \
             patch("wakeword.input_rate", return_value=16000), \
             patch("wakeword.utterances", return_value=segments), \
             patch.dict(sys.modules, {"sounddevice": fake}):
            self.assertTrue(engine.train(name=name))
            engine.thread.join(5)
        return seen

    def test_train_saves_name_and_reports_it(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = WakeWordEngine(Path(folder) / "ativacao_voz.npz", queue.Queue())
            seen = self.run_train(engine, "Sexta", [word_signal(), word_signal(), word_signal()])
            self.assertEqual(seen, [True])
            self.assertFalse(engine.training)
            self.assertEqual(engine.trained_name(), "Sexta")
            with np.load(engine.model_path, allow_pickle=False) as stored:
                self.assertEqual(str(stored["name"]), "Sexta")
            messages = drain(engine.events)
            self.assertIn(("wake_training", "Diga “Sexta” três vezes, pausando entre elas…"), messages)
            self.assertIn(("wake_trained", "Palavra local “Sexta” configurada."), messages)

    def test_npz_with_only_templates_means_jarvis(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = WakeWordEngine(Path(folder) / "ativacao_voz.npz", queue.Queue())
            np.savez_compressed(engine.model_path,
                                templates=np.vstack([fingerprint(word_signal())] * 3))
            self.assertEqual(engine.trained_name(), "Jarvis")

    def test_missing_file_means_no_trained_name(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = WakeWordEngine(Path(folder) / "ativacao_voz.npz", queue.Queue())
            self.assertIsNone(engine.trained_name())

    def test_training_flag_returns_to_false_after_failure_and_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = WakeWordEngine(Path(folder) / "ativacao_voz.npz", queue.Queue())
            np.savez_compressed(engine.model_path,
                                templates=np.vstack([fingerprint(word_signal())] * 3),
                                name=np.array("Jarvis"))
            seen = self.run_train(engine, "Sexta", [])
            self.assertEqual(seen, [True])
            self.assertFalse(engine.training)
            self.assertEqual(engine.trained_name(), "Jarvis")
            kinds = [kind for kind, _ in drain(engine.events)]
            self.assertIn("wake_error", kinds)

    def test_start_announces_saved_name(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = WakeWordEngine(Path(folder) / "ativacao_voz.npz", queue.Queue())
            np.savez_compressed(engine.model_path,
                                templates=np.vstack([fingerprint(word_signal())] * 3),
                                name=np.array("Sexta"))
            with patch("wakeword.resolve_device", return_value=None), \
                 patch("wakeword.input_rate", return_value=16000), \
                 patch.dict(sys.modules, {"sounddevice": SimpleNamespace(InputStream=EmptyStream)}):
                self.assertTrue(engine.start())
                engine.stop()
                engine.thread.join(2)
            states = [value for kind, value in drain(engine.events) if kind == "wake_state"]
            self.assertIn("Aguardando “Sexta” localmente.", states)


class ModelPathTests(unittest.TestCase):
    def test_copies_legacy_model_to_new_name_and_keeps_legacy(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            legacy = data / "wake_jarvis.npz"
            legacy.write_bytes(b"legacy-model")
            result = wakeword.model_path(data)
            self.assertEqual(result, data / "ativacao_voz.npz")
            self.assertEqual(result.read_bytes(), b"legacy-model")
            self.assertEqual(legacy.read_bytes(), b"legacy-model")

    def test_keeps_new_model_and_does_not_overwrite_it(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            legacy = data / "wake_jarvis.npz"
            new = data / "ativacao_voz.npz"
            legacy.write_bytes(b"legacy-model")
            new.write_bytes(b"new-model")
            self.assertEqual(wakeword.model_path(data), new)
            self.assertEqual(new.read_bytes(), b"new-model")
            self.assertEqual(legacy.read_bytes(), b"legacy-model")

    def test_returns_new_name_without_creating_file_when_nothing_exists(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            self.assertEqual(wakeword.model_path(data), data / "ativacao_voz.npz")
            self.assertEqual(list(data.iterdir()), [])

    def test_copy_failure_falls_back_to_legacy_model(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            legacy = data / "wake_jarvis.npz"
            legacy.write_bytes(b"legacy-model")
            with patch("wakeword.shutil.copy2", side_effect=OSError("disco ocupado")):
                self.assertEqual(wakeword.model_path(data), legacy)
            self.assertFalse((data / "ativacao_voz.npz").exists())
            self.assertEqual(legacy.read_bytes(), b"legacy-model")


if __name__ == "__main__":
    unittest.main()
