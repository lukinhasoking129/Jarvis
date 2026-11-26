"""Testes da seção Conversa e modelo (settings_conversa), com app falso e sem Tk.

Gravações só vão para uma pasta temporária (assistente.DATA_DIR), nunca para data/.
"""
import os
import threading
import types
import unittest
from unittest import mock

import settings_conversa
import settings_host
from providers import Connection

FAKE_SECRET = "sk-FAKE-SEGREDO-TESTE-0001"
FAKE_ENV_NAME = "FAKE_TEST_MODEL_KEY_NAME"
MODE_LOCAL_LABEL = "Pipeline local — STT→LLM→TTS (offline)"


class Var:
    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


class FakeThread:
    def __init__(self, alive):
        self._alive = alive

    def is_alive(self):
        return self._alive


class FakeRuntime:
    def __init__(self, ready):
        self.ready = threading.Event()
        if ready:
            self.ready.set()


def make_app(**overrides):
    app = types.SimpleNamespace(
        default_conversation_mode="economico",
        conversation_mode=Var("Econômico — áudio por turnos"),
        connection=Connection(mode="vertex", project="meu-projeto-123"),
        busy=False,
        pipeline_thread=None,
        model_profile={"preset": "ollama", "model": "llama3", "base_url": "http://127.0.0.1:11434",
                       "api_key_env": FAKE_ENV_NAME, "native_api": False, "allow_cloud": False},
        started=0,
        saves=0,
        save_result=True,
    )
    for name, value in overrides.items():
        setattr(app, name, value)

    def start_local_pipeline():
        app.started += 1
        app.pipeline_thread = FakeThread(True)

    def save_audio_preferences():
        app.saves += 1
        return app.save_result

    app.start_local_pipeline = start_local_pipeline
    app.save_audio_preferences = save_audio_preferences
    return app


class ConversationModeTests(unittest.TestCase):
    def test_modo_padrao_ida_e_volta_pelo_host(self):
        app = make_app()
        result = settings_host.set_value(app, "conversation_mode", "ao_vivo")
        self.assertTrue(result["ok"], result)
        self.assertEqual(settings_conversa.OPTIONS["conversation_mode"][0](app), "ao_vivo")
        self.assertEqual(app.default_conversation_mode, "ao_vivo")
        self.assertEqual(app.saves, 1)
        # A barra da conversa não muda: é outra tarefa.
        self.assertEqual(app.conversation_mode.get(), "Econômico — áudio por turnos")

    def test_modo_padrao_volta_se_nao_conseguir_salvar(self):
        app = make_app(save_result=False)
        result = settings_host.set_value(app, "conversation_mode", "local")
        self.assertFalse(result["ok"])
        self.assertEqual(app.default_conversation_mode, "economico")

    def test_codigo_invalido_nao_grava(self):
        app = make_app()
        result = settings_host.set_value(app, "conversation_mode", "nao_existe")
        self.assertFalse(result["ok"])
        self.assertEqual(app.default_conversation_mode, "economico")
        with self.assertRaises(ValueError):
            settings_conversa.OPTIONS["conversation_mode"][1](app, "nao_existe")


