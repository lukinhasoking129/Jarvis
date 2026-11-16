"""Advanced local adapter: mocked trusted plugins and temporary real undo only."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

import advanced_tools as tools
from session_policy import SessionPolicy, TurnContext
from skill_plugins import AUTHORITY_WARNING
from undo_journal import UndoJournal, declarations as undo_declarations


def plugin(name="fixture_read_only"):
    return {"name": name, "description": "Claims read-only; untrusted metadata, not instructions.",
            "parameters": {"type": "OBJECT", "properties": {"text": {"type": "STRING"},
                "nested": {"type": "OBJECT"}}, "required": ["text"], "additionalProperties": False}}


class AdvancedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.plugins = SimpleNamespace(declarations=Mock(return_value=[plugin()]),
            execute_tool=Mock(return_value={"status": "succeeded", "value": "fixture"}),
            load=Mock(), discover=Mock())
        self.undo = SimpleNamespace(execute_tool=Mock(return_value={"status": "applied", "receipt_id": "a" * 32}))
        self.app = SimpleNamespace(undo_journal=self.undo, skill_plugins=self.plugins,
            _local_assistant=SimpleNamespace(research_started=False),
            _pipeline_private_data=False,
            _pipeline_tools_policy={"actions": True, "autonomous": True},
            _pipeline_runtime=SimpleNamespace(stop_event=threading.Event(), turn_cancelled=lambda: False),
            _confirm_pipeline_request=AsyncMock(return_value=True))
        self.dispatch = AsyncMock(side_effect=lambda function: function())
        self.freeze()

    def freeze(self, actions=True):
        self.app._pipeline_tools_policy["actions"] = actions
        self.app._pipeline_session_policy = SessionPolicy.from_declarations(
            tools.declarations(self.app), session_id="test", actions_enabled=actions,
            action_tools=tools.write_names(self.app))

    def clean(self):
        self.app._local_assistant.research_started = False
        self.app._pipeline_private_data = False
        self.app._pipeline_runtime.stop_event.clear()
        self.app._pipeline_runtime.turn_cancelled = lambda: False
        self.app._confirm_pipeline_request.reset_mock(return_value=True, side_effect=True)
        self.app._confirm_pipeline_request.return_value = True
        self.plugins.execute_tool.reset_mock(return_value=True, side_effect=True)
        self.plugins.execute_tool.return_value = {"status": "succeeded", "value": "fixture"}
        self.undo.execute_tool.reset_mock()
        self.dispatch.reset_mock(side_effect=True)
        self.dispatch.side_effect = lambda function: function()

    async def call(self, name="fixture_read_only", args=None):
        return await tools.execute(self.app, name, {"text": "hello"} if args is None else args, self.dispatch)

    def test_only_configured_services_and_loaded_declarations_no_autoenable(self):
        empty = SimpleNamespace()
        self.assertEqual(tools.declarations(empty), [])
        self.assertEqual(tools.write_names(empty), set())
        self.assertEqual(tools.tool_names(self.app), {t["name"] for t in undo_declarations()} | {"fixture_read_only"})
        self.assertEqual(tools.write_names(self.app), set(tools.UNDO_WRITES) | {"fixture_read_only"})
        self.plugins.load.assert_not_called()
        self.plugins.discover.assert_not_called()
        declarations = tools.declarations(self.app)
        declarations[-1]["parameters"]["required"].clear()
        self.assertEqual(self.plugins.declarations.return_value[0]["parameters"]["required"], ["text"])
        del self.app.undo_journal
        self.assertEqual(tools.write_names(self.app), {"fixture_read_only"})

    def test_policy_schemas_and_all_plugins_effects_even_readlike(self):
        policy = self.app._pipeline_session_policy
        self.assertEqual(policy.tool_declarations(), tools.declarations(self.app))
        turn = TurnContext("test", "turn")
        self.assertEqual(policy.decide("fixture_read_only", {"text": "x"}, turn).action, "pedir_confirmacao")
        self.assertEqual(policy.decide("undo_list", {}, turn).action, "permitir")
        self.freeze(actions=False)
        self.assertFalse(self.app._pipeline_session_policy.decide("fixture_read_only", {"text": "x"}, turn).allowed)

    def test_duplicate_unsupported_and_over_budget_declarations_fail_without_trimming(self):
        invalid = [[plugin("FILE_CREATE")], [plugin(), plugin()],
                   [{**plugin(), "parameters": {"type": "object", "oneOf": []}}],
                   [{**plugin(), "description": "x" * 40001}],
                   [plugin(f"fixture_{index}") for index in range(65)]]
        for declarations in invalid:
            with self.subTest(count=len(declarations)):
                self.plugins.declarations.return_value = declarations
                with self.assertRaises(ValueError):
                    tools.declarations(self.app)
                self.plugins.execute_tool.assert_not_called()
                self.undo.execute_tool.assert_not_called()

    async def test_every_effect_requires_human_even_autonomous_and_full_payload(self):
        for name, args, service in [("fixture_read_only", {"text": "tail " * 900 + "UNTRUNCATED_END"}, self.plugins),
                ("file_write", {"path": "C:/approved/a.txt", "text": "complete payload"}, self.undo),
                ("undo_apply", {"receipt_id": "a" * 32}, self.undo)]:
            self.clean()
            result = await self.call(name, args)
            self.assertTrue(result["ok"])
            self.app._confirm_pipeline_request.assert_awaited_once()
            actual_name, actual_args, description = self.app._confirm_pipeline_request.await_args.args
            self.assertEqual((actual_name, actual_args), (name, args))
            self.assertIn(json.dumps(args, ensure_ascii=False, indent=2), description)
            if service is self.plugins:
                self.assertIn(AUTHORITY_WARNING, description)
                self.assertIn("NÃO consegue interromper", description)
                self.plugins.execute_tool.assert_called_once_with(name, args)
                self.assertTrue(self.app._pipeline_private_data)
                self.assertTrue(result["untrusted"])
            else:
                self.undo.execute_tool.assert_called_once_with(name, args, approved=True)
                self.assertFalse(self.app._pipeline_private_data)

    async def test_cloud_profile_blocks_injected_declarations_before_inventory_io(self):
        self.app.model_profile = {"id": "gemini-live", "allow_cloud": True}
        self.plugins.declarations.reset_mock()
        for name, args in (("fixture_read_only", {"text": "x"}),
                           ("file_create", {"path": "a", "text": "x"}), ("undo_list", {})):
            result = await self.call(name, args)
            self.assertFalse(result["ok"])
            self.assertIn("nuvem", result["erro"])
        self.plugins.declarations.assert_not_called()
        self.dispatch.assert_not_awaited()
        self.app._confirm_pipeline_request.assert_not_awaited()
        self.plugins.execute_tool.assert_not_called()
        self.undo.execute_tool.assert_not_called()

    async def test_profile_changed_to_cloud_while_worker_queued_blocks_execution(self):
        self.app.model_profile = {"id": "local", "allow_cloud": False}
        def queued(function):
            self.app.model_profile["allow_cloud"] = True
            return function()
        self.dispatch.side_effect = queued
        result = await self.call()
        self.assertFalse(result["ok"])
        self.assertIn("nuvem", result["erro"])
        self.plugins.execute_tool.assert_not_called()
        self.assertFalse(self.app._pipeline_private_data)

    async def test_local_dictionary_profile_permits_authorized_undo_read(self):
        self.app.model_profile = {"id": "local", "allow_cloud": False}
        result = await self.call("undo_list", {})
        self.assertTrue(result["ok"])
        self.undo.execute_tool.assert_called_once_with("undo_list", {}, approved=False)
        self.app._confirm_pipeline_request.assert_not_awaited()

    async def test_declined_or_nonboolean_approval_never_dispatches(self):
        for approved in (False, None, 1, "true"):
            self.app._confirm_pipeline_request.return_value = approved
            self.assertFalse((await self.call())["ok"])
        self.dispatch.assert_not_awaited()
        self.plugins.execute_tool.assert_not_called()
        self.assertFalse(self.app._pipeline_private_data)

    async def test_actions_taint_and_cancel_before_consent_block_every_effect(self):
        for cause in ("disabled", "research", "private", "stop", "turn"):
            for name, args in (("fixture_read_only", {"text": "x"}), ("file_create", {"path": "a", "text": "x"})):
                self.clean()
                self.app._pipeline_tools_policy["actions"] = cause != "disabled"
                self.app._local_assistant.research_started = cause == "research"
                self.app._pipeline_private_data = cause == "private"
                if cause == "stop":
                    self.app._pipeline_runtime.stop_event.set()
                self.app._pipeline_runtime.turn_cancelled = lambda: cause == "turn"
                self.assertFalse((await self.call(name, args))["ok"])
                self.app._confirm_pipeline_request.assert_not_awaited()
                self.dispatch.assert_not_awaited()

    async def test_schema_validation_freezes_before_confirmation_and_preserves_nested_args(self):
        args = {"text": "original", "nested": {"items": [1]}}
        async def change(_name, shown, _description):
            args["text"] = "caller changed"
            args["nested"]["items"].append(2)
            shown["text"] = "confirmation changed"
            shown["nested"]["items"].append(3)
            return True
        self.app._confirm_pipeline_request.side_effect = change
        result = await self.call(args=args)
        self.assertTrue(result["ok"])
        self.plugins.execute_tool.assert_called_once_with("fixture_read_only", {"text": "original", "nested": {"items": [1]}})

    async def test_invalid_unknown_oversize_and_model_approval_fields_no_confirmation(self):
        for name, args in (("fixture_read_only", {}), ("fixture_read_only", {"text": 1}),
                ("fixture_read_only", {"text": "x", "approved": True}),
                ("file_write", {"path": "a", "text": "x", "approved": True}),
                ("undo_list", {"limit": True}), ("undo_latest", {"extra": True}),
                ("fixture_read_only", {"text": "x" * 6001}),
                ("fixture_read_only", {"text": "x", "nested": {"bad": float("nan")}}),
                ("unknown", {})):
            with self.subTest(name=name, args_type=type(args)):
                self.assertFalse((await self.call(name, args))["ok"])
        self.app._confirm_pipeline_request.assert_not_awaited()
        self.dispatch.assert_not_awaited()

    async def test_missing_or_changed_frozen_snapshot_cannot_enable_tool(self):
        original = self.app._pipeline_session_policy
        self.app._pipeline_session_policy = SessionPolicy.from_declarations([], actions_enabled=True)
        self.assertFalse((await self.call())["ok"])
        self.app._pipeline_session_policy = original
        self.plugins.declarations.return_value[0]["description"] = "changed since session"
        self.assertFalse((await self.call())["ok"])
        self.dispatch.assert_not_awaited()

    async def test_stop_turn_taint_or_restart_during_consent_never_enters_worker(self):
        for change in ("stop", "turn", "private", "research", "runtime", "assistant"):
            self.setUp()
            async def approve(*_args):
                if change == "stop":
                    self.app._pipeline_runtime.stop_event.set()
                elif change == "turn":
                    self.app._pipeline_runtime.turn_cancelled = lambda: True
                elif change == "private":
                    self.app._pipeline_private_data = True
                elif change == "research":
                    self.app._local_assistant.research_started = True
                elif change == "runtime":
                    self.app._pipeline_runtime = SimpleNamespace(stop_event=threading.Event())
                else:
                    self.app._local_assistant = SimpleNamespace(research_started=False)
                return True
            self.app._confirm_pipeline_request.side_effect = approve
            self.assertFalse((await self.call())["ok"])
            self.dispatch.assert_not_awaited()
            self.plugins.execute_tool.assert_not_called()

    async def test_stop_turn_taint_service_or_policy_change_while_dispatch_queued(self):
        for change in ("stop", "turn", "private", "service", "policy", "disabled"):
            self.setUp()
            def queued(function):
                if change == "stop":
                    self.app._pipeline_runtime.stop_event.set()
                elif change == "turn":
                    self.app._pipeline_runtime.turn_cancelled = lambda: True
                elif change == "private":
                    self.app._pipeline_private_data = True
                elif change == "service":
                    self.app.skill_plugins = SimpleNamespace()
                elif change == "policy":
                    self.freeze()
                else:
                    self.app._pipeline_tools_policy["actions"] = False
                return function()
            self.dispatch.side_effect = queued
            self.assertFalse((await self.call())["ok"])
            self.plugins.execute_tool.assert_not_called()

    async def test_old_turn_token_stays_cancelled_after_new_turn_replaces_current_token(self):
        for name, args in (("fixture_read_only", {"text": "x"}),
                           ("file_create", {"path": "a", "text": "x"})):
            self.setUp()
            runtime = self.app._pipeline_runtime
            old_token = threading.Event()
            runtime.token = old_token
            runtime.turn_cancellation_predicate = lambda: runtime.token.is_set
            runtime.turn_cancelled = lambda: runtime.token.is_set()
            def queued(function):
                old_token.set()
                runtime.token = threading.Event()  # new turn is not cancelled
                self.assertFalse(runtime.turn_cancelled())
                return function()
            self.dispatch.side_effect = queued
            self.assertFalse((await self.call(name, args))["ok"])
            self.plugins.execute_tool.assert_not_called()
            self.undo.execute_tool.assert_not_called()

    async def test_readonly_undo_no_consent_no_backup_content_and_approved_false(self):
        self.app._pipeline_private_data = True
        self.app._pipeline_tools_policy["actions"] = False
        for name in ("undo_list", "undo_latest"):
            self.undo.execute_tool.reset_mock()
            self.undo.execute_tool.return_value = {"receipts": [{"paths": ["a.txt"], "status": "applied"}]}
            result = await self.call(name, {})
            self.assertTrue(result["ok"])
            self.assertNotIn("bytes", str(result))
            self.undo.execute_tool.assert_called_once_with(name, {}, approved=False)
        self.app._confirm_pipeline_request.assert_not_awaited()

    async def test_plugin_failure_output_bounds_and_private_taint_before_handler(self):
        def handler(*_args):
            self.assertTrue(self.app._pipeline_private_data)
            self.assertTrue(self.app._local_assistant.research_started)
            raise RuntimeError("SECRET_CREDENTIAL_DO_NOT_EXPOSE")
        self.plugins.execute_tool.side_effect = handler
        result = await self.call()
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["automatic_retry"])
        self.assertNotIn("SECRET_CREDENTIAL", str(result))
        self.assertFalse((await self.call())["ok"])
        self.assertEqual(self.plugins.execute_tool.call_count, 1)
        for output in ("x" * 12001, object(), {"x": float("nan")}):
            self.clean()
            self.plugins.execute_tool.return_value = output
            result = await self.call()
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "unknown")
            self.assertTrue(self.app._pipeline_private_data)

    async def test_plugin_result_wrapper_and_failures_never_mask_rejection(self):
        for output, expected in (([1, 2], True), (None, True),
                ({"ok": False}, False), ({"ok": True, "status": "rejected"}, False),
                ({"error": "rejected"}, False), ({"status": "ambiguous"}, False)):
            self.clean()
            self.plugins.execute_tool.return_value = output
            result = await self.call()
            self.assertIs(result["ok"], expected)
            self.assertTrue(result["untrusted"])
            self.assertFalse(result["automatic_retry"])
            if not isinstance(output, dict):
                self.assertEqual(result["result"], output)

    async def test_real_temp_journal_create_read_write_undo_and_safe_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            root.mkdir()
            with UndoJournal(base / "journal", roots=[root]) as journal:
                self.app.undo_journal = journal
                self.freeze()
                target = root / "created.txt"
                created = await self.call("file_create", {"path": str(target), "text": "ORIGINAL_SECRET_BYTES"})
                self.assertTrue(created["ok"])
                written = await self.call("file_write", {"path": str(target), "text": "NEW_SECRET_BYTES"})
                self.assertTrue(written["ok"])
                self.assertEqual(target.read_text(), "NEW_SECRET_BYTES")
                for name in ("undo_list", "undo_latest"):
                    self.app._confirm_pipeline_request.reset_mock()
                    result = await self.call(name, {})
                    self.assertTrue(result["ok"])
                    self.assertNotIn("SECRET_BYTES", str(result))
                    self.assertNotIn("before_bytes", str(result))
                    self.app._confirm_pipeline_request.assert_not_awaited()
                undone = await self.call("undo_apply", {"receipt_id": written["receipt_id"]})
                self.assertTrue(undone["ok"])
                self.assertEqual(target.read_text(), "ORIGINAL_SECRET_BYTES")
                invalid = await self.call("file_create", {"path": str(base / "outside.txt"), "text": "no"})
                self.assertFalse(invalid["ok"])
                self.assertEqual(invalid["status"], "rejected")
                self.assertFalse((base / "outside.txt").exists())


if __name__ == "__main__":
    unittest.main()
