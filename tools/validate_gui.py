"""Optional real Tk/App + Ollama text smoke check, with no audio or cloud.

Run from the project with its existing environment::

    .venv\\Scripts\\python.exe -B tools\\validate_gui.py

Requires an interactive Tk-capable Windows session, running local Ollama with
qwen2.5:7b already installed, and the already-cached Whisper base model (the real
App warms STT even for text). Nothing is installed or downloaded. The window is
withdrawn: this checks widgets/callbacks/state, not visual layout, microphone,
speaker, tray, hotkeys, wake detection, STT accuracy, TTS, or cloud access.

App data/preferences and provider fingerprint caches live in a TemporaryDirectory.
Only hardware/OS entry points are replaced; App.send, App.poll, runtime/provider
construction, model responses and shutdown are real. A process-local audit hook
rejects non-loopback Python socket.connect/connect_ex/DNS calls, not an OS
sandbox. Windows native overlapped ConnectEx may bypass those audit events, so
socket_destinations is partial, not proof of exhaustive network isolation. The
separate Ollama service is also outside that guard. The 180-second scenario
deadline is followed, on failure, by at most 10 seconds of worker-join cleanup.
"""
from __future__ import annotations

import argparse
import copy
from contextlib import ExitStack
from dataclasses import replace
import datetime as dt
import hashlib
import importlib
import inspect
import ipaddress
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "VALIDACAO_GUI.json"
SOURCE_FILES = (
    "tools/validate_gui.py", "assistente.py", "cinematic_ui.py", "local_runtime.py",
    "session_policy.py", "local_assistant.py", "learning.py", "memory.py",
    "knowledge.py", "personality.py", "job_supervisor.py", "sqlite_storage.py",
    "local_providers/base.py", "local_providers/registry.py",
    "local_providers/llm_openai.py", "local_providers/stt_whisper.py",
    "local_providers/engine_pipeline.py",
)
PROMPTS = (
    "Qual é o código do projeto Nebulosa na minha memória? Responda só o código.",
    "Quanto é dois mais dois? Responda com uma frase curta.",
)


def source_hashes():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in SOURCE_FILES}


def prior_report_summary():
    """Keep historical measurements separate from this current-source attempt."""
    if not OUTPUT.exists():
        return None
    previous = json.loads(OUTPUT.read_text(encoding="utf-8"))
    return {"status": previous.get("status"), "total_seconds": previous.get("total_seconds"),
            "startup_seconds": previous.get("startup_seconds"),
            "turn_seconds": [item.get("seconds") for item in previous.get("turns", [])],
            "source_hashes_recorded": bool(previous.get("source_sha256")),
            "scope": ("Historical two-turn hidden real Tk/App/Ollama smoke check; "
                      "not a current-source pass or visual/hardware/cloud test.")}


def require(condition, message):
    """Do not let python -O silently remove validation assertions."""
    if not condition:
        raise AssertionError(message)


class LoopbackAudit:
    """Observe Python socket calls, not native Windows overlapped ConnectEx."""

    def __init__(self):
        self.destinations = set()
        self.denied = []
        self.lock = threading.Lock()

    @staticmethod
    def is_loopback(host):
        if isinstance(host, bytes):
            host = host.decode("ascii")
        if str(host).lower().rstrip(".") == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def __call__(self, event, args):
        if event == "socket.connect":
            sock, address = args
            if sock.family not in (socket.AF_INET, socket.AF_INET6):
                return
            host = address[0]
            if self.is_loopback(host):
                with self.lock:
                    self.destinations.add(f"{host}:{address[1]}")
                return
        elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
            host = args[0]
            if self.is_loopback(host):
                return
        else:
            return
        with self.lock:
            self.denied.append(f"{event}: {host}")
        raise RuntimeError(f"Non-loopback networking denied during GUI validation: {host}")


def noop(*_args, **_kwargs):
    """Deliberately disable a hardware/OS integration, not a GUI/backend path."""


