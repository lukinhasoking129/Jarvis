"""Local capability contracts: real App/policy, temporary SQLite, no GUI or I/O.

The headless fixture follows test_memory_route_contracts.RouteTests, but does not
inherit/import its TestCase (unittest would otherwise discover duplicate tests).
Only service execution boundaries are mocked; declarations are production schemas.
"""
import asyncio
import json
from pathlib import Path
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from actions import LocalActions
from capability_tools import declarations, receipt, write_names
from completion_notices import CompletionNotices
from creative_tasks import CreativeTaskService
from assistente import App
from knowledge import KnowledgeBase
from learning import LearningInbox
from local_assistant import LocalAssistant
from local_providers.llm_openai import apply_tool_budget
from memory import MemoryStore
from personal_connectors import GooglePersonalConnector
from session_policy import SessionPolicy, TurnContext
from specialist_agents import SpecialistAgents
from web_research import WebResearch


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class CapabilityRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.app = app = App.__new__(App)  # never construct Tk/audio/warmup
        app.memory = MemoryStore(self.base / "memory.sqlite3")
        app.knowledge = KnowledgeBase(self.base / "knowledge.sqlite3", self.base / "knowledge.json")
        app.learning = LearningInbox(app.memory)
        app._pipeline_result_queue = queue.Queue()
        app._pipeline_runtime = SimpleNamespace(stop_event=threading.Event(), events=queue.Queue())
        app._pipeline_tools_policy = {"actions": True, "autonomous": False, "semantic": True}
        app.local_actions_enabled = Value(True)
        app.semantic_ui_enabled = Value(True)
        app._loop_guardian = None
        app._pipeline_private_data = False
        app._record_pipeline_metric = Mock()
        # No PATH probing, executable launching, credentials or ambient data reads.
        with patch("creative_tasks._detect", return_value=None):
            app.creative_tasks = CreativeTaskService(self.base / "creative")
        app.specialist_agents = SpecialistAgents(self.base / "specialists")
        app.personal_connectors = GooglePersonalConnector(
            self.base / "connectors", protector=SimpleNamespace(available=False))
        self.addCleanup(app.creative_tasks.close)
        self.addCleanup(app.specialist_agents.close)
        app.actions = LocalActions(self.base / "actions.jsonl", memory=app.memory, knowledge=app.knowledge)
        self.fetcher = Mock()
        self.fetcher.read.side_effect = AssertionError("Unexpected real web fetch")
        self.web = WebResearch(enabled=True, budget_path=self.base / "web.sqlite3", fetcher=self.fetcher)
        app._local_assistant = LocalAssistant(
            app.memory, app.knowledge, app.learning, web=self.web, events=app._pipeline_result_queue)
        # Spy on the actual assistant; do not replace its taint/learning enforcement.
        self.assistant_execute = self.enterContext(patch.object(
            app._local_assistant, "execute", wraps=app._local_assistant.execute))
        self.creative = self.enterContext(patch.object(
            app.creative_tasks, "execute_tool", return_value={"status": "queued", "job_id": "a" * 32}))
        self.specialists = self.enterContext(patch.object(
            app.specialist_agents, "execute_tool", return_value={"status": "queued", "id": "b" * 32}))
        self.google = self.enterContext(patch.object(app.personal_connectors, "execute_tool", return_value={
            "items": [{"summary": "PRIVATE BODY"}], "private": True, "untrusted": True, "read_only": True}))
        self.actions = self.enterContext(patch.object(app.actions, "execute", return_value={"ok": True}))
        self.web_execute = self.enterContext(patch.object(self.web, "execute_tool", return_value={
            "ok": True, "fontes": [], "untrusted": True}))
        self.confirm = app._confirm_pipeline_request = AsyncMock(return_value=True)
        self.freeze()
        self.turn()

    def freeze(self, *, actions=True, autonomous=False):
        app = self.app
        app.local_actions_enabled.value = actions
        app._pipeline_tools_policy.update(actions=actions, autonomous=autonomous)
        self.tools = app._get_pipeline_tools()
        app._pipeline_session_policy = SessionPolicy.from_declarations(
            self.tools, session_id=app._local_assistant.session_id,
            actions_enabled=actions, memory_enabled=True, knowledge_enabled=True,
            semantic_enabled=True,
            action_tools=[item["name"] for item in app._pipeline_action_declarations] +
                         [item["name"] for item in app._pipeline_extension_declarations
                          if item["name"] in write_names()],
            read_only_tools=[item["name"] for item in app._pipeline_action_declarations
                             if app.actions.read_only(item["name"])],
            semantic_tools=[item["name"] for item in app._pipeline_action_declarations
                            if app.actions.is_semantic(item["name"])],
            memory_tools=[item["name"] for item in app.learning.tool_declarations()],
            knowledge_tools=["buscar_conhecimento_local"])
        app._pipeline_turn = None

    def turn(self, text="Prefiro respostas curtas."):
        self.app._pipeline_context_for_turn(text)

    @staticmethod
    def call(name, args=None):
        return {"name": name, "id": name + "-call", "args": {} if args is None else args}

    @classmethod
    def writes(cls):
        return [cls.call("creative_delegate", {"capability": "blender_scene", "scene": {
                    "objects": [{"primitive": "cube"}]}}),
                cls.call("creative_cancel", {"job_id": "a" * 32}),
                cls.call("agent_delegate", {"capability": "text_review", "task": "Review this text."})]

    @classmethod
    def learning(cls):
        return cls.call("propor_aprendizado", {"tipo": "preferencia", "titulo": "Estilo",
            "conteudo": "Prefiro respostas curtas.", "evidencia": "Prefiro respostas curtas."})

    def assert_no_dispatch(self):
        for service in (self.google, self.creative, self.specialists, self.actions,
                        self.web_execute, self.assistant_execute):
            service.assert_not_called()
        self.fetcher.read.assert_not_called()

    async def execute(self, call):
        results = await self.app._handle_pipeline_tools([call])
        self.assertEqual(results[0]["id"], call["id"])
        self.assertEqual(results[0]["name"], call["name"])
        return results[0]["result"]

    def test_actual_declarations_all_survive_host_64_tool_40000_char_budget(self):
        for enabled in (False, True):
            with self.subTest(actions=enabled):
                self.freeze(actions=enabled)
                selected = apply_tool_budget(self.tools, 64, 40000)[0]["function_declarations"]
                self.assertEqual(selected, self.tools, "Budget silently dropped actual pipeline tools")
                self.assertLessEqual(len(selected), 64)
                self.assertLessEqual(sum(len(json.dumps(t, ensure_ascii=False)) for t in selected), 40_000)
                names = [t["name"] for t in selected]
                self.assertEqual(len(names), len(set(names)))
                expected = {t["name"] for t in declarations(self.app)}
                if not enabled:
                    expected -= write_names()
                self.assertTrue(expected <= set(names))
                # Every production schema is accepted by the real frozen policy.
                self.assertEqual(self.app._pipeline_session_policy.tool_declarations(), self.tools)
                for t in selected:
                    from session_policy import _schema_check
                    _schema_check(t["parameters"])
        self.assert_no_dispatch()
        self.assertFalse((self.base / "creative").exists())
        self.assertFalse((self.base / "specialists").exists())
        self.assertFalse((self.base / "connectors").exists())

    async def test_actions_disabled_excludes_and_rejects_all_extension_writes(self):
        self.freeze(actions=False)
        names = {t["name"] for t in self.tools}
        self.assertFalse(names & write_names())
        self.assertTrue(all(self.app.actions.read_only(t['name']) for t in self.app._pipeline_action_declarations))
        self.assertTrue({"creative_status", "creative_query", "agent_list", "agent_query",
                         "google_calendar_events", "google_gmail_messages"} <= names)
        for call in self.writes():
            with self.subTest(name=call["name"]):
                self.assertFalse((await self.execute(call))["ok"])
                # Direct dispatch must also respect the frozen policy.
                self.assertFalse((await self.app._execute_pipeline_tool(call))["ok"])
        self.confirm.assert_not_awaited()
        self.assert_no_dispatch()

    async def test_whole_batch_external_private_and_effects_rejected_both_orders_before_io(self):
        reads = [self.call("google_calendar_events"), self.call("google_gmail_messages"),
                 self.call("pesquisar_web", {"consulta": "Python unittest"}),
                 self.call("ler_pagina_web", {"url": "https://example.org/"}),
                 self.call("agent_query", {"id": "b" * 32})]
        effects = self.writes() + [self.learning(), self.call("abrir_aplicativo", {"nome": "calculadora"})]
        for read in reads:
            for effect in effects:
                for calls in ([read, effect], [effect, read]):
                    with self.subTest(names=[c["name"] for c in calls]):
                        self.turn()
                        policy = self.app._pipeline_session_policy
                        context = TurnContext(policy.session_id, self.app._local_assistant.turn_id,
                                              user_text=self.app._local_assistant.user_text)
                        self.assertTrue(policy.preflight_batch(calls, context).allowed,
                                        "Must reach capability conflict, not fail schema validation")
                        results = await self.app._handle_pipeline_tools(calls)
                        self.assertEqual(len(results), 2)
                        self.assertTrue(all(not r["result"]["ok"] for r in results))
                        self.assertTrue(all("Não combine" in r["result"]["erro"] for r in results))
                        self.assertIsNone(self.app._pipeline_turn)
        self.confirm.assert_not_awaited()
        self.assert_no_dispatch()
        self.assertEqual(self.app.learning.pending(), [])
        self.assertEqual(self.app.memory.records(), [])

    async def test_private_and_public_reads_rejected_both_orders_before_io(self):
        for private in ("google_calendar_events", "google_gmail_messages"):
            for public, args in (("pesquisar_web", {"consulta": "Python"}),
                                 ("ler_pagina_web", {"url": "https://example.org/"})):
                for reverse in (False, True):
                    with self.subTest(private=private, public=public, reverse=reverse):
                        calls = [self.call(private), self.call(public, args)]
                        if reverse:
                            calls.reverse()
                        results = await self.app._handle_pipeline_tools(calls)
                        self.assertTrue(all(not r["result"]["ok"] for r in results))
                        self.assertTrue(all("lotes separados" in r["result"]["erro"] for r in results))
        self.confirm.assert_not_awaited()
        self.assert_no_dispatch()

    async def test_google_requires_new_explicit_consent_for_every_read_even_autonomous(self):
        for autonomous in (False, True):
            self.freeze(autonomous=autonomous)
            for name in ("google_calendar_events", "google_gmail_messages"):
                for limit in (1, 2):
                    with self.subTest(autonomous=autonomous, name=name, limit=limit):
                        self.turn()
                        self.confirm.reset_mock()
                        self.google.reset_mock()
                        args = {"max_results": limit}
                        result = await self.execute(self.call(name, args))
                        self.assertTrue(result["ok"])
                        self.assertTrue(result["private"])
                        self.confirm.assert_awaited_once()
                        actual_name, actual_args, description = self.confirm.await_args.args
                        self.assertEqual((actual_name, actual_args), (name, args))
                        for fragment in ("Ollama local", "Nada será enviado ao Gemini", "renovar o token",
                                         "Não serão enviados e-mails nem alterados eventos"):
                            self.assertIn(fragment, description)
                        self.google.assert_called_once_with(name, args)
        self.assertTrue(self.app._pipeline_private_data)
        self.assertTrue(self.app._local_assistant.research_started)

    async def test_google_denial_does_not_call_service_or_set_private_taint(self):
        self.freeze(autonomous=True)
        self.confirm.return_value = False
        for name in ("google_calendar_events", "google_gmail_messages"):
            result = await self.execute(self.call(name))
            self.assertFalse(result["ok"])
            self.assertIn("não autorizada", result["erro"])
        self.assertEqual(self.confirm.await_count, 2)
        self.assertFalse(self.app._pipeline_private_data)
        self.assertFalse(self.app._local_assistant.research_started)
        self.assert_no_dispatch()

    async def test_google_stop_during_consent_prevents_io_and_taint(self):
        async def stop(*_args):
            self.app._pipeline_runtime.stop_event.set()
            return True
        self.confirm.side_effect = stop
        result = await self.execute(self.call("google_gmail_messages"))
        self.assertFalse(result["ok"])
        self.assertIn("encerrada", result["erro"])
        self.assertFalse(self.app._pipeline_private_data)
        self.assert_no_dispatch()

    async def test_real_confirmation_queue_denial_and_session_stop_never_dispatch(self):
        del self.app._confirm_pipeline_request  # exercise the real App method
        requests = []
        def decide(event):
            kind, request = event
            self.assertEqual(kind, "action_request")
            requests.append(request)
            request.decide(False)
        self.app._pipeline_runtime.events = SimpleNamespace(put=decide)
        self.assertFalse((await self.execute(self.call("google_calendar_events")))["ok"])
        self.assertEqual(len(requests), 1)
        self.assertTrue(requests[0].done.is_set())
        self.assertFalse(requests[0].approved)
        self.turn()
        self.app._pipeline_runtime.events = queue.Queue()
        async def stop_on_wait(_delay):
            self.app._pipeline_runtime.stop_event.set()
        with patch("asyncio.sleep", side_effect=stop_on_wait):
            self.assertFalse((await self.execute(self.call("google_gmail_messages")))["ok"])
        _, pending = self.app._pipeline_runtime.events.get_nowait()
        self.assertTrue(pending.done.is_set())
        self.assertFalse(pending.approved)
        self.assert_no_dispatch()

    async def test_private_taint_survives_next_user_input_and_blocks_web_learning_delegation(self):
        self.assertTrue((await self.execute(self.call("google_calendar_events")))["ok"])
        original_turn = self.app._local_assistant.turn_id
        self.google.reset_mock()
        self.confirm.reset_mock()
        self.turn("Prefiro respostas curtas.")
        self.assertNotEqual(self.app._local_assistant.turn_id, original_turn)
        self.assertTrue(self.app._local_assistant.research_started)
        for call in [self.call("pesquisar_web", {"consulta": "Python"}),
                     self.call("ler_pagina_web", {"url": "https://example.org/"}),
                     self.learning()] + self.writes() + [self.call("abrir_aplicativo", {"nome": "calculadora"})]:
            with self.subTest(name=call["name"]):
                result = await self.execute(call)
                self.assertFalse(result["ok"], result)
                self.assertIn("bloquead", result["erro"].lower())
        self.google.assert_not_called()
        self.creative.assert_not_called()
        self.specialists.assert_not_called()
        self.actions.assert_not_called()
        self.web_execute.assert_not_called()
        self.confirm.assert_not_awaited()
        self.assertEqual(self.app.learning.pending(), [])
        self.assertEqual(self.app.memory.records(), [])

    async def test_failed_private_read_is_conservatively_tainted_after_user_input(self):
        self.google.side_effect = RuntimeError("Synthetic connector failure")
        self.assertFalse((await self.execute(self.call("google_gmail_messages")))["ok"])
        self.turn("Uma nova solicitação pública.")
        self.assertTrue(self.app._pipeline_private_data)
        self.assertTrue(self.app._local_assistant.research_started)
        self.assertFalse((await self.execute(self.call("pesquisar_web", {"consulta": "Python"})))["ok"])
        self.web_execute.assert_not_called()

    async def test_creative_delegate_cancel_and_specialist_require_host_approval(self):
        self.freeze(autonomous=True)
        for call in self.writes():
            with self.subTest(name=call["name"]):
                self.turn()
                self.confirm.return_value = False
                self.confirm.reset_mock()
                self.assertFalse((await self.execute(call))["ok"])
                self.confirm.assert_awaited_once()
                self.assert_no_dispatch()
                self.turn()
                self.confirm.return_value = True
                result = await self.execute(call)
                self.assertTrue(result["ok"])
                self.assertEqual(result["status"], "queued")
                service = self.specialists if call["name"] == "agent_delegate" else self.creative
                service.assert_called_once_with(call["name"], call["args"], approved=True)
                service.reset_mock()

    async def test_stop_before_or_during_write_confirmation_prevents_service_calls(self):
        for call in self.writes():
            for during in (False, True):
                with self.subTest(name=call["name"], during=during):
                    self.app._pipeline_runtime.stop_event.clear()
                    self.turn()
                    self.confirm.reset_mock()
                    async def stop(*_args):
                        self.app._pipeline_runtime.stop_event.set()
                        return True
                    self.confirm.side_effect = stop if during else None
                    if not during:
                        self.app._pipeline_runtime.stop_event.set()
                    result = await self.execute(call)
                    self.assertFalse(result["ok"])
                    self.assertIn("encerrada", result["erro"])
                    self.assertEqual(self.confirm.await_count, int(during))
                    self.assert_no_dispatch()

    async def test_model_cannot_smuggle_host_approval_in_schema(self):
        for call in self.writes():
            with self.subTest(name=call["name"]):
                call["args"]["approved"] = True
                result = await self.execute(call)
                self.assertFalse(result["ok"])
                self.assertIn("propriedade não declarada", result["erro"])
        self.confirm.assert_not_awaited()
        self.assert_no_dispatch()

    async def test_readonly_status_query_pass_approved_false_and_agent_query_taints(self):
        for name, args in (("creative_status", {}), ("creative_list_agents", {}),
                           ("creative_query", {"job_id": "a" * 32}), ("agent_list", {}),
                           ("agent_query", {"id": "b" * 32})):
            with self.subTest(name=name):
                result = await self.execute(self.call(name, args))
                self.assertTrue(result["ok"])
                service = self.specialists if name.startswith("agent_") else self.creative
                service.assert_called_once_with(name, args, approved=False)
                service.reset_mock()
        self.confirm.assert_not_awaited()
        self.assertTrue(self.app._local_assistant.research_started)
        self.assertFalse((await self.execute(self.writes()[2]))["ok"])
        self.specialists.assert_not_called()

    async def test_queued_and_failed_service_receipts_drive_real_dispatch_metrics(self):
        for service, call in ((self.creative, self.writes()[0]), (self.specialists, self.writes()[2])):
            for status in ("queued", "succeeded", "failed", "rejected", "cancelled", "timeout", "not_found"):
                with self.subTest(name=call["name"], status=status):
                    self.turn()
                    service.return_value = {"status": status, "artifacts": [], "error": "synthetic"}
                    result = await self.execute(call)
                    expected = status in {"queued", "succeeded"}
                    self.assertIs(result["ok"], expected)
                    self.assertEqual(result["status"], status)
                    self.app._record_pipeline_metric.assert_called_with(
                        "tool_call", tool_name=call["name"], success=expected,
                        latency_ms=unittest.mock.ANY, status=status)
        original = {"status": "queued", "ok": False}
        self.assertFalse(receipt(original)["ok"])
        self.assertEqual(original, {"status": "queued", "ok": False})

    def test_completion_events_publish_private_safe_deduplicated_compact_popup_only(self):
        app = self.app
        app.completion_notices = CompletionNotices()
        app.notifications_enabled = Value(True)
        app.tray = Mock()
        app.events = queue.Queue()
        app.closed = False
        app._central_layout = "compact"
        app._central_window_active = True
        app.root = Mock()
        popup = self.enterContext(patch("compact_popup.show_notice"))
        app._poll_pipeline = Mock()
        app.append = Mock()
        creative = {"job_id": "a" * 32, "status": "succeeded", "artifacts": [{
            "path": str(self.base / "PRIVATE BODY secret scene.blend")}], "error": "PRIVATE BODY"}
        specialist = {"id": "b" * 32, "status": "failed", "artifacts": [], "error": "PRIVATE BODY"}
        app.creative_tasks.drain_events = Mock(return_value=[creative])
        app.specialist_agents.drain_events = Mock(return_value=[specialist])
        app.poll()
        app.poll()  # same synthetic delivery twice; inbox/popup must deduplicate
        self.assertEqual(popup.call_count, 2)
        app.tray.notify.assert_not_called()
        self.assertEqual(len(app.completion_notices.snapshot()), 2)
        self.assertNotIn("PRIVATE BODY", str(popup.call_args_list))
        self.assertNotIn("PRIVATE BODY", str(app.completion_notices.snapshot()))
        self.assertEqual([call.args[1]["title"] for call in popup.call_args_list],
                         ["Tarefa criativa concluída", "Especialista não concluiu"])
        app.notifications_enabled.value = False
        app.creative_tasks.drain_events.return_value = [{**creative, "job_id": "c" * 32}]
        app.specialist_agents.drain_events.return_value = []
        app.poll()
        self.assertEqual(popup.call_count, 2)
        app.tray.notify.assert_not_called()
        self.assertEqual(len(app.completion_notices.snapshot()), 3)


if __name__ == "__main__":
    unittest.main()
