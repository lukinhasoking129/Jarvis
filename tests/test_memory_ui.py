"""Real Tk + temporary SQLite only: no App runtime, model, network or hardware."""
from __future__ import annotations

import datetime as dt
import gc
from pathlib import Path
import tempfile
import sys
import traceback
import threading
import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
import weakref
from unittest.mock import Mock, patch

from autonomous_metrics import AutonomousMetric, MetricsLogger
from learning import LearningInbox
from memory import KINDS, MemoryError, MemoryStore
from memory_ui import (CONSOLIDATION_UNAVAILABLE, MemoryLearningDialog, TABS,
                       forget_memory, load_metrics, review_proposal, save_memory,
                       show_memory_learning_dialog, validate_editor_values)


def drain(controller, timeout=5):
    """Pump real Tk until its queue consumer has completed, including refresh."""
    deadline = time.monotonic() + timeout
    while controller._busy and not controller._closed and time.monotonic() < deadline:
        controller.owner.update()
        time.sleep(0.005)
    if controller._busy and not controller._closed:
        raise AssertionError("Memory UI operation timed out: " + repr({
            "worker_alive": controller._worker.is_alive() if controller._worker else None,
            "queued_results": controller._results.qsize(), "after_id": controller._after_id,
            "pending_after": controller.owner.tk.call("after", "info"),
            "status": controller.status.get(), "closed": controller._closed,
            "worker_stack": "".join(traceback.format_stack(sys._current_frames()[controller._worker.ident]))
                if controller._worker and controller._worker.ident in sys._current_frames() else "finished"}))
    controller.owner.update()


def select(controller, tab, identifier):
    tree = controller.trees[tab]
    tree.selection_set(str(identifier))
    controller._show_detail(tab)


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def measure_layout(controller):
    """Bounds for visible containers/controls; independent Toplevels are excluded."""
    dialog = controller.dialog
    dialog.update_idletasks()
    violations = []
    for widget in descendants(dialog):
        if not widget.winfo_viewable() or isinstance(widget, tk.Toplevel):
            continue
        parent = widget.master
        x, y, width, height = widget.winfo_x(), widget.winfo_y(), widget.winfo_width(), widget.winfo_height()
        if x < -1 or y < -1 or x + width > parent.winfo_width() + 1 or y + height > parent.winfo_height() + 1:
            violations.append({"widget": str(widget), "class": widget.winfo_class(),
                               "bounds": [x, y, width, height],
                               "parent": [parent.winfo_width(), parent.winfo_height()]})
        if isinstance(widget, ttk.Button) and (width < widget.winfo_reqwidth() - 1 or height < widget.winfo_reqheight() - 1):
            violations.append({"widget": str(widget), "clipped_button": widget.cget("text")})
    return {"width": dialog.winfo_width(), "height": dialog.winfo_height(),
            "tab": controller.current_tab, "violations": violations,
            "detail_height": controller.details[controller.current_tab].winfo_height(),
            "tree_height": controller.trees[controller.current_tab].winfo_height()}


