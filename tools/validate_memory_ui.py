r"""Hidden/off-screen, real Tk + SQLite validation without App/models/user data.

Run: .venv\Scripts\python.exe -B tools\validate_memory_ui.py
Writes VALIDACAO_MEMORIA_UI.json with a CRUD/review/reopen/cleanup smoke and
isolated unittest results. Simulated Tk scaling is NOT Windows display-DPI or
multi-monitor validation. No screenshots, foreground window, provider or OS
integration are needed. The database and metrics fixtures live in tempdirs.
"""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import gc
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
import traceback
from types import SimpleNamespace
import unittest
import warnings
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "VALIDACAO_MEMORIA_UI.json"
sys.path.insert(0, str(ROOT))


class EntryAudit:
    """Reject Python network/process APIs; not an OS/native-code sandbox."""
    def __init__(self):
        self.denied = []

    def __call__(self, event, _args):
        if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                     "subprocess.Popen", "os.system", "os.startfile", "os.exec", "os.posix_spawn"):
            self.denied.append(event)
            raise RuntimeError("External entry point forbidden during memory UI validation: " + event)


class TkOwnerProxy:
    """Verify every Python entry into this interpreter, including worker misuse."""
    def __init__(self, tkapp, report):
        self._tkapp, self._owner, self._report = tkapp, threading.get_ident(), report

    def __getattr__(self, name):
        value = getattr(self._tkapp, name)
        if not callable(value):
            return value
        def checked(*args, **kwargs):
            if threading.get_ident() != self._owner:
                self._report["wrong_thread_tk_calls"].append(name)
                raise RuntimeError("Tk entry outside owner thread: " + name)
            self._report["owner_thread_tk_calls"] += 1
            return value(*args, **kwargs)
        return checked


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def styles(root):
    style = ttk.Style(root)
    return {"theme": style.theme_use(), "generic": {
        name: {key: str(value) for key, value in (style.configure(name) or {}).items()}
        for name in ("TButton", "TLabel", "TFrame", "Treeview", "Modern.TLabel")}}


