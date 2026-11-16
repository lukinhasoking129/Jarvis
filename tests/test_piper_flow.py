"""Exact Piper text/audio association using synthetic WAVs, no models or devices."""
import asyncio
from contextlib import aclosing
import io
import threading
import unittest
import wave

from local_providers.tts_piper import PiperTTS, SpokenWav


class SpokenWavTests(unittest.TestCase):
    def test_bytes_compatibility_and_exact_text_without_audio_changes(self):
        audio = b"RIFF\x00\x01\xffWAVE\x00"
        text = "  Texto exato, com pontuação!  "
        data = SpokenWav(audio, text)
        self.assertIsInstance(data, bytes)
        self.assertEqual(data, audio)
        self.assertEqual(bytes(data), audio)
        self.assertEqual(io.BytesIO(data).read(), audio)
        self.assertEqual(memoryview(data).tobytes(), audio)
        self.assertEqual(data.spoken_text, text)
        # Unknown engines' ordinary bytes have no fabricated attribution.
        self.assertEqual(getattr(audio, "spoken_text", ""), "")


class PiperTextSpanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tts = PiperTTS({})
        self.tts._voice = object()  # Bypass model imports/loading entirely.
        self.synthesized = []
        self.wavs = []

        def synthesize(text):
            self.synthesized.append(text)
            output = io.BytesIO()
            with wave.open(output, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(22050)
                wav.writeframes(bytes([len(self.synthesized), 0]) * 100)
            result = output.getvalue()
            self.wavs.append(result)
            return result

        self.tts._synthesize_bytes = synthesize

    def assert_attributed_wavs(self, outputs):
        self.assertEqual([data.spoken_text for data in outputs], self.synthesized)
        self.assertEqual([bytes(data) for data in outputs], self.wavs)
        for data in outputs:
            self.assertIsInstance(data, bytes)
            self.assertIsInstance(data, SpokenWav)
            with wave.open(io.BytesIO(data), "rb") as wav:
                self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()),
                                 (1, 2, 22050))
                self.assertEqual(wav.getnframes(), 100)

    async def test_incremental_sentences_and_final_tail_have_own_exact_text(self):
        async def text():
            yield " A Dra. Silva mediu 3."
            yield "14 metros. Tudo certo!  "
            yield "Último trecho sem ponto"

        outputs = [data async for data in self.tts.stream(text())]
        self.assertEqual(self.synthesized, ["A Dra. Silva mediu 3.14 metros.",
                                           "Tudo certo!", "Último trecho sem ponto"])
        self.assert_attributed_wavs(outputs)
        self.assertNotEqual(outputs[0].spoken_text, " ".join(self.synthesized))

    async def test_long_punctuation_free_splits_match_native_input_not_whole_response(self):
        original = " ".join(f"palavra{index}" for index in range(130))

        async def text():
            for offset in range(0, len(original), 37):
                yield original[offset:offset + 37]

        outputs = [data async for data in self.tts.stream(text())]
        self.assertGreater(len(outputs), 1)
        self.assertTrue(all(len(data.spoken_text) <= 240 for data in outputs))
        self.assertEqual(" ".join(data.spoken_text for data in outputs), original)
        self.assert_attributed_wavs(outputs)

    async def test_prefetched_unplayed_chunk_not_reattributed_to_first(self):
        second_ready = threading.Event()
        source_closed = asyncio.Event()
        synthesize = self.tts._synthesize_bytes

        def wrapped(text):
            result = synthesize(text)
            if len(self.synthesized) == 2:
                second_ready.set()
            return result

        self.tts._synthesize_bytes = wrapped

        async def text():
            try:
                yield "Primeira frase. Segunda frase. Terceira frase."
            finally:
                source_closed.set()

        received = []
        async with aclosing(self.tts.stream(text())) as audio:
            received.append(await anext(audio))
            self.assertTrue(await asyncio.to_thread(second_ready.wait, 2))
            self.assertEqual(self.synthesized, ["Primeira frase.", "Segunda frase."])
            self.assertEqual(received[0].spoken_text, "Primeira frase.")
        self.assertTrue(source_closed.is_set())
        self.assertEqual(len(received), 1)
        self.assertEqual(len(self.synthesized), 2)
        self.assertEqual(bytes(received[0]), self.wavs[0])

    async def test_failed_synthesis_never_yields_attribution_and_closes_source(self):
        source_closed = asyncio.Event()

        async def text():
            try:
                yield "Esta frase não será produzida. "
                await asyncio.Event().wait()
            finally:
                source_closed.set()

        def fail(_text):
            raise ValueError("synthetic synthesis failure")

        self.tts._synthesize_bytes = fail
        received = []
        with self.assertRaisesRegex(ValueError, "synthetic synthesis failure"):
            async for data in self.tts.stream(text()):
                received.append(data)
        self.assertEqual(received, [])
        self.assertTrue(source_closed.is_set())


if __name__ == "__main__":
    unittest.main()
