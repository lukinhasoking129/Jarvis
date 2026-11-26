"""Testes do despacho das Configurações para os módulos por seção (Lote D, D0a).

App falso, sem Tk. Os módulos falsos entram por unittest.mock.patch.dict(settings_host.SECTION_MODULES).
Esperas em thread sempre com limite de tempo.
"""
import json
import threading
import time
import types
import unittest
from unittest import mock

import settings_host
import settings_schema

NOT_YET = "Esta opção ainda não muda pela Central. Use a janela antiga por enquanto."
GENERIC = "Não consegui concluir. Tente de novo."
ENCERRE = "Encerre a conversa antes de mudar esta opção."
PERSONALITY = {"idioma": "pt-BR", "tom": "calmo", "detalhe": "medio",
               "diretrizes": "Seja breve.", "finalidade": "Ajudar no dia a dia."}


class Var:
    """Imita tk.BooleanVar/StringVar: get() e set()."""

    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


class FakeApp:
    """App falso: as variáveis que o snapshot lê, conversa, preferências e salvamento."""

    def __init__(self):
        self.prefs = {"speak_enabled": False}
        self.busy = False
        self.saves = 0
        for opt in settings_schema.OPTIONS:
            if opt.attr:
                setattr(self, opt.attr, Var(False))
        self.startup = types.SimpleNamespace(enabled=lambda: False, set_enabled=lambda value: None)

    def save_audio_preferences(self):
        self.saves += 1
        return True


def _module(**kwargs):
    """Módulo de seção falso com os registros vazios, trocados pelo que o teste pede."""
    base = {"OPTIONS": {}, "GROUPS": {}, "ACTIONS": {}, "snapshot": lambda app: {}}
    base.update(kwargs)
    return types.SimpleNamespace(**base)


def _get_speak(app):
    return app.prefs["speak_enabled"]


def _set_speak(app, value):
    app.prefs["speak_enabled"] = value


def _blocking_action(raises=None):
    """Ação em segundo plano que avisa quando começa e só termina quando liberada."""
    started, release = threading.Event(), threading.Event()

    def run(app, item_id, confirmed):
        started.set()
        release.wait(5)
        if raises is not None:
            raise raises
        return "Microfone ok."

    return _module(ACTIONS={"mic_test": (run, True)}), started, release


def _find_thread(name):
    for thread in threading.enumerate():
        if thread.name == name:
            return thread
    return None


def _espera_poll(app, limite=2.0):
    """Chama poll até entrar um resultado ou estourar o limite (2 s)."""
    prazo = time.monotonic() + limite
    while time.monotonic() < prazo:
        if settings_host.poll(app):
            return True
        time.sleep(0.01)
    return False


class OptionDispatchTests(unittest.TestCase):
    def test_option_is_read_and_written_by_the_section_module(self):
        app = FakeApp()
        module = _module(OPTIONS={"speak_enabled": (_get_speak, _set_speak)})
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voz": module}):
            settings_host.view(app, True, "voz")
            result = settings_host.set_value(app, "speak_enabled", True)
            snap = settings_host.snapshot(app)
        self.assertTrue(result["ok"])
        self.assertIs(app.prefs["speak_enabled"], True)
        self.assertEqual(app.saves, 1)
        self.assertIs(snap["values"]["speak_enabled"], True)

    def test_option_without_registration_says_not_yet(self):
        app = FakeApp()
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voz": _module()}):
            result = settings_host.set_value(app, "speak_enabled", True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], NOT_YET)
        self.assertIs(app.prefs["speak_enabled"], False)
        self.assertEqual(app.saves, 0)