class GuiScenario:
    def __init__(self, root, app, assistente, report, started, timeout):
        self.root = root
        self.app = app
        self.assistente = assistente
        self.report = report
        self.started = started
        self.deadline = started + timeout
        self.stage = "startup"
        self.turn_index = 0
        self.turn_started = None
        self.chat_start = None
        self.finished = False
        self.success = False
        self.worker = None
        self.stop_started = None
        self.errors = []
        root.report_callback_exception = self.callback_exception

    def callback_exception(self, exc_type, exc_value, exc_traceback):
        self.errors.append("".join(traceback.format_exception(exc_type, exc_value, exc_traceback)))
        self.finish(False)

    def finish(self, success):
        if self.finished:
            return
        self.finished = True
        self.success = success
        runtime = self.app._pipeline_runtime
        if runtime is not None:
            runtime.stop()
        # Never join or destroy Tk from an in-flight Tk callback. Cleanup follows
        # mainloop, after runtime cancellation has been requested.
        self.root.quit()

    def begin(self):
        self.app.conversation_mode.set(self.assistente.CONVERSATION_MODES[2])
        self.app.start_local_pipeline()
        self.worker = self.app.pipeline_thread
        require(self.worker is not None, "App did not create a local worker")
        require(self.app._pipeline_runtime.config.llm_id == "llm:ollama", "Wrong LLM provider")
        require(self.app._pipeline_runtime.config.llm_config["model"] == "qwen2.5:7b", "Wrong model")
        require(self.app._pipeline_runtime.config.tts_id is None, "Speech was not disabled")
        names = {tool["name"] for tool in self.app._pipeline_runtime.tools}
        require(names == {"consultar_memoria", "buscar_conhecimento_local", "propor_aprendizado"},
                "Only local memory/knowledge/learning tools should be exposed; no OS or web")
        runtime = self.app._pipeline_runtime
        expected_llm = {"model": "qwen2.5:7b", "native_api": True, "num_ctx": 4096,
                        "num_thread": 4, "num_gpu": 0, "keep_alive": "2m", "timeout": 120.0}
        for key, expected in expected_llm.items():
            require(runtime.config.llm_config.get(key) == expected, f"Changed Ollama budget: {key}")
        expected_engine = {"max_turn_tokens": 256, "max_history_turns": 4,
                           "max_history_chars": 12000, "max_tool_rounds": 3,
                           "max_tool_calls": 8, "max_tool_result_chars": 3500,
                           "max_input_chars": 6000, "turn_timeout_seconds": 180}
        for key, expected in expected_engine.items():
            require(runtime.config.engine_config.get(key) == expected, f"Changed engine budget: {key}")
        require(runtime.config.stt_id == "stt:whisper" and
                runtime.config.stt_config == {"language": "pt", "device": "cpu", "compute_type": "int8"},
                "Real cached CPU/int8 Whisper profile changed")
        policy = self.app._pipeline_session_policy
        assistant = self.app._local_assistant
        require(policy.session_id == assistant.session_id and policy.memory_enabled and policy.knowledge_enabled,
                "App common policy lost actual assistant provenance or memory/knowledge capability")
        require(not policy.actions_enabled and policy.max_calls == 8 and policy.max_proposals == 2,
                "App common policy permissions/budgets changed")
        require(names.intersection(policy.memory_tools) == {"consultar_memoria", "propor_aprendizado"}
                and names.intersection(policy.knowledge_tools) == {"buscar_conhecimento_local"},
                "App tools are not classified in the actual SessionPolicy")
        from session_policy import TurnContext
        evidence = "Prefiro respostas curtas."
        snapshot = TurnContext(assistant.session_id, "gui-policy-probe", user_text=evidence)
        good = {"tipo": "preferencia", "titulo": "Teste de política",
                "conteudo": evidence, "evidencia": evidence}
        def call(args):
            return {"name": "propor_aprendizado", "args": args}
        before = assistant.learning.pending()
        for label, calls, effective in (
                ("whole_batch_domain_refusal", [call(good), call(dict(good, tipo="rotina"))], policy),
                ("literal_current_user_refusal", [call(dict(good, evidencia=evidence.upper()))], policy),
                ("memory_disabled_refusal", [call(good)], replace(policy, memory_enabled=False)),
                ("knowledge_disabled_refusal", [{"name": "buscar_conhecimento_local", "args": {"consulta": "Aurora"}}],
                 replace(policy, knowledge_enabled=False))):
            original = copy.deepcopy(calls)
            decision = effective.preflight_batch(calls, snapshot)
            require(not decision.allowed and decision.context == snapshot and calls == original,
                    f"Actual App policy failed synthetic probe: {label}")
            self.report["synthetic_policy_probes"].append({"name": label, "allowed": False,
                                                           "reason": decision.reason})
        require(assistant.learning.pending() == before, "Synthetic policy probes changed learning inbox")
        self.report["resource_options"] = dict(expected_llm)
        self.report["engine_limits"] = dict(expected_engine)
        self.report["whisper_profile"] = dict(runtime.config.stt_config)
        self.report["common_policy_classification_verified"] = True
        self.report["assistant_session_id"] = assistant.session_id
        self.report["policy_session_id"] = policy.session_id
        self.root.after(50, self.tick)

    def preserve_modes_before_send(self):
        """Actual live idle runtime identity, not a second model or inert fixture."""
        runtime = self.app._pipeline_runtime
        handle = runtime.session
        require(handle is not None and handle.on_close is not None, "Runtime has no engine-owned session")
        # Observe the existing engine's session through the send closure; no callback
        # replacement, private mutation, extra session or model call is performed.
        pipeline = inspect.getclosurevars(handle.send_text).nonlocals.get("session")
        require(pipeline is not None, "Could not observe the real idle pipeline conversation")
        conversation = pipeline._conversation
        identity = (self.root, self.app, runtime, runtime.loop, runtime.task, handle, pipeline,
                    conversation, self.worker, self.app._local_assistant,
                    self.app._pipeline_session_policy, self.app._pipeline_turn,
                    self.app.history, self.app.chat, self.app.prompt)
        baseline_history = copy.deepcopy(self.app.history)
        baseline_conversation = repr(conversation)
        baseline_chat = self.app.chat.get("1.0", "end-1c")
        baseline_prompt = self.app.prompt.get("1.0", "end-1c")
        baseline_turn = (self.app._local_assistant.session_id, self.app._local_assistant.turn_id,
                         self.app._local_assistant.user_text)
        require(self.root.state() == "withdrawn", "Window became visible before mode checks")
        transitions = []
        for mode in ("central", "compacto", "painel"):
            self.app.workspace.set_mode(mode)
            self.root.update_idletasks()
            current = (self.root, self.app, self.app._pipeline_runtime, runtime.loop, runtime.task,
                       runtime.session, pipeline, pipeline._conversation, self.app.pipeline_thread,
                       self.app._local_assistant, self.app._pipeline_session_policy, self.app._pipeline_turn,
                       self.app.history, self.app.chat, self.app.prompt)
            require(all(old is new for old, new in zip(identity, current)),
                    f"Mode {mode} replaced runtime/session/history/widget identity")
            require(self.root.state() == "withdrawn", f"Mode {mode} deiconified hidden App")
            require(self.app.history == baseline_history and repr(pipeline._conversation) == baseline_conversation,
                    f"Mode {mode} changed conversation contents")
            require(self.app.chat.get("1.0", "end-1c") == baseline_chat and
                    self.app.prompt.get("1.0", "end-1c") == baseline_prompt,
                    f"Mode {mode} changed chat or draft")
            require((self.app._local_assistant.session_id, self.app._local_assistant.turn_id,
                     self.app._local_assistant.user_text) == baseline_turn,
                    f"Mode {mode} changed trusted turn provenance")
            self.idle_text_controls()
            transitions.append({"mode": mode, "hidden": True, "identities_and_content_preserved": True})
        self.report["mode_transition_checks"].append({
            "before_send": self.turn_index + 1, "transitions": transitions,
            "pipeline_session_id": handle.session_id,
            "assistant_session_id": baseline_turn[0], "assistant_turn_id_before_send": baseline_turn[1],
            "runtime_identity": id(runtime), "worker_identity": id(self.worker),
            "pipeline_conversation_identity": id(conversation), "app_history_identity": id(self.app.history),
            "chat_identity": id(self.app.chat), "prompt_identity": id(self.app.prompt)})

    def idle_text_controls(self):
        require(self.app._pipeline_running, "Pipeline unexpectedly stopped")
        require(not self.app._pipeline_working, "Generation is still in progress")
        require(str(self.app.send_button.cget("state")) == "normal", "Idle send button is disabled")
        require(str(self.app.mode_box.cget("state")) == "disabled", "Mode must remain locked during session")
        require(not self.app.recording and self.app.voice.job is None, "Microphone capture unexpectedly started")
        require(self.app.speaker.proc is None, "Speaker process unexpectedly started")
        require(not self.app.request_inflight and not self.app.live_active, "Unexpected cloud request/session")

    def send_next(self):
        self.idle_text_controls()
        self.chat_start = self.app.chat.index("end-1c")
        self.app.prompt.insert("1.0", PROMPTS[self.turn_index])
        self.preserve_modes_before_send()
        self.turn_started = time.monotonic()
        # Invoke the real ttk button command: this exercises App.send, prompt
        # clearing, user transcript insertion, submit, and busy controls.
        self.app.send_button.invoke()
        require(not self.app.prompt.get("1.0", "end").strip(), "Accepted prompt was not cleared")
        require(self.app._pipeline_working, "Send did not enter working state")
        require(str(self.app.send_button.cget("state")) == "disabled", "Send must disable during generation")
        self.stage = "response"
        print(f"GUI: submitted text turn {self.turn_index + 1}", flush=True)

    def tick(self):
        if self.finished:
            return
        require(time.monotonic() < self.deadline, f"GUI smoke timeout during {self.stage}")
        chat = self.app.chat.get("1.0", "end-1c")
        require("Erro do pipeline\n" not in chat, f"Local pipeline reported an error:\n{chat}")
        runtime = self.app._pipeline_runtime
        if self.stage == "startup":
            require(self.worker.is_alive(), f"Worker exited during startup:\n{chat}")
            if runtime.ready.is_set() and str(self.app.send_button.cget("state")) == "normal":
                self.report["startup_seconds"] = round(time.monotonic() - self.started, 3)
                print(f"GUI: real local model ready after {self.report['startup_seconds']}s", flush=True)
                self.send_next()
        elif self.stage == "response":
            require(self.worker.is_alive(), f"Worker exited during a turn:\n{chat}")
            if not self.app._pipeline_working:
                self.idle_text_controls()
                displayed = self.app.chat.get(self.chat_start, "end-1c")
                answer = self.app.last_answer.strip()
                require(answer, "Model response is empty")
                require(displayed.count("Jarvis local\n") == 1, "Expected one newly displayed model response")
                require(answer in displayed, "Model response is not present in actual chat widget")
                if self.turn_index == 0:
                    require("7429" in answer, "Real App failed to recall seeded local memory")
                    self.report["memory_recalled"] = True
                require(PROMPTS[self.turn_index] in displayed, "Submitted user text was not displayed")
                require(self.app._local_assistant.user_text == PROMPTS[self.turn_index] and
                        self.app._local_assistant.session_id == self.app._pipeline_session_policy.session_id,
                        "Actual App turn lost current trusted text/session provenance")
                self.report["turns"].append({
                    "prompt": PROMPTS[self.turn_index], "response": answer,
                    "seconds": round(time.monotonic() - self.turn_started, 3),
                    "displayed_in_chat": True, "idle_send_enabled": True,
                    "assistant_session_id": self.app._local_assistant.session_id,
                    "assistant_turn_id": self.app._local_assistant.turn_id,
                    "trusted_user_text_matches": self.app._local_assistant.user_text == PROMPTS[self.turn_index],
                    "app_policy_session_id": self.app._pipeline_session_policy.session_id,
                })
                print(f"GUI: turn {self.turn_index + 1} displayed: {answer}", flush=True)
                self.turn_index += 1
                if self.turn_index < len(PROMPTS):
                    self.send_next()
                else:
                    self.stop_started = time.monotonic()
                    self.app.stop_button.invoke()
                    require(runtime.stop_event.is_set(), "Stop button did not stop the runtime")
                    self.stage = "stopping"
        elif self.stage == "stopping":
            if not self.worker.is_alive() and not self.app.busy:
                require(not self.app._pipeline_running and not self.app._pipeline_working,
                        "Pipeline flags were not reset after shutdown")
                require(not runtime.ready.is_set(), "Stopped runtime still claims ready")
                require(runtime.loop is None and runtime.task is None and runtime.session is None,
                        "Worker-owned runtime resources were not released")
                require(str(self.app.mode_box.cget("state")) == "readonly", "Mode selector did not unlock")
                require(str(self.app.send_button.cget("state")) == "normal", "Send not enabled after shutdown")
                require(not self.app.recording, "Recording still active after shutdown")
                self.report["stop_seconds"] = round(time.monotonic() - self.stop_started, 3)
                self.report["stopped_worker_alive"] = False
                self.report["stopped_busy"] = False
                self.report["stopped_mode_box_state"] = "readonly"
                # Select the actual cloud-mode UI value, but do not invoke start
                # or send. No provider/authentication method is called.
                self.app.mode_box.current(1)
                require(self.app.conversation_mode.get() == self.assistente.CONVERSATION_MODES[1],
                        "Could not select cloud-mode UI after local shutdown")
                self.report["cloud_mode_ui_selected"] = self.app.conversation_mode.get()
                self.stage = "cloud_ui"
        elif self.stage == "cloud_ui":
            require(not self.app.request_inflight and not self.app.live_active and self.app.live.job is None,
                    "Selecting cloud-mode UI started a request")
            require(self.app.connection.credentials is None, "Cloud credentials were loaded")
            _, _, count = self.app.ledger.summary()
            require(count == 0, "A cloud request was entered in the usage ledger")
            require(not self.worker.is_alive() and not self.app.busy, "Stopped GUI became busy again")
            self.report["cloud_requests"] = 0
            self.finish(True)
            return
        self.root.after(50, self.tick)


