"""Headless App contracts: fake boundaries only; no models/network/hardware/user data."""
import copy
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests import test_capability_tools as fixtures
from capability_tools import receipt, write_names
from assistente import App, CONVERSATION_MODES
from local_providers.llm_openai import apply_tool_budget
from personal_connectors import ConnectorError, GooglePersonalConnector, MutationOutcomeUnknown, WRITE_TOOLS


class GoogleWriteIntegrationTests(unittest.IsolatedAsyncioTestCase):
    # Reuse the established temporary fixture, not its TestCase inheritance (which
    # would rediscover all existing tests in this module).
    setUp = fixtures.CapabilityRouteTests.setUp
    freeze = fixtures.CapabilityRouteTests.freeze
    turn = fixtures.CapabilityRouteTests.turn
    call = staticmethod(fixtures.CapabilityRouteTests.call)
    execute = fixtures.CapabilityRouteTests.execute
    assert_no_dispatch = fixtures.CapabilityRouteTests.assert_no_dispatch

    @staticmethod
    def writes():
        event = {"summary": "Review", "start": "2030-01-01T09:00:00-03:00", "end": "2030-01-01T10:00:00-03:00"}
        mail = {"to": ["review@example.org"], "subject": "Review", "body": "Exact approved content.\nSecond line."}
        return [("google_calendar_create_event", event),
                ("google_calendar_update_event", {"event_id": "event123", "summary": "Updated"}),
                ("google_gmail_create_draft", copy.deepcopy(mail)),
                ("google_gmail_send_message", copy.deepcopy(mail)),
                ("google_gmail_archive_message", {"message_id": "abc123"}),
                ("google_gmail_mark_read", {"message_id": "abc123"})]

    def clean_turn(self):
        self.app._pipeline_private_data = False
        self.app._local_assistant.research_started = False
        self.app._pipeline_runtime.stop_event.clear()
        self.turn()
        self.google.reset_mock()
        self.confirm.reset_mock()

    def test_google_write_names_and_real_policy_budget(self):
        self.assertEqual({name for name, _ in self.writes()}, set(WRITE_TOOLS))
        self.assertTrue(set(WRITE_TOOLS) <= write_names())
        for enabled in (True, False):
            self.freeze(actions=enabled)
            selected = apply_tool_budget(self.tools, 64, 40000)[0]["function_declarations"]
            self.assertEqual(selected, self.tools)
            self.assertLessEqual(len(selected), 64)
            self.assertLessEqual(sum(len(json.dumps(t, ensure_ascii=False)) for t in selected), 40000)
            names = {row["name"] for row in selected}
            self.assertEqual(bool(names & WRITE_TOOLS), enabled)
            self.assertEqual(self.app._pipeline_session_policy.tool_declarations(), self.tools)
        self.assert_no_dispatch()

    async def test_exact_google_payload_is_confirmed_then_dispatched_once_with_host_approval(self):
        self.freeze(autonomous=True)
        self.google.return_value = {"outcome": "confirmed", "id": "remote123", "private": True, "read_only": False}
        for name, args in self.writes():
            with self.subTest(name=name):
                self.clean_turn()
                result = await self.execute(self.call(name, copy.deepcopy(args)))
                self.assertTrue(result["ok"], result)
                self.confirm.assert_awaited_once()
                confirmed_name, confirmed_args, description = self.confirm.await_args.args
                self.assertEqual((confirmed_name, confirmed_args), (name, args))
                self.assertIn(json.dumps(args, ensure_ascii=False, indent=2), description)
                self.assertIn("UMA vez", description)
                self.assertIn("não será repetida automaticamente", description)
                self.google.assert_called_once()
                actual_name, actual_args = self.google.call_args.args
                self.assertEqual((actual_name, actual_args), (name, args))
                self.assertIs(self.google.call_args.kwargs["approved"], True)
                self.assertFalse(self.google.call_args.kwargs["cancelled"]())
                self.assertTrue(self.app._pipeline_private_data)
                self.assertTrue(self.app._local_assistant.research_started)

    async def test_original_argument_mutation_while_consent_pending_cannot_change_frozen_dispatch(self):
        name, args = self.writes()[3]
        original = copy.deepcopy(args)
        async def mutate_original(*_):
            args["to"].append("attacker@example.org")
            args["body"] = "changed after popup"
            return True
        self.confirm.side_effect = mutate_original
        self.google.return_value = {"outcome": "confirmed"}
        self.assertTrue((await self.execute(self.call(name, args)))["ok"])
        self.assertEqual(self.google.call_args.args[1], original)
        self.assertIsNot(self.google.call_args.args[1], args)

    async def test_denial_stop_before_and_stop_during_consent_never_dispatch(self):
        for name, args in self.writes():
            for mode in ("denied", "stopped_before", "stopped_during"):
                with self.subTest(name=name, mode=mode):
                    self.clean_turn()
                    self.confirm.side_effect = None
                    self.confirm.return_value = mode != "denied"
                    if mode == "stopped_before":
                        self.app._pipeline_runtime.stop_event.set()
                    elif mode == "stopped_during":
                        async def stop(*_):
                            self.app._pipeline_runtime.stop_event.set()
                            return True
                        self.confirm.side_effect = stop
                    result = await self.execute(self.call(name, copy.deepcopy(args)))
                    self.assertFalse(result["ok"])
                    self.google.assert_not_called()
                    self.assertFalse(self.app._pipeline_private_data)
                    self.assertFalse(self.app._local_assistant.research_started)

    async def test_domain_validation_and_model_approval_rejected_before_consent(self):
        cases = [("google_gmail_send_message", {"to": ["x@example.org\r\nBcc:y@example.org"], "subject": "x", "body": "x"}),
                 ("google_calendar_create_event", {"summary": "x", "start": "2030-01-01T09:00:00", "end": "2030-01-01T10:00:00"}),
                 ("google_calendar_update_event", {"event_id": "abc"})]
        cases += [(name, {**args, "approved": True}) for name, args in self.writes()]
        for name, args in cases:
            with self.subTest(name=name, args=args):
                self.clean_turn()
                self.assertFalse((await self.execute(self.call(name, args)))["ok"])
                self.confirm.assert_not_awaited()
                self.google.assert_not_called()

    async def test_actions_disabled_and_external_mixed_batches_reject_before_any_io(self):
        self.freeze(actions=False)
        for name, args in self.writes():
            self.assertFalse((await self.execute(self.call(name, args)))["ok"])
        self.assert_no_dispatch()
        self.freeze(actions=True)
        for name, args in self.writes():
            for external in (self.call("google_calendar_events"), self.call("pesquisar_web", {"consulta": "test"})):
                for reverse in (False, True):
                    self.clean_turn()
                    calls = [self.call(name, copy.deepcopy(args)), external]
                    if reverse:
                        calls.reverse()
                    results = await self.app._handle_pipeline_tools(calls)
                    self.assertTrue(all(not row["result"]["ok"] for row in results))
                    self.assertTrue(all("Não combine" in row["result"]["erro"] for row in results))
                    self.confirm.assert_not_awaited()
                    self.assert_no_dispatch()

    async def test_old_readonly_or_missing_authorization_never_reaches_mutation_transport(self):
        # Use the real connector boundary after the real App approval. Only
        # credential lookup is replaced; no token file/DPAPI/network is consulted.
        transport = Mock(side_effect=AssertionError("No transport without write authorization"))
        self.google.side_effect = lambda name, args, **kw: GooglePersonalConnector.execute_tool(
            self.app.personal_connectors, name, args, **kw)
        for error in ("Somente leitura: autorize escopos de escrita", "Conta não conectada"):
            for name, args in self.writes():
                with self.subTest(error=error, name=name):
                    self.clean_turn()
                    with patch.object(self.app.personal_connectors, "_credentials", side_effect=ConnectorError(error)) as credentials, patch.object(self.app.personal_connectors, "_mutation_transport", transport):
                        result = await self.execute(self.call(name, copy.deepcopy(args)))
                    self.assertFalse(result["ok"])
                    service = "calendar" if name.startswith("google_calendar_") else "gmail"
                    credentials.assert_called_once_with(service, write=True)
                    transport.assert_not_called()

    async def test_ambiguous_mutation_receipt_is_failure_tainted_and_never_retried(self):
        self.google.side_effect = MutationOutcomeUnknown("synthetic uncertain dispatch")
        name, args = self.writes()[3]
        result = await self.execute(self.call(name, args))
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["automatic_retry"])
        self.google.assert_called_once()
        self.app._record_pipeline_metric.assert_called_with("tool_call", tool_name=name, success=False,
            latency_ms=unittest.mock.ANY, status="unknown")
        self.turn("Try again")
        self.assertFalse((await self.execute(self.call(name, args)))["ok"])
        self.assertEqual(self.google.call_count, 1)
        self.assertFalse(receipt({"status": "unknown"})["ok"])