class GroupDispatchTests(unittest.TestCase):
    def test_group_with_confirm_field_asks_first_then_saves_confirmed(self):
        app = FakeApp()
        estado = {"allow_cloud": False}
        aplicados = []

        def read(app):
            return {"preset": "ollama", "model": "qwen", "base_url": "http://localhost:11434",
                    "native_api": False, "allow_cloud": estado["allow_cloud"]}

        def apply(app, values, confirmed):
            aplicados.append((dict(values), confirmed))
            estado["allow_cloud"] = values["allow_cloud"]
            return "Salvo."

        module = _module(GROUPS={"model_profile": (read, apply)})
        valores = {"preset": "openai", "model": "gpt", "base_url": "https://api.example.com",
                   "native_api": False, "allow_cloud": True}
        with mock.patch.dict(settings_host.SECTION_MODULES, {"conversa": module}):
            primeiro = settings_host.apply_group(app, "model_profile", valores)
            self.assertFalse(primeiro["ok"])
            self.assertTrue(primeiro["needs_confirmation"])
            self.assertEqual(primeiro["message"], settings_schema.group("model_profile").confirm)
            self.assertEqual(aplicados, [])
            segundo = settings_host.apply_group(app, "model_profile", valores, confirmed=True)
            self.assertTrue(segundo["ok"])
            self.assertEqual(segundo["message"], "Salvo.")
            self.assertEqual(len(aplicados), 1)
            self.assertIs(aplicados[0][1], True)
            self.assertIs(aplicados[0][0]["allow_cloud"], True)
            # Campo já estava ligado: não pergunta de novo.
            terceiro = settings_host.apply_group(app, "model_profile", valores)
            self.assertTrue(terceiro["ok"])
            self.assertFalse(terceiro["needs_confirmation"])

    def test_group_with_needs_stop_is_refused_during_conversation(self):
        app = FakeApp()
        app.busy = True
        aplicados = []

        def apply(app, values, confirmed):
            aplicados.append(values)
            return ""

        module = _module(GROUPS={"personality": (lambda app: {}, apply)})
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voce": module}):
            recusado = settings_host.apply_group(app, "personality", PERSONALITY)
            self.assertFalse(recusado["ok"])
            self.assertEqual(recusado["message"], ENCERRE)
            self.assertEqual(aplicados, [])
            app.busy = False
            aceito = settings_host.apply_group(app, "personality", PERSONALITY)
        self.assertTrue(aceito["ok"])
        self.assertEqual(len(aplicados), 1)

    def test_group_error_from_module_never_leaks_its_text(self):
        def apply(app, values, confirmed):
            raise RuntimeError("C:\\dados\\token=SEGREDO")

        module = _module(GROUPS={"personality": (lambda app: {}, apply)})
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voce": module}):
            result = settings_host.apply_group(FakeApp(), "personality", PERSONALITY)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], GENERIC)
        self.assertNotIn("SEGREDO", json.dumps(result, ensure_ascii=False))

    def test_module_needs_confirmation_is_passed_with_the_question(self):
        def apply(app, values, confirmed):
            raise settings_schema.NeedsConfirmation("Aplicar mesmo assim?")

        module = _module(GROUPS={"personality": (lambda app: {}, apply)})
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voce": module}):
            result = settings_host.apply_group(FakeApp(), "personality", PERSONALITY)
        self.assertFalse(result["ok"])
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual(result["message"], "Aplicar mesmo assim?")


