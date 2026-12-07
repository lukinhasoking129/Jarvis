"""Lote D0a2: speak_enabled, voice_volume, piper_voice e modo de conversa padrão em audio.json.

Sem Tk: os métodos são chamados com um app falso. O wiring do __init__ (StringVar/BooleanVar
criados com esses valores) precisa de Tk e fica para o terminal real.
"""
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import assistente


class Var:
    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


def make_app(**overrides):
    state = dict(
        audio_preference=None, output_preference=None, language_preference="pt-BR",
        tts_backend="piper", voicestudio_config={}, live_voice="Puck",
        silence_seconds=Var(1.2), live_screen_enabled=Var(False),
        local_actions_enabled=Var(True), action_confirmations_enabled=Var(True),
        wake_word_enabled=Var(False), memory_enabled=Var(True), semantic_ui_enabled=Var(False),
        resident_enabled=Var(False), local_wake_enabled=Var(False), always_on_top=Var(False),
        panel_on_top=Var(True), compact_on_top=Var(True), compact_mode=Var(False),
        vision_scope=Var("main"), private_windows=Var(""), autonomous_mode=Var(False),
        notifications_enabled=Var(True),
        speak_enabled=Var(True), voice_volume=1.0, piper_voice="",
        default_conversation_mode="economico", conversation_mode=Var(assistente.CONVERSATION_MODES[0]),
    )
    state.update(overrides)
    return types.SimpleNamespace(**state)


def load_into_fresh_app(value):
    """Simula o carregamento do __init__: defaults primeiro, depois o trecho de audio.json."""
    app = types.SimpleNamespace(saved_speak_enabled=True, voice_volume=1.0, piper_voice="",
                                default_conversation_mode="economico")
    assistente._load_voice_prefs(app, value)
    return app


class VoicePrefsRoundTripTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        patcher = mock.patch("assistente.DATA_DIR", self.data_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.target = self.data_dir / "audio.json"

    def read(self):
        return json.loads(self.target.read_text(encoding="utf-8"))

    def test_four_keys_round_trip(self):
        app = make_app(speak_enabled=Var(False), voice_volume=0.35, piper_voice="pt_BR-faber-medium",
                       default_conversation_mode="ao_vivo")
        self.assertTrue(assistente.App.save_audio_preferences(app))
        saved = self.read()
        self.assertIs(saved["speak_enabled"], False)
        self.assertEqual(saved["voice_volume"], 0.35)
        self.assertEqual(saved["piper_voice"], "pt_BR-faber-medium")
        self.assertEqual(saved["conversation_mode"], "ao_vivo")

        loaded = load_into_fresh_app(saved)
        self.assertIs(loaded.saved_speak_enabled, False)
        self.assertEqual(loaded.voice_volume, 0.35)
        self.assertEqual(loaded.piper_voice, "pt_BR-faber-medium")
        self.assertEqual(loaded.default_conversation_mode, "ao_vivo")

    def test_defaults_are_written_when_app_has_no_new_attributes(self):
        app = make_app()
        for name in ("speak_enabled", "voice_volume", "piper_voice", "default_conversation_mode"):
            delattr(app, name)
        self.assertTrue(assistente.App.save_audio_preferences(app))
        saved = self.read()
        self.assertIs(saved["speak_enabled"], True)
        self.assertEqual(saved["voice_volume"], 1.0)
        self.assertEqual(saved["piper_voice"], "")
        self.assertEqual(saved["conversation_mode"], "economico")

    def test_saved_default_mode_ignores_current_mode_changes(self):
        app = make_app(default_conversation_mode="economico")
        app.conversation_mode.set(assistente.CONVERSATION_MODES[2])  # troca na sessão
        self.assertTrue(assistente.App.save_audio_preferences(app))
        self.assertEqual(self.read()["conversation_mode"], "economico")


class VoicePrefsInvalidValueTests(unittest.TestCase):
    def test_wrong_types_fall_back_to_defaults(self):
        loaded = load_into_fresh_app({
            "speak_enabled": "sim",
            "voice_volume": "0.5",
            "piper_voice": 123,
            "conversation_mode": "turbo",
        })
        self.assertIs(loaded.saved_speak_enabled, True)
        self.assertEqual(loaded.voice_volume, 1.0)
        self.assertEqual(loaded.piper_voice, "")
        self.assertEqual(loaded.default_conversation_mode, "economico")

    def test_out_of_range_and_bool_volume_fall_back(self):
        for bad in (1.5, -0.1, True, float("nan")):
            with self.subTest(volume=bad):
                self.assertEqual(load_into_fresh_app({"voice_volume": bad}).voice_volume, 1.0)

    def test_volume_is_rounded_to_two_places(self):
        self.assertEqual(load_into_fresh_app({"voice_volume": 0.456}).voice_volume, 0.46)

    def test_piper_voice_longer_than_128_falls_back(self):
        self.assertEqual(load_into_fresh_app({"piper_voice": "x" * 129}).piper_voice, "")
        self.assertEqual(load_into_fresh_app({"piper_voice": "x" * 128}).piper_voice, "x" * 128)

    def test_speak_enabled_false_is_kept(self):
        self.assertIs(load_into_fresh_app({"speak_enabled": False}).saved_speak_enabled, False)


class UnknownKeyPreservationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        patcher = mock.patch("assistente.DATA_DIR", self.data_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.target = self.data_dir / "audio.json"

    def test_unknown_key_survives_next_write(self):
        self.target.write_text(json.dumps({"chave_futura": {"a": 1}, "piper_voice": "antiga"}),
                               encoding="utf-8")
        app = make_app(piper_voice="nova")
        self.assertTrue(assistente.App.save_audio_preferences(app))
        saved = json.loads(self.target.read_text(encoding="utf-8"))
        self.assertEqual(saved["chave_futura"], {"a": 1})
        self.assertEqual(saved["piper_voice"], "nova")


class BrokenAudioFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        patcher = mock.patch("assistente.DATA_DIR", self.data_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.target = self.data_dir / "audio.json"
        self.broken = self.data_dir / "audio.json.estragado"

    def test_broken_audio_json_is_copied_before_overwrite(self):
        old_bytes = b'{ isto nao e json'
        self.target.write_bytes(old_bytes)
        self.assertTrue(assistente.App.save_audio_preferences(make_app()))
        self.assertEqual(old_bytes, self.broken.read_bytes())
        self.assertIsInstance(json.loads(self.target.read_text(encoding="utf-8")), dict)

    def test_valid_or_missing_audio_json_makes_no_broken_copy(self):
        self.assertTrue(assistente.App.save_audio_preferences(make_app()))
        self.assertFalse(self.broken.exists())
        self.target.write_text(json.dumps({"piper_voice": "antiga"}), encoding="utf-8")
        self.assertTrue(assistente.App.save_audio_preferences(make_app(piper_voice="nova")))
        self.assertFalse(self.broken.exists())

    def test_failed_copy_returns_false_and_keeps_broken_file(self):
        old_bytes = b'{ quebrado'
        self.target.write_bytes(old_bytes)
        self.broken.mkdir()  # cópia falha: já existe uma pasta com esse nome
        self.assertIs(assistente.App.save_audio_preferences(make_app()), False)
        self.assertEqual(old_bytes, self.target.read_bytes())


class ConversationModeLabelTests(unittest.TestCase):
    def test_ids_map_to_the_menu_labels_in_order(self):
        self.assertEqual(assistente.CONVERSATION_MODE_IDS, ("economico", "ao_vivo", "local"))
        for index, mode_id in enumerate(assistente.CONVERSATION_MODE_IDS):
            self.assertEqual(assistente.conversation_mode_label(mode_id),
                             assistente.CONVERSATION_MODES[index])

    def test_saved_default_is_applied_on_open_and_invalid_id_is_not_loaded(self):
        loaded = load_into_fresh_app({"conversation_mode": "local"})
        self.assertEqual(assistente.conversation_mode_label(loaded.default_conversation_mode),
                         assistente.CONVERSATION_MODES[2])
        not_loaded = load_into_fresh_app({"conversation_mode": "Pipeline local"})
        self.assertEqual(assistente.conversation_mode_label(not_loaded.default_conversation_mode),
                         assistente.CONVERSATION_MODES[0])


if __name__ == "__main__":
    unittest.main()