class PipelineTestAction(unittest.TestCase):
    def test_sem_confirmacao_pede_e_nao_inicia(self):
        app = make_app()
        result = settings_host.run_action(app, "pipeline_test", None, False)
        self.assertFalse(result["ok"])
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual(result["message"], "Isso carrega o modelo local e inicia uma conversa. Continuar?")
        self.assertEqual(app.started, 0)

    def test_com_confirmacao_inicia_pipeline_local(self):
        app = make_app()
        result = settings_host.run_action(app, "pipeline_test", None, True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(app.started, 1)
        self.assertEqual(app.conversation_mode.get(), MODE_LOCAL_LABEL)
        self.assertEqual(result["message"], "Pipeline local iniciado.")

    def test_recusa_com_conversa_ativa_com_mensagem(self):
        app = make_app(busy=True)
        result = settings_host.run_action(app, "pipeline_test", None, True)
        self.assertFalse(result["ok"])
        self.assertFalse(result["needs_confirmation"])
        self.assertEqual(result["message"], "Encerre a conversa atual antes de testar o pipeline local.")
        self.assertEqual(app.started, 0)

    def test_pipeline_que_nao_iniciou_nao_diz_que_iniciou(self):
        app = make_app()
        app.start_local_pipeline = lambda: None
        result = settings_host.run_action(app, "pipeline_test", None, True)
        self.assertTrue(result["ok"])
        self.assertIn("não iniciou", result["message"])


class ModelProfileGroup(unittest.TestCase):
    def test_read_sem_segredo_so_o_nome_da_variavel(self):
        app = make_app()
        with mock.patch.dict(os.environ, {FAKE_ENV_NAME: FAKE_SECRET}):
            read = settings_conversa.GROUPS["model_profile"][0](app)
        self.assertEqual(read["api_key_env"], FAKE_ENV_NAME)
        self.assertNotIn(FAKE_SECRET, repr(read))
        self.assertNotIn("api_key", read)

    def test_apply_chama_apply_model_profile_com_os_valores(self):
        app = make_app()
        values = {"preset": "ollama", "model": "qwen2.5:7b", "base_url": "http://127.0.0.1:11434",
                  "api_key_env": "", "native_api": True, "allow_cloud": False}
        with mock.patch("app_advanced.apply_model_profile") as apply_profile:
            result = settings_host.apply_group(app, "model_profile", values, False)
        self.assertTrue(result["ok"], result)
        profile = apply_profile.call_args.args[1]
        self.assertEqual(profile["model"], "qwen2.5:7b")
        self.assertTrue(profile["native_api"])

    def test_permitir_nuvem_pede_confirmacao(self):
        app = make_app()
        values = {"preset": "openai", "model": "gpt", "base_url": "https://api.openai.com/v1",
                  "api_key_env": "", "native_api": False, "allow_cloud": True}
        with mock.patch("app_advanced.apply_model_profile") as apply_profile:
            result = settings_host.apply_group(app, "model_profile", values, False)
        self.assertTrue(result["needs_confirmation"])
        apply_profile.assert_not_called()

    def test_recusa_com_conversa_ativa(self):
        app = make_app(busy=True)
        values = {"preset": "ollama", "model": "llama3", "base_url": "http://127.0.0.1:11434",
                  "api_key_env": "", "native_api": False, "allow_cloud": False}
        with mock.patch("app_advanced.apply_model_profile") as apply_profile:
            result = settings_host.apply_group(app, "model_profile", values, False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Encerre a conversa antes de mudar esta opção.")
        apply_profile.assert_not_called()


class ConversaSnapshot(unittest.TestCase):
    def test_snapshot_sem_segredo_e_com_estado(self):
        app = make_app()
        app._pipeline_runtime = FakeRuntime(ready=True)
        with mock.patch.dict(os.environ, {FAKE_ENV_NAME: FAKE_SECRET}):
            snap = settings_conversa.snapshot(app)
        self.assertTrue(snap["local_loaded"])
        self.assertEqual(snap["responding"]["modo"], "Econômico — áudio por turnos")
        self.assertEqual(snap["responding"]["provedor"], "Vertex AI")
        self.assertEqual(snap["profile"]["preset"], "ollama")
        self.assertNotIn(FAKE_SECRET, repr(snap))

    def test_snapshot_sem_runtime_diz_que_nao_carregou(self):
        app = make_app()
        self.assertFalse(settings_conversa.snapshot(app)["local_loaded"])


class ConversaRegistros(unittest.TestCase):
    def test_registros_esperados(self):
        self.assertEqual(set(settings_conversa.OPTIONS), {"conversation_mode"})
        self.assertEqual(set(settings_conversa.GROUPS), {"model_profile"})
        self.assertEqual(set(settings_conversa.ACTIONS), {"pipeline_test"})
        self.assertFalse(settings_conversa.ACTIONS["pipeline_test"][1])


if __name__ == "__main__":
    unittest.main()
