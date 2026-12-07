"""Testes do settings_host: a ponte entre a Central e o App, sem interface grafica.

Usa um app falso (SimpleNamespace) com a classe Var, no estilo de tests/test_settings_fase1.py.
Toda gravacao vai para uma pasta temporaria (assistente.DATA_DIR), nunca para data/ do usuario.
"""
import json
import pathlib
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import assistente
import settings_host
import settings_schema
from settings_schema import Option


class Var:
    """Imita tk.BooleanVar/StringVar/DoubleVar: get() e set()."""

    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


class FakeStartup:
    """Imita desktop.StartupManager: enabled() e set_enabled()."""

    def __init__(self, enabled=False, fail=False):
        self._enabled = enabled
        self.fail = fail
        self.calls = []

    def enabled(self):
        return self._enabled

    def set_enabled(self, value):
        if self.fail:
            raise OSError("sem permissão")
        self.calls.append(value)
        self._enabled = value


class FakeWake:
    def __init__(self, trained):
        self._trained = trained

    def trained(self):
        return self._trained


def make_app(**overrides):
    state = dict(
        audio_preference=None, output_preference=None, language_preference="pt-BR",
        tts_backend="piper", voicestudio_config={}, live_voice="Puck",
        silence_seconds=Var(1.2), live_screen_enabled=Var(False),
        local_actions_enabled=Var(True), action_confirmations_enabled=Var(True),
        wake_word_enabled=Var(False), memory_enabled=Var(True), semantic_ui_enabled=Var(False),
        resident_enabled=Var(False), local_wake_enabled=Var(False), always_on_top=Var(False),
        panel_on_top=Var(True), compact_on_top=Var(True), motion_preference=Var("sistema"),
        compact_mode=Var(False), vision_scope=Var("main"), private_windows=Var(""),
        autonomous_mode=Var(False), notifications_enabled=Var(True),
        web_research_enabled=Var(False), busy=False, status=mock.Mock(),
        speech_status=mock.Mock(), startup=FakeStartup(), wake=FakeWake(True),
        apply_preferences_effects=mock.Mock(),
    )
    state.update(overrides)
    app = types.SimpleNamespace(**state)
    if "save_audio_preferences" not in overrides:
        app.save_audio_preferences = lambda: assistente.App.save_audio_preferences(app)
    return app


def _empty_sections(*sections):
    """Seções com módulo vazio: o teste não depende do que cada fase registrou."""
    vazio = types.SimpleNamespace(OPTIONS={}, GROUPS={}, ACTIONS={}, snapshot=lambda app: {})
    return mock.patch.dict(settings_host.SECTION_MODULES,
                           dict.fromkeys(sections or settings_host.SECTION_MODULES, vazio))


class SettingsHostTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        patcher = mock.patch("assistente.DATA_DIR", self.data_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.target = self.data_dir / "audio.json"

    def new_app(self, **overrides):
        app = make_app(**overrides)
        settings_host.initialize(app)
        return app

    def read(self):
        return json.loads(self.target.read_text(encoding="utf-8"))


class RoundTripAudioOptionsTests(SettingsHostTestCase):
    def new_value(self, option, current):
        if option.kind == "bool":
            return not current
        if option.kind == "choice":
            return next(choice for choice in option.choices if choice != current)
        if option.kind == "number":
            return round((option.minimum + option.maximum) / 2, option.decimals or 0)
        if option.kind == "text":
            return "teste-ida"
        raise AssertionError("tipo inesperado: " + option.kind)

    def test_every_app_option_stored_in_audio_json_round_trips(self):
        options = [o for o in settings_schema.OPTIONS
                   if o.handler == "app" and o.store == "audio.json"]
        self.assertTrue(options)
        for option in options:
            with self.subTest(option=option.key):
                app = self.new_app()
                var = getattr(app, option.attr)
                old = var.get()
                new = self.new_value(option, old)
                result = settings_host.set_value(app, option.key, new, confirmed=True)
                self.assertTrue(result["ok"], result)
                self.assertEqual(self.read()[option.key], new)
                back = settings_host.set_value(app, option.key, old, confirmed=True)
                self.assertTrue(back["ok"], back)
                self.assertEqual(self.read()[option.key], old)
                self.assertEqual(var.get(), old)


class WebResearchTests(SettingsHostTestCase):
    def test_web_research_changes_app_value_without_writing_audio_json(self):
        app = self.new_app()
        result = settings_host.set_value(app, "web_research_enabled", True)
        self.assertTrue(result["ok"])
        self.assertTrue(app.web_research_enabled.get())
        self.assertFalse(self.target.exists())


class ConfirmationTests(SettingsHostTestCase):
    def test_turning_on_screen_without_confirmation_asks_and_changes_nothing(self):
        app = self.new_app()
        result = settings_host.set_value(app, "screen_enabled", True)
        self.assertFalse(result["ok"])
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual(result["message"], settings_schema.option("screen_enabled").confirm)
        self.assertFalse(app.live_screen_enabled.get())
        self.assertFalse(self.target.exists())

    def test_turning_on_screen_with_confirmation_applies_and_saves(self):
        app = self.new_app()
        result = settings_host.set_value(app, "screen_enabled", True, confirmed=True)
        self.assertTrue(result["ok"])
        self.assertFalse(result["needs_confirmation"])
        self.assertTrue(app.live_screen_enabled.get())
        self.assertIs(self.read()["screen_enabled"], True)

    def test_turning_off_actions_does_not_ask(self):
        app = self.new_app()
        result = settings_host.set_value(app, "actions_enabled", False)
        self.assertTrue(result["ok"])
        self.assertFalse(result["needs_confirmation"])
        self.assertFalse(app.local_actions_enabled.get())

    def test_turning_off_confirmations_asks_first(self):
        app = self.new_app()
        result = settings_host.set_value(app, "confirmations_enabled", False)
        self.assertFalse(result["ok"])
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual(result["message"],
                         settings_schema.option("confirmations_enabled").confirm)
        self.assertTrue(app.action_confirmations_enabled.get())

    def test_turning_off_confirmations_with_confirmation_applies(self):
        app = self.new_app()
        result = settings_host.set_value(app, "confirmations_enabled", False, confirmed=True)
        self.assertTrue(result["ok"])
        self.assertFalse(app.action_confirmations_enabled.get())
        self.assertIs(self.read()["confirmations_enabled"], False)


class DiskFailureTests(SettingsHostTestCase):
    def test_failed_write_restores_the_old_value(self):
        app = self.new_app()
        with mock.patch.object(pathlib.Path, "replace", side_effect=OSError("disco cheio")):
            result = settings_host.set_value(app, "memory_enabled", False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"],
                         "Não consegui salvar. Confira a pasta de dados e tente de novo.")
        self.assertTrue(app.memory_enabled.get())
        app.apply_preferences_effects.assert_not_called()


class EffectTests(SettingsHostTestCase):
    def test_effect_options_call_apply_preferences_effects(self):
        effect_keys = [o.key for o in settings_schema.OPTIONS if o.effect]
        self.assertEqual(sorted(effect_keys),
                         ["always_on_top", "local_wake_enabled", "resident_enabled"])
        for key in effect_keys:
            with self.subTest(option=key):
                app = self.new_app()
                result = settings_host.set_value(app, key, True, confirmed=True)
                self.assertTrue(result["ok"], result)
                app.apply_preferences_effects.assert_called_once_with()

    def test_plain_option_does_not_call_effects(self):
        app = self.new_app()
        result = settings_host.set_value(app, "notifications_enabled", False)
        self.assertTrue(result["ok"])
        app.apply_preferences_effects.assert_not_called()

    def test_effect_exception_keeps_saved_value_and_changes_message(self):
        app = self.new_app(apply_preferences_effects=mock.Mock(side_effect=RuntimeError("x")))
        result = settings_host.set_value(app, "resident_enabled", True)
        self.assertEqual(result["message"], "Salvo, mas não consegui aplicar agora.")
        self.assertTrue(app.resident_enabled.get())
        self.assertIs(self.read()["resident_enabled"], True)


class LocalWakeTests(SettingsHostTestCase):
    def test_local_wake_without_trained_name_warns_but_is_ok(self):
        app = self.new_app(wake=FakeWake(False))
        result = settings_host.set_value(app, "local_wake_enabled", True, confirmed=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"],
                         "Grave o nome antes: a escuta só liga depois disso.")
        self.assertTrue(app.local_wake_enabled.get())

    def test_local_wake_with_trained_name_has_no_message(self):
        app = self.new_app(wake=FakeWake(True))
        result = settings_host.set_value(app, "local_wake_enabled", True, confirmed=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "")


class StartupTests(SettingsHostTestCase):
    def test_startup_uses_the_startup_manager_and_not_audio_json(self):
        startup = FakeStartup(enabled=False)
        app = self.new_app(startup=startup, save_audio_preferences=mock.Mock(return_value=True))
        result = settings_host.set_value(app, "startup_enabled", True)
        self.assertTrue(result["ok"])
        self.assertEqual(startup.calls, [True])
        app.save_audio_preferences.assert_not_called()
        app.apply_preferences_effects.assert_not_called()

    def test_startup_failure_reports_and_keeps_the_value(self):
        startup = FakeStartup(enabled=False, fail=True)
        app = self.new_app(startup=startup)
        result = settings_host.set_value(app, "startup_enabled", True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Não consegui mudar a inicialização com o Windows.")
        self.assertFalse(startup.enabled())


class RefusalTests(SettingsHostTestCase):
    def test_option_without_handler_says_not_yet(self):
        app = self.new_app()
        with _empty_sections("voz"):
            result = settings_host.set_value(app, "speak_enabled", False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"],
                         "Esta opção ainda não muda pela Central. Use a janela antiga por enquanto.")
        self.assertFalse(self.target.exists())

    def test_unknown_option(self):
        app = self.new_app()
        result = settings_host.set_value(app, "nao_existe", True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Opção desconhecida.")

    def test_invalid_value_returns_the_schema_message_and_changes_nothing(self):
        app = self.new_app()
        result = settings_host.set_value(app, "silence_seconds", 9.0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Valor fora da faixa permitida.")
        self.assertEqual(app.silence_seconds.get(), 1.2)

    def test_same_value_is_ok_and_writes_nothing(self):
        app = self.new_app()
        result = settings_host.set_value(app, "memory_enabled", True)
        self.assertTrue(result["ok"])
        self.assertFalse(self.target.exists())

    def test_needs_stop_refuses_while_conversation_is_active(self):
        test_option = Option("teste_parada", "voz", "bool", "Teste", "audio.json",
                             "proxima_conversa", handler="app", attr="teste_parada",
                             needs_stop=True)
        app = self.new_app(teste_parada=Var(False), live_active=True)
        with mock.patch("settings_schema.option", return_value=test_option):
            result = settings_host.set_value(app, "teste_parada", True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Encerre a conversa antes de mudar esta opção.")
        self.assertFalse(app.teste_parada.get())

    def test_needs_stop_allows_change_when_idle(self):
        test_option = Option("teste_parada", "voz", "bool", "Teste", "audio.json",
                             "proxima_conversa", handler="app", attr="teste_parada",
                             needs_stop=True)
        app = self.new_app(teste_parada=Var(False))
        with mock.patch("settings_schema.option", return_value=test_option):
            result = settings_host.set_value(app, "teste_parada", True)
        self.assertTrue(result["ok"])
        self.assertTrue(app.teste_parada.get())

    def test_every_active_flag_counts_as_conversation(self):
        for flag in settings_host.ACTIVE_FLAGS:
            with self.subTest(flag=flag):
                app = self.new_app()
                setattr(app, flag, True)
                self.assertTrue(settings_host.conversation_active(app))


class ResultSequenceTests(SettingsHostTestCase):
    def test_every_call_bumps_sequence_and_rev(self):
        app = self.new_app()
        settings_host.set_value(app, "nao_existe", True)
        settings_host.set_value(app, "memory_enabled", True)
        state = app._settings_state
        self.assertEqual(state["result"]["sequence"], 2)
        self.assertEqual(state["rev"], 2)
        self.assertEqual(state["result"]["key"], "memory_enabled")

    def test_result_has_the_expected_keys(self):
        app = self.new_app()
        settings_host.set_value(app, "memory_enabled", False)
        self.assertEqual(set(app._settings_state["result"]),
                         {"sequence", "key", "ok", "needs_confirmation", "message"})


class GroupAndActionTests(SettingsHostTestCase):
    def test_apply_group_validates_then_says_not_yet(self):
        app = self.new_app()
        valores = {"idioma": "pt-BR", "tom": "calmo", "detalhe": "medio",
                   "diretrizes": "Seja breve.", "finalidade": "Ajudar no dia a dia."}
        with _empty_sections("voce"):
            result = settings_host.apply_group(app, "personality", valores)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"],
                         "Esta opção ainda não muda pela Central. Use a janela antiga por enquanto.")

    def test_apply_group_rejects_unknown_group(self):
        app = self.new_app()
        result = settings_host.apply_group(app, "nao_existe", {})
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Grupo desconhecido.")

    def test_run_action_says_not_yet(self):
        app = self.new_app()
        with _empty_sections("conversa"):
            result = settings_host.run_action(app, "pipeline_test")
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"],
                         "Esta opção ainda não muda pela Central. Use a janela antiga por enquanto.")

    def test_run_action_rejects_unknown_action(self):
        app = self.new_app()
        result = settings_host.run_action(app, "nao_existe")
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Ação desconhecida.")


class SnapshotTests(SettingsHostTestCase):
    def test_closed_snapshot_has_only_rev_open_and_result(self):
        app = self.new_app()
        snap = settings_host.snapshot(app)
        self.assertEqual(set(snap), {"rev", "open", "result"})
        self.assertIs(snap["open"], False)

    def test_open_snapshot_has_values_meta_and_lock(self):
        app = self.new_app(startup=FakeStartup(enabled=True))
        settings_host.view(app, True, "voce")
        with _empty_sections():
            snap = settings_host.snapshot(app)
        self.assertIs(snap["open"], True)
        self.assertEqual(snap["section"], "voce")
        expected_values = {o.key for o in settings_schema.OPTIONS if o.handler}
        self.assertEqual(set(snap["values"]), expected_values)
        self.assertIs(snap["values"]["startup_enabled"], True)
        self.assertEqual(snap["values"]["silence_seconds"], 1.2)
        self.assertEqual(set(snap["meta"]), {o.key for o in settings_schema.OPTIONS})
        self.assertEqual(snap["meta"]["memory_enabled"],
                         {"applies": "proxima_conversa", "locked": False})
        self.assertEqual(snap["lock"], {
            "active": False, "reason": "",
            "keys": ["device", "output_device", "language", "tts_backend"]})

    def test_open_snapshot_locks_stop_keys_during_conversation(self):
        app = self.new_app(live_active=True)
        settings_host.view(app, True, "voz")
        snap = settings_host.snapshot(app)
        self.assertEqual(snap["lock"]["reason"], "Conversa em andamento.")
        self.assertIs(snap["lock"]["active"], True)
        self.assertIs(snap["meta"]["device"]["locked"], True)
        self.assertIs(snap["meta"]["memory_enabled"]["locked"], False)

    def test_secret_value_never_appears_in_snapshot(self):
        app = self.new_app(api_key=Var("sk-SEGREDO-123"))
        settings_host.view(app, True, "conexoes")
        dumped = json.dumps(settings_host.snapshot(app), ensure_ascii=False)
        self.assertNotIn("SEGREDO", dumped)
        self.assertNotIn("api_key", dumped)

    def test_view_bumps_rev_and_stores_section(self):
        app = self.new_app()
        settings_host.view(app, True, "sistema")
        self.assertEqual(app._settings_state["rev"], 1)
        self.assertEqual(app._settings_state["section"], "sistema")
        self.assertIs(app._settings_state["open"], True)


class ApplyPreferencesEffectsTests(unittest.TestCase):
    def make_fake(self, resident, tray):
        return types.SimpleNamespace(
            root=mock.Mock(), pin_button=mock.Mock(), tray=tray,
            ensure_tray=mock.Mock(), refresh_wake_listener=mock.Mock(),
            always_on_top=Var(True), resident_enabled=Var(resident))

    def test_resident_true_ensures_tray_and_pins_window(self):
        fake = self.make_fake(resident=True, tray=None)
        assistente.App.apply_preferences_effects(fake)
        fake.root.attributes.assert_called_once_with("-topmost", True)
        fake.pin_button.configure.assert_called_once_with(text="◆")
        fake.ensure_tray.assert_called_once_with()
        fake.refresh_wake_listener.assert_called_once_with()

    def test_resident_false_stops_existing_tray(self):
        tray = mock.Mock()
        fake = self.make_fake(resident=False, tray=tray)
        fake.always_on_top.set(False)
        assistente.App.apply_preferences_effects(fake)
        fake.root.attributes.assert_called_once_with("-topmost", False)
        fake.pin_button.configure.assert_called_once_with(text="◇")
        tray.stop.assert_called_once_with()
        self.assertIsNone(fake.tray)
        fake.ensure_tray.assert_not_called()
        fake.refresh_wake_listener.assert_called_once_with()

    def test_resident_false_without_tray_does_nothing_to_tray(self):
        fake = self.make_fake(resident=False, tray=None)
        assistente.App.apply_preferences_effects(fake)
        fake.ensure_tray.assert_not_called()
        self.assertIsNone(fake.tray)


if __name__ == "__main__":
    unittest.main()
