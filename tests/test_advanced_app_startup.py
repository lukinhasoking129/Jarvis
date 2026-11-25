"""Actual App/Tk host wiring, isolated stores and fake transport/audio boundaries.

No model discovery/inference, sockets, physical devices, tray or private config.
Service validation tests live elsewhere; this exercises the App callers and teardown.
"""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
import gc
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import assistente
from model_profiles import save_profile


class CapturedRuntime:
    """Transport boundary only: no event loop, provider import or device access."""
    def __init__(self, config, system_prompt, tools, events, **options):
        self.config = config
        self.system_prompt = system_prompt
        self.tools = deepcopy(tools)
        self.events = events
        self.options = options
        self.stop_event = threading.Event()
        self.playback_stop_event = threading.Event()
        self.ready = threading.Event()
        self.history = [{"role": "user", "text": "Synthetic previous question"},
                        {"role": "model", "text": "Synthetic previous answer"}]

    def run(self):
        self.ready.set()

    def stop(self):
        self.stop_event.set()
        self.playback_stop_event.set()
        self.ready.clear()

    def history_snapshot(self):
        return deepcopy(self.history)


class AdvancedAppStartupTests(unittest.TestCase):
    @contextmanager
    def host(self, *, profile=None, invalid_profile=False, audio=None):
        owner = threading.get_ident()
        with tempfile.TemporaryDirectory(prefix="jarvis-advanced-app-") as directory, ExitStack() as stack:
            folder = Path(directory)
            stack.enter_context(patch.object(assistente, "DATA_DIR", folder))
            # registry has a legacy import-time cache mkdir: isolate that too.
            stack.enter_context(patch.object(Path, "home", return_value=folder))
            stack.enter_context(patch.dict(os.environ, {
                "GOOGLE_CLOUD_PROJECT": "", "GEMINI_API_KEY": "", "VERTEX_API_KEY": "",
                "JARVIS_TEST_MODEL_TOKEN": "synthetic-runtime-token"}))
            if profile is not None:
                save_profile(folder / "modelo.json", profile)
            if invalid_profile:
                (folder / "modelo.json").write_text("invalid profile", encoding="utf-8")
            if audio is not None:
                (folder / "audio.json").write_text(json.dumps(audio), encoding="utf-8")
            for name in ("ensure_tray", "refresh_wake_listener", "_start_background_warmup"):
                stack.enter_context(patch.object(assistente.App, name))
            for name in ("Speaker", "VoiceInput", "WakeWordEngine", "GlobalHotkey"):
                stack.enter_context(patch.object(assistente, name))
            stack.enter_context(patch.object(assistente, "input_devices", side_effect=AssertionError("No input enumeration")))
            stack.enter_context(patch("device_audio._backend", side_effect=AssertionError("No physical audio")))
            stack.enter_context(patch("voice_policy.discover_piper_voices", return_value=()))
            stack.enter_context(patch.object(socket, "create_connection", side_effect=AssertionError("No sockets")))
            stack.enter_context(patch.object(socket.socket, "connect", side_effect=AssertionError("No sockets")))
            stack.enter_context(patch.object(socket, "getaddrinfo", side_effect=AssertionError("No DNS")))
            unraisable = stack.enter_context(patch.object(sys, "unraisablehook"))
            confirmation = stack.enter_context(patch.object(assistente.messagebox, "askyesno", return_value=False))
            for name in ("showinfo", "showerror", "showwarning"):
                stack.enter_context(patch.object(assistente.messagebox, name))
            runtimes = []
            def construct_runtime(*args, **kwargs):
                runtime = CapturedRuntime(*args, **kwargs)
                runtimes.append(runtime)
                return runtime
            stack.enter_context(patch("local_runtime.LocalPipelineRuntime", side_effect=construct_runtime))
            root = tk.Tk()
            root.withdraw()
            callbacks = []
            root.report_callback_exception = lambda *args: callbacks.append(args)
            app = assistente.App.__new__(assistente.App)
            initialized = False
            try:
                app.__init__(root)
                initialized = True
                # Ensure night_study.drain_events() returns an iterable (empty list)
                # to avoid 'Mock' object is not iterable errors in tests.
                if hasattr(app, "night_study") and app.night_study is not None:
                    stack.enter_context(patch.object(app.night_study, "drain_events", return_value=[]))
                root.withdraw()
                self.assertEqual(app.data_dir, folder)
                self.assertEqual(app.memory.path.parent, folder)
                self.assertTrue(app.chat.winfo_exists())
                self.assertTrue(app.prompt.winfo_exists())
                yield SimpleNamespace(app=app, root=root, folder=folder,
                                      runtimes=runtimes, confirmation=confirmation)
            finally:
                self.assertEqual(threading.get_ident(), owner)
                if initialized:
                    workspace = app.workspace
                    app.close()
                    for worker in (workspace._reader, workspace._detail_reader, app.pipeline_thread):
                        if worker is not None:
                            worker.join(timeout=3)
                            self.assertFalse(worker.is_alive(), "App worker outlived owner teardown")
                    self.assertFalse(app.jobs._thread.is_alive())
                    self.assertEqual(root.tk.splitlist(root.tk.call("after", "info")), ())
                else:
                    if hasattr(app, "jobs"):
                        app.jobs.close()
                    for callback_id in root.tk.splitlist(root.tk.call("after", "info")):
                        root.after_cancel(callback_id)
                    root.destroy()
                # Drop callback closures and Tcl variables on their owning thread.
                for runtime in runtimes:
                    runtime.options.clear()
                app.__dict__.clear()
                del app, root
                gc.collect()
                self.assertEqual(callbacks, [], "Tk reported callback exception")
                unraisable.assert_not_called()

    def start(self, host):
        host.app.start_local_pipeline()
        worker = host.app.pipeline_thread
        if worker is not None:
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive())
        return host.runtimes[-1] if host.runtimes else None

    @staticmethod
    def idle(app):
        app._pipeline_running = False
        app._pipeline_working = False
        app.busy = False

    def test_default_startup_is_local_without_implicit_plugins_journal_or_continuity(self):
        with self.host() as host:
            app = host.app
            self.assertEqual(app.model_profile["preset"], "ollama")
            self.assertFalse(app.model_profile["allow_cloud"])
            self.assertFalse(app.web_research_enabled.get())
            self.assertIsNone(app.undo_journal)
            self.assertIsNone(app.authorized_file_root)
            self.assertEqual(app.skill_plugins.declarations(), [])
            self.assertFalse(app._continuity_enabled)
            self.assertFalse((host.folder / "continuidade").exists())
            self.assertEqual(host.runtimes, [])
            host.confirmation.assert_not_called()

    def test_compatible_profile_reaches_runtime_with_selected_model_language_and_no_wrong_voice(self):
        profile = {"preset": "lmstudio", "model": "synthetic-compatible-model", "max_tokens": 321}
        with self.host(profile=profile, audio={"language": "en-US"}) as host:
            runtime = self.start(host)
            self.assertIsNotNone(runtime)
            self.assertEqual(runtime.config.llm_id, "llm:openai-compatible")
            self.assertEqual(runtime.config.llm_config["model"], "synthetic-compatible-model")
            self.assertEqual(runtime.config.llm_config["max_tokens"], 321)
            self.assertFalse(runtime.config.llm_config["trust_env"])
            self.assertFalse(runtime.config.llm_config["follow_redirects"])
            self.assertEqual(runtime.config.stt_config["language"], "en")
            self.assertIsNone(runtime.config.tts_id, "No installed matching voice must mean text-only")
            host.confirmation.assert_not_called()

    def test_selected_identity_and_tool_budget_are_in_actual_runtime_prompt(self):
        with self.host(profile={"preset": "llamacpp", "model": "identity-selected-model"}) as host:
            runtime = self.start(host)
            self.assertIsNotNone(runtime)
            self.assertIn("IDENTIDADE OPERACIONAL", runtime.system_prompt)
            self.assertIn("identity-selected-model", runtime.system_prompt)
            self.assertIn("llm:openai-compatible", runtime.system_prompt)
            names = [item["name"] for item in runtime.tools]
            self.assertEqual(len(names), len(set(names)))
            self.assertLessEqual(len(names), 64)
            self.assertLessEqual(sum(len(json.dumps(t, ensure_ascii=False)) for t in runtime.tools), 40000)
            self.assertIn("max_tools=64", runtime.system_prompt)

    def test_personal_read_works_with_actions_disabled_in_actual_frozen_policy(self):
        from session_policy import TurnContext
        with self.host() as host:
            host.app.local_actions_enabled.set(False)
            runtime = self.start(host)
            self.assertIsNotNone(runtime)
            policy = host.app._pipeline_session_policy
            decision = policy.decide('listar_tarefas', {}, TurnContext(policy.session_id, 'trusted-turn'))
            self.assertEqual(decision.action, 'permitir')
            self.assertNotIn('adicionar_tarefa', {tool['name'] for tool in runtime.tools})

    def test_corrupt_saved_profile_blocks_runtime_instead_of_default_fallback(self):
        with self.host(invalid_profile=True) as host:
            self.assertTrue(host.app.model_profile_error)
            self.assertIsNone(self.start(host))
            self.assertFalse(host.app._pipeline_running)
            self.assertIn("Perfil", host.app.status.get())
            self.assertEqual((host.folder / "modelo.json").read_text(encoding="utf-8"), "invalid profile")

    def test_remote_declined_never_constructs_runtime(self):
        profile = {"preset": "openai", "model": "synthetic-cloud-model", "allow_cloud": True,
                   "api_key_env": "JARVIS_TEST_MODEL_TOKEN"}
        with self.host(profile=profile) as host:
            self.assertIsNone(self.start(host))
            host.confirmation.assert_called_once()
            self.assertFalse(host.app._pipeline_running)
            self.assertNotIn("synthetic-runtime-token", (host.folder / "modelo.json").read_text(encoding="utf-8"))

    def test_remote_approved_has_correct_transport_no_private_tools_or_secret_in_prompt(self):
        profile = {"preset": "groq", "model": "synthetic-remote-selected", "allow_cloud": True,
                   "api_key_env": "JARVIS_TEST_MODEL_TOKEN"}
        with self.host(profile=profile) as host:
            host.confirmation.return_value = True
            runtime = self.start(host)
            self.assertIsNotNone(runtime)
            self.assertEqual(runtime.config.llm_id, "llm:openai-compatible")
            self.assertEqual(runtime.config.llm_config["api_key"], "synthetic-runtime-token")
            self.assertIn("synthetic-remote-selected", runtime.system_prompt)
            self.assertNotIn("synthetic-runtime-token", runtime.system_prompt)
            from capability_tools import private_reads
            names = {item["name"] for item in runtime.tools}
            self.assertFalse(names & private_reads())
            self.assertFalse(any(name.startswith(("google_", "skill_", "undo_")) for name in names))
            self.assertIn("remot", runtime.system_prompt.lower())

    def test_voice_device_identities_and_language_persist_through_actual_app(self):
        microphone = {"name": "Synthetic microphone", "hostapi": "MME"}
        speaker = {"name": "Synthetic headset", "hostapi": "WASAPI"}
        with self.host() as host:
            result = host.app.apply_voice_preferences(microphone, speaker, "es-MX")
            self.assertTrue(result["saved"])
            saved = json.loads((host.folder / "audio.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["device"], microphone)
            self.assertEqual(saved["output_device"], speaker)
            self.assertEqual(saved["language"], "es-MX")
        with self.host(audio=saved) as host:
            self.assertEqual(host.app.audio_preference, microphone)
            self.assertEqual(host.app.output_preference, speaker)
            self.assertEqual(host.app.language_preference, "es-MX")

    def test_invalid_or_unsaved_voice_preferences_leave_previous_selection_untouched(self):
        with self.host() as host:
            app = host.app
            app.save_audio_preferences()
            path = host.folder / "audio.json"
            before = path.read_bytes()
            previous = (deepcopy(app.audio_preference), deepcopy(app.output_preference),
                        app.language_preference)
            with self.assertRaises(ValueError):
                app.apply_voice_preferences({"name": "New mic", "hostapi": "MME"}, None,
                                            "invalid_language_tag_for_test")
            self.assertEqual((app.audio_preference, app.output_preference,
                              app.language_preference), previous)
            self.assertEqual(path.read_bytes(), before)
            with patch.object(app, "save_audio_preferences", return_value=False):
                with self.assertRaises(OSError):
                    app.apply_voice_preferences(None, {"name": "New output", "hostapi": "MME"}, "en-US")
            self.assertEqual((app.audio_preference, app.output_preference,
                              app.language_preference), previous)
            self.assertEqual(path.read_bytes(), before)

    def test_continuity_is_opt_in_then_saves_and_prepares_only_text_without_starting_runtime(self):
        with self.host() as host:
            app = host.app
            with self.assertRaises(ValueError):
                app.save_conversation_checkpoint()
            app.set_continuity_enabled(True)
            runtime = self.start(host)
            self.assertIsNotNone(runtime)
            receipt = app.save_conversation_checkpoint()
            sessions = app.continuity_store.list_sessions()
            self.assertEqual(len(sessions), 1)
            session_id = sessions[0]["session_id"]
            self.assertEqual(receipt["session_id"], session_id)
            self.idle(app)
            result = app.restore_conversation_checkpoint(session_id)
            self.assertFalse(result["network_started"])
            self.assertEqual(result["prepared_messages"], 2)
            self.assertEqual(app._pending_history, runtime.history)
            self.assertTrue(app._pending_history_private)
            self.assertEqual(len(host.runtimes), 1)
            restarted = self.start(host)
            self.assertEqual(restarted.options["initial_history"], runtime.history)
            self.assertTrue(app._pipeline_private_data)
            self.assertIs(restarted.config.engine_config["context_provider"].__self__, app)
            app._pipeline_context_for_turn("Synthetic direct user question")
            self.assertTrue(app._local_assistant.research_started)
            with patch.object(app._local_assistant.learning, "propose",
                              side_effect=AssertionError("Historical text cannot authorize learning")) as propose:
                denied = app._local_assistant.execute("propor_aprendizado", {
                    "tipo": "preferencia", "titulo": "Synthetic", "conteudo": "Synthetic preference",
                    "evidencia": "Synthetic direct user question"})
                self.assertFalse(denied["ok"])
                propose.assert_not_called()

    def test_changed_model_checkpoint_requires_explicit_migration_not_source_selfcomparison(self):
        with self.host() as host:
            app = host.app
            app.set_continuity_enabled(True)
            self.start(host)
            app.save_conversation_checkpoint()
            session_id = app.continuity_store.list_sessions()[0]["session_id"]
            self.idle(app)
            app.apply_model_profile({"preset": "ollama", "model": "different-local-model"})
            with self.assertRaises((ValueError, RuntimeError)):
                app.restore_conversation_checkpoint(session_id)
            self.assertEqual(app._pending_history, [])
            self.assertEqual(len(host.runtimes), 1)

    def test_changed_security_checkpoint_requires_policy_restore_not_implicit_migration(self):
        with self.host() as host:
            app = host.app
            app.set_continuity_enabled(True)
            self.start(host)
            app.save_conversation_checkpoint()
            session_id = app.continuity_store.list_sessions()[0]["session_id"]
            self.idle(app)
            app.local_actions_enabled.set(not app.local_actions_enabled.get())
            with self.assertRaises((ValueError, RuntimeError)):
                app.restore_conversation_checkpoint(session_id)
            self.assertEqual(app._pending_history, [])
            self.assertEqual(len(host.runtimes), 1)

    def test_pending_approval_is_registered_by_call_id_and_revoked_before_execution(self):
        with self.host() as host:
            app = host.app
            runtime = self.start(host)
            self.assertIsNotNone(runtime)

            class PausedSleep:
                def __await__(self):
                    yield "confirmation-wait"

            # Drive this single coroutine without a real event loop: Windows
            # ProactorEventLoop itself opens a socketpair, forbidden in this fixture.
            coroutine = app._confirm_pipeline_request(
                "synthetic_write", {"text": "not executed"}, "Synthetic confirmation")
            try:
                with patch("asyncio.sleep", new=lambda _delay: PausedSleep()):
                    self.assertEqual(coroutine.send(None), "confirmation-wait")
                    kind, pending = runtime.events.get_nowait()
                    self.assertEqual(kind, "action_request")
                    self.assertIs(app._pending_local_approvals[pending.call_id], pending)
                    app._revoke_local_approvals()
                    with self.assertRaises(StopIteration) as completion:
                        coroutine.send(None)
                    self.assertFalse(completion.exception.value)
                    self.assertTrue(pending.done.is_set())
                    self.assertFalse(pending.approved)
                    self.assertEqual(app._pending_local_approvals, {})
            finally:
                coroutine.close()

    def test_pending_local_history_cannot_silently_transfer_to_remote_selection(self):
        with self.host() as host:
            app = host.app
            app._pending_history = [{"role": "user", "text": "synthetic local-private question"},
                                    {"role": "model", "text": "synthetic local-private answer"}]
            app._pending_history_private = True
            app.apply_model_profile({"preset": "openai", "model": "remote", "allow_cloud": True,
                                     "api_key_env": "JARVIS_TEST_MODEL_TOKEN"})
            host.confirmation.return_value = True
            # Generic cloud session approval must NOT authorize saved private history migration.
            self.assertIsNone(self.start(host))
            self.assertFalse(app._pipeline_running)
            self.assertEqual(len(app._pending_history), 2)


if __name__ == "__main__":
    unittest.main()