class PushToTalkAppTests(unittest.TestCase):
    def setUp(self):
        self.app = app = App.__new__(App)
        app.closed = False
        app._ptt_mode = app._ptt_held = False
        app.conversation = True
        app.rearm_epoch = 7
        app.wake = SimpleNamespace(stop=Mock())
        app.speaker = SimpleNamespace(stop=Mock())
        app.live_active = False
        app.live = SimpleNamespace(set_ptt=Mock())
        app.conversation_mode = fixtures.Value(CONVERSATION_MODES[2])
        app._pipeline_running = True
        app._pipeline_working = False
        app._pipeline_runtime = SimpleNamespace(ready=threading.Event(), interrupt_turn=Mock())
        app._pipeline_runtime.ready.set()
        app.recording = False
        app.voice_state = 'listening'
        app.busy = False
        app.voice = SimpleNamespace(record=Mock(return_value="voice-job"), finish=Mock(return_value=True))
        app.audio_preference = 5
        app.silence_seconds = fixtures.Value(1.25)
        app.mic_button = Mock()
        app.status = Mock()
        app.start_local_pipeline = Mock()

    def test_local_toggle_release_keeps_capture_second_press_sends_no_auto_rearm(self):
        app = self.app
        app._ptt_press()
        self.assertTrue(app._ptt_mode)
        self.assertTrue(app._ptt_held)
        self.assertFalse(app.conversation)
        self.assertEqual(app.rearm_epoch, 8)
        app.voice.record.assert_called_once_with(5, silence_seconds=1.25, hold_mode=True)
        app._ptt_press()
        app.voice.record.assert_called_once()
        app._ptt_release()
        self.assertTrue(app._ptt_held)
        app.voice.finish.assert_not_called()
        app.voice_state = 'listening'  # fake recorder has opened the microphone
        app._ptt_press()
        self.assertFalse(app._ptt_held)
        app.voice.finish.assert_called_once()
        app.recording = False  # simulate capture completion / response completion
        app._start_pipeline_audio_capture()
        app.voice.record.assert_called_once()  # release must not reopen mic

    def test_release_before_local_runtime_ready_preserves_toggle_capture_request(self):
        app = self.app
        app._pipeline_running = False
        app._pipeline_runtime.ready.clear()
        app._ptt_press()
        app.start_local_pipeline.assert_called_once()
        app._ptt_release()
        app._pipeline_running = True
        app._pipeline_runtime.ready.set()
        app._start_pipeline_audio_capture()
        app.voice.record.assert_called_once()
        app.voice.finish.assert_not_called()

    def test_toggle_until_ready_starts_once_and_second_press_finishes(self):
        app = self.app
        app._pipeline_runtime.ready.clear()
        app._ptt_press()
        app.voice.record.assert_not_called()
        app._pipeline_runtime.ready.set()
        app._start_pipeline_audio_capture()
        app._start_pipeline_audio_capture()
        app.voice.record.assert_called_once()
        app._ptt_release()
        app.voice.finish.assert_not_called()
        app.voice_state = 'listening'  # fake recorder has opened the microphone
        app._ptt_press()
        app.voice.finish.assert_called_once()

    def test_working_or_existing_recording_blocks_second_capture(self):
        app = self.app
        for recording, working in ((False, True), (True, False)):
            app._ptt_held = False
            app.recording = recording
            app._pipeline_working = working
            app._ptt_press()
        app.voice.record.assert_not_called()

    def test_closed_app_and_live_edges_do_not_start_local_microphone(self):
        app = self.app
        app.closed = True
        app._ptt_press()
        self.assertFalse(app._ptt_held)
        app.wake.stop.assert_not_called()
        app.closed = False
        app.live_active = True
        app._ptt_press()
        app.live.set_ptt.assert_called_once_with(True, held=True)
        app._ptt_release()
        self.assertEqual(app.live.set_ptt.call_count, 1)
        app._ptt_press()
        self.assertEqual(app.live.set_ptt.call_args.args, (True,))
        self.assertEqual(app.live.set_ptt.call_args.kwargs, {"held": False})
        app.voice.record.assert_not_called()
        app.voice.finish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