def smoke(report):
    from learning import LearningInbox
    from memory import MemoryStore
    from memory_ui import TABS, show_memory_learning_dialog
    from tests.test_memory_ui import drain, measure_layout, select

    state = report["smoke"] = {"steps": [], "layouts": [], "owner_thread_tk_calls": 0,
                                "wrong_thread_tk_calls": [], "callback_errors": []}
    root = tk.Tk()
    root.withdraw()
    # Match the existing App theme without importing/starting the App.
    ttk.Style(root).theme_use("clam")
    root.tk = TkOwnerProxy(root.tk, state)
    root.report_callback_exception = lambda kind, value, tb: state["callback_errors"].append(str(value))
    controller = None
    controllers = []
    original_scaling = float(root.tk.call("tk", "scaling"))
    release = threading.Event()
    with tempfile.TemporaryDirectory(prefix="jarvis-memory-ui-") as directory, ExitStack() as stack:
        memory = MemoryStore(Path(directory) / "synthetic.sqlite3")
        learning = LearningInbox(memory)
        app = SimpleNamespace(root=root, memory=memory, learning=learning, busy="parent-owned",
            status=tk.StringVar(master=root), _refresh_memory_nodes=Mock(),
            memory_enabled=tk.BooleanVar(master=root, value=True),
            autonomous_mode=tk.BooleanVar(master=root, value=False))
        errors, confirmations = [], []
        stack.enter_context(patch("memory_ui.messagebox.askyesno", side_effect=lambda *args, **kwargs: confirmations.append(args[0]) or True))
        stack.enter_context(patch("memory_ui.messagebox.showerror", side_effect=lambda *args, **kwargs: errors.append(args[1])))
        stack.enter_context(patch("memory_ui.messagebox.showinfo"))
        state["styles_before"] = styles(root)

        def open_tab(tab="memories"):
            ui = show_memory_learning_dialog(app, initial_tab=tab)
            controllers.append(ui)
            ui.dialog.geometry("800x560+20000+20000")
            root.update_idletasks()
            ui.dialog.withdraw()
            drain(ui)
            require(ui.current_tab == tab, "Wrong explicit initial tab")
            return ui

        try:
            controller = open_tab()
            require(not controller.items["memories"], "New fixture database must be empty")
            controller.action_buttons["add"].invoke()
            editor = controller.editor
            editor.title.set("Projeto sintético")
            editor.kind.set("projeto")
            editor.content.insert("1.0", "Conteúdo fictício NEBULA-42")
            editor.save_button.invoke()
            drain(controller)
            record = memory.records()[0]
            identifier = record["id"]
            require(record["source"] == "manual", "Manual provenance not persisted")
            select(controller, "memories", identifier)
            controller.action_buttons["edit"].invoke()
            editor = controller.editor
            editor.content.delete("1.0", "end")
            editor.content.insert("1.0", "Conteúdo fictício NEBULA-43")
            editor.save_button.invoke()
            drain(controller)
            require(memory.get(identifier)["content"] == "Conteúdo fictício NEBULA-43", "Editor did not persist real update")
            state["steps"].append("manual_widget_create_and_edit_persisted")

            evidence = "Eu prefiro tema escuro no projeto sintético."
            candidates = [learning.propose({"tipo": "preferencia", "titulo": title,
                "conteudo": "Prefere tema escuro.", "evidencia": evidence}, evidence,
                source="synthetic_ui", session_id="fixture-session", turn_id="fixture-turn")
                for title in ("Tema aprovado", "Tema rejeitado")]
            controller.refresh()
            drain(controller)
            controller.select_tab("pending")
            select(controller, "pending", candidates[0]["proposal_id"])
            detail = controller.details["pending"].get("1.0", "end")
            require(evidence in detail and "fixture-session" in detail and "fixture-turn" in detail,
                    "Literal evidence and provenance must be visible")
            controller.action_buttons["approve"].invoke()
            drain(controller)
            require(len(memory.records()) == 2, "Approval must activate one memory")
            select(controller, "pending", candidates[1]["proposal_id"])
            controller.action_buttons["reject"].invoke()
            drain(controller)
            require(not learning.pending(), "Pending queue must be empty after both reviews")
            require({row["status"] for row in controller.items["history"]} == {"approved", "rejected"}, "Terminal review history missing")
            require(len(memory.records()) == 2, "Rejection must not activate a memory")
            state["steps"].append("pending_evidence_approve_reject_real_transactions")

            controller.close()
            controller = open_tab("history")
            require(len(controller.items["history"]) == 2, "Reviewed state did not survive reopen")
            controller.select_tab("memories")
            approved_memory = next(row for row in memory.records() if row["title"] == "Tema aprovado")
            require(approved_memory["source"].startswith("reviewed_"), "Human-reviewed active source missing")
            select(controller, "memories", approved_memory["id"])
            require(evidence in controller.details["memories"].get("1.0", "end"), "Active memory lacks retained evidence")
            controller.action_buttons["forget"].invoke()
            drain(controller)
            require(memory.get(approved_memory["id"]) is None and not learning.history_for(approved_memory["id"]),
                    "Forget must remove memory and retained related revisions")
            require(len(controller.items["history"]) == 1, "Forget must remove only related terminal proposals")
            state["steps"].append("reopen_forget_related_history_removed")

            # Simulated viewport/scaling, NOT native OS DPI. Windows remain off-screen.
            for percent in (100, 125, 150):
                controller.close()
                root.tk.call("tk", "scaling", (96 / 72) * percent / 100)
                controller = open_tab()
                controller.dialog.deiconify()
                root.update()
                for tab in TABS:
                    controller.select_tab(tab)
                    root.update()
                    measured = measure_layout(controller)
                    measured["tk_scale_percent"] = percent
                    state["layouts"].append(measured)
                    require(not measured["violations"], f"Layout bounds violated: {percent}%/{tab}")
                    require(measured["tree_height"] >= 55 and measured["detail_height"] >= 40,
                            f"List/detail unusably small: {percent}%/{tab}")
                editor = controller._add_manual_memory()
                editor.window.geometry("680x540+20000+20000")
                editor.kind.set("rotina")
                editor._conditional()
                root.update()
                measured = measure_layout(controller)
                require(not measured["violations"], f"Editor bounds violated at {percent}%")
                editor.close()
                controller.dialog.withdraw()
            state["steps"].append("three_tabs_at_800x560_and_three_tk_scales_with_editor")

            # Read failure is surfaced, not a fake empty database; previous view retained.
            previous = controller.trees["memories"].get_children()
            with patch.object(memory, "records", side_effect=RuntimeError("synthetic read failure")):
                controller.refresh()
                drain(controller)
            require("synthetic read failure" in controller.status.get(), "Read failure not surfaced")
            require(controller.trees["memories"].get_children() == previous, "Read failure erased previous rows")
            state["expected_error_dialogs"] = errors
            state["steps"].append("read_failure_visible_previous_data_retained")

            # Late worker completes only into queue after closing, with no surviving Tk timer.
            entered, callback = threading.Event(), Mock()
            def blocked_read():
                entered.set()
                release.wait(3)
                return "synthetic-late-result"
            controller._submit("Synthetic delayed read", blocked_read, callback)
            require(entered.wait(1), "Worker did not start")
            token = controller._after_id
            require(token in root.tk.call("after", "info"), "Queue poll not scheduled on owner")
            controller.close()
            require(token not in root.tk.call("after", "info"), "Queue poll survived close")
            release.set()
            controller._worker.join(3)
            root.update()
            require(not controller._worker.is_alive(), "Fixture worker did not terminate")
            callback.assert_not_called()
            require(app._memory_learning_dialog is None, "Singleton reference survived close")
            state["cancelled_poll_token"] = token
            state["late_worker_callback_called"] = callback.called
            state["steps"].append("late_worker_queue_only_callback_cancelled_on_close")
            controller = open_tab("pending")
            require(not controller.items["pending"], "Reopen changed review state")
            controller.close()
            require(app.busy == "parent-owned", "Memory UI changed parent busy lock")
            state["styles_after"] = styles(root)
            require(state["styles_before"] == state["styles_after"], "Theme/generic styles were modified")
            require(not state["callback_errors"] and not state["wrong_thread_tk_calls"], "Tk callback or owner-thread error")
            state["confirmations"] = confirmations
            state["graph_refresh_calls"] = app._refresh_memory_nodes.call_count
            state["status"] = "passed"
        finally:
            release.set()
            for ui in controllers:
                ui.close()
                if ui._worker:
                    ui._worker.join(3)
            root.tk.call("tk", "scaling", original_scaling)
            root.update()
            root.destroy()
            app.status = app.autonomous_mode = app.memory_enabled = None
            del root.report_callback_exception
            controllers.clear()
            controller = ui = editor = None
    # Clear Tk-bearing mock call histories/closures on their creating thread.
    stack = root = app = None
    gc.collect()


class RecordedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed_ids = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed_ids.append(test.id())


def main():
    started = time.monotonic()
    audit = EntryAudit()
    sys.addaudithook(audit)
    report = {"status": "failed", "timestamp_utc": datetime.now(timezone.utc).isoformat(),
              "python": sys.version, "tk_version": tk.TkVersion, "tcl_version": tk.TclVersion,
              "scope": "real Tk widgets, fake App, temporary SQLite and metrics fixtures only",
              "limits": ["No real App launch, provider, inference, microphone/speaker or web/hardware test.",
                         "Off-screen Tk geometry and simulated 100/125/150% scaling; not Windows DPI, accessibility, multi-monitor or visual screenshot review.",
                         "Consolidation explicitly disabled because current consolidator and learning schema disagree.",
                         "History is bounded to 200 retained terminal proposals, not a complete audit; manual edits do not append revisions.",
                         "Closing cancels UI callbacks, not an already-running database transaction or its effects.",
                         "Python entry-point audit is not a native-code/network sandbox."]}
    report["unraisable_errors"], report["runtime_warnings"] = [], []
    def unraisable(event):
        report["unraisable_errors"].append({"error": str(event.exc_value), "object": repr(event.object)})
    with patch.object(sys, "unraisablehook", unraisable), warnings.catch_warnings(record=True) as observed:
        warnings.simplefilter("always", RuntimeWarning)
        try:
            smoke(report)
            from tests import test_memory_ui
            stream = io.StringIO()
            result = unittest.TextTestRunner(stream=stream, verbosity=2, resultclass=RecordedResult).run(
                unittest.defaultTestLoader.loadTestsFromModule(test_memory_ui))
            gc.collect()  # Owner-thread finalization, audited for unraisable exceptions too.
            report["tests"] = {"run": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
                                "skipped": len(result.skipped), "passed": result.passed_ids, "output": stream.getvalue()}
            report["runtime_warnings"] = [str(item.message) for item in observed if issubclass(item.category, RuntimeWarning)]
            require(result.wasSuccessful() and not result.skipped, "Isolated memory UI tests failed or were skipped")
            require(not report["unraisable_errors"] and not report["runtime_warnings"], "Tk finalizer/lifecycle errors or warnings")
            require(not audit.denied, "Unexpected Python external entry points")
            report["status"] = "passed"
        except Exception:
            report["error"] = traceback.format_exc()
    report["external_entry_points_denied"] = audit.denied
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    report["source_sha256"] = {str(path.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(path.read_bytes()).hexdigest()
                               for path in (ROOT / "memory_ui.py", ROOT / "tests/test_memory_ui.py", Path(__file__))}
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "elapsed_seconds": report["elapsed_seconds"], "report": REPORT.name,
                      "tests": report.get("tests", {}).get("run", 0), "error": report.get("error")}, ensure_ascii=False))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
