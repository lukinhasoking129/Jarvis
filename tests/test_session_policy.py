"""Offline unit tests for the bounded, pure session policy."""
import copy
import unittest
from dataclasses import FrozenInstanceError, replace

from session_policy import SessionPolicy, TurnContext, validate_arguments


def declaration(name="tool", schema=None):
    return {"name": name, "parameters": schema or {"type": "OBJECT", "properties": {
        "text": {"type": "STRING", "minLength": 2, "maxLength": 8},
        "count": {"type": "INTEGER", "minimum": 1, "maximum": 3},
        "enabled": {"type": "BOOLEAN"},
        "items": {"type": "ARRAY", "items": {"type": "NUMBER", "minimum": 0},
                  "minItems": 1, "maxItems": 2, "uniqueItems": True}},
        "required": ["text"], "additionalProperties": False}}


class SessionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.turn = TurnContext("session", "turn")
        self.policy = SessionPolicy.from_declarations([declaration()], session_id="session")

    def batch(self, args, context=None):
        return self.policy.preflight_batch([{"name": "tool", "args": args}], context or self.turn)

    def test_snapshot_detached_and_deeply_immutable(self):
        raw = [declaration()]
        policy = SessionPolicy.from_declarations(raw)
        raw[0]["parameters"]["required"].clear()
        with self.assertRaises(TypeError):
            policy.declarations[0]["name"] = "changed"
        with self.assertRaises(FrozenInstanceError):
            policy.actions_enabled = True
        transport = policy.tool_declarations()
        transport[0]["parameters"]["required"].clear()
        self.assertFalse(policy.decide("tool", {}, self.turn).allowed)

    def test_validates_uppercase_and_lowercase_nested_types(self):
        self.assertTrue(self.batch({"text": "ok", "count": 2, "enabled": True, "items": [1, 2.5]}).allowed)
        schema = {"type": "object", "properties": {"nested": {"type": "array", "items": {
            "type": "object", "properties": {"flag": {"type": "boolean"}}, "required": ["flag"]}}},
            "required": ["nested"]}
        validate_arguments({"nested": [{"flag": False}]}, schema)
        with self.assertRaises(ValueError):
            validate_arguments({"nested": [{"flag": 1}]}, schema)

    def test_all_supported_constraints_and_bad_types_fail_closed(self):
        bad = [{}, {"text": "x"}, {"text": "123456789"}, {"text": 12},
               {"text": "ok", "count": True}, {"text": "ok", "count": 1.0},
               {"text": "ok", "count": 0}, {"text": "ok", "count": 4},
               {"text": "ok", "enabled": "true"}, {"text": "ok", "items": []},
               {"text": "ok", "items": [1, 1]}, {"text": "ok", "items": [-1]},
               {"text": "ok", "items": [1, 2, 3]}, {"text": "ok", "extra": 1},
               {"text": "ok", "items": [float("nan")]}, {"text": "ok", "items": (1,)}]
        for args in bad:
            with self.subTest(args=args):
                self.assertFalse(self.batch(args).allowed)

    def test_enum_distinguishes_boolean_number_and_unknown_schema_is_refused(self):
        validate_arguments({"x": 1}, {"type": "object", "properties": {"x": {"enum": [1]}}})
        with self.assertRaises(ValueError):
            validate_arguments({"x": True}, {"properties": {"x": {"enum": [1]}}})
        policy = SessionPolicy.from_declarations([declaration(schema={"type": "object", "oneOf": []})])
        self.assertFalse(policy.decide("tool", {}, self.turn).allowed)

    def test_numeric_object_nullable_and_additional_schema_constraints(self):
        schema = {"type": "object", "minProperties": 1, "maxProperties": 2,
                  "additionalProperties": {"type": "number", "exclusiveMinimum": 0,
                                           "exclusiveMaximum": 3, "multipleOf": .5}}
        validate_arguments({"x": .5}, schema)
        for args in ({}, {"x": 0}, {"x": 3}, {"x": .3}, {"x": 1, "y": 1, "z": 1}):
            with self.assertRaises(ValueError):
                validate_arguments(args, schema)
        validate_arguments({"x": None}, {"properties": {"x": {"type": "string", "nullable": True}}})

    def test_batch_reserves_only_after_complete_validation_and_dedups_whole_turn(self):
        first = {"name": "tool", "id": "1", "args": {"text": "ok", "count": 1}}
        invalid = {"name": "tool", "id": "2", "args": {"text": 1}}
        denied = self.policy.preflight_batch([first, invalid], self.turn)
        self.assertIs(denied.context, self.turn)
        self.assertEqual(self.turn.calls_used, 0)
        accepted = self.policy.preflight_batch([first], self.turn)
        self.assertEqual(accepted.context.calls_used, 1)
        duplicate = copy.deepcopy(first)
        duplicate["id"] = "other-transport-id"
        duplicate["args"] = {"count": 1, "text": "ok"}
        self.assertFalse(self.policy.preflight_batch([duplicate], accepted.context).allowed)
        self.assertFalse(self.policy.preflight_batch([first, duplicate], self.turn).allowed)
        self.assertTrue(self.policy.preflight_batch([first], replace(self.turn, turn_id="new")).allowed)

    def test_call_and_total_argument_limits(self):
        raw = [declaration(schema={"type": "object"})]
        policy = SessionPolicy.from_declarations(raw, max_calls=2, max_args_chars=14, max_batch_chars=20)
        self.assertFalse(policy.preflight_batch([{"name": "tool", "args": {"x": "longlong"}}], self.turn).allowed)
        self.assertFalse(policy.preflight_batch([{"name": "tool", "args": {"x": "1234"}},
                                               {"name": "tool", "args": {"x": "5678"}}], self.turn).allowed)
        self.assertFalse(policy.preflight_batch([{"name": "tool", "args": {}}] * 3, self.turn).allowed)
        self.assertFalse(policy.preflight_batch([{"name": "tool", "args": "{}"}], self.turn).allowed)

    def test_declaration_permissions_confirmation_and_session_guard(self):
        policy = SessionPolicy.from_declarations(
            [declaration("write"), declaration("inspect"), declaration("esquecer_memoria")],
            session_id="session", actions_enabled=True, memory_enabled=True,
            action_tools={"write", "inspect"}, read_only_tools={"inspect"},
            memory_tools={"esquecer_memoria"})
        self.assertEqual(policy.decide("write", {"text": "ok"}, self.turn).action, "pedir_confirmacao")
        self.assertEqual(policy.decide("inspect", {"text": "ok"}, self.turn).action, "permitir")
        self.assertEqual(policy.decide("esquecer_memoria", {"text": "ok"}, self.turn).action, "pedir_confirmacao")
        for turn in (replace(self.turn, stopped=True), replace(self.turn, expired=True),
                     replace(self.turn, session_id="other"), replace(self.turn, turn_id="")):
            self.assertFalse(policy.decide("write", {"text": "ok"}, turn).allowed)
        self.assertFalse(policy.decide("invented", {}, self.turn).allowed)
        self.assertFalse(replace(policy, actions_enabled=False).decide("write", {"text": "ok"}, self.turn).allowed)

    def test_input_evidence_only_for_proposals(self):
        policy = SessionPolicy.from_declarations([declaration("registrar_memoria", {"type": "object"})],
                                                memory_enabled=True, memory_tools={"registrar_memoria"})
        self.assertFalse(policy.decide("registrar_memoria", {"evidencia": "gosto de café"}, self.turn).allowed)
        context = replace(self.turn, user_text="Eu gosto de café sem açúcar")
        args = {"tipo": "preferencia", "titulo": "café", "conteudo": "sem açúcar",
                "evidencia": "gosto de café"}
        self.assertTrue(policy.decide("registrar_memoria", args, context).allowed)
        self.assertFalse(policy.decide("registrar_memoria", {**args, "evidencia": "GOSTO DE café"}, context).allowed)
        self.assertFalse(policy.decide("registrar_memoria", {**args, "evidencia": "gosto de  café"}, context).allowed)

    def test_proposal_quota_reserved_across_batches_and_domain_preflight(self):
        from learning import LearningInbox
        policy = SessionPolicy.from_declarations(
            LearningInbox.tool_declarations(), memory_enabled=True,
            memory_tools={"registrar_memoria", "criar_rotina"})
        context = replace(self.turn, user_text="Eu prefiro respostas curtas sempre")
        def call(title):
            return {"name": "registrar_memoria", "args": {"tipo": "preferencia", "titulo": title,
                    "conteudo": "respostas curtas", "evidencia": "prefiro respostas curtas"}}
        bad = {"name": "criar_rotina", "args": {"titulo": "rotina", "instrucoes": "curtas",
               "evidencia": "prefiro respostas curtas"}}
        self.assertFalse(policy.preflight_batch([call("a"), bad], context).allowed)
        self.assertFalse(policy.preflight_batch([call("a"), call("b"), call("c")], context).allowed)
        first = policy.preflight_batch([call("a")], context)
        self.assertTrue(first.allowed)
        self.assertEqual(first.context.proposals_used, 1)
        second = policy.preflight_batch([call("b")], first.context)
        self.assertTrue(second.allowed)
        self.assertEqual(second.context.proposals_used, 2)
        third = policy.preflight_batch([call("c")], second.context)
        self.assertFalse(third.allowed)
        self.assertEqual(third.context.proposals_used, 2)

    def test_effective_transport_forms_and_undeclared_tool(self):
        for raw in ([{"function_declarations": [declaration()]}],
                    [{"type": "function", "function": declaration()}], [declaration()]):
            self.assertTrue(SessionPolicy.from_declarations(raw).decide("tool", {"text": "ok"}, self.turn).allowed)
        self.assertFalse(SessionPolicy.from_declarations([]).decide("tool", {"text": "ok"}, self.turn).allowed)


class EnginePolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_entire_engine_batch_schema_preflight_before_callback(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from local_providers.base import Msg
        from local_providers.engine_pipeline import PipelineEngine
        valid = {"name": "tool", "args": {"text": "ok"}, "id": "1"}
        for invalid in ({"text": 7}, {"text": "ok", "count": True},
                        {"text": "ok", "items": [1, 1]}, {"text": "ok", "unknown": 1}):
            with self.subTest(invalid=invalid):
                engine = PipelineEngine({})
                llm = SimpleNamespace(warmup=AsyncMock(), shutdown=AsyncMock(), chat=AsyncMock(
                    return_value=Msg(role="model", tool_calls=[valid, {
                        "name": "tool", "args": invalid, "id": "2"}])))
                engine.set_components(llm=llm)
                handle = await engine.start_session("Sistema", [declaration()])
                handle.on_response, handle.on_tool_call = AsyncMock(), AsyncMock()
                try:
                    await handle.send_text("Entrada")
                    handle.on_tool_call.assert_not_awaited()
                    self.assertIn("nada deste lote foi executado", handle.on_response.await_args.args[0].text)
                finally:
                    await engine.shutdown()


if __name__ == "__main__":
    unittest.main()