class ActionDispatchTests(unittest.TestCase):
    def test_background_action_result_only_enters_state_after_poll(self):
        app = FakeApp()
        module, started, release = _blocking_action()
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voz": module}):
            settings_host.view(app, True, "voz")
            settings_host.run_action(app, "mic_test")
            self.assertTrue(started.wait(5))
            self.assertIs(settings_host.snapshot(app)["jobs"]["mic_test"]["running"], True)
            worker = _find_thread("jarvis-settings-mic_test")
            self.assertIsNotNone(worker)
            self.assertIs(worker.daemon, True)
            release.set()
            worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertNotEqual(app._settings_state["result"]["message"], "Microfone ok.")
        self.assertTrue(settings_host.poll(app))
        snap = settings_host.snapshot(app)
        self.assertEqual(snap["result"]["key"], "mic_test")
        self.assertIs(snap["result"]["ok"], True)
        self.assertEqual(snap["result"]["message"], "Microfone ok.")
        self.assertIs(snap["jobs"]["mic_test"]["running"], False)
        self.assertFalse(settings_host.poll(app))

    def test_repeated_background_action_is_refused_while_running(self):
        app = FakeApp()
        module, started, release = _blocking_action()
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voz": module}):
            settings_host.run_action(app, "mic_test")
            self.assertTrue(started.wait(5))
            repetido = settings_host.run_action(app, "mic_test")
            self.assertFalse(repetido["ok"])
            self.assertEqual(repetido["message"], "Já está em andamento.")
            worker = _find_thread("jarvis-settings-mic_test")
            self.assertIsNotNone(worker)
            release.set()
            worker.join(5)
        self.assertTrue(settings_host.poll(app))

    def test_common_exception_in_background_does_not_leak_its_text(self):
        app = FakeApp()
        module, started, release = _blocking_action(raises=RuntimeError("C:\\dados\\token=SEGREDO"))
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voz": module}):
            settings_host.run_action(app, "mic_test")
            self.assertTrue(started.wait(5))
            worker = _find_thread("jarvis-settings-mic_test")
            self.assertIsNotNone(worker)
            release.set()
            worker.join(5)
        self.assertTrue(settings_host.poll(app))
        result = settings_host.snapshot(app)["result"]
        self.assertIs(result["ok"], False)
        self.assertEqual(result["message"], GENERIC)
        self.assertNotIn("SEGREDO", json.dumps(result, ensure_ascii=False))

    def test_action_without_registration_says_not_yet(self):
        # Módulo vazio: o mic_test real abriria o microfone.
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voz": _module()}):
            result = settings_host.run_action(FakeApp(), "mic_test")
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], NOT_YET)


class ActionConfirmationTests(unittest.TestCase):
    def test_foreground_action_asks_first_then_runs_confirmed(self):
        app = FakeApp()
        chamadas = []

        def run(app, item_id, confirmed):
            chamadas.append((item_id, confirmed))
            if not confirmed:
                raise settings_schema.NeedsConfirmation("Apagar a memória desta pasta?")
            return "Apagado."

        module = _module(ACTIONS={"continuity_delete": (run, False)})
        with mock.patch.dict(settings_host.SECTION_MODULES, {"memoria": module}):
            primeiro = settings_host.run_action(app, "continuity_delete", 7)
            segundo = settings_host.run_action(app, "continuity_delete", 7, confirmed=True)
        self.assertFalse(primeiro["ok"])
        self.assertIs(primeiro["needs_confirmation"], True)
        self.assertEqual(primeiro["message"], "Apagar a memória desta pasta?")
        self.assertTrue(segundo["ok"])
        self.assertIs(segundo["needs_confirmation"], False)
        self.assertEqual(segundo["message"], "Apagado.")
        self.assertEqual(chamadas, [(7, False), (7, True)])

    def test_background_action_asks_first_then_runs_confirmed(self):
        app = FakeApp()
        chamadas = []

        def run(app, item_id, confirmed):
            chamadas.append(confirmed)
            if not confirmed:
                raise settings_schema.NeedsConfirmation("Gravar o teste no microfone?")
            return "Microfone ok."

        module = _module(ACTIONS={"mic_test": (run, True)})
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voz": module}):
            settings_host.run_action(app, "mic_test")
            self.assertTrue(_espera_poll(app))
            primeiro = settings_host.snapshot(app)["result"]
            settings_host.run_action(app, "mic_test", confirmed=True)
            self.assertTrue(_espera_poll(app))
            segundo = settings_host.snapshot(app)["result"]
        self.assertFalse(primeiro["ok"])
        self.assertIs(primeiro["needs_confirmation"], True)
        self.assertEqual(primeiro["message"], "Gravar o teste no microfone?")
        self.assertTrue(segundo["ok"])
        self.assertIs(segundo["needs_confirmation"], False)
        self.assertEqual(segundo["message"], "Microfone ok.")
        self.assertEqual(chamadas, [False, True])


