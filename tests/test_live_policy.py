"""Live policy tests use only fakes; no audio device, SDK client, or network."""
import asyncio
from dataclasses import replace
import queue
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from actions import ActionRequest
from live_audio import LiveConversation, LiveJob, MAX_LIVE_INPUT_CHARS, live_system
from operation_guard import checkpoint


def tool(name, properties=None, required=()):
    return {"name": name, "parameters": {"type": "OBJECT", "properties": properties or {},
                                        "required": list(required)}}


class Actions:
    def __init__(self):
        self.effects = []
        self.tools = [tool("write", {"text": {"type": "STRING"}}, ["text"]), tool("inspect"),
                      tool("clicar_tela", {"x": {"type": "INTEGER", "minimum": 0, "maximum": 1000},
                                           "y": {"type": "INTEGER", "minimum": 0, "maximum": 1000}}, ["x", "y"])]
    def declarations(self, semantic=False):
        return self.tools
    def read_only(self, name):
        return name == "inspect"
    def is_semantic(self, name):
        return False
    def describe(self, name, args):
        return name
    def focus_sensitive(self, name):
        return False
    def execute(self, name, args):
        checkpoint()
        self.effects.append((name, args))
        return {"ok": True}


class Memory:
    def __init__(self):
        self.effects = []
    def declarations(self):
        return [tool("consultar_memoria"), tool("esquecer_memoria", {"titulo": {"type": "STRING"}}, ["titulo"]),
                tool("registrar_memoria")]
    def execute_tool(self, name, args, source):
        checkpoint()
        self.effects.append((name, args, source))
        return {"ok": True, "changed": name == "esquecer_memoria"}


class Learning:
    def __init__(self):
        self.proposals = []
    def tool_declarations(self):
        return [tool("consultar_memoria"), tool("registrar_memoria", {
            "evidencia": {"type": "STRING", "minLength": 8}, "conteudo": {"type": "STRING"}},
            ["evidencia", "conteudo"])]
    def propose_tool(self, name, args, user_text, **metadata):
        checkpoint()
        self.proposals.append((name, args, user_text, metadata))
        return {"ok": True, "pending": True, "created": True, "id": len(self.proposals)}


class Session:
    def __init__(self):
        self.responses = []
    async def send_tool_response(self, function_responses):
        self.responses.extend(function_responses)