def run(timeout=180.0):
    started = time.monotonic()
    sys.dont_write_bytecode = True
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    audit = LoopbackAudit()
    sys.addaudithook(audit)
    report = {
        "status": "failed", "python": sys.version.split()[0],
        "timeout_seconds": timeout, "model": "qwen2.5:7b", "turns": [],
        "real_tk_app": True, "real_model": True, "window_withdrawn": True,
        "visual_tested": False, "microphone_tested": False,
        "speaker_tested": False, "cloud_tested": False,
        "os_features_tested": False, "actions_enabled": False,
        "user_data_isolated": True, "errors": [],
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "attempts": 1, "budgets_expanded": False, "retry_performed": False,
        "mode_transition_checks": [], "synthetic_policy_probes": [],
        "scope": ("Real hidden Tk/App dispatcher, one LocalPipelineRuntime/session, native Ollama, cached "
                  "Whisper startup and actual Send/poll/Stop/close; two unchanged text prompts. "
                  "Idle real-runtime mode transitions check identity/content, not visible layout. "
                  "Policy rejection probes are synthetic and never execute tools or model turns. "
                  "Background scheduler shutdown only; no job inference/actions executed."),
        "source_hash_scope": "SHA256 of listed local route sources before/after, not model binaries or all imports.",
    }
    report["previous_report_summary"] = prior_report_summary()
    report["source_sha256"] = source_hashes()
    with tempfile.TemporaryDirectory(prefix="jarvis-gui-validation-") as directory, ExitStack() as stack:
        folder = Path(directory)
        stack.enter_context(patch.dict(os.environ, {
            "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1", "HF_TOKEN": "offline-validation-no-token",
            "LOCALAPPDATA": str(folder), "APPDATA": str(folder), "JARVIS_DATA_DIR": str(folder),
            "GOOGLE_CLOUD_PROJECT": "", "GOOGLE_APPLICATION_CREDENTIALS": "",
            "GEMINI_API_KEY": "", "VERTEX_API_KEY": "",
            # Ignore inherited proxy settings without ever reading their values.
            "HTTP_PROXY": "", "HTTPS_PROXY": "", "ALL_PROXY": "",
            "http_proxy": "", "https_proxy": "", "all_proxy": "", "NO_PROXY": "*",
        }))
        # registry creates its cache directory at import time. Redirect Path.home
        # only for that small import, preserving access to existing model caches
        # when the genuine Whisper provider later starts in the worker.
        with patch.object(Path, "home", return_value=folder):
            registry = importlib.import_module("local_providers.registry")
        cache_dir = folder / "provider_cache"
        cache_dir.mkdir()
        stack.enter_context(patch.object(registry, "_CACHE_DIR", cache_dir))
        stack.enter_context(patch.object(registry, "_CACHE_FILE", cache_dir / "fingerprints.json"))
        import tkinter as tk
        import assistente
        stack.enter_context(patch.object(assistente, "DATA_DIR", folder))
        for name in ("ensure_tray", "refresh_wake_listener", "check_reminders", "_start_pipeline_audio_capture"):
            stack.enter_context(patch.object(assistente.App, name, noop))
        for name in ("start", "stop"):
            stack.enter_context(patch.object(assistente.GlobalHotkey, name, noop))

        root = app = scenario = None
        try:
            root = tk.Tk()
            root.withdraw()
            # Catch construction-time scheduled Tk failures too, before Scenario
            # takes ownership of report_callback_exception.
            root.report_callback_exception = lambda kind, value, trace: report["errors"].append(
                "".join(traceback.format_exception(kind, value, trace)))
            app = assistente.App(root)
            root.withdraw()
            app.speak_enabled.set(False)
            app.memory_enabled.set(True)
            app.web_research_enabled.set(False)
            app.memory.upsert("projeto", "Nebulosa", "O código do projeto Nebulosa é 7429.")
            app.local_actions_enabled.set(False)
            app.local_wake_enabled.set(False)
            app.resident_enabled.set(False)
            require(root.state() == "withdrawn", "Smoke-test window must be hidden")
            require(app.ledger.path.parent == folder and app.memory.path.parent == folder,
                    "Application stores escaped the temporary directory")
            report["tk_version"] = str(root.tk.call("info", "patchlevel"))
            scenario = GuiScenario(root, app, assistente, report, started, timeout)
            root.after(0, scenario.begin)
            root.mainloop()
            report["errors"].extend(scenario.errors)
            require(scenario.finished and scenario.success, "GUI scenario did not complete successfully")
            require(not report["errors"], "Tk reported callback exceptions")
            require(not audit.denied, "Unexpected non-loopback network attempt")
            require(len(report["turns"]) == 2, "Both real-model turns must complete")
            report["status"] = "passed"
        except Exception:
            report["errors"].append(traceback.format_exc())
        finally:
            if app is not None:
                runtime = app._pipeline_runtime
                worker = app.pipeline_thread
                if runtime is not None:
                    runtime.stop()
                if worker is not None:
                    # mainloop has returned: joining here cannot block a Tk callback.
                    worker.join(timeout=10)
                    report["cleanup_worker_alive"] = worker.is_alive()
                    if worker.is_alive():
                        report["errors"].append("Local worker failed to stop within 10-second cleanup join")
                if app.request_inflight:
                    report["errors"].append("Unexpected cloud request flag during cleanup")
                    app.request_inflight = False  # Never permit a modal exit prompt.
                try:
                    app.close()
                    report["app_close_completed"] = True
                    supervisor = getattr(app, "jobs", None)
                    if supervisor is not None:
                        report["cleanup_job_supervisor_thread_alive"] = supervisor._thread.is_alive()
                        require(not supervisor._thread.is_alive(), "App close left the job-supervisor thread alive")
                    require(not root.tk.splitlist(root.tk.call("after", "info")),
                            "App close left scheduled Tk callbacks behind")
                    report["cleanup_tk_after_callbacks"] = 0
                except Exception:
                    report["errors"].append(traceback.format_exc())
            if root is not None:
                try:
                    if root.winfo_exists():
                        root.destroy()
                except tk.TclError:
                    pass  # App.close already destroyed the Tcl application.
    report["total_seconds"] = round(time.monotonic() - started, 3)
    report["socket_destinations"] = sorted(audit.destinations)
    report["denied_network_attempts"] = list(audit.denied)
    report["network_scope"] = (
        "Partial Python socket audit coverage only; native Windows overlapped ConnectEx may bypass events. "
        "No OS network sandbox; separate Ollama service not guarded."
    )
    report["source_sha256_after"] = source_hashes()
    report["source_files_changed_during_run"] = [
        name for name, digest in report["source_sha256"].items()
        if report["source_sha256_after"][name] != digest]
    if report["source_files_changed_during_run"]:
        report["errors"].append("Relevant listed source changed during this attempt")
    report["tk_callback_exceptions"] = len(scenario.errors) if scenario is not None else None
    if report["errors"]:
        report["status"] = "failed"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--timeout", type=float, default=180.0,
                        help="scenario timeout in seconds (default: 180; excludes bounded cleanup join)")
    args = parser.parse_args()
    if not 1 <= args.timeout <= 180:
        parser.error("--timeout must be between 1 and 180 seconds")
    report = run(args.timeout)
    report["evidence_source"] = "Generated and autosaved by this validator main(), not reconstructed from historical stdout."
    report["command"] = ".venv\\Scripts\\python.exe -B tools\\validate_gui.py"
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
