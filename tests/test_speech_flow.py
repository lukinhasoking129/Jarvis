"""Synthetic speech contracts only: no Piper model, network, playback or hardware."""
import asyncio
from contextlib import aclosing
import io
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from local_providers.tts_piper import PiperTTS
from speech_flow import SentenceChunker, prefetch_one, split_speech_text


class SentenceChunkerTests(unittest.TestCase):
    def test_portuguese_abbreviations_decimal_and_closing_quote(self):
        text = 'A Dra. Silva mediu 3.14 metros. "Tudo certo!" Vamos seguir?'
        self.assertEqual(split_speech_text(text), [
            'A Dra. Silva mediu 3.14 metros.', '"Tudo certo!"', 'Vamos seguir?'])

    def test_incremental_decimal_punctuation_and_end_flush(self):
        chunker = SentenceChunker()
        self.assertEqual(chunker.feed("O valor é 3."), [])
        self.assertEqual(chunker.feed("14. Tudo"), ["O valor é 3.14."])
        self.assertEqual(chunker.feed(" pronto!"), [])
        self.assertEqual(chunker.feed("", final=True), ["Tudo pronto!"])
        self.assertEqual(chunker.feed("", final=True), [])

    def test_initials_ellipsis_and_acronyms_stay_together(self):
        self.assertEqual(split_speech_text("J. Silva usa e.g. um exemplo... Próximo."),
                         ["J. Silva usa e.g. um exemplo...", "Próximo."])

    def test_long_text_bounded_with_word_and_clause_boundaries(self):
        text = "Uma frase com muitas palavras que mantém uma pausa, depois continua " * 10
        chunks = split_speech_text(text, target_chars=32, max_chars=80)
        self.assertGreater(len(chunks), 4)
        self.assertTrue(all(0 < len(chunk) <= 80 for chunk in chunks))
        self.assertEqual(" ".join(chunks), " ".join(text.split()))
        self.assertTrue(any(chunk.endswith(",") for chunk in chunks))

    def test_unbroken_token_cannot_grow_unbounded(self):
        chunker = SentenceChunker(target_chars=16, max_chars=32)
        self.assertEqual(chunker.feed("a" * 100), ["a" * 32] * 3)
        self.assertEqual(chunker.feed("", final=True), ["a" * 4])

    def test_empty_text_and_invalid_limits(self):
        self.assertEqual(split_speech_text(" \n\t"), [])
        with self.assertRaises(ValueError):
            SentenceChunker(target_chars=0)
        with self.assertRaises(ValueError):
            SentenceChunker(target_chars=80, max_chars=40)


class PrefetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_exactly_one_ahead_and_closes_source_on_early_exit(self):
        produced = []
        second_ready = asyncio.Event()
        closed = asyncio.Event()

        async def source():
            try:
                for value in range(10):
                    produced.append(value)
                    if value == 1:
                        second_ready.set()
                    yield value
            finally:
                closed.set()

        async with aclosing(prefetch_one(source())) as stream:
            self.assertEqual(await anext(stream), 0)
            await asyncio.wait_for(second_ready.wait(), 2)
            self.assertEqual(produced, [0, 1])
        self.assertTrue(closed.is_set())
        self.assertEqual(produced, [0, 1])

    async def test_preserves_order_and_propagates_failure(self):
        async def source():
            yield "first"
            yield "second"
            raise ValueError("synthetic failure")

        async with aclosing(prefetch_one(source())) as stream:
            self.assertEqual(await anext(stream), "first")
            self.assertEqual(await anext(stream), "second")
            with self.assertRaisesRegex(ValueError, "synthetic failure"):
                await anext(stream)

    async def test_cancellation_closes_blocked_source(self):
        entered, closed = asyncio.Event(), asyncio.Event()

        async def source():
            try:
                entered.set()
                await asyncio.Event().wait()
                yield b"unreachable"
            finally:
                closed.set()

        stream = prefetch_one(source())
        consumer = asyncio.create_task(anext(stream))
        await asyncio.wait_for(entered.wait(), 2)
        consumer.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await consumer
        self.assertTrue(closed.is_set())


class SyntheticVoice:
    def __init__(self):
        self.texts = []
        self.configs = []

    def synthesize_wav(self, text, wav, *, syn_config):
        self.texts.append(text)
        self.configs.append(syn_config)
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        wav.writeframes(b"\x00\x00\x10\x00" * 100)


class PiperSpeechTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config_patch = patch.dict(sys.modules, {
            "piper.config": SimpleNamespace(SynthesisConfig=lambda **kwargs: kwargs)})
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.tts = PiperTTS({"length_scale": 1.05, "noise_scale": .6, "noise_w": .7})
        self.voice = SyntheticVoice()
        self.tts._voice = self.voice

    def assert_wav(self, data):
        self.assertEqual(data[:4], b"RIFF")
        with wave.open(io.BytesIO(data), "rb") as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()),
                             (1, 2, 22050))
            self.assertEqual(wav.getnframes(), 200)
            self.assertEqual(len(wav.readframes(200)), 400)

    async def test_speak_keeps_valid_wav_and_prosody_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "speech.wav"
            await self.tts.speak("Olá!", path)
            self.assert_wav(path.read_bytes())
        self.assertEqual(self.voice.configs, [
            {"length_scale": 1.05, "noise_scale": .6, "noise_w_scale": .7}])

    async def test_stream_full_wavs_abbreviations_order_and_no_temporary_files(self):
        async def text():
            yield "A Dra. Silva mediu 3."
            yield "14 metros. Tudo certo! Fim"

        with patch("tempfile.NamedTemporaryFile", side_effect=AssertionError("disk tempfile")):
            outputs = [wav async for wav in self.tts.stream(text())]
        self.assertEqual(self.voice.texts, ["A Dra. Silva mediu 3.14 metros.", "Tudo certo!", "Fim"])
        self.assertEqual(len(outputs), 3)
        for data in outputs:
            self.assert_wav(data)
        self.assertEqual(self.tts.get_caps()["streaming_mode"], "sentence_wav")

    async def test_second_synthesis_runs_during_consumer_playback_but_not_third(self):
        second_started = threading.Event()
        original = self.voice.synthesize_wav

        def synthesize(text, wav, *, syn_config):
            original(text, wav, syn_config=syn_config)
            if len(self.voice.texts) == 2:
                second_started.set()

        self.voice.synthesize_wav = synthesize

        async def text():
            yield "Primeira frase. Segunda frase. Terceira frase."

        async with aclosing(self.tts.stream(text())) as audio:
            self.assert_wav(await anext(audio))
            started = await asyncio.to_thread(second_started.wait, 2)
            self.assertTrue(started, "Next synthesis should run while consumer holds first WAV")
            self.assertEqual(self.voice.texts, ["Primeira frase.", "Segunda frase."])
        self.assertEqual(len(self.voice.texts), 2)

    async def test_cancel_waits_for_native_worker_and_serializes_shutdown(self):
        started, release, done = threading.Event(), threading.Event(), threading.Event()
        original = self.tts._synthesize_bytes

        def blocked(text):
            started.set()
            if not release.wait(3):
                raise RuntimeError("test release timed out")
            try:
                return original(text)
            finally:
                done.set()

        async def text():
            yield "Frase inteira."

        self.tts._synthesize_bytes = blocked
        audio = self.tts.stream(text())
        task = asyncio.create_task(anext(audio))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            task.cancel()
            shutdown = asyncio.create_task(self.tts.shutdown())
            # A deterministic event-loop turn without a timing/sleep assertion.
            turn = asyncio.get_running_loop().create_future()
            asyncio.get_running_loop().call_soon(turn.set_result, None)
            await turn
            self.assertFalse(task.done())
            self.assertFalse(shutdown.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await shutdown
            self.assertTrue(done.is_set())
            self.assertIsNone(self.tts._voice)
            self.assertFalse(self.tts._warmed)
        finally:
            release.set()
            await audio.aclose()

    async def test_synthesis_exception_propagates_and_source_closes(self):
        closed = asyncio.Event()

        async def text():
            try:
                yield "Uma frase. "
                await asyncio.Event().wait()
            finally:
                closed.set()

        self.tts._synthesize_bytes = lambda text: (_ for _ in ()).throw(ValueError("bad voice"))
        with self.assertRaisesRegex(ValueError, "bad voice"):
            async for _ in self.tts.stream(text()):
                pass
        self.assertTrue(closed.is_set())


if __name__ == "__main__":
    unittest.main()
