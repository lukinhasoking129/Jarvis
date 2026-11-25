"""Current memory/learning integration, without model, network or audio calls."""
import asyncio
from dataclasses import asdict
from pathlib import Path
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from autonomous_mode import AutonomousConfig, LoopGuardian
from core import build_payload
from assistente import App
from knowledge import KnowledgeBase
from learning import LearningInbox
from local_assistant import LocalAssistant
from memory import MemoryStore
from personality import DEFAULT_PROFILE
from session_policy import SessionPolicy
from system_prompts import get_system_prompt, learning_instructions


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class FakeWeb:
    enabled = True

    def __init__(self):
        self.calls = []

    def get_declarations(self):
        return [{"name": "pesquisar_web", "parameters": {"type": "OBJECT", "properties": {
            "consulta": {"type": "STRING"}}, "required": ["consulta"]}}]

    def reset_turn(self):
        pass

    def execute_tool(self, name, args):
        self.calls.append((name, args))
        return {"ok": True, "fontes": [], "untrusted": True}


class MemoryPromptTests(unittest.TestCase):
    def test_prompt_matches_actual_capabilities_and_subordinate_profile(self):
        disabled = get_system_prompt(memory_enabled=False)
        self.assertIn("desativados", disabled)
        self.assertIn("efetivamente declaradas: nenhuma", disabled)
        self.assertIn("Pesquisa web indisponível", disabled)
        self.assertNotIn("registrar_memoria", disabled)
        tools = [{"name": "propor_aprendizado"}, {"name": "pesquisar_web"}]
        normal = get_system_prompt(tools=tools, web_enabled=True)
        automatic = get_system_prompt("autonomous", DEFAULT_PROFILE, tools=tools, web_enabled=True)
        self.assertIn("todas as propostas ficam pendentes", normal)
        self.assertIn("Cada consulta/URL exige autorização", normal)
        self.assertIn("aprovados automaticamente", automatic)
        self.assertIn("lembrete/rotina continuam pendentes", automatic)
        self.assertIn("não pede confirmação por consulta", automatic)
        self.assertIn("status=approved", automatic)
        self.assertIn("memory_active=true", automatic)
        self.assertIn("unchanged", automatic)
        self.assertIn("Nunca muda permissões", automatic)
        self.assertIn("não treina pesos", automatic)
        self.assertLess(len(automatic), 6500)

    def test_cloud_explanations_never_claim_local_autoapproval_or_tools(self):
        economic = build_payload("Como funciona sua memória?", [], learning_enabled=True)
        text = economic["systemInstruction"]["parts"][0]["text"]
        self.assertIn("não há ferramentas executáveis de memória nem pesquisa web", text)
        self.assertIn("memory_updates", text)
        self.assertIn("Áudio nesta rota não gera aprendizado", text)
        self.assertNotIn("aprovados automaticamente", text)
        live = learning_instructions(route="live")
        self.assertIn("PENDENTES", live)
        self.assertIn("sem transcrição de entrada confiável não proponha", live)
        self.assertNotIn("aprovados automaticamente", live)

    def test_entrypoints_select_distinct_tabs_and_return_controller(self):
        app = App.__new__(App)
        app.busy = False
        with patch("assistente.show_memory_learning_dialog", return_value="controller") as show:
            self.assertEqual(app.configure_memory(), "controller")
            show.assert_called_once_with(app, initial_tab="memories")
            show.reset_mock()
            owner = object()
            self.assertEqual(app.configure_learning(owner), "controller")
            show.assert_called_once_with(app, owner, initial_tab="pending")
            app.busy = True
            show.reset_mock()
            self.assertIsNone(app.configure_memory())
            self.assertIsNone(app.configure_learning())
            show.assert_not_called()


class RouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.memory = MemoryStore(self.base / "memory.sqlite3")
        self.knowledge = KnowledgeBase(self.base / "knowledge.sqlite3", self.base / "knowledge.json")
        self.app = App.__new__(App)
        self.app.memory = self.memory
        self.app.knowledge = self.knowledge
        self.app.learning = LearningInbox(self.memory)
        self.app._pipeline_result_queue = queue.Queue()
        self.app._pipeline_tools_policy = {"autonomous": True, "actions": False}
        self.app._local_assistant = LocalAssistant(
            self.memory, self.knowledge, LearningInbox(self.memory, autonomous_mode=True),
            events=self.app._pipeline_result_queue, web=FakeWeb())
        self.app._pipeline_runtime = SimpleNamespace(stop_event=threading.Event())
        self.app._pipeline_action_declarations = []
        self.app._loop_guardian = LoopGuardian(AutonomousConfig())
        self.app._pipeline_turn = None
        assistant = self.app._local_assistant
        declarations = assistant.declarations()
        self.app._pipeline_session_policy = SessionPolicy.from_declarations(
            declarations, session_id=assistant.session_id, memory_enabled=True,
            memory_tools=[item["name"] for item in assistant.learning.tool_declarations()],
            knowledge_tools=["buscar_conhecimento_local"])
        self.app._record_pipeline_metric = Mock()

    @staticmethod
    def call(title="Estilo", evidence="Prefiro respostas curtas."):
        return {"name": "propor_aprendizado", "id": title, "args": {
            "tipo": "preferencia", "titulo": title, "conteudo": evidence, "evidencia": evidence}}

    async def test_context_precedes_learning_and_two_batches_are_one_user_turn(self):
        self.app._pipeline_context_for_turn("Prefiro respostas curtas.")
        turn_id = self.app._local_assistant.turn_id
        first = await self.app._handle_pipeline_tools([self.call()])
        second = await self.app._handle_pipeline_tools([self.call("Detalhamento")])
        self.assertTrue(first[0]["result"]["ok"])
        self.assertTrue(second[0]["result"]["ok"])
        self.assertEqual(self.app._loop_guardian.turn_count, 1)
        self.assertEqual(self.app._local_assistant.turn_id, turn_id)
        self.assertEqual(len(self.memory.records()), 2)
        self.assertFalse(self.app.learning.autonomous_mode)
        self.assertEqual(self.app.learning.pending(), [])
        with self.memory.connect() as db:
            rows = db.execute("SELECT session_id, turn_id FROM learning_proposals").fetchall()
        self.assertEqual({row["turn_id"] for row in rows}, {turn_id})
        self.assertEqual({row["session_id"] for row in rows}, {self.app._local_assistant.session_id})

    async def test_failed_receipt_increments_guardian_error_instead_of_success(self):
        self.app._pipeline_context_for_turn("Uma pergunta sem ferramenta.")
        self.app._execute_pipeline_tool = AsyncMock(return_value={"ok": False, "erro": "offline"})
        result = await self.app._handle_pipeline_tools([
            {"name": "pesquisar_web", "id": "search", "args": {"consulta": "Python unittest"}}])
        self.assertFalse(result[0]["result"]["ok"])
        self.assertEqual(self.app._loop_guardian.consecutive_errors, 1)
        self.app._record_pipeline_metric.assert_called_with(
            "tool_call", tool_name="pesquisar_web", success=False,
            latency_ms=unittest.mock.ANY)

    async def test_autonomous_web_skips_dialog_but_keeps_sensitive_payload_validation(self):
        self.app._pipeline_context_for_turn("Pesquise documentação pública.")
        self.app._confirm_pipeline_request = AsyncMock(side_effect=AssertionError("No autonomous dialog"))
        result = await self.app._execute_pipeline_tool(
            {"name": "pesquisar_web", "args": {"consulta": "Python unittest"}})
        self.assertTrue(result["ok"])
        web = self.app._local_assistant.web
        self.assertEqual(len(web.calls), 1)
        blocked = await self.app._execute_pipeline_tool(
            {"name": "pesquisar_web", "args": {"consulta": "senha: nao-enviar"}})
        self.assertFalse(blocked["ok"])
        self.assertEqual(len(web.calls), 1)
        self.app._confirm_pipeline_request.assert_not_called()

    def test_repetition_applies_even_to_turns_without_tools(self):
        for _ in range(2):
            self.app._pipeline_context_for_turn("Olá, Jarvis.")
        with self.assertRaisesRegex(ValueError, "repetition_detected"):
            self.app._pipeline_context_for_turn("Olá, Jarvis.")
        self.assertEqual(self.app._loop_guardian.turn_count, 3)

    def test_metrics_do_not_contain_evidence_user_text_or_payload(self):
        del self.app._record_pipeline_metric  # exercise the real class method
        self.app._pipeline_context_for_turn("Prefiro respostas curtas.")
        logger = Mock()
        with patch("assistente.get_metrics_logger", return_value=logger):
            self.app._record_pipeline_metric(
                "tool_call", tool_name="propor_aprendizado", status="approved", success=True,
                evidence="private input", user_prompt="private input", tool_args={"secret": "private input"})
        metric = asdict(logger.log.call_args.args[0])
        self.assertEqual(metric["tool_result"], {"status": "approved"})
        for field in ("user_prompt", "tool_args", "evidence_text", "model_response_preview"):
            self.assertIsNone(metric[field])
        self.assertNotIn("private input", str(metric))

    def test_first_start_and_restart_bind_new_assistant_without_changing_cloud_policy(self):
        app = self.app
        app._prepare_interaction = Mock(return_value=True)
        app.pipeline_thread = None
        app.rearm_epoch = 0
        app.profile = dict(DEFAULT_PROFILE)
        app.data_dir = self.base
        app.actions = Mock()
        app.actions.pipeline_declarations.return_value = []
        app.actions.read_only.return_value = False
        app.actions.is_semantic.return_value = False
        for name in ("wake", "speaker", "voice", "mic_button", "conversation_button"):
            setattr(app, name, Mock())
        for name, value in (("autonomous_mode", True), ("memory_enabled", True),
                            ("local_actions_enabled", False), ("action_confirmations_enabled", True),
                            ("semantic_ui_enabled", False), ("speak_enabled", False),
                            ("web_research_enabled", False)):
            setattr(app, name, Value(value))
        app.status = SimpleNamespace(set=Mock())
        app.save_audio_preferences = Mock()
        app.set_busy = Mock()
        runtimes = []

        def runtime_factory(config, prompt, tools, events, **callbacks):
            result = SimpleNamespace(config=config, prompt=prompt, tools=tools, callbacks=callbacks,
                                     stop_event=threading.Event(), run=Mock())
            runtimes.append(result)
            return result

        with patch("local_runtime.LocalPipelineRuntime", side_effect=runtime_factory), \
                patch("assistente.threading.Thread") as thread_factory, patch("assistente.init_metrics_logger"):
            thread_factory.return_value.is_alive.return_value = False
            app.start_local_pipeline()
            first = app._local_assistant
            self.assertTrue(first.learning.autonomous_mode)
            self.assertFalse(app.learning.autonomous_mode)
            cfg = runtimes[-1].config
            self.assertEqual(cfg.llm_config["num_ctx"], 4096)
            self.assertEqual(cfg.llm_config["keep_alive"], "24h")
            self.assertTrue(cfg.engine_config["personal_read_shortcuts"])
            self.assertEqual(cfg.engine_config["max_turn_tokens"], cfg.llm_config["max_tokens"])
            self.assertEqual(cfg.engine_config["temperature"], cfg.llm_config["temperature"])
            cfg.engine_config["context_provider"]("Prefiro respostas curtas.")
            first_turn = first.turn_id
            self.assertEqual(first.user_text, "Prefiro respostas curtas.")
            app.start_local_pipeline()
            current = app._local_assistant
            self.assertIsNot(current, first)
            runtimes[-1].config.engine_config["context_provider"]("Prefiro respostas detalhadas.")
            self.assertEqual(current.user_text, "Prefiro respostas detalhadas.")
            self.assertEqual(first.user_text, "Prefiro respostas curtas.")
            self.assertEqual(first.turn_id, first_turn)
            self.assertNotEqual(current.session_id, first.session_id)
            self.assertIn("aprovados automaticamente", runtimes[-1].prompt)
            thread_factory.return_value.start.assert_called()
            app.profile["idioma"] = "English"
            app.start_local_pipeline()
            self.assertFalse(runtimes[-1].config.engine_config["personal_read_shortcuts"])
            # A remote profile must never opt into local literal Portuguese reads.
            app.profile["idioma"] = "Português do Brasil"
            app.model_profile = {**app.model_profile, "allow_cloud": True}
            app.root = Mock()
            with patch("app_advanced.runtime_llm_config", return_value=("llm:remote", {
                    "max_tokens": 123, "temperature": 0.25})),  patch("assistente.messagebox.askyesno", return_value=True):
                app.start_local_pipeline()
            self.assertFalse(runtimes[-1].config.engine_config["personal_read_shortcuts"])
            self.assertEqual(runtimes[-1].config.engine_config["max_turn_tokens"], 123)
            self.assertEqual(runtimes[-1].config.engine_config["temperature"], 0.25)


if __name__ == "__main__":
    unittest.main()