class DomainAdapterTests(unittest.TestCase):
    def test_validation_blocks_empty_content_and_routine_trigger(self):
        for content, trigger in (("", "go"), ("Ação segura", "")):
            with self.subTest(content=content, trigger=trigger), self.assertRaises(MemoryError):
                validate_editor_values("rotina", "Trabalho", content, trigger)

    def test_validation_uses_domain_limits_dates_secrets_and_optional_reminder(self):
        for args in (("preferencia", "T", "x" * 1001), ("projeto", "T" * 121, "x"),
                     ("aprendizado", "Acesso", "senha=nao-salve"),
                     ("rotina", "T", "Ação", "gatilho", "", "29:90"),
                     ("lembrete", "T", "Avisar", "", "não-é-data")):
            with self.subTest(args=args), self.assertRaises(MemoryError):
                validate_editor_values(*args)
        self.assertIsNone(validate_editor_values("lembrete", "T", "Anotação")["due_at"])
        self.assertEqual(len(validate_editor_values("sql_consulta", "Q", "x" * 4000)["content"]), 4000)

    def test_no_false_success_when_backend_rejects(self):
        values = validate_editor_values("preferencia", "Tema", "Escuro")
        with self.assertRaisesRegex(MemoryError, "criação"):
            save_memory(SimpleNamespace(upsert=lambda **kwargs: {"ok": False}), values)
        with self.assertRaisesRegex(MemoryError, "edição"):
            save_memory(SimpleNamespace(update=lambda *args, **kwargs: False), values, 1)
        with self.assertRaisesRegex(MemoryError, "revisão"):
            review_proposal(SimpleNamespace(review=lambda *args: {"ok": False}), 1, True)
        with self.assertRaisesRegex(MemoryError, "não encontrada"):
            forget_memory(SimpleNamespace(forget_by_id=lambda identifier: False), 1)

    def test_metrics_real_signature_and_nested_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            logger = MetricsLogger(Path(directory))
            try:
                logger.log(AutonomousMetric(event_id="fixture", timestamp=dt.datetime.now().isoformat(),
                    session_id="fixture", turn_id="1", event_type="learning_auto_approve", memory_kind="projeto",
                    evidence_length=20, auto_approved=True))
                with patch("autonomous_metrics.get_metrics_logger", return_value=logger):
                    summary = load_metrics()
                self.assertEqual(summary["total_events"], 1)
                self.assertEqual(summary["learning"]["auto_approved"], 1)
            finally:
                logger.close()
        with patch("autonomous_metrics.get_metrics_logger", return_value=None), self.assertRaisesRegex(MemoryError, "não inicializado"):
            load_metrics()


class MemoryUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            root = tk.Tk()
            root.withdraw()
            root.destroy()
        except tk.TclError as exc:
            raise unittest.SkipTest(f"Tk indisponível: {exc}")

    def setUp(self):
        # Other Tk test modules may leave unreachable mocks/widgets. Collect on
        # the common creating thread before any I/O worker can run cyclic GC.
        gc.collect()
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "memory.sqlite3"
        self.root = tk.Tk()
        self.root.withdraw()
        self.tk_errors = []
        self.root.report_callback_exception = lambda *args: self.tk_errors.append(args)
        self.memory = MemoryStore(self.path)
        self.learning = LearningInbox(self.memory)
        self.app = SimpleNamespace(root=self.root, memory=self.memory, learning=self.learning,
            status=tk.StringVar(master=self.root), _refresh_memory_nodes=Mock(),
            autonomous_mode=tk.BooleanVar(master=self.root, value=False),
            memory_enabled=tk.BooleanVar(master=self.root, value=True), busy=False)
        self.messages = []
        self.patches = [patch("memory_ui.messagebox.askyesno", return_value=True),
                        patch("memory_ui.messagebox.showerror", side_effect=lambda *args, **kwargs: self.messages.append(args)),
                        patch("memory_ui.messagebox.showinfo", side_effect=lambda *args, **kwargs: self.messages.append(args))]
        for mocker in self.patches:
            mocker.start()
        self.controllers = []

    def open(self, tab="memories"):
        controller = show_memory_learning_dialog(self.app, initial_tab=tab)
        # Real geometry is computed off-screen, then hidden; no screenshot/hardware required.
        controller.dialog.geometry("800x560+20000+20000")
        self.root.update_idletasks()
        controller.dialog.withdraw()
        if controller not in self.controllers:
            self.controllers.append(controller)
        drain(controller)
        return controller

    def tearDown(self):
        for controller in self.controllers:
            controller.close()
        for controller in self.controllers:
            if controller._worker:
                controller._worker.join(timeout=3)
                self.assertFalse(controller._worker.is_alive())
        self.root.update()
        self.root.destroy()
        # This fixture owns App's variables too. Drop them on Tk's owner, and
        # break callback/self cycles before a later test starts an I/O worker.
        self.app.status = self.app.autonomous_mode = self.app.memory_enabled = None
        del self.root.report_callback_exception
        self.controllers.clear()
        for mocker in reversed(self.patches):
            mocker.stop()
        self.patches.clear()
        self.app = None
        self.root = None
        self.temp.cleanup()
        self.assertEqual(self.tk_errors, [])
        # Tcl interpreters/widgets in unittest/mock cycles must also be collected
        # on the creating thread before subsequent test workers can trigger GC.
        gc.collect()

    def proposal(self, title="Tema", content="Prefere tema escuro.", kind="preferencia"):
        evidence = f"Eu prefiro tema escuro para {title}."
        candidate = {"tipo": kind, "titulo": title, "conteudo": content, "evidencia": evidence}
        if kind == "rotina":
            candidate["gatilho"] = "iniciar trabalho"
        return self.learning.propose(candidate, evidence, source="fixture_local", session_id="sessao-teste", turn_id="turno-1")

    def test_explicit_initial_tabs_singleton_and_reopen(self):
        for tab in TABS:
            controller = self.open(tab)
            self.assertEqual(controller.current_tab, tab)
            self.assertIs(show_memory_learning_dialog(self.app, initial_tab="pending"), controller)
            self.assertEqual(controller.current_tab, "pending")
            controller.close()
            self.assertIsNone(self.app._memory_learning_dialog)
        self.assertEqual(self.open().current_tab, "memories")
        with self.assertRaises(ValueError):
            show_memory_learning_dialog(self.app, initial_tab="inexistente")

    def test_minimal_app_without_optional_flags_status_refresh(self):
        self.app = SimpleNamespace(root=self.root, memory=self.memory, learning=self.learning)
        controller = self.open()
        self.assertIn("Normal no serviço desta tela", controller.explanation.cget("text"))
        controller._mutation_done("Sem opcionais")
        drain(controller)
        self.assertIn("Sem opcionais", controller.status.get())

    def test_real_manual_create_edit_forget_reopen_via_widgets(self):
        controller = self.open()
        controller.action_buttons["add"].invoke()
        editor = controller.editor
        editor.title.set("Projeto de teste")
        editor.kind.set("projeto")
        editor.content.insert("1.0", "Código fictício NEBULA-42")
        editor.save_button.invoke()
        drain(controller)
        records = self.memory.records()
        self.assertEqual(len(records), 1)
        identifier = records[0]["id"]
        self.assertEqual(records[0]["source"], "manual")
        self.assertIsNone(controller.editor)
        select(controller, "memories", identifier)
        controller.action_buttons["edit"].invoke()
        editor = controller.editor
        editor.content.delete("1.0", "end")
        editor.content.insert("1.0", "Código fictício NEBULA-43")
        editor.save_button.invoke()
        drain(controller)
        self.assertEqual(self.memory.get(identifier)["content"], "Código fictício NEBULA-43")
        controller.close()
        controller = self.open()
        self.assertEqual(controller.trees["memories"].get_children(), (str(identifier),))
        select(controller, "memories", identifier)
        controller.action_buttons["forget"].invoke()
        drain(controller)
        self.assertIsNone(self.memory.get(identifier))
        self.assertEqual(controller.trees["memories"].get_children(), ())
        self.assertEqual(self.app._refresh_memory_nodes.call_count, 3)

    def test_all_nine_kinds_real_editor_roundtrip_and_temporal_fields(self):
        controller = self.open()
        due = (dt.datetime.now() + dt.timedelta(days=1)).isoformat(timespec="minutes")
        for kind in KINDS:
            with self.subTest(kind=kind):
                editor = controller._add_manual_memory()
                editor.kind.set(kind)
                editor._conditional()
                editor.title.set(f"Fixture {kind}")
                editor.content.insert("1.0", "Instrução fictícia para teste local")
                if kind == "rotina":
                    editor.trigger.set("iniciar teste")
                    editor.schedule.set("14:30")
                    editor.watch_app.set("Editor fictício")
                elif kind == "lembrete":
                    editor.due.set(due)
                editor.save_button.invoke()
                drain(controller)
        records = self.memory.records()
        self.assertEqual({row["kind"] for row in records}, set(KINDS))
        routine = next(row for row in records if row["kind"] == "rotina")
        self.assertEqual((routine["trigger_text"], routine["schedule_time"], routine["watch_app"]),
                         ("iniciar teste", "14:30", "Editor fictício"))
        reminder = next(row for row in records if row["kind"] == "lembrete")
        self.assertEqual(reminder["due_at"], due)
        select(controller, "memories", routine["id"])
        editor = controller._edit_memory()
        self.assertEqual(editor.schedule.get(), "14:30")
        editor.kind.set("aprendizado")
        editor._conditional()
        editor.save_button.invoke()
        drain(controller)
        updated = self.memory.get(routine["id"])
        self.assertEqual((updated["trigger_text"], updated["schedule_time"], updated["watch_app"]), ("", "", ""))

    def test_editor_invalid_inputs_do_not_write_or_close_and_conditional_widgets_stable(self):
        controller = self.open()
        editor = controller._add_manual_memory()
        editor.title.set("Rascunho")
        for kind, content, trigger in (("preferencia", "", ""), ("rotina", "Ação segura", "")):
            editor.kind.set(kind)
            editor.content.delete("1.0", "end")
            editor.content.insert("1.0", content)
            editor.trigger.set(trigger)
            self.assertFalse(editor.save())
            self.assertTrue(editor.window.winfo_exists())
            self.assertTrue(editor.error.get())
            self.assertEqual(self.memory.records(), [])
        before = len(list(descendants(editor.window)))
        for _ in range(20):
            editor.kind.set("rotina")
            editor._conditional()
            editor.kind.set("lembrete")
            editor._conditional()
        self.assertEqual(len(list(descendants(editor.window))), before)

    def test_pending_approve_reject_evidence_replacement_and_forget_related_history(self):
        original = self.memory.upsert("preferencia", "Tema", "Claro", source="manual")
        approved = self.proposal()
        rejected = self.proposal(title="Fonte")
        controller = self.open("pending")
        select(controller, "pending", approved["id"])
        detail = controller.details["pending"].get("1.0", "end")
        for literal in ("EVIDÊNCIA LITERAL", "sessao-teste", "turno-1", "fixture_local", "SUBSTITUI", "Claro"):
            self.assertIn(literal, detail)
        controller.action_buttons["approve"].invoke()
        drain(controller)
        self.assertEqual(self.memory.get(original["id"])["content"], "Prefere tema escuro.")
        self.assertTrue(self.memory.get(original["id"])["source"].startswith("reviewed_"))
        select(controller, "pending", rejected["id"])
        controller.action_buttons["reject"].invoke()
        drain(controller)
        self.assertEqual(self.learning.pending(), [])
        self.assertEqual({row["status"] for row in controller.items["history"]}, {"approved", "rejected"})
        select(controller, "memories", original["id"])
        self.assertIn("Evidência:", controller.details["memories"].get("1.0", "end"))
        controller._forget_memory()
        drain(controller)
        self.assertEqual(len(controller.items["history"]), 1)
        self.assertEqual(controller.items["history"][0]["status"], "rejected")
        self.assertEqual(self.learning.history_for(original["id"]), [])

    def test_cancel_review_has_no_effect_but_forget_is_one_click_and_no_doubleclick_approval(self):
        saved = self.memory.upsert("projeto", "Jarvis", "Fictício")
        proposed = self.proposal()
        controller = self.open("pending")
        select(controller, "pending", proposed["id"])
        select(controller, "memories", saved["id"])
        with patch("memory_ui.messagebox.askyesno", return_value=False):
            self.assertFalse(controller._review_pending(True))
            self.assertFalse(controller._review_pending(False))
        with patch("memory_ui.messagebox.askyesno", side_effect=AssertionError("Forget must not confirm")):
            self.assertTrue(controller._forget_memory())
            drain(controller)
        self.assertEqual(len(self.learning.pending()), 1)
        self.assertIsNone(self.memory.get(saved["id"]))
        self.assertFalse(controller.trees["pending"].bind("<Double-1>"))

    def test_backend_errors_are_visible_and_keep_previous_rows(self):
        saved = self.memory.upsert("projeto", "Jarvis", "Fictício")
        controller = self.open()
        with patch.object(self.memory, "records_page", side_effect=RuntimeError("fixture read failed")):
            controller.refresh()
            drain(controller)
        self.assertIn("fixture read failed", controller.status.get())
        self.assertEqual(controller.trees["memories"].get_children(), (str(saved["id"]),))
        select(controller, "memories", saved["id"])
        with patch.object(self.memory, "forget_by_id", return_value=False):
            controller._forget_memory()
            drain(controller)
        self.assertIn("nenhuma exclusão", controller.status.get())
        self.assertIsNotNone(self.memory.get(saved["id"]))

    def test_successful_write_with_failed_reload_is_not_reported_as_failed_save(self):
        controller = self.open()
        editor = controller._add_manual_memory()
        editor.title.set("Persistiu antes da leitura falhar")
        editor.content.insert("1.0", "Conteúdo fictício")
        with patch.object(self.memory, "records_page", side_effect=RuntimeError("fixture reload failed")):
            editor.save_button.invoke()
            drain(controller)
        self.assertIn("salva no banco", controller.status.get())
        self.assertIn("fixture reload failed", controller.status.get())
        self.assertIsNone(controller.editor)
        self.assertEqual(len(self.memory.records()), 1)

    def test_editor_save_failure_keeps_editor_open_and_displays_real_error(self):
        controller = self.open()
        editor = controller._add_manual_memory()
        editor.title.set("Fixture")
        editor.content.insert("1.0", "Conteúdo fictício")
        with patch.object(self.memory, "upsert", side_effect=MemoryError("fixture write failed")):
            editor.save()
            drain(controller)
        self.assertIs(controller.editor, editor)
        self.assertIn("fixture write failed", editor.error.get())
        self.assertEqual(self.memory.records(), [])

    def test_closed_editor_during_write_failure_does_not_call_destroyed_stringvar(self):
        controller = self.open()
        editor = controller._add_manual_memory()
        editor.title.set("Fixture")
        editor.content.insert("1.0", "Conteúdo fictício")
        entered, release = threading.Event(), threading.Event()
        def failed(**kwargs):
            entered.set()
            release.wait(2)
            raise MemoryError("fixture delayed failure")
        with patch.object(self.memory, "upsert", side_effect=failed):
            editor.save()
            self.assertTrue(entered.wait(1))
            editor.close()
            release.set()
            drain(controller)
        self.assertIn("fixture delayed failure", controller.status.get())

    def test_closed_editor_during_successful_write_keeps_real_success_and_refresh(self):
        controller = self.open()
        editor = controller._add_manual_memory()
        editor.title.set("Fixture tardia")
        editor.content.insert("1.0", "Conteúdo fictício persistido")
        entered, release = threading.Event(), threading.Event()
        upsert = self.memory.upsert
        def delayed(**kwargs):
            entered.set()
            release.wait(2)
            return upsert(**kwargs)
        with patch.object(self.memory, "upsert", side_effect=delayed):
            editor.save()
            self.assertTrue(entered.wait(1))
            editor.close()
            release.set()
            drain(controller)
        self.assertEqual(len(self.memory.records()), 1)
        self.assertIn("salva no banco", controller.status.get())
        self.assertEqual(len(controller.items["memories"]), 1)
        self.assertEqual(self.messages, [])

    def test_close_releases_owned_tk_variables_on_owner_before_late_worker_gc(self):
        controller = self.open()
        editor = controller._add_manual_memory()
        owner = threading.get_ident()
        finalized, unraisable = [], []
        original_del = tk.Variable.__del__
        tracked = [controller.status, *controller.searches.values(), editor.kind, editor.title,
                   editor.trigger, editor.due, editor.schedule, editor.watch_app, editor.error]
        identifiers = {id(variable) for variable in tracked}
        references = [weakref.ref(variable) for variable in tracked]
        del tracked
        def recording_del(variable):
            if id(variable) in identifiers:
                finalized.append(threading.get_ident())
            original_del(variable)
        entered, release, worker_collected = threading.Event(), threading.Event(), threading.Event()
        def work():
            entered.set()
            release.wait(3)
            gc.collect()
            worker_collected.set()
            return "no GUI payload"
        with patch.object(tk.Variable, "__del__", recording_del), patch.object(sys, "unraisablehook", unraisable.append):
            controller._submit("Fixture late worker GC", work, editor._set_error, on_error=editor._set_error)
            try:
                self.assertTrue(entered.wait(1))
                controller.close()
                self.assertIsNone(controller._callbacks)
                self.assertEqual(controller._search_traces, [])
                self.assertTrue(all(reference() is None for reference in references))
                self.assertEqual(finalized, [owner] * len(identifiers))
            finally:
                release.set()
                controller._worker.join(3)
            self.assertTrue(worker_collected.is_set())
        self.assertEqual(unraisable, [])
        self.assertEqual(controller._results.get_nowait(), (True, "no GUI payload"))

    def test_reopen_while_closed_dialog_sqlite_writer_is_inflight_has_independent_queue(self):
        identifier = self.memory.upsert("projeto", "Fixture inflight", "Valor anterior")["id"]
        controller = self.open()
        entered, release, old_callback = threading.Event(), threading.Event(), Mock()
        def delayed():
            with self.memory.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE memories SET content=? WHERE id=?", ("Valor confirmado depois de fechar", identifier))
                entered.set()
                release.wait(3)
            return identifier
        controller._submit("Fixture old pending transaction", delayed, old_callback)
        self.assertTrue(entered.wait(1))
        old_token = controller._after_id
        controller.close()
        self.assertNotIn(old_token, self.root.tk.call("after", "info"))
        try:
            reopened = self.open("history")
            self.assertIsNot(reopened, controller)
            self.assertIsNot(reopened._results, controller._results)
            self.assertFalse(reopened._busy)
            self.assertEqual(reopened.items["memories"][0]["content"], "Valor anterior")
        finally:
            release.set()
            controller._worker.join(3)
        self.root.update()
        old_callback.assert_not_called()
        self.assertFalse(reopened._busy)
        self.assertIn("atualizados", reopened.status.get())
        self.assertEqual(self.memory.get(identifier)["content"], "Valor confirmado depois de fechar")
        reopened.refresh()
        drain(reopened)
        self.assertEqual(reopened.items["memories"][0]["content"], "Valor confirmado depois de fechar")

    def test_explicit_owner_and_reopen_releases_parent_toplevel(self):
        owner = tk.Toplevel(self.root)
        owner.withdraw()
        controller = show_memory_learning_dialog(self.app, owner=owner, initial_tab="history")
        self.controllers.append(controller)
        controller.dialog.withdraw()
        drain(controller)
        self.assertIs(controller.owner, owner)
        self.assertIs(controller.dialog.master, owner)
        self.assertEqual(controller.current_tab, "history")
        controller.close()
        self.assertIsNone(controller._after_id)
        self.assertIsNone(self.app._memory_learning_dialog)
        owner.destroy()

    def test_local_autonomy_option_does_not_mislabel_all_routes(self):
        self.app.autonomous_mode.set(True)
        controller = self.open()
        text = controller.explanation.cget("text")
        for literal in ("Normal no serviço desta tela", "rota local", "Live/econômico", "difere"):
            self.assertIn(literal, text)
        self.assertFalse(self.learning.autonomous_mode)

    def test_all_tk_callbacks_run_on_owner_and_cleanup_after_close_with_worker_inflight(self):
        controller = self.open()
        entered, release = threading.Event(), threading.Event()
        calls = []
        owner_thread = threading.get_ident()
        original_after, original_cancel = self.root.after, self.root.after_cancel
        def guarded_after(*args, **kwargs):
            calls.append(("after", threading.get_ident()))
            self.assertEqual(threading.get_ident(), owner_thread)
            return original_after(*args, **kwargs)
        def guarded_cancel(*args, **kwargs):
            calls.append(("cancel", threading.get_ident()))
            self.assertEqual(threading.get_ident(), owner_thread)
            return original_cancel(*args, **kwargs)
        callback = Mock()
        def work():
            entered.set()
            release.wait(2)
            return 42
        with patch.object(self.root, "after", side_effect=guarded_after), patch.object(self.root, "after_cancel", side_effect=guarded_cancel):
            controller._submit("Fixture delayed read", work, callback)
            self.assertTrue(entered.wait(1))
            token = controller._after_id
            self.assertIn(token, self.root.tk.call("after", "info"))
            controller.close()
            self.assertNotIn(token, self.root.tk.call("after", "info"))
            self.assertIsNone(controller._after_id)
            release.set()
            controller._worker.join(2)
            self.root.update()
        callback.assert_not_called()
        self.assertEqual({thread for _, thread in calls}, {owner_thread})

    def test_external_destroy_also_cancels_poll_and_restores_grab(self):
        prior = tk.Toplevel(self.root)
        prior.grab_set()
        controller = self.open()
        self.assertIs(self.root.grab_current(), controller.dialog)
        release = threading.Event()
        controller._submit("Fixture", lambda: release.wait(2), lambda result: None)
        token = controller._after_id
        controller.dialog.destroy()
        release.set()
        controller._worker.join(2)
        self.assertTrue(controller._closed)
        self.assertNotIn(token, self.root.tk.call("after", "info"))
        self.assertIs(self.root.grab_current(), prior)
        prior.destroy()

    def test_busy_blocks_duplicate_actions_without_modifying_parent_busy(self):
        controller = self.open()
        release = threading.Event()
        self.app.busy = "owned by parent"
        controller._submit("Fixture", lambda: release.wait(2), lambda result: None)
        self.assertFalse(controller.refresh())
        self.assertIsNone(controller._add_manual_memory())
        self.assertIn("disabled", controller.action_buttons["add"].state())
        self.assertEqual(self.app.busy, "owned by parent")
        release.set()
        drain(controller)

    def test_normal_autonomous_disabled_memory_explanations_follow_service(self):
        self.learning.autonomous_mode = True
        self.app.memory_enabled.set(False)
        controller = self.open()
        text = controller.explanation.cget("text")
        for literal in ("não treinar pesos", "Autônomo no serviço", "lembretes e rotinas", "difere", "desativado"):
            self.assertIn(literal, text)
        automatic = self.proposal(title="Tema automático")
        routine = self.proposal(title="Rotina pendente", kind="rotina", content="Abrir aplicativo fictício.")
        controller.refresh()
        drain(controller)
        self.assertFalse(automatic["pending"])
        self.assertTrue(routine["pending"])
        select(controller, "memories", automatic["memory_id"])
        self.assertIn("autoaprovação", controller.details["memories"].get("1.0", "end"))
        self.assertFalse(self.app.memory_enabled.get())

    def test_consolidation_is_disabled_and_explained(self):
        controller = self.open()
        self.assertIn("disabled", controller.consolidation_button.state())
        self.assertEqual(controller.unavailable.cget("text"), CONSOLIDATION_UNAVAILABLE)

    def test_full_database_paging_search_dates_and_last_page_one_click_forget(self):
        from tests.test_memory_paging import seed_facts
        seed_facts(self.memory, 101)
        controller = self.open()
        self.assertEqual(len(controller.items["memories"]), 50)
        self.assertEqual(controller.memory_page["total"], 101)
        first_ids = set(controller.trees["memories"].get_children())
        self.assertIn("disabled", controller.previous_page_button.state())
        controller.next_page_button.invoke()
        drain(controller)
        self.assertEqual(controller.memory_offset, 50)
        self.assertFalse(first_ids.intersection(controller.trees["memories"].get_children()))
        controller.next_page_button.invoke()
        drain(controller)
        self.assertEqual(controller.memory_offset, 100)
        self.assertEqual(len(controller.items["memories"]), 1)
        identifier = controller.items["memories"][0]["id"]
        tree = controller.trees["memories"]
        values = tree.item(str(identifier), "values")
        self.assertEqual(values[2:4], ("2020-01-02T03:04:05", "2020-01-02T03:04:05"))
        select(controller, "memories", identifier)
        with patch("memory_ui.messagebox.askyesno", side_effect=AssertionError("No second click")):
            controller.action_buttons["forget"].invoke()
            drain(controller)
        self.assertEqual(controller.memory_offset, 50)
        self.assertEqual(controller.memory_page["total"], 100)
        self.assertIn("disabled", controller.next_page_button.state())
        controller.searches["memories"].set("fixture 00001")
        controller._refresh_memory_search()
        drain(controller)
        self.assertEqual(controller.memory_offset, 0)
        self.assertEqual([row["id"] for row in controller.items["memories"]], [2])
        self.assertEqual(controller.memory_page["total"], 1)
        self.assertIn("100 ativas", controller.counts["memories"].cget("text"))
        controller.searches["memories"].set("")
        controller._refresh_memory_search()
        drain(controller)
        self.assertEqual(len(controller.items["memories"]), 50)
        self.assertEqual(controller.memory_page["total"], 100)

    def test_pending_replacement_preview_searches_beyond_current_active_page(self):
        from tests.test_memory_paging import seed_facts
        seed_facts(self.memory, 80, kind="preferencia")
        proposal = self.proposal(title="Fixture 00000", content="Novo conteúdo proposto")
        controller = self.open("pending")
        self.assertNotIn(1, [row["id"] for row in controller.items["memories"]])
        select(controller, "pending", proposal["id"])
        detail = controller.details["pending"].get("1.0", "end")
        self.assertIn("SUBSTITUI", detail)
        self.assertIn("Conteúdo durável número 00000", detail)

    def test_query_changed_during_inflight_read_refreshes_latest_query_and_cleans_timer(self):
        from tests.test_memory_paging import seed_facts
        seed_facts(self.memory, 80)
        controller = self.open()
        original = self.memory.records_page
        entered, release = threading.Event(), threading.Event()
        def delayed(**kwargs):
            entered.set()
            release.wait(3)
            return original(**kwargs)
        with patch.object(self.memory, "records_page", side_effect=delayed):
            controller.refresh()
            self.assertTrue(entered.wait(1))
            controller.searches["memories"].set("fixture 00000")
            controller._refresh_memory_search()
            self.assertTrue(controller._memory_refresh_pending)
            controller.searches["memories"].set("fixture 00002")
            release.set()
            drain(controller)
        self.assertEqual([row["id"] for row in controller.items["memories"]], [3])
        controller.searches["memories"].set("pending timer")
        token = controller._memory_query_after
        self.assertIn(token, self.root.tk.call("after", "info"))
        controller.close()
        self.assertNotIn(token, self.root.tk.call("after", "info"))
        self.assertIsNone(controller._memory_query_after)
        self.assertEqual(controller.searches, {})

    def test_theme_generic_styles_and_layout_800x560_at_100_125_150_percent(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")  # Existing main App theme; UI must preserve it.
        style.configure("Modern.TLabel", foreground="#123456")
        original_theme = style.theme_use()
        originals = {name: {key: str(value) for key, value in (style.configure(name) or {}).items()} for name in
                     ("TButton", "TLabel", "TFrame", "Treeview", "Modern.TLabel")}
        original_scaling = float(self.root.tk.call("tk", "scaling"))
        try:
            for percent in (100, 125, 150):
                with self.subTest(percent=percent):
                    self.root.tk.call("tk", "scaling", (96 / 72) * percent / 100)
                    controller = self.open()
                    controller.dialog.geometry("800x560+20000+20000")
                    controller.dialog.deiconify()
                    self.root.update()
                    for tab in TABS:
                        controller.select_tab(tab)
                        self.root.update()
                        measured = measure_layout(controller)
                        self.assertEqual(measured["violations"], [])
                        self.assertGreaterEqual(measured["tree_height"], 55)
                        self.assertGreaterEqual(measured["detail_height"], 40)
                    editor = controller._add_manual_memory()
                    editor.window.geometry("680x540+20000+20000")
                    self.root.update()
                    measured = measure_layout(controller)
                    self.assertEqual(measured["violations"], [])
                    editor.close()
                    controller.close()
                    self.assertEqual(style.theme_use(), original_theme)
                    for name, expected in originals.items():
                        self.assertEqual({key: str(value) for key, value in (style.configure(name) or {}).items()}, expected, name)
        finally:
            self.root.tk.call("tk", "scaling", original_scaling)


if __name__ == "__main__":
    unittest.main(verbosity=2)
