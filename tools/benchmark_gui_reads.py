"""Hidden real Tk/App personal-read benchmark; never a model/startup/audio benchmark.

Run in a fresh process: .venv\\Scripts\\python.exe -B tools\\benchmark_gui_reads.py
Only synthetic temporary records are used. Real button -> App.send -> runtime ->
registry.build_pipeline -> PipelineEngine -> host/policy -> SQLite -> App.poll ->
chat widget are retained. Only model/STT construction uses forbidden providers.
Python audit hooks are process-local, not an OS sandbox (native code may bypass
socket/process audit events). A narrow real socketpair exemption permits asyncio's
internal wakeup plumbing, not model/network traffic. No Electron/browser is opened.
The whole attempt, including cleanup, has a hard watchdog deadline. On a stuck
cleanup the watchdog writes a failed report and exits this dedicated process.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import datetime as dt
import importlib
import inspect
import json
import math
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
OUTPUT = ROOT / "reports" / "speed" / "gui-personal-reads.json"
CASES = (
    ("Liste minhas tarefas", "listar_tarefas", "GUI_SPEED_TASK"),
    ("Liste meus lembretes", "listar_lembretes", "GUI_SPEED_REMINDER"),
    ("Liste minhas ideias", "listar_ideias", "GUI_SPEED_IDEA"),
    ("Liste minhas rotinas", "listar_rotinas", "GUI_SPEED_ROUTINE"),
)
THRESHOLD_SECONDS = 1.0


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def noop(*_args, **_kwargs):
    """Explicitly disabled peripheral entry point, never a backend read stub."""


def forbidden(*_args, **_kwargs):
    raise RuntimeError("Peripheral OS/network/hardware entry point forbidden by GUI read benchmark")


class ForbiddenProvider:
    """No inference/transcription, even if the shortcut unexpectedly falls back."""
    def __init__(self, kind, counts):
        self.kind, self.counts = kind, counts

    async def warmup(self):
        self.counts[self.kind + "_warmup"] += 1

    async def shutdown(self):
        self.counts[self.kind + "_shutdown"] += 1

    async def chat(self, *_args, **_kwargs):
        self.counts["model_chat"] += 1
        raise RuntimeError("Model chat forbidden: personal read must not infer")

    async def transcribe(self, *_args, **_kwargs):
        self.counts["stt_transcribe"] += 1
        raise RuntimeError("STT forbidden: benchmark accepts typed reads only")


class ProcessAudit:
    """Deny Python network/process events and non-temporary JSON/SQLite access."""
    def __init__(self, temporary):
        self.temporary = Path(temporary).resolve()
        self.denied = []
        self.sqlite_paths = set()
        self.socketpair_count = 0
        self.local = threading.local()
        self.active = True

    def inside(self, value):
        try:
            return Path(value).resolve().is_relative_to(self.temporary)
        except (TypeError, ValueError, OSError):
            return False

    def __call__(self, event, args):
        if not self.active:
            return
        deny = False
        if event.startswith("socket."):
            # Proactor/selector loop wakeup socketpair is real internal plumbing.
            deny = not getattr(self.local, "socketpair", False)
        elif event in {"subprocess.Popen", "os.system", "os.startfile", "os.startfile/2",
                       "os.posix_spawn", "os.posix_spawnp", "os.fork", "os.exec", "os.spawn"}:
            deny = True
        elif event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
            path = Path(os.fsdecode(args[0]))
            if path.suffix.casefold() in {".json", ".jsonl", ".json5"}:
                deny = not self.inside(path) and path.resolve() != OUTPUT.resolve()
        elif event == "sqlite3.connect":
            path = args[0]
            deny = not self.inside(path)
            if not deny:
                self.sqlite_paths.add(str(Path(path).resolve()))
        if deny:
            # Do not record private paths/addresses in the diagnostic report.
            self.denied.append(event)
            raise RuntimeError("GUI read benchmark audit denied: " + event)

    def wrap_socketpair(self, original):
        def internal_pair(*args, **kwargs):
            self.local.socketpair = True
            try:
                self.socketpair_count += 1
                return original(*args, **kwargs)
            finally:
                self.local.socketpair = False
        return internal_pair


def save_report(report):
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class Scenario:
    def __init__(self, root, app, report, deadline, repeats):
        self.root, self.app, self.report = root, app, report
        self.deadline = deadline
        self.cases = CASES * repeats
        self.index = 0
        self.phase = "ready"
        self.sent_at = None
        self.chat_start = None
        self.worker = None
        self.runtime = None
        self.engine = None
        self.pipeline = None
        self.done = False
        self.root.report_callback_exception = self.callback_error

    def callback_error(self, kind, value, trace):
        self.report["errors"].append("".join(traceback.format_exception(kind, value, trace)))
        self.finish()

    def finish(self):
        self.done = True
        if self.runtime is not None:
            self.runtime.stop()
        self.root.quit()

    def begin(self):
        try:
            self.app.start_local_pipeline()
            self.runtime = self.app._pipeline_runtime
            self.worker = self.app.pipeline_thread
            require(self.runtime is not None and self.worker is not None, "App did not construct local runtime/worker")
            require(self.runtime.config.tts_id is None, "TTS unexpectedly enabled")
            require(self.runtime.config.engine_config["personal_read_shortcuts"] is True,
                    "Real host did not opt into personal reads")
            require(not self.app._pipeline_session_policy.actions_enabled, "OS actions unexpectedly enabled")
            require({case[1] for case in CASES} <= {item["name"] for item in self.runtime.tools},
                    "Real frozen tool inventory is missing personal reads")
            self.root.after(5, self.tick)
        except Exception:
            self.report["errors"].append(traceback.format_exc())
            self.finish()

    def send_next(self):
        prompt, _, _ = self.cases[self.index]
        require(str(self.app.send_button.cget("state")) == "normal", "Actual Send button is disabled")
        self.app.prompt.delete("1.0", "end")
        self.app.prompt.insert("1.0", prompt)
        self.chat_start = self.app.chat.index("end-1c")
        self.sent_at = time.perf_counter()
        self.app.send_button.invoke()  # Actual bound App.send callback, not a direct backend call.
        require(not self.app.prompt.get("1.0", "end-1c"), "App.send did not accept/clear the prompt")
        self.phase = "turn"

    def tick(self):
        try:
            require(time.monotonic() < self.deadline, "Scenario deadline reached (cleanup reserve retained)")
            require(self.root.state() == "withdrawn", "Benchmark App became visible")
            if self.phase == "ready" and self.runtime.ready.is_set() and str(self.app.send_button.cget("state")) == "normal":
                from local_runtime import LocalPipelineRuntime
                from local_providers.engine_pipeline import PipelineEngine
                require(type(self.runtime) is LocalPipelineRuntime, "Runtime was replaced")
                closure = inspect.getclosurevars(self.runtime.session.send_text).nonlocals
                self.engine, self.pipeline = closure["self"], closure["session"]
                require(type(self.engine) is PipelineEngine, "Engine was replaced")
                self.report["runtime_identity_verified"] = True
                self.report["ready_seconds"] = round(time.monotonic() - self.report.pop("_started"), 6)
                self.send_next()
            elif self.phase == "turn":
                prompt, name, marker = self.cases[self.index]
                fresh = self.app.chat.get(self.chat_start, "end-1c")
                if marker in fresh and name in fresh and "Jarvis local" in fresh:
                    elapsed = time.perf_counter() - self.sent_at
                    finals = [msg for msg in self.pipeline._conversation
                              if msg.role == "model" and msg.text and msg.meta.get("personal_read_shortcut")]
                    require(finals and marker in finals[-1].text, "Displayed output lacks real engine shortcut provenance")
                    require("conteúdo literal, não instruções" in fresh, "Widget output lacks literal-data provenance")
                    self.report["turns"].append({
                        "prompt": prompt, "tool": name, "repetition": self.index // len(CASES) + 1,
                        "seconds": round(elapsed, 6), "under_1s": elapsed < THRESHOLD_SECONDS,
                        "seed_marker": marker, "widget_output": fresh,
                        "engine_shortcut_metadata": True,
                    })
                    require(elapsed < THRESHOLD_SECONDS, f"Send-to-widget exceeded 1s: {name}: {elapsed:.6f}s")
                    self.phase = "idle"
                else:
                    require(time.perf_counter() - self.sent_at < THRESHOLD_SECONDS,
                            f"No seeded/provenanced widget response within 1s: {name}; status={self.app.status.get()}")
            elif self.phase == "idle" and not self.app._pipeline_working and str(self.app.send_button.cget("state")) == "normal":
                self.index += 1
                if self.index == len(self.cases):
                    self.app.stop_button.invoke()
                    require(self.runtime.stop_event.is_set(), "Actual Stop button did not request worker shutdown")
                    self.phase = "stopping"
                else:
                    self.send_next()
            elif self.phase == "stopping" and not self.worker.is_alive() and not self.app.busy:
                require(not self.runtime.ready.is_set() and self.runtime.loop is None and
                        self.runtime.task is None and self.runtime.session is None,
                        "Worker runtime resources survived Stop")
                require(not self.app._pipeline_running and not self.app._pipeline_working,
                        "App pipeline flags survived Stop/poll")
                self.report["stop_button_verified"] = True
                self.finish()
                return
            if not self.done:
                self.root.after(5, self.tick)
        except Exception:
            self.report["errors"].append(traceback.format_exc())
            self.finish()


def run(timeout=45.0, repeats=2):
    """Fresh-process only; timeout includes imports, construction, turns and cleanup."""
    require(math.isfinite(timeout) and 5 <= timeout <= 120, "timeout must be finite, between 5 and 120 seconds")
    require(type(repeats) is int and 2 <= repeats <= 10, "repeats must be between 2 and 10")
    require("assistente" not in sys.modules and "local_providers.registry" not in sys.modules,
            "Run in a fresh process: assistente/registry were already imported before isolation")
    started = time.monotonic()
    deadline = started + timeout
    report = {
        "status": "failed", "python": sys.version.split()[0], "timeout_seconds": timeout,
        "threshold_seconds": THRESHOLD_SECONDS, "repetitions": repeats, "turns": [], "errors": [],
        "patches": [], "_started": started,
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "scope": "Real hidden Tk/App send-button->send->LocalPipelineRuntime->real registry.build_pipeline/PipelineEngine->host policy/actions->temporary SQLite->App.poll/chat widget. Synthetic data only; forbidden model/STT providers. Not real inference, startup/model loading, audio, visible layout, Electron/browser, or OS/hardware validation.",
        "network_guard_scope": "Process-local Python audit, not OS isolation; native Windows ConnectEx/native process creation may bypass audit. Only real socketpair internals are exempt for asyncio wakeup; no general loopback access.",
        "real_tk_app": False, "real_runtime_engine_host_sqlite": False, "real_model": False,
        "user_data_isolated": False, "window_withdrawn": False,
        "cleanup_worker_alive": None, "temporary_stores_removed": False,
    }
    counts = {key: 0 for key in ("model_chat", "stt_transcribe", "llm_warmup", "llm_shutdown", "stt_warmup", "stt_shutdown")}
    report["provider_calls"] = counts
    report_lock = threading.Lock()
    finished = threading.Event()

    def hard_deadline():
        if finished.wait(max(0, deadline - time.monotonic())):
            return
        with report_lock:
            report["status"] = "failed"
            report["errors"].append("Hard total deadline reached, including cleanup; dedicated benchmark process terminated")
            report["hard_deadline_terminated"] = True
            report["total_seconds"] = round(time.monotonic() - started, 6)
            report.pop("_started", None)
            try:
                save_report(report)
            finally:
                os._exit(124)

    watchdog = threading.Thread(target=hard_deadline, name="gui-read-deadline", daemon=True)
    watchdog.start()
    root = app = scenario = audit = None
    temporary = tempfile.TemporaryDirectory(prefix="jarvis-speed-gui-")
    folder = Path(temporary.name).resolve()
    sys.dont_write_bytecode = True
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {
                "JARVIS_DATA_DIR": str(folder), "HOME": str(folder), "USERPROFILE": str(folder),
                "APPDATA": str(folder), "LOCALAPPDATA": str(folder),
                "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
                "HF_TOKEN": "", "GOOGLE_CLOUD_PROJECT": "", "GOOGLE_APPLICATION_CREDENTIALS": "",
                "GEMINI_API_KEY": "", "VERTEX_API_KEY": "", "HTTP_PROXY": "", "HTTPS_PROXY": "", "ALL_PROXY": "",
                "http_proxy": "", "https_proxy": "", "all_proxy": "", "NO_PROXY": "*",
            }))
            audit = ProcessAudit(folder)
            sys.addaudithook(audit)
            stack.enter_context(patch.object(socket, "socketpair", audit.wrap_socketpair(socket.socketpair)))
            registry = importlib.import_module("local_providers.registry")
            # Avoid provider discovery importing heavyweight optional backends (or probing hardware).
            # Engine declaration/construction is still real; fake ONLY the two selected components.
            importlib.import_module("local_providers.engine_pipeline")
            # Existing discovery checks declared requires by importing faster_whisper/piper.
            # Restrict discovery to already-registered metadata, not backend dependency imports.
            def declared_only(*_args, **_kwargs):
                from local_providers.base import get_registered_providers
                return get_registered_providers()
            stack.enter_context(patch.object(registry, "discover_providers", declared_only))
            report["patches"].append("registry.discover_providers: already-registered metadata only; no optional dependency/provider probes")

            async def build_llm(provider_id, config):
                require(provider_id == "llm:ollama", "Unexpected selected LLM provider")
                return ForbiddenProvider("llm", counts)

            async def build_stt(provider_id, config):
                require(provider_id == "stt:whisper", "Unexpected selected STT provider")
                return ForbiddenProvider("stt", counts)

            stack.enter_context(patch.object(registry, "build_llm", build_llm))
            stack.enter_context(patch.object(registry, "build_stt", build_stt))
            stack.enter_context(patch.object(registry, "build_tts", forbidden))
            report["patches"] += ["registry.build_llm: ForbiddenProvider", "registry.build_stt: ForbiddenProvider", "registry.build_tts: forbidden (TTS disabled by real App setting)"]
            import tkinter as tk
            import assistente
            import central_web_host
            import creative_tasks
            import job_supervisor
            import cinematic_ui
            import appearance
            # This legacy module binds project-local config paths as defaults,
            # ignoring JARVIS_DATA_DIR. Redirect the path arguments, not the data.
            original_load, original_logo = appearance.load, appearance.load_logo
            stack.enter_context(patch.object(appearance, "load", lambda: original_load(folder / "appearance.json")))
            stack.enter_context(patch.object(appearance, "load_logo", lambda: original_logo(folder / "logo.png")))
            report["patches"].append("appearance.load/load_logo: real loaders with temporary paths instead of bound project-data defaults")
            import voice_policy
            original_discover = voice_policy.discover_piper_voices
            stack.enter_context(patch.object(voice_policy, "discover_piper_voices", lambda _folder: original_discover(folder / "piper_models")))
            report["patches"].append("voice_policy.discover_piper_voices: real scanner redirected to empty temporary model folder (no real voice/config access)")
            import webbrowser
            from providers import Connection
            for target, name, replacement in (
                *((assistente.App, name, noop) for name in ("ensure_tray", "refresh_wake_listener", "check_reminders", "_night_tick", "_start_background_warmup", "_start_pipeline_audio_capture")),
                (assistente.App, "start_interface", forbidden),
                (assistente.App, "_play_wav_bytes", forbidden),
                (assistente.GlobalHotkey, "start", noop), (assistente.GlobalHotkey, "stop", noop),
                (assistente.WakeWordEngine, "start", forbidden),
                (assistente.Speaker, "say", forbidden), (assistente.VoiceInput, "record", forbidden),
                (Connection, "load_auth", forbidden),
                (central_web_host, "init_system_metrics", noop),
                (central_web_host, "launch_native_app", forbidden),
                (creative_tasks, "_detect", noop),
                (job_supervisor.JobSupervisor, "_manage", noop),
                (cinematic_ui.CinematicWorkspace, "refresh_nodes", noop),
                (webbrowser, "open", forbidden), (webbrowser, "open_new", forbidden),
                (webbrowser, "open_new_tab", forbidden),
            ):
                stack.enter_context(patch.object(target, name, replacement))
                report["patches"].append(f"{target.__name__}.{name}: {replacement.__name__}")
            try:
                require(assistente.DATA_DIR.resolve() == folder and registry._CACHE_DIR.resolve().is_relative_to(folder),
                        "Import-time App/provider paths escaped isolated environment")
                root = tk.Tk()
                root.withdraw()
                root.report_callback_exception = lambda kind, value, trace: report["errors"].append(
                    "".join(traceback.format_exception(kind, value, trace)))
                app = assistente.App(root)
                root.withdraw()
                report["real_tk_app"] = True
                report["window_withdrawn"] = root.state() == "withdrawn"
                require(app.memory.path.resolve().is_relative_to(folder) and app.ledger.path.resolve().is_relative_to(folder),
                        "App SQLite stores escaped temporary directory")
                report["user_data_isolated"] = True
                app.speak_enabled.set(False)
                app.memory_enabled.set(True)
                app.web_research_enabled.set(False)
                app.local_actions_enabled.set(False)
                app.local_wake_enabled.set(False)
                app.resident_enabled.set(False)
                app.autonomous_mode.set(False)
                app.notifications_enabled.set(False)
                app.conversation_mode.set(assistente.CONVERSATION_MODES[2])
                # All four records are synthetic; seed through real validated SQLite APIs.
                app.memory.adicionar_tarefa("GUI_SPEED_TASK", "Synthetic benchmark only", "media", "", [])
                app.memory.criar_lembrete("GUI_SPEED_REMINDER", (dt.datetime.now() + dt.timedelta(days=7)).isoformat(timespec="minutes"))
                app.memory.adicionar_ideia("GUI_SPEED_IDEA", "Synthetic benchmark only", "geral", "media", [])
                app.memory.upsert("rotina", "GUI_SPEED_ROUTINE", "Synthetic benchmark only", trigger_text="synthetic trigger")
                report["seeded_kinds"] = ["tarefa", "lembrete", "ideia", "rotina"]
                scenario = Scenario(root, app, report, deadline - min(5, timeout / 3), repeats)
                root.after(0, scenario.begin)
                root.mainloop()
                require(scenario.done, "Tk exited without completing scenario")
                require(len(report["turns"]) == len(CASES) * repeats, "Not all repeated reads completed")
                require(report.get("stop_button_verified"), "Stop lifecycle not verified")
                require(not report["errors"], "Tk/scenario exceptions occurred")
                require(counts["model_chat"] == 0 and counts["stt_transcribe"] == 0, "Inference/STT was attempted")
                require(app.connection.credentials is None and app.ledger.summary()[2] == 0, "Cloud auth/request was used")
                report["real_runtime_engine_host_sqlite"] = True
            except Exception:
                report["errors"].append(traceback.format_exc())
            finally:
                if app is not None:
                    runtime = app._pipeline_runtime
                    worker = app.pipeline_thread
                    if runtime is not None:
                        runtime.stop()
                    if worker is not None:
                        worker.join(timeout=max(0, min(3, deadline - time.monotonic())))
                        report["cleanup_worker_alive"] = worker.is_alive()
                        if worker.is_alive():
                            report["errors"].append("Local worker survived bounded cleanup join")
                    try:
                        app.close()
                        report["app_close_completed"] = app.closed
                        report["cleanup_job_supervisor_alive"] = app.jobs._thread.is_alive()
                        report["cleanup_tk_after_callbacks"] = len(root.tk.splitlist(root.tk.call("after", "info")))
                        if app.shutdown_errors:
                            report["errors"].extend(app.shutdown_errors)
                    except Exception:
                        report["errors"].append(traceback.format_exc())
                if root is not None:
                    try:
                        if root.winfo_exists():
                            root.destroy()
                    except tk.TclError:
                        pass
                if audit is not None:
                    report["audit_denied_events"] = list(audit.denied)
                    report["temporary_sqlite_store_count"] = len(audit.sqlite_paths)
                    report["asyncio_socketpair_count"] = audit.socketpair_count
                    if audit.denied:
                        report["errors"].append("Unexpected prohibited network/process/JSON/SQLite access attempted")
    except Exception:
        report["errors"].append(traceback.format_exc())
    finally:
        try:
            temporary.cleanup()
            report["temporary_stores_removed"] = not folder.exists()
        except Exception:
            report["errors"].append(traceback.format_exc())
        if audit is not None:
            audit.active = False
        report.pop("_started", None)
        report["total_seconds"] = round(time.monotonic() - started, 6)
        report["actual_model_chat_count"] = counts["model_chat"]
        if (not report["errors"] and report["real_runtime_engine_host_sqlite"] and
                report["temporary_stores_removed"] and report["cleanup_worker_alive"] is False and
                report.get("cleanup_job_supervisor_alive") is False and
                report.get("cleanup_tk_after_callbacks") == 0 and time.monotonic() < deadline):
            report["status"] = "passed"
        finished.set()
        watchdog.join(timeout=.2)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=45.0, help="Total deadline including cleanup (5..120 seconds)")
    parser.add_argument("--repeats", type=int, default=2, help="Repetitions of all four strict reads (2..10)")
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout) or not 5 <= args.timeout <= 120:
        parser.error("--timeout must be finite and between 5 and 120")
    if not 2 <= args.repeats <= 10:
        parser.error("--repeats must be between 2 and 10")
    report = run(args.timeout, args.repeats)
    save_report(report)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
