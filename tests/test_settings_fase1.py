"""Fase 1 da reforma das Configuracoes: bugs graves sem mudar a interface.

Os testes chamam metodos nao ligados de assistente.App com um app falso (SimpleNamespace),
sem construir Tk. Dialogos que dependem de Tk ficam para o terminal real.
"""
import json
import pathlib
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import assistente


class Var:
    """Imita tk.BooleanVar/StringVar/DoubleVar: get() e set()."""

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
        panel_on_top=Var(True), compact_on_top=Var(True),
        compact_mode=Var(False), vision_scope=Var("main"), private_windows=Var(""),
        autonomous_mode=Var(False), notifications_enabled=Var(True),
        busy=False, status=mock.Mock(), speech_status=mock.Mock(),
    )
    state.update(overrides)
    app = types.SimpleNamespace(**state)
    if "save_audio_preferences" not in overrides:
        app.save_audio_preferences = lambda: assistente.App.save_audio_preferences(app)
    return app


class AudioPreferencesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        patcher = mock.patch("assistente.DATA_DIR", self.data_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.target = self.data_dir / "audio.json"
        self.addCleanup(self._tmp.cleanup)

    def read(self):
        return json.loads(self.target.read_text(encoding="utf-8"))

    def test_save_keeps_autonomous_and_notifications_from_app(self):
        app = make_app(autonomous_mode=Var(True), notifications_enabled=Var(False))
        self.assertTrue(assistente.App.save_audio_preferences(app))
        saved = self.read()
        self.assertIs(saved["autonomous_mode"], True)
        self.assertIs(saved["notifications_enabled"], False)

    def test_unknown_keys_survive_a_write(self):
        self.target.write_text(json.dumps({"x_teste": 42, "device": None}), encoding="utf-8")
        app = make_app()
        self.assertTrue(assistente.App.save_audio_preferences(app))
        self.assertEqual(self.read()["x_teste"], 42)

    def test_corrupt_existing_file_is_replaced_and_reports_success(self):
        self.target.write_text("{nao e json", encoding="utf-8")
        app = make_app()
        self.assertTrue(assistente.App.save_audio_preferences(app))
        self.assertIn("autonomous_mode", self.read())

    def test_disk_failure_returns_false_and_keeps_old_file(self):
        original = json.dumps({"x_teste": 1, "device": "antigo"})
        self.target.write_text(original, encoding="utf-8")
        app = make_app(autonomous_mode=Var(True))
        with mock.patch.object(pathlib.Path, "replace", side_effect=OSError("disco cheio")):
            self.assertIs(assistente.App.save_audio_preferences(app), False)
        self.assertEqual(self.target.read_text(encoding="utf-8"), original)

    def test_apply_audio_selection_keeps_flags_and_saves_selection(self):
        app = make_app(autonomous_mode=Var(True), notifications_enabled=Var(False))
        dialog = object()
        with mock.patch("assistente.messagebox") as box:
            ok = assistente.App._apply_audio_selection(app, dialog, {"name": "Mic"}, "Kore", 1.66)
        self.assertTrue(ok)
        box.showerror.assert_not_called()
        saved = self.read()
        self.assertEqual(saved["device"], {"name": "Mic"})
        self.assertEqual(saved["live_voice"], "Kore")
        self.assertEqual(saved["silence_seconds"], 1.7)
        self.assertIs(saved["autonomous_mode"], True)
        self.assertIs(saved["notifications_enabled"], False)
        self.assertEqual(app.audio_preference, {"name": "Mic"})
        self.assertEqual(app.live_voice, "Kore")

    def test_apply_audio_selection_restores_previous_values_on_failure(self):
        app = make_app(audio_preference={"name": "Antigo"}, live_voice="Puck",
                       silence_seconds=Var(1.2))
        dialog = object()
        with mock.patch.object(pathlib.Path, "replace", side_effect=OSError("disco cheio")), \
                mock.patch("assistente.messagebox") as box:
            ok = assistente.App._apply_audio_selection(app, dialog, {"name": "Novo"}, "Kore", 2.0)
        self.assertIs(ok, False)
        self.assertEqual(app.audio_preference, {"name": "Antigo"})
        self.assertEqual(app.live_voice, "Puck")
        self.assertEqual(app.silence_seconds.get(), 1.2)
        box.showerror.assert_called_once_with("Áudio", "Não consegui salvar a seleção.",
                                              parent=dialog)


class PreferencesSaveTests(unittest.TestCase):
    def test_report_returns_true_without_error_when_saved(self):
        app = make_app(save_audio_preferences=mock.Mock(return_value=True))
        dialog = object()
        with mock.patch("assistente.messagebox") as box:
            self.assertIs(assistente.App._save_preferences_or_report(app, dialog), True)
        box.showerror.assert_not_called()

    def test_report_shows_error_and_returns_false_when_disk_fails(self):
        app = make_app(save_audio_preferences=mock.Mock(return_value=False))
        dialog = object()
        with mock.patch("assistente.messagebox") as box:
            self.assertIs(assistente.App._save_preferences_or_report(app, dialog), False)
        box.showerror.assert_called_once_with(
            "Preferências",
            "Não foi possível salvar as preferências. Confira a pasta de dados e tente de novo.",
            parent=dialog)


class RiskyEnableTests(unittest.TestCase):
    OFF = {"screen": False, "actions": False, "autonomous": False}
    ON = {"screen": True, "actions": True, "autonomous": True}

    def test_turning_on_without_yes_keeps_it_off_and_other_changes_apply(self):
        old = dict(self.OFF)
        new = {"screen": False, "actions": True, "autonomous": True}
        with mock.patch("assistente.messagebox") as box:
            box.askyesno.return_value = False
            final = assistente.App._confirm_risky_enable(make_app(), object(), old, new)
        self.assertEqual(box.askyesno.call_count, 2)
        self.assertEqual(final, {"screen": False, "actions": False, "autonomous": False})

    def test_turning_on_with_yes_turns_it_on(self):
        new = {"screen": True, "actions": False, "autonomous": False}
        with mock.patch("assistente.messagebox") as box:
            box.askyesno.return_value = True
            final = assistente.App._confirm_risky_enable(make_app(), object(), dict(self.OFF), new)
        box.askyesno.assert_called_once()
        self.assertIs(final["screen"], True)

    def test_asks_with_parent_dialog(self):
        dialog = object()
        new = {"screen": False, "actions": True, "autonomous": False}
        with mock.patch("assistente.messagebox") as box:
            box.askyesno.return_value = True
            assistente.App._confirm_risky_enable(make_app(), dialog, dict(self.OFF), new)
        self.assertIs(box.askyesno.call_args.kwargs["parent"], dialog)

    def test_already_on_or_turning_off_never_asks(self):
        with mock.patch("assistente.messagebox") as box:
            final = assistente.App._confirm_risky_enable(
                make_app(), object(), dict(self.ON),
                {"screen": True, "actions": False, "autonomous": False})
        box.askyesno.assert_not_called()
        self.assertEqual(final, {"screen": True, "actions": False, "autonomous": False})


class NightStudyOwnerTests(unittest.TestCase):
    """Usa um night_study_ui falso: o modulo real esta em obra por outro executor."""

    def setUp(self):
        self.show = mock.Mock()
        fake_module = types.ModuleType("night_study_ui")
        fake_module.show_night_study_dialog = self.show
        patcher = mock.patch.dict("sys.modules", {"night_study_ui": fake_module})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_owner_is_passed_to_night_study_dialog(self):
        app = make_app()
        dialog = object()
        assistente.App.configure_night_study(app, owner=dialog)
        self.show.assert_called_once_with(app, owner=dialog)

    def test_call_without_owner_still_works(self):
        app = make_app()
        assistente.App.configure_night_study(app)
        self.show.assert_called_once_with(app, owner=None)


class LocalPipelineConfirmTests(unittest.TestCase):
    def make(self):
        return make_app(conversation_mode=Var("x"), start_local_pipeline=mock.Mock())

    def test_answer_no_starts_nothing_and_keeps_dialog_open(self):
        app = self.make()
        parent = mock.Mock()
        with mock.patch("assistente.messagebox") as box:
            box.askyesno.return_value = False
            assistente.App.test_local_pipeline(app, parent)
        box.askyesno.assert_called_once()
        self.assertIs(box.askyesno.call_args.kwargs["parent"], parent)
        app.start_local_pipeline.assert_not_called()
        parent.destroy.assert_not_called()

    def test_answer_yes_starts_the_pipeline(self):
        app = self.make()
        parent = mock.Mock()
        with mock.patch("assistente.messagebox") as box:
            box.askyesno.return_value = True
            assistente.App.test_local_pipeline(app, parent)
        app.start_local_pipeline.assert_called_once()
        parent.destroy.assert_called_once()


class BusySessionMessageTests(unittest.TestCase):
    def test_configure_connection_says_why_when_busy(self):
        app = make_app(busy=True)
        msg = "Encerre a conversa atual antes de mudar a conexão."
        with mock.patch("assistente.messagebox") as box:
            assistente.App.configure_connection(app)
        app.status.set.assert_called_once_with(msg)
        box.showinfo.assert_called_once_with("Configurações", msg)

    def test_configure_providers_says_why_when_busy(self):
        app = make_app(busy=True)
        msg = "Encerre a conversa atual antes de mudar os provedores."
        with mock.patch("assistente.messagebox") as box:
            assistente.App.configure_providers(app)
        app.status.set.assert_called_once_with(msg)
        box.showinfo.assert_called_once_with("Configurações", msg)


if __name__ == "__main__":
    unittest.main()