class Response:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class LivePolicyTests(unittest.TestCase):
    def setUp(self):
        self.events, self.actions, self.memory, self.learning = queue.Queue(), Actions(), Memory(), Learning()
        self.live = LiveConversation(self.events, object(), self.actions, self.memory, learning=self.learning)
        self.live._wait_for_approval = lambda job, pending: True
        self.job, self.session = LiveJob(1, actions_enabled=True), Session()

    def call(self, name="write", args=None, id="1"):
        if name == "registrar_memoria" and args:
            args = {"tipo": "preferencia", "titulo": "resposta", **args}
        return NS(name=name, args={"text": "hello"} if args is None else args, id=id)

    def dispatch(self, *calls):
        asyncio.run(self.live._handle_tool_calls(self.job, self.session, NS(function_calls=list(calls)),
                                               NS(FunctionResponse=Response)))
        if self.session.responses:
            return self.session.responses[-1].response
        return [value[2] for kind, value in self.events.queue
                if kind == "live_event" and value[1] == "action_result"][-1]

    def event_kinds(self):
        return [value[1] for kind, value in self.events.queue if kind == "live_event"]

    def test_disabled_actions_and_undeclared_names_cannot_dispatch(self):
        self.job.actions_enabled = False
        self.assertFalse(self.dispatch(self.call())["ok"])
        self.assertFalse(self.dispatch(self.call("invented"))["ok"])
        self.assertFalse(self.actions.effects)
        self.assertNotIn("action_request", self.event_kinds())

    def test_snapshot_immutable_permissions_and_detached_declarations(self):
        self.live._snapshot_policy(self.job)
        self.job.actions_enabled = False
        self.actions.tools.clear()
        self.assertTrue(self.dispatch(self.call())["ok"])
        self.assertEqual(len(self.actions.effects), 1)
        self.assertIn("action_request", self.event_kinds())

    def test_entire_batch_validated_before_any_confirmation_or_effect(self):
        self.assertFalse(self.dispatch(self.call(), self.call(args={"text": 7}, id="2"))["ok"])
        self.assertEqual(self.actions.effects, [])
        self.assertNotIn("action_request", self.event_kinds())
        self.assertEqual(self.job.turn_context.calls_used, 0)

    def test_whole_turn_dedup_and_call_count_before_effects(self):
        self.assertTrue(self.dispatch(self.call())["ok"])
        self.assertFalse(self.dispatch(self.call(id="other"))["ok"])
        self.assertEqual(len(self.actions.effects), 1)
        self.live._finish_turn(self.job)
        self.assertTrue(self.dispatch(self.call())["ok"])
        calls = [self.call(args={"text": str(i)}, id=str(i)) for i in range(8)]
        self.assertFalse(self.dispatch(*calls)["ok"])
        self.assertEqual(len(self.actions.effects), 2)

    def test_confirmation_flag_never_bypasses_os_effects_but_readonly_skips(self):
        self.job.confirmations_enabled = False
        self.live._wait_for_approval = lambda job, pending: False
        self.assertFalse(self.dispatch(self.call())["ok"])
        self.assertFalse(self.actions.effects)
        self.assertIn("action_request", self.event_kinds())
        self.assertTrue(self.dispatch(self.call("inspect", {}, "2"))["ok"])
        self.assertEqual(self.actions.effects, [("inspect", {})])
        self.assertNotIn("action_auto", self.event_kinds())

    def test_forget_requires_confirmation_even_with_flag_off(self):
        self.job.confirmations_enabled = False
        self.live._wait_for_approval = lambda job, pending: False
        self.assertFalse(self.dispatch(self.call("esquecer_memoria", {"titulo": "test"}))["ok"])
        self.assertFalse(self.memory.effects)
        self.live._wait_for_approval = lambda job, pending: True
        self.assertTrue(self.dispatch(self.call("esquecer_memoria", {"titulo": "other"}, "2"))["ok"])
        self.assertEqual(self.memory.effects[0][0], "esquecer_memoria")
        self.assertEqual(self.job.memories_saved, 0)  # Forget is not a pending proposal.

    def test_learning_only_pending_and_uses_current_input_evidence(self):
        self.live._append_input_transcript(self.job, "Eu prefiro respostas curtas sempre")
        args = {"evidencia": "prefiro respostas curtas", "conteudo": "respostas curtas"}
        self.assertTrue(self.dispatch(self.call("registrar_memoria", args))["ok"])
        self.assertFalse(self.memory.effects)
        proposal = self.learning.proposals[0]
        self.assertEqual(proposal[2], self.job.input_transcript)
        self.assertEqual(proposal[3]["session_id"], self.job.session_id)
        self.assertEqual(proposal[3]["turn_id"], self.job.turn_context.turn_id)
        self.assertEqual(proposal[3]["source"], "live")
        self.assertIn("learning_pending", self.event_kinds())
        self.assertNotIn("learning_proposed", self.event_kinds())
        self.assertNotIn("memory_saved", self.event_kinds())
        self.assertEqual(self.job.memories_saved, 1)

    def test_missing_evidence_and_no_inbox_never_directly_write(self):
        self.assertFalse(self.dispatch(self.call("registrar_memoria", {
            "evidencia": "modelo inventou", "conteudo": "test"}))["ok"])
        self.assertFalse(self.learning.proposals)
        self.live.learning = None
        self.live._finish_turn(self.job)
        self.job.policy = None
        self.assertFalse(self.dispatch(self.call("registrar_memoria", {}))["ok"])
        self.assertFalse(self.memory.effects)

    def test_memory_and_knowledge_dispatch_guards(self):
        class Knowledge:
            effects = []
            def roots(self): return []
            def declarations(self): return [tool("buscar_conhecimento_local")]
            def execute_tool(self, *args): self.effects.append(args); return {"ok": True}
        knowledge = Knowledge()
        self.live.knowledge = knowledge
        self.job.memory_enabled = False
        self.assertFalse(self.dispatch(self.call("consultar_memoria", {}))["ok"])
        self.assertFalse(self.dispatch(self.call("buscar_conhecimento_local", {}))["ok"])
        self.assertFalse(knowledge.effects)
        self.assertFalse(self.memory.effects)

    def test_click_screen_semantic_protections_preserved(self):
        self.assertIn("tela não está compartilhada", self.dispatch(self.call("clicar_tela", {"x": 5, "y": 5}))["erro"])
        self.job.policy = None
        self.job.screen_enabled = True
        self.assertIn("monitor principal", self.dispatch(self.call("clicar_tela", {"x": 5, "y": 5}))["erro"])

    def test_stopped_expired_and_late_approval_refused(self):
        self.job.stop.set()
        self.assertFalse(self.dispatch(self.call())["ok"])
        self.assertFalse(self.actions.effects)
        self.job.stop.clear()
        self.job.expired.set()
        self.assertFalse(self.dispatch(self.call())["ok"])
        pending = ActionRequest("1", "write", {}, "Write")
        pending.decide(True)
        pending.deadline = 1
        with patch("live_audio.time.monotonic", return_value=2):
            self.assertFalse(LiveConversation._wait_for_approval(LiveJob(2), pending))

    def test_timeout_token_blocks_delayed_worker_effect_and_future_calls(self):
        entered, release = threading.Event(), threading.Event()
        def slow(name, args):
            entered.set()
            release.wait(2)
            checkpoint()
            self.actions.effects.append((name, args))
            return {"ok": True}
        self.actions.execute = slow
        async def exercise():
            try:
                with patch("live_audio.LIVE_TOOL_TIMEOUT_SECONDS", .03):
                    task = asyncio.create_task(self.live._handle_tool_calls(
                        self.job, self.session, NS(function_calls=[self.call()]), NS(FunctionResponse=Response)))
                    await asyncio.to_thread(entered.wait, 1)
                    await task
                    self.assertTrue(self.job.expired.is_set())
                    self.assertFalse(self.session.responses[-1].response["ok"])
            finally:
                release.set()
        asyncio.run(exercise())
        self.assertFalse(self.actions.effects)
        self.assertFalse(self.dispatch(self.call(args={"text": "next"}))["ok"])

    def test_stop_during_approval_blocks_effect_checkpoint(self):
        def approve(job, pending):
            job.stop.set()
            return True
        self.live._wait_for_approval = approve
        asyncio.run(self.live._handle_tool_calls(
            self.job, self.session, NS(function_calls=[self.call()]), NS(FunctionResponse=Response)))
        self.assertFalse(self.actions.effects)
        self.assertFalse(self.job.pending_actions)
        self.assertFalse(self.job.operation_tokens)

    def test_receive_input_before_tool_output_is_never_evidence_and_bounded_reset(self):
        args = {"evidencia": "prefiro respostas curtas", "conteudo": "curtas"}
        call = self.call("registrar_memoria", args)
        content = NS(input_transcription=NS(text="Eu prefiro respostas curtas"), interrupted=False,
                     output_transcription=NS(text="Meu texto de saída inventado"), turn_complete=True)
        message = NS(usage_metadata=None, server_content=content, data=None,
                     tool_call=NS(function_calls=[call]))
        job, session = self.job, self.session
        async def receive():
            yield message
            if job.tool_tasks:
                await asyncio.gather(*tuple(job.tool_tasks))
            job.stop.set()
        session.receive = receive
        asyncio.run(self.live._receive_audio(job, session, NS(FunctionResponse=Response)))
        self.assertEqual(self.learning.proposals[0][2], "Eu prefiro respostas curtas")
        self.assertEqual(job.input_transcript, "")
        self.assertIsNone(job.turn_context)
        self.live._append_input_transcript(job, "x" * (MAX_LIVE_INPUT_CHARS + 100))
        self.assertEqual(len(job.input_transcript), MAX_LIVE_INPUT_CHARS)
        self.assertTrue(job.input_transcript_truncated)

    def test_real_learning_contract_with_temporary_memory_and_reviewed_pending_only(self):
        import tempfile
        from pathlib import Path
        from learning import LearningInbox
        from memory import MemoryStore
        with tempfile.TemporaryDirectory() as directory:
            memory = MemoryStore(Path(directory) / "private.db")
            inbox = LearningInbox(memory)
            self.live = LiveConversation(self.events, object(), self.actions, memory, learning=inbox)
            self.live._append_input_transcript(self.job, "Eu prefiro respostas curtas sempre")
            args = {"tipo": "preferencia", "titulo": "resposta", "conteudo": "curta",
                    "evidencia": "prefiro respostas curtas"}
            self.assertTrue(self.dispatch(self.call("registrar_memoria", args))["ok"])
            self.assertEqual(memory.records(), [])
            self.assertEqual(len(inbox.pending()), 1)
            self.assertEqual(inbox.pending()[0]["session_id"], self.job.session_id)
            # All proposals in a batch pass pure domain checks BEFORE the first insert.
            self.live._finish_turn(self.job)
            self.live._append_input_transcript(self.job, "Eu prefiro respostas curtas sempre")
            valid = {**args, "titulo": "nova"}
            invalid = {**args, "titulo": "inválida", "evidencia": "PREFIRO respostas curtas"}
            self.assertFalse(self.dispatch(self.call("registrar_memoria", valid, "2"),
                                           self.call("registrar_memoria", invalid, "3"))["ok"])
            self.assertEqual(len(inbox.pending()), 1)
            invalid = {"titulo": "rotina", "instrucoes": "curtas", "evidencia": args["evidencia"]}
            self.assertFalse(self.dispatch(self.call("registrar_memoria", valid, "4"),
                                           self.call("criar_rotina", invalid, "5"))["ok"])
            self.assertEqual(len(inbox.pending()), 1)
            # The third proposal in the same turn is denied even in a later batch.
            for index in (2, 3):
                self.assertTrue(self.dispatch(self.call("registrar_memoria", {
                    **args, "titulo": f"resposta{index}"}, str(index + 10)))["ok"])
            self.assertFalse(self.dispatch(self.call("registrar_memoria", {
                **args, "titulo": "resposta4"}, "14"))["ok"])
            self.assertEqual(len(inbox.pending()), 3)
            self.assertEqual(memory.records(), [])

    def test_output_transcription_alone_cannot_supply_learning_evidence(self):
        args = {"evidencia": "prefiro respostas curtas", "conteudo": "curtas"}
        content = NS(input_transcription=None, interrupted=False,
                     output_transcription=NS(text="Eu prefiro respostas curtas"), turn_complete=False)
        messages = [NS(usage_metadata=None, server_content=content, data=None, tool_call=None),
                    NS(usage_metadata=None, server_content=None, data=None,
                       tool_call=NS(function_calls=[self.call("registrar_memoria", args)]))]
        async def receive():
            for message in messages:
                yield message
            if self.job.tool_tasks:
                await asyncio.gather(*tuple(self.job.tool_tasks))
            self.job.stop.set()
        self.session.receive = receive
        asyncio.run(self.live._receive_audio(self.job, self.session, NS(FunctionResponse=Response)))
        self.assertFalse(self.learning.proposals)
        self.assertFalse(self.session.responses[-1].response["ok"])
        self.assertEqual(self.job.input_transcript, "")

    def test_interruption_closes_old_evidence_before_new_input_and_tool(self):
        self.live._append_input_transcript(self.job, "Entrada antiga não é evidência")
        self.live._turn_context(self.job)
        old_id = self.job.turn_context.turn_id
        self.job.action_turn = self.job.turns
        args = {"evidencia": "prefiro respostas curtas", "conteudo": "curtas"}
        content = NS(input_transcription=NS(text="Eu prefiro respostas curtas"), interrupted=True,
                     output_transcription=None, turn_complete=False)
        message = NS(usage_metadata=None, server_content=content, data=None,
                     tool_call=NS(function_calls=[self.call("registrar_memoria", args)]))
        async def receive():
            yield message
            if self.job.tool_tasks:
                await asyncio.gather(*tuple(self.job.tool_tasks))
            self.job.stop.set()
        self.session.receive = receive
        asyncio.run(self.live._receive_audio(self.job, self.session, NS(FunctionResponse=Response)))
        self.assertEqual(self.learning.proposals[0][2], "Eu prefiro respostas curtas")
        self.assertNotEqual(self.learning.proposals[0][3]["turn_id"], old_id)
        self.assertEqual(self.job.input_transcript, "")  # Receiver exit retires evidence.

    @staticmethod
    def message(*, text=None, interrupted=False, complete=False, calls=(), **extra):
        return NS(usage_metadata=None, data=None,
                  server_content=NS(interrupted=interrupted, turn_complete=complete,
                                    input_transcription=NS(text=text) if text else None,
                                    output_transcription=None),
                  tool_call=NS(function_calls=list(calls)) if calls else None, **extra)

    def test_receiver_consumes_bargein_during_confirmation_and_new_turn_is_independent(self):
        self.live._wait_for_approval = LiveConversation._wait_for_approval
        async def exercise():
            requested = asyncio.Event()
            original_emit = self.live._emit
            pending = []
            def emit(job, kind, value):
                original_emit(job, kind, value)
                if kind == "action_request":
                    pending.append(value)
                    requested.set()
            self.live._emit = emit
            args = {"evidencia": "prefiro respostas curtas", "conteudo": "curtas"}
            captured = {}
            async def receive():
                yield self.message(text="Abra algo agora", calls=[self.call()])
                await asyncio.wait_for(requested.wait(), 1)
                captured["old"] = self.job.turn_context
                captured["cancel"] = self.job.turn_cancel
                # This event must be consumed BEFORE approving the old request.
                yield self.message(interrupted=True, text="Eu prefiro respostas curtas",
                                   calls=[self.call("registrar_memoria", args, "new")])
                captured["new"] = self.job.turn_context
                self.assertTrue(captured["cancel"].is_set())
                self.assertFalse(pending[0].approved)
                pending[0].decide(True)  # stale GUI response cannot resurrect it
                if self.job.tool_tasks:
                    await asyncio.wait_for(asyncio.gather(*tuple(self.job.tool_tasks)), 2)
                self.assertEqual(self.job.turn_context, captured["new"])
                self.job.stop.set()
            self.session.receive = receive
            await asyncio.wait_for(self.live._receive_audio(
                self.job, self.session, NS(FunctionResponse=Response)), 3)
            self.assertNotEqual(captured["old"].turn_id, captured["new"].turn_id)
            self.assertEqual(captured["new"].calls_used, 1)
            self.assertIsNone(self.job.turn_context)
            self.assertEqual(self.learning.proposals[0][2], "Eu prefiro respostas curtas")
            self.assertEqual(self.learning.proposals[0][3]["turn_id"], captured["new"].turn_id)
            self.assertEqual(self.actions.effects, [])
            old_response = next(item for item in self.session.responses if item.id == "1")
            self.assertFalse(old_response.response["ok"])
            self.assertFalse(self.job.tool_tasks)
            self.assertFalse(self.job.pending_actions)
        asyncio.run(exercise())

    def test_delayed_proposal_uses_captured_input_after_normal_completion_and_new_input(self):
        entered, release = threading.Event(), threading.Event()
        original = self.learning.propose_tool
        def slow(*args, **kwargs):
            entered.set()
            release.wait(2)
            checkpoint()
            return original(*args, **kwargs)
        self.learning.propose_tool = slow
        async def exercise():
            captured = {}
            args = {"evidencia": "prefiro respostas curtas", "conteudo": "curtas"}
            async def receive():
                yield self.message(text="Eu prefiro respostas curtas", complete=True,
                                   calls=[self.call("registrar_memoria", args)])
                await asyncio.wait_for(asyncio.to_thread(entered.wait, 1), 2)
                # Old worker is still running, but current evidence is a NEW turn.
                yield self.message(text="Novo pedido sem relação")
                captured["new"] = self.live._turn_context(self.job)
                release.set()
                if self.job.tool_tasks:
                    await asyncio.wait_for(asyncio.gather(*tuple(self.job.tool_tasks)), 2)
                self.assertEqual(self.job.turn_context, captured["new"])
                self.assertEqual(self.job.input_transcript, "Novo pedido sem relação")
                self.job.stop.set()
            self.session.receive = receive
            try:
                await asyncio.wait_for(self.live._receive_audio(
                    self.job, self.session, NS(FunctionResponse=Response)), 3)
            finally:
                release.set()
            proposal = self.learning.proposals[0]
            self.assertEqual(proposal[2], "Eu prefiro respostas curtas")
            self.assertNotEqual(proposal[3]["turn_id"], captured["new"].turn_id)
            self.assertEqual(self.job.input_transcript, "")
        asyncio.run(exercise())

    def test_receiver_exit_cancels_pending_tasks_and_awaits_cleanup(self):
        self.live._wait_for_approval = LiveConversation._wait_for_approval
        async def exercise():
            requested = asyncio.Event()
            original_emit = self.live._emit
            def emit(job, kind, value):
                original_emit(job, kind, value)
                if kind == "action_request":
                    requested.set()
            self.live._emit = emit
            async def receive():
                yield self.message(calls=[self.call()])
                await asyncio.wait_for(requested.wait(), 1)
                raise RuntimeError("fake receiver closed")
            self.session.receive = receive
            with self.assertRaisesRegex(RuntimeError, "fake receiver closed"):
                await self.live._receive_audio(self.job, self.session, NS(FunctionResponse=Response))
            self.assertFalse(self.job.tool_tasks)
            self.assertFalse(self.job.operation_tokens)
            self.assertFalse(self.job.pending_actions)
            self.assertFalse(self.actions.effects)
            self.assertFalse(self.job.turn_cancel.is_set())  # Fresh reconnect turn, old tasks gone.
            self.assertIsNone(self.job.turn_context)
        asyncio.run(exercise())

    def test_new_pending_count_uses_created_and_never_counts_duplicate_or_forget(self):
        import tempfile
        from pathlib import Path
        from learning import LearningInbox
        from memory import MemoryStore
        with tempfile.TemporaryDirectory() as directory:
            memory = MemoryStore(Path(directory) / "private.db")
            inbox = LearningInbox(memory)
            self.live = LiveConversation(self.events, object(), self.actions, memory, learning=inbox)
            args = {"tipo": "preferencia", "titulo": "curtas", "conteudo": "curtas",
                    "evidencia": "prefiro respostas curtas"}
            for index in range(2):
                self.live._finish_turn(self.job)
                self.live._append_input_transcript(self.job, "Eu prefiro respostas curtas")
                result = self.dispatch(self.call("registrar_memoria", args, str(index)))
                self.assertEqual(result["created"], index == 0)
                self.assertEqual(self.job.memories_saved, 1)
            self.assertEqual(len(inbox.pending()), 1)
            self.assertEqual(self.event_kinds().count("learning_pending"), 2)

    def test_enabled_profile_base_remains_truthful_with_empty_reviewed_memory_and_snapshot(self):
        from personality import compose_prompt
        # Mirrors the parent's capability marker: no fabricated user evidence.
        base = live_system(memory_context="Contexto revisado será anexado; não é fala de entrada.")
        prompt = compose_prompt(base, None)
        live = LiveConversation(queue.Queue(), object(), profile_prompt=prompt)
        with patch("live_audio.threading.Thread"):
            live.start(object(), memory_enabled=True)
        snapshot = live.job.profile_prompt
        live.profile_prompt = "changed after session start"
        result = live._system_prompt(live.job, False, "")
        self.assertNotIn("memória personalizada está desativada", result)
        self.assertIn("memória personalizada local está ativa", result)
        self.assertIn("evidencia", result)
        self.assertEqual(live.job.profile_prompt, snapshot)
        self.assertEqual(result, snapshot)

    def test_back_to_back_batches_reserve_dedup_before_task_starts(self):
        async def exercise():
            async def receive():
                # No await between yields: both batches are prepared before any
                # tool task gets CPU. The second still sees the first reservation.
                yield self.message(calls=[self.call()])
                yield self.message(calls=[self.call(id="duplicate")])
                self.assertEqual(self.job.turn_context.calls_used, 1)
                await asyncio.gather(*tuple(self.job.tool_tasks))
                self.job.stop.set()
            self.session.receive = receive
            await self.live._receive_audio(self.job, self.session, NS(FunctionResponse=Response))
        asyncio.run(exercise())
        self.assertEqual(len(self.actions.effects), 1)
        responses = {response.id: response.response for response in self.session.responses}
        self.assertTrue(responses["1"]["ok"])
        self.assertFalse(responses["duplicate"]["ok"])

    def test_goaway_cleans_previous_turn_then_reconnect_can_dispatch(self):
        self.live._append_input_transcript(self.job, "old private input")
        old = self.live._turn_context(self.job)
        old_cancel = self.job.turn_cancel
        self.job.session_handle = "resume-token"
        async def receive():
            yield self.message(go_away=object())
        self.session.receive = receive
        result = asyncio.run(self.live._receive_audio(self.job, self.session, NS(FunctionResponse=Response)))
        self.assertEqual(result, "resume")
        self.assertTrue(old_cancel.is_set())
        self.assertFalse(self.job.turn_cancel.is_set())
        self.assertEqual(self.job.input_transcript, "")
        self.assertIsNone(self.job.turn_context)
        self.assertTrue(self.dispatch(self.call())["ok"])
        self.assertNotEqual(self.job.turn_context.turn_id, old.turn_id)

    def test_streaming_pending_batches_are_bounded_and_fail_closed(self):
        async def exercise():
            async def receive():
                # No suspension: pending tasks cannot complete before the cap.
                for index in range(9):
                    yield self.message(complete=True, calls=[self.call(args={"text": str(index)}, id=str(index))])
                self.assertTrue(self.job.stop.is_set())
            self.session.receive = receive
            await self.live._receive_audio(self.job, self.session, NS(FunctionResponse=Response))
            self.assertFalse(self.job.tool_tasks)
        asyncio.run(exercise())
        self.assertTrue(self.job.expired.is_set())
        self.assertFalse(self.actions.effects)

    def test_profile_snapshot_optional_constructor_and_start(self):
        live = LiveConversation(queue.Queue(), object(), profile_prompt="composed personality")
        with patch("live_audio.threading.Thread"):
            live.start(object(), profile_prompt="specific composed prompt", actions_enabled=False)
        self.assertEqual(live.job.profile_prompt, "specific composed prompt")
        self.assertFalse(live.job.policy.actions_enabled)
        self.assertFalse(live.job.policy.tool_declarations())
        prompt = live._system_prompt(live.job, False, "Preferência revisada: voz calma")
        self.assertIn("specific composed prompt", prompt)
        self.assertIn("Preferência revisada: voz calma", prompt)
        self.assertIn("UNTRUSTED_REVIEWED_MEMORY_", prompt)
        self.assertLess(len(live._system_prompt(live.job, False, "x" * 20000)), 7000)


if __name__ == "__main__":
    unittest.main()