class ConversationActiveTests(unittest.TestCase):
    def test_live_pipeline_thread_counts_as_conversation(self):
        app = FakeApp()
        app.pipeline_thread = types.SimpleNamespace(is_alive=lambda: True)
        self.assertIs(settings_host.conversation_active(app), True)

    def test_dead_pipeline_thread_does_not_count(self):
        app = FakeApp()
        app.pipeline_thread = types.SimpleNamespace(is_alive=lambda: False)
        self.assertIs(settings_host.conversation_active(app), False)


class SnapshotDispatchTests(unittest.TestCase):
    def test_secret_field_never_reaches_snapshot(self):
        app = FakeApp()

        def read(app):
            return {"mode": "gemini", "project": "", "auth_mode": "adc",
                    "api_key": "sk-SEGREDO-123", "api_key_set": True}

        module = _module(GROUPS={"connection": (read, lambda app, values, confirmed: "")})
        with mock.patch.dict(settings_host.SECTION_MODULES, {"conexoes": module}):
            settings_host.view(app, True, "conexoes")
            snap = settings_host.snapshot(app)
        self.assertNotIn("api_key", snap["groups"]["connection"])
        self.assertIs(snap["groups"]["connection"]["api_key_set"], True)
        self.assertNotIn("SEGREDO", json.dumps(snap, ensure_ascii=False))

    def test_section_data_comes_only_from_the_open_section(self):
        app = FakeApp()
        voz = _module(snapshot=mock.Mock(return_value={"devices": {"input": []}}))
        conversa = _module(snapshot=mock.Mock(return_value={"marcador": "so-conversa"}))
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voz": voz, "conversa": conversa}):
            settings_host.view(app, True, "voz")
            snap = settings_host.snapshot(app)
        self.assertEqual(snap["section_data"], {"devices": {"input": []}})
        voz.snapshot.assert_called_once_with(app)
        conversa.snapshot.assert_not_called()
        self.assertNotIn("so-conversa", json.dumps(snap, ensure_ascii=False))


class SnapshotIsolationTests(unittest.TestCase):
    def test_failing_option_getter_is_left_out_and_others_stay(self):
        app = FakeApp()

        def get_quebrado(app):
            raise RuntimeError("C:\\dados\\token=SEGREDO")

        module = _module(OPTIONS={"speak_enabled": (get_quebrado, _set_speak)})
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voz": module}):
            settings_host.view(app, True, "voz")
            snap = settings_host.snapshot(app)
        self.assertNotIn("speak_enabled", snap["values"])
        self.assertIn("speak_enabled", snap["unavailable"])
        self.assertIn("silence_seconds", snap["values"])
        self.assertIn("screen_enabled", snap["meta"])
        self.assertNotIn("SEGREDO", json.dumps(snap, ensure_ascii=False))

    def test_failing_group_read_is_left_out_and_named_unavailable(self):
        app = FakeApp()

        def read_quebrado(app):
            raise RuntimeError("token=SEGREDO")

        module = _module(GROUPS={"connection": (read_quebrado, lambda app, v, c: "")})
        with mock.patch.dict(settings_host.SECTION_MODULES, {"conexoes": module}):
            settings_host.view(app, True, "conexoes")
            snap = settings_host.snapshot(app)
        self.assertNotIn("connection", snap["groups"])
        self.assertIn("connection", snap["unavailable"])
        self.assertIn("lock", snap)
        self.assertNotIn("SEGREDO", json.dumps(snap, ensure_ascii=False))

    def test_failing_section_snapshot_gives_empty_data_and_fixed_message(self):
        app = FakeApp()

        def snapshot_quebrado(app):
            raise RuntimeError("C:\\dados\\token=SEGREDO")

        module = _module(snapshot=snapshot_quebrado)
        with mock.patch.dict(settings_host.SECTION_MODULES, {"voz": module}):
            settings_host.view(app, True, "voz")
            snap = settings_host.snapshot(app)
        self.assertEqual(snap["section_data"], {})
        self.assertEqual(snap["section_error"], "Esta seção não carregou. Tente reabrir.")
        self.assertIn("silence_seconds", snap["values"])
        self.assertIn("memory_enabled", snap["meta"])
        self.assertNotIn("SEGREDO", json.dumps(snap, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
