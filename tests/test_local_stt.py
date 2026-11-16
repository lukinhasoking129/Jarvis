"""Local speech regression tests; no network, microphone, or model download."""
import importlib.util
import io
import unittest
import wave


@unittest.skipUnless(
    importlib.util.find_spec("faster_whisper"), "Instale requirements-voice.txt"
)
class WhisperDecoderTests(unittest.TestCase):
    def test_decode_audio_accepts_installed_pyav_api(self):
        """Exercise the real av.open call that previously raised metadata_errors."""
        import numpy as np
        from faster_whisper.audio import decode_audio

        samples = np.tile(np.array([-8192, 8192], dtype="<i2"), 16000)
        source = io.BytesIO()
        with wave.open(source, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(samples.tobytes())
        source.seek(0)

        decoded = decode_audio(source)

        self.assertEqual(decoded.shape, (32000,))
        self.assertEqual(decoded.dtype, np.float32)
        np.testing.assert_allclose(decoded, samples.astype(np.float32) / 32768.0)


class WhisperConfigTests(unittest.TestCase):
    def test_locale_tags_are_normalized_for_whisper(self):
        from local_providers.stt_whisper import WhisperSTT

        for value, expected in (("pt-BR", "pt"), ("pt_BR", "pt"),
                                (" EN-us ", "en"), ("pt", "pt"),
                                ("", None), (None, None)):
            with self.subTest(language=value):
                self.assertEqual(WhisperSTT({"language": value}).language, expected)

    def test_cpu_auto_precision_resolves_to_int8(self):
        from local_providers.stt_whisper import WhisperSTT
        self.assertEqual(WhisperSTT({"device": "cpu"})._resolve_device_and_compute(),
                         ("cpu", "int8"))


if __name__ == "__main__":
    unittest.main()
