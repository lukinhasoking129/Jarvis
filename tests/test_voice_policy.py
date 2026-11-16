"""Pure policy tests: temporary metadata only, no models/devices/network."""
import json
from pathlib import Path
import tempfile
import unittest

from voice_policy import (InstalledVoice, SelfEchoGuard, choose_ack, choose_language,
                          discover_piper_voices, normalize_language)


TEXT = "Agora vou conferir os detalhes da configuração antes de explicar os próximos passos com cuidado."


class SelfEchoGuardTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.guard = SelfEchoGuard(clock=lambda: self.now)

    def test_no_playback_no_echo(self):
        self.assertFalse(self.guard.is_echo(TEXT))

    def test_long_exact_playback_is_echo_and_normalizes_accents_punctuation(self):
        self.guard.register_playback(TEXT)
        self.assertTrue(self.guard.is_echo(TEXT.upper().replace("configuração", "configuracao")))
        self.assertTrue(self.guard.is_echo("agora vou conferir os detalhes da configuracao antes de explicar"))

    def test_long_contiguous_excerpt_is_echo(self):
        self.guard.register_playback("Uma introdução anterior. " + TEXT + " Até mais.")
        self.assertTrue(self.guard.is_echo(TEXT))

    def test_spelling_like_single_internal_substitution(self):
        self.guard.register_playback(TEXT)
        self.assertTrue(self.guard.is_echo(TEXT.replace("configuração", "configurxção")))
        self.assertTrue(self.guard.is_echo(TEXT.replace("configuração", "configurração")))
        self.assertFalse(self.guard.is_echo(TEXT.replace("configuração", "segurança")))
        # Similarity alone would wrongly treat this meaningful antonym as echo.
        security = "Agora preciso analisar a segurança para desativar todos os filtros deste aplicativo."
        self.guard.register_playback(security)
        self.assertFalse(self.guard.is_echo(security.replace("desativar", "reativar")))
        self.assertFalse(self.guard.is_echo(TEXT.replace("configuração", "configurações")))

    def test_short_interruptions_always_pass_even_if_spoken_by_assistant(self):
        self.guard.register_playback("Pare agora. Jarvis pare. Sim. Não. Abra o navegador.")
        for text in ("Pare agora", "Jarvis pare", "Sim", "Não", "Abra o navegador"):
            with self.subTest(text=text):
                self.assertFalse(self.guard.is_echo(text))

    def test_explicit_user_always_passes_even_exact_long_playback(self):
        self.guard.register_playback(TEXT)
        self.assertFalse(self.guard.is_echo(TEXT, explicit_user=True))

    def test_new_prefix_suffix_and_command_are_not_discarded(self):
        self.guard.register_playback(TEXT)
        for text in ("Não " + TEXT, TEXT + " Agora abra o navegador.",
                     TEXT.replace("vou conferir", "não confira"),
                     "Jarvis " + TEXT, TEXT.replace("detalhes", "detalhes e pare")):
            with self.subTest(text=text):
                self.assertFalse(self.guard.is_echo(text))

    def test_unrelated_and_partial_word_overlap_pass(self):
        self.guard.register_playback(TEXT)
        self.assertFalse(self.guard.is_echo("Agora preciso que você veja minhas configurações do Windows e abra outra janela."))

    def test_recent_tail_expires_at_real_playback_end(self):
        ident = self.guard.register_playback(TEXT, duration_seconds=50)
        self.now = 102
        self.guard.finish_playback(ident)
        self.now = 110
        self.assertTrue(self.guard.is_echo(TEXT))
        self.now = 110.001
        self.assertFalse(self.guard.is_echo(TEXT))

    def test_real_finish_overrides_short_estimate_and_is_idempotent(self):
        ident = self.guard.register_playback(TEXT, duration_seconds=1)
        self.guard.finish_playback(ident, at=110)
        self.assertTrue(self.guard.is_echo(TEXT, now=117))
        self.guard.finish_playback(ident, at=200)
        self.assertFalse(self.guard.is_echo(TEXT, now=119))

    def test_changed_number_is_not_spelling_error(self):
        text = "Agora vou transferir para a conta 12345678 antes de concluir esta operação solicitada."
        self.guard.register_playback(text)
        self.assertFalse(self.guard.is_echo(text.replace("12345678", "12305678")))

    def test_capture_timestamp_can_precede_slow_stt_completion(self):
        ident = self.guard.register_playback(TEXT, duration_seconds=1)
        self.guard.finish_playback(ident, at=101)
        self.now = 140
        self.assertFalse(self.guard.is_echo(TEXT))
        self.assertTrue(self.guard.is_echo(TEXT, now=102))

    def test_future_playback_cannot_match(self):
        self.guard.register_playback(TEXT, started_at=105)
        self.assertFalse(self.guard.is_echo(TEXT))

    def test_finish_specific_playback_does_not_shorten_other_playback(self):
        first = self.guard.register_playback(TEXT, duration_seconds=50)
        self.guard.register_playback(TEXT + " Mais um trecho.", duration_seconds=50)
        self.guard.finish_playback(first, at=100)
        self.now = 130
        self.assertTrue(self.guard.is_echo(TEXT))

    def test_finish_all_and_clear(self):
        self.guard.register_playback(TEXT, duration_seconds=50)
        self.guard.finish_playback(at=100)
        self.now = 109
        self.assertFalse(self.guard.is_echo(TEXT))
        self.guard.register_playback(TEXT)
        self.guard.clear()
        self.assertFalse(self.guard.is_echo(TEXT))

    def test_storage_and_input_are_bounded(self):
        for _ in range(12):
            self.guard.register_playback("palavra " * 20000)
        self.assertEqual(len(self.guard._recent), 8)
        self.assertTrue(all(len(entry.words) <= 600 for entry in self.guard._recent))
        self.assertFalse(self.guard.is_echo("palavra " * 20000))

    def test_invalid_empty_and_timing(self):
        for text in (None, "", " ... "):
            self.assertIsNone(self.guard.register_playback(text))
            self.assertFalse(self.guard.is_echo(text))
        for value in (-1, float("nan"), float("inf"), 601):
            with self.assertRaises(ValueError):
                self.guard.register_playback(TEXT, duration_seconds=value)
        with self.assertRaises(ValueError):
            self.guard.finish_playback(at=float("inf"))
        with self.assertRaises(ValueError):
            SelfEchoGuard(tail_seconds=float("nan"))
        self.assertFalse(self.guard.is_echo(TEXT, now=float("nan")))


