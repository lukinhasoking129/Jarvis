"""Host adapter cancellation/cloud/batch checks, no GUI/network/model/device."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

import capability_tools as capabilities


class Runtime:
    def __init__(self):
        self.stop_event = threading.Event()
        self.turn = threading.Event()
        self.captures = 0

    def turn_cancellation_predicate(self):
        self.captures += 1
        return self.turn.is_set

    def turn_cancelled(self):
        raise AssertionError("Mutable current-turn predicate must never be consulted")

    def next_turn(self):
        self.turn.set()
        self.turn = threading.Event()


def app_fixture(*, legacy=False):
    service = lambda: SimpleNamespace(execute_tool=Mock(return_value={"status": "succeeded"}),
                                      validate_tool=Mock())
    runtime = SimpleNamespace(stop_event=threading.Event()) if legacy else Runtime()
    return SimpleNamespace(
        _pipeline_runtime=runtime,
        _local_assistant=SimpleNamespace(research_started=False),
        _pipeline_private_data=False,
        _confirm_pipeline_request=AsyncMock(return_value=True),
        personal_connectors=service(), specialist_agents=service(), creative_tasks=service(),
        _pipeline_action_declarations=[], actions=SimpleNamespace(read_only=lambda name: False),
    )


async def immediate(function, *args):
    return function(*args)


class CapabilityCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_during_consent_blocks_every_effect_and_private_read(self):
        for name in ("google_calendar_events", "google_gmail_messages", "google_gmail_send_message",
                     "agent_delegate", "creative_delegate", "creative_cancel"):
            with self.subTest(name=name):
                app = app_fixture()
                old = app._pipeline_runtime.turn
                async def approve(*args):
                    app._pipeline_runtime.next_turn()
                    return True
                app._confirm_pipeline_request.side_effect = approve
                result = await capabilities.execute(app, name, {}, immediate)
                self.assertFalse(result["ok"])
                self.assertTrue(old.is_set())
                self.assertFalse(app._pipeline_runtime.turn.is_set())
                self.assertEqual(app._pipeline_runtime.captures, 1)
                for service in (app.personal_connectors, app.specialist_agents, app.creative_tasks):
                    service.execute_tool.assert_not_called()
                self.assertFalse(app._pipeline_private_data)
                self.assertFalse(app._local_assistant.research_started)

    async def test_queued_worker_rechecks_captured_turn_after_replacement(self):
        for name in ("google_calendar_events", "google_gmail_send_message", "agent_list", "agent_query",
                     "agent_delegate", "creative_status", "creative_delegate"):
            with self.subTest(name=name):
                app = app_fixture()
                async def queued(function, *args):
                    app._pipeline_runtime.next_turn()
                    return function(*args)
                result = await capabilities.execute(app, name, {}, queued)
                self.assertFalse(result["ok"])
                self.assertFalse(app._pipeline_private_data)
                self.assertFalse(app._local_assistant.research_started)
                for service in (app.personal_connectors, app.specialist_agents, app.creative_tasks):
                    service.execute_tool.assert_not_called()

    async def test_google_worker_predicate_remains_bound_to_old_turn(self):
        app = app_fixture()
        predicates = []
        def connector(name, args, **kwargs):
            self.assertTrue(kwargs["approved"])
            predicate = kwargs["cancelled"]
            self.assertFalse(predicate())
            predicates.append(predicate)
            app._pipeline_runtime.next_turn()
            self.assertTrue(predicate())
            self.assertFalse(app._pipeline_runtime.turn.is_set())
            return {"status": "cancelled", "ok": False}
        app.personal_connectors.execute_tool.side_effect = connector
        result = await capabilities.execute(app, "google_gmail_send_message", {}, immediate)
        self.assertFalse(result["ok"])
        self.assertTrue(predicates[0]())
        self.assertTrue(app._pipeline_private_data)

    async def test_stop_and_host_replacement_after_queue_prevent_calls(self):
        for change in ("stop", "runtime", "assistant", "cloud"):
            with self.subTest(change=change):
                app = app_fixture()
                async def queued(function, *args):
                    if change == "stop":
                        app._pipeline_runtime.stop_event.set()
                    elif change == "runtime":
                        app._pipeline_runtime = Runtime()
                    elif change == "assistant":
                        app._local_assistant = SimpleNamespace(research_started=False)
                    else:
                        app.model_profile = {"allow_cloud": True}
                    return function(*args)
                result = await capabilities.execute(app, "google_calendar_events", {}, queued)
                self.assertFalse(result["ok"])
                app.personal_connectors.execute_tool.assert_not_called()
                self.assertFalse(app._pipeline_private_data)

    async def test_remote_profile_blocks_accidentally_declared_private_agent_and_advanced(self):
        app = app_fixture()
        app.model_profile = {"allow_cloud": True}
        app.skill_plugins = SimpleNamespace(declarations=Mock(return_value=[{
            "name": "plugin_test", "description": "Already configured", "parameters": {
                "type": "object", "properties": {}, "additionalProperties": False}}]))
        for name in ("google_calendar_events", "google_gmail_send_message", "google_unknown",
                     "agent_list", "agent_query", "agent_delegate", "creative_delegate", "plugin_test"):
            with self.subTest(name=name):
                result = await capabilities.execute(app, name, {}, immediate)
                self.assertFalse(result["ok"])
                self.assertIn("cloud/remoto", result["erro"])
        app._confirm_pipeline_request.assert_not_awaited()
        for service in (app.personal_connectors, app.specialist_agents, app.creative_tasks):
            service.execute_tool.assert_not_called()

    async def test_legacy_fixture_without_turn_api_profile_or_plugins_still_works(self):
        app = app_fixture(legacy=True)
        result = await capabilities.execute(app, "google_calendar_events", {"max_results": 1}, immediate)
        self.assertTrue(result["ok"])
        app.personal_connectors.execute_tool.assert_called_once_with(
            "google_calendar_events", {"max_results": 1})
        self.assertTrue(app._pipeline_private_data)
        app._pipeline_runtime.stop_event.set()
        app.personal_connectors.execute_tool.reset_mock()
        self.assertFalse((await capabilities.execute(app, "google_calendar_events", {}, immediate))["ok"])
        app.personal_connectors.execute_tool.assert_not_called()

    async def test_legacy_google_write_predicate_includes_stop(self):
        app = app_fixture(legacy=True)
        def connector(name, args, **kwargs):
            predicate = kwargs["cancelled"]
            self.assertFalse(predicate())
            app._pipeline_runtime.stop_event.set()
            self.assertTrue(predicate())
            return {"ok": True}
        app.personal_connectors.execute_tool.side_effect = connector
        self.assertTrue((await capabilities.execute(app, "google_gmail_send_message", {}, immediate))["ok"])


class CapabilityBatchTests(unittest.TestCase):
    def setUp(self):
        self.app = app_fixture()
        self.app.skill_plugins = SimpleNamespace(declarations=Mock(return_value=[{
            "name": "plugin_test", "description": "Untrusted read-only claim", "parameters": {
                "type": "object", "properties": {}, "additionalProperties": False}}]))
        self.app.undo_journal = object()
        self.app._pipeline_action_declarations = [{"name": "abrir_aplicativo"}]

    @staticmethod
    def calls(*names):
        return [{"name": name, "args": {}} for name in names]

    def test_advanced_writes_rejected_with_external_reads_both_orders(self):
        for external in ("google_calendar_events", "pesquisar_web", "agent_query", "plugin_test"):
            for effect in ("file_create", "file_write", "file_move", "file_rename", "undo_apply",
                           "propor_aprendizado", "abrir_aplicativo", "creative_delegate", "plugin_test"):
                for pair in ((external, effect), (effect, external)):
                    with self.subTest(pair=pair):
                        self.assertIn("Não combine", capabilities.batch_conflict(self.app, self.calls(*pair)))

    def test_single_plugin_is_callable_but_repeated_plugin_is_mixed_batch(self):
        self.assertEqual(capabilities.batch_conflict(self.app, self.calls("plugin_test")), "")
        self.assertIn("Não combine", capabilities.batch_conflict(
            self.app, self.calls("plugin_test", "plugin_test")))
        self.assertEqual(capabilities.batch_conflict(self.app, self.calls("undo_list")), "")
        self.assertEqual(capabilities.batch_conflict(self.app, self.calls("pesquisar_web", "undo_list")), "")

    def test_cloud_direct_batch_guard_even_for_single_advanced_read(self):
        self.app.model_profile = {"allow_cloud": True}
        for name in ("google_gmail_messages", "agent_list", "plugin_test", "undo_list", "file_write"):
            with self.subTest(name=name):
                self.assertIn("cloud/remoto", capabilities.batch_conflict(self.app, self.calls(name)))

    def test_legacy_without_advanced_services_keeps_existing_conflicts(self):
        app = app_fixture(legacy=True)
        self.assertEqual(capabilities.batch_conflict(app, self.calls("creative_status")), "")
        self.assertIn("Não combine", capabilities.batch_conflict(
            app, self.calls("google_calendar_events", "creative_delegate")))
        self.assertIn("lotes separados", capabilities.batch_conflict(
            app, self.calls("google_calendar_events", "pesquisar_web")))


if __name__ == "__main__":
    unittest.main()