class VoiceLanguageTests(unittest.TestCase):
    def voice(self, lang):
        return InstalledVoice(lang + "-test", lang, Path("test.onnx"), Path("test.onnx.json"), 22050)

    def pair(self, folder, name="pt_BR-test-medium", metadata=None):
        (folder / (name + ".onnx")).write_bytes(b"fake-not-loaded")
        config = folder / (name + ".onnx.json")
        config.write_text(json.dumps(metadata if metadata is not None else {
            "language": {"code": "pt_BR"}, "audio": {"sample_rate": 22050}}), encoding="utf-8")
        return config

    def test_normalizes_explicit_tags_and_auto(self):
        self.assertEqual(normalize_language("PT_br"), "pt-BR")
        self.assertEqual(normalize_language("en-us"), "en-US")
        for value in (None, "", "auto", " AUTO "):
            self.assertIsNone(normalize_language(value))
        for value in ("Português", "../../en", "en-US-extra", "p", "pt;download"):
            with self.assertRaises(ValueError):
                normalize_language(value)

    def test_explicit_preference_wins_detection_with_no_foreign_fallback(self):
        choice = choose_language("en-US", (self.voice("pt-BR"),), detected_language="pt-BR")
        self.assertEqual(choice.requested_language, "en-US")
        self.assertEqual(choice.stt_language, "en")
        self.assertIsNone(choice.tts_voice)
        self.assertEqual(choice.reason, "no_installed_voice_text_only")

    def test_exact_locale_precedes_same_family(self):
        british, american = self.voice("en-GB"), self.voice("en-US")
        self.assertEqual(choose_language("en_US", (british, american)).tts_voice, american)
        self.assertEqual(choose_language("en-AU", (british, american)).tts_voice, british)
        self.assertEqual(choose_language("en-AU", (british, american)).reason, "installed_same_language")

    def test_auto_keeps_whisper_autodetect_but_selects_detected_voice(self):
        spanish = self.voice("es-ES")
        choice = choose_language("auto", (self.voice("pt-BR"), spanish), detected_language="es")
        self.assertIsNone(choice.stt_language)
        self.assertIsNone(choice.requested_language)
        self.assertEqual(choice.tts_voice, spanish)

    def test_default_portuguese_and_missing_directory(self):
        self.assertEqual(choose_language(None, (self.voice("pt-BR"),)).tts_language, "pt-BR")
        with tempfile.TemporaryDirectory() as temporary:
            self.assertEqual(discover_piper_voices(Path(temporary) / "absent"), ())

    def test_discovery_requires_pair_and_metadata_not_filename_guess(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.pair(folder)
            self.pair(folder, "filename_claims_english", {
                "language": {"code": "es_ES"}, "audio": {"sample_rate": 24000}})
            (folder / "missing.onnx.json").write_text("{}", encoding="utf-8")
            (folder / "no_metadata.onnx").write_bytes(b"fake")
            voices = discover_piper_voices(folder)
            self.assertEqual([voice.language for voice in voices], ["es-ES", "pt-BR"])
            self.assertEqual(voices[1].id, "pt_BR-test-medium")
            self.assertTrue(voices[1].model_path.is_file())

    def test_discovery_skips_corrupt_empty_oversize_wrong_shape_and_invalid_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.pair(folder, "invalid_json").write_text("{", encoding="utf-8")
            self.pair(folder, "large").write_text("x" * 65537, encoding="utf-8")
            self.pair(folder, "missing_fields", {})
            self.pair(folder, "bad_language", {"language": {"code": "download"}, "audio": {"sample_rate": 22050}})
            self.pair(folder, "bool_rate", {"language": {"code": "pt"}, "audio": {"sample_rate": True}})
            self.pair(folder, "empty_model")
            (folder / "empty_model.onnx").write_bytes(b"")
            self.pair(folder, "wrong_shape", [])
            self.assertEqual(discover_piper_voices(folder), ())


class AcknowledgementTests(unittest.TestCase):
    def test_meaningful_localized_intentions(self):
        self.assertEqual(choose_ack("Pesquise a documentação", "pt-BR"), "Vou pesquisar.")
        self.assertEqual(choose_ack("Check the settings", "en-US"), "I'll check.")
        self.assertEqual(choose_ack("Resume el texto", "es-ES"), "Voy a resumirlo.")
        self.assertEqual(choose_ack("Quais são os passos?", "pt", {"intent": "plan"}), "Vou organizar os passos.")

    def test_optional_unknown_language_or_intent_and_short_interrupts(self):
        for text in ("", None, "Pare agora", "Abra o aplicativo", "Você disse pesquise antes", "Oi"):
            self.assertIsNone(choose_ack(text, "pt"))
        self.assertIsNone(choose_ack("Check settings", "fr"))
        self.assertIsNone(choose_ack("Check settings", "invalid"))
        self.assertIsNone(choose_ack("Check settings", None))
        self.assertIsNone(choose_ack("Check settings", "en", {"intent": "done"}))
        self.assertIsNone(choose_ack("Check settings", "en", {"intent": {}}))

    def test_never_ack_when_disabled_confirming_completed_cancelled_or_repeated(self):
        for context in ({"enabled": False}, {"needs_confirmation": True}, {"completed": True},
                        {"cancelled": True}, {"already_acknowledged": True}):
            self.assertIsNone(choose_ack("Pesquise o manual", "pt", context))


if __name__ == "__main__":
    unittest.main()
