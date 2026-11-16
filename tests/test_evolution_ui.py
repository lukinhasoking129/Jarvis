"""Real Tk plus a small in-memory fake store/host. No App/model/network/hardware."""
from __future__ import annotations

from copy import deepcopy
import gc
import json
import threading
import tkinter as tk
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from evolution_ui import MAX_JSON_CHARS, _json_object, open_evolution


SPEC = {"name": "evo_saudacao", "description": "Saudação declarativa",
        "parameters": {"type": "object", "properties": {"nome": {"type": "string"}}, "required": ["nome"]},
        "steps": [{"op": "template", "text": "Olá {nome}"}],
        "tests": [{"input": {"nome": "Ana"}, "expected": "Olá Ana"}]}


def record(identifier="one", status="pending", passed=1):
    return {"id": identifier, "name": "evo_saudacao", "goal": "Saudação de teste",
            "spec": deepcopy(SPEC), "sha256": "a" * 64, "status": status,
            "tests_passed": passed, "test_count": 1,
            "created_at": "2026-01-01T00:00:00Z", "previous_id": None}


class FakeStore:
    def __init__(self):
        self.rows = {"one": record()}
        self.proposals = []
        self.list_calls = []

    def list(self, limit=50):
        self.list_calls.append(limit)
        return deepcopy(list(self.rows.values())[:limit])

    def get(self, identifier):
        return deepcopy(self.rows.get(identifier))

    def propose(self, goal, spec):
        self.proposals.append((goal, deepcopy(spec)))
        self.rows["two"] = record("two")
        self.rows["two"].update(goal=goal, spec=deepcopy(spec))
        return self.get("two")

    def review(self, *args, **kwargs):
        raise AssertionError("UI must call the host review guard, not store.review")

    def rollback(self, *args, **kwargs):
        raise AssertionError("UI must call the host rollback guard, not store.rollback")


class OwnerTk:
    def __init__(self, interpreter, owner, errors):
        self.interpreter, self.owner, self.errors = interpreter, owner, errors

    def __getattr__(self, name):
        value = getattr(self.interpreter, name)
        if not callable(value):
            return value
        def checked(*args, **kwargs):
            if threading.get_ident() != self.owner:
                self.errors.append(name)
                raise AssertionError("Tk accessed outside its owner thread")
            return value(*args, **kwargs)
        return checked


class JSONTests(unittest.TestCase):
    def test_rejects_malformed_duplicate_nonfinite_and_nonobject_data(self):
        for text in ("", "[]", "null", "{} trailing", '{"x":1,"x":2}', '{"x":NaN}',
                     '{"x":Infinity}', " " * (MAX_JSON_CHARS + 1) + "{}", "[" * 1200):
            with self.subTest(text=text[:40]), self.assertRaises(ValueError):
                _json_object(text)
        self.assertEqual(_json_object(json.dumps(SPEC)), SPEC)


class EvolutionUITests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.errors, self.unraisable = [], []
        self.root.tk = OwnerTk(self.root.tk, threading.get_ident(), self.errors)
        self.root.report_callback_exception = lambda *args: self.errors.append(str(args[1]))
        self.store = FakeStore()
        self.prepare = Mock(return_value={"status": "prepared"})
        self.review = Mock(return_value={"status": "active"})
        self.rollback = Mock(return_value={"status": "retired"})
        self.app = SimpleNamespace(root=self.root, evolution=self.store,
                                   prepare_evolution_request=self.prepare,
                                   review_evolution=self.review, rollback_evolution=self.rollback)
        self.patches = [
            patch("evolution_ui.messagebox.askyesno", return_value=True),
            patch("evolution_ui.messagebox.showerror"),
            patch("socket.socket.connect", side_effect=AssertionError("network forbidden")),
            patch("socket.create_connection", side_effect=AssertionError("network forbidden")),
            patch("subprocess.Popen", side_effect=AssertionError("subprocess forbidden")),
            patch("sys.unraisablehook", side_effect=lambda event: self.unraisable.append(str(event.exc_value))),
        ]
        self.confirm, self.message, *_ = [item.start() for item in self.patches]
        self.after_before = self.after_ids()

    def after_ids(self):
        return set(self.root.tk.splitlist(self.root.tk.call("after", "info")))

    def open(self):
        dialog = open_evolution(self.app)
        dialog.geometry("640x480+20000+20000")
        self.root.update()
        return dialog._evolution_controller

    def select(self, view, identifier="one"):
        row = next(row for row, value in view.records.items() if value == identifier)
        view.tree.selection_set(row)
        self.root.update()
        return view.selected

    def fill(self, view, goal="Saudar por nome", spec=None):
        view.goal.insert("1.0", goal)
        view.spec.insert("1.0", json.dumps(SPEC if spec is None else spec, ensure_ascii=False))

    def tearDown(self):
        for child in list(self.root.winfo_children()):
            child.destroy()
        self.root.update()
        self.assertEqual(self.after_ids(), self.after_before)
        self.root.destroy()
        del self.root.report_callback_exception
        self.app = self.root = None
        gc.collect()
        for item in reversed(self.patches):
            item.stop()
        self.assertEqual(self.errors, [])
        self.assertEqual(self.unraisable, [])

    def test_singleton_cleanup_reopen_and_no_polling(self):
        view = self.open()
        self.assertIs(open_evolution(self.app), view.dialog)
        self.assertEqual(self.after_ids(), self.after_before)
        self.assertEqual(self.store.list_calls, [50])
        view.dialog.destroy()
        self.root.update()
        self.assertIsNone(self.app._evolution_dialog)
        self.assertTrue(view.closed)
        self.assertIsNot(self.open(), view)

    def test_handoff_restores_settings_grab(self):
        settings = tk.Toplevel(self.root)
        settings.geometry("400x300+20000+20000")
        self.root.update()
        settings.grab_set()
        view = self.open()
        self.assertIs(self.root.grab_current(), view.dialog)
        view.dialog.destroy()
        self.root.update()
        self.assertIs(self.root.grab_current(), settings)
        settings.destroy()

    def test_destroy_does_not_take_grab_from_newer_modal(self):
        view = self.open()
        newer = tk.Toplevel(self.root)
        self.root.update()
        newer.grab_set()
        view.dialog.destroy()
        self.root.update()
        self.assertIs(self.root.grab_current(), newer)
        newer.destroy()

    def test_prepare_only_fills_host_composer_and_preserves_fields(self):
        view = self.open()
        self.fill(view)
        view.prepare()
        self.prepare.assert_called_once_with("Saudar por nome")
        self.assertEqual(view.goal.get("1.0", "end-1c"), "Saudar por nome")
        self.assertEqual(self.store.proposals, [])
        self.review.assert_not_called()
        self.rollback.assert_not_called()
        self.confirm.assert_not_called()

    def test_empty_and_overlong_goal_never_call_host(self):
        view = self.open()
        view.prepare()
        view.goal.insert("1.0", "x" * 4001)
        view.prepare()
        self.assertEqual(self.message.call_count, 2)
        self.prepare.assert_not_called()

    def test_valid_json_creates_pending_only_and_shows_readonly_details(self):
        view = self.open()
        self.fill(view)
        view.propose()
        self.root.update()
        self.assertEqual(self.store.proposals, [("Saudar por nome", SPEC)])
        self.assertEqual(view.selected["id"], "two")
        self.assertEqual(view.details.cget("state"), "disabled")
        details = json.loads(view.details.get("1.0", "end-1c"))
        for key in ("goal", "spec", "sha256", "status", "tests_passed", "test_count"):
            self.assertIn(key, details)
        self.review.assert_not_called()
        self.rollback.assert_not_called()

    def test_invalid_json_and_store_validation_error_do_not_activate(self):
        view = self.open()
        self.fill(view)
        view.spec.delete("1.0", "end")
        view.spec.insert("1.0", "not JSON")
        view.propose()
        self.assertEqual(self.store.proposals, [])
        view.spec.delete("1.0", "end")
        view.spec.insert("1.0", json.dumps(SPEC))
        with patch.object(self.store, "propose", side_effect=ValueError("Operação não permitida")):
            view.propose()
        self.assertEqual(self.message.call_count, 2)
        self.review.assert_not_called()

    def test_activate_uses_host_and_hash_actually_shown_before_confirmation(self):
        view = self.open()
        self.select(view)
        self.store.rows["one"]["sha256"] = "b" * 64
        view.review(True)
        self.review.assert_called_once_with("one", activate=True, expected_hash="a" * 64)
        summary = self.confirm.call_args.args[1]
        self.assertIn("Testes limitados aprovados não são prova", summary)
        self.assertIn("Não executa Python arbitrário", summary)
        self.assertEqual(self.confirm.call_args.kwargs["parent"], view.dialog)

    def test_reject_and_cancel_activation(self):
        view = self.open()
        self.select(view)
        self.confirm.return_value = False
        view.review(True)
        self.review.assert_not_called()
        self.confirm.return_value = True
        view.review(False)
        self.review.assert_called_once_with("one", activate=False, expected_hash="a" * 64)

    def test_failed_tests_or_nonpending_cannot_activate_even_direct_callback(self):
        self.store.rows["one"].update(tests_passed=0)
        view = self.open()
        self.select(view)
        self.assertIn("disabled", view.buttons["activate"].state())
        view.review(True)
        self.review.assert_not_called()
        self.store.rows["one"].update(status="archived", tests_passed=1)
        view.refresh()
        view.review(True)
        view.review(False)
        self.review.assert_not_called()
        self.confirm.assert_not_called()

    def test_rollback_only_selected_active_and_host_receives_exact_hash(self):
        view = self.open()
        self.select(view)
        view.rollback()
        self.rollback.assert_not_called()
        self.store.rows["one"]["status"] = "active"
        view.refresh()
        view.rollback()
        self.rollback.assert_called_once_with("one", expected_hash="a" * 64)

    def test_real_temporary_store_propose_activate_rollback(self):
        from evolution_store import EvolutionStore
        with tempfile.TemporaryDirectory(prefix="jarvis-evolution-ui-") as directory:
            store = EvolutionStore(Path(directory) / "synthetic.sqlite3")
            self.app.evolution = store
            self.app.review_evolution = lambda identifier, **kwargs: store.review(identifier, **kwargs)
            self.app.rollback_evolution = lambda identifier, **kwargs: store.rollback(identifier, **kwargs)
            view = self.open()
            self.fill(view)
            view.propose()
            self.root.update()
            identifier = view.selected["id"]
            self.assertEqual(store.get(identifier)["status"], "pending")
            self.assertIn("test_results", json.loads(view.details.get("1.0", "end-1c")))
            view.review(True)
            self.assertEqual(store.get(identifier)["status"], "active")
            view.rollback()
            self.assertEqual(store.get(identifier)["status"], "retired")
            view.dialog.destroy()
            self.root.update()

    def test_host_value_error_is_visible_and_no_state_change_is_presumed(self):
        view = self.open()
        self.select(view)
        self.review.side_effect = ValueError("Aguarde a sessão ficar ociosa")
        view.review(True)
        self.assertIn("ociosa", self.message.call_args.args[1])
        self.assertEqual(self.store.rows["one"]["status"], "pending")

    def test_guard_refusal_is_not_reported_as_success(self):
        view = self.open()
        self.select(view)
        self.review.return_value = (False, "Aguarde: sessão ocupada")
        view.review(True)
        self.assertIn("ocupada", view.notice.cget("text"))
        self.message.assert_called_once()
        self.assertEqual(self.store.rows["one"]["status"], "pending")

    def test_refresh_loads_current_state_no_automatic_first_selection(self):
        view = self.open()
        self.assertIsNone(view.selected)
        self.store.rows["one"]["status"] = "rejected"
        self.select(view)
        self.assertEqual(view.selected["status"], "rejected")
        self.assertIn("disabled", view.buttons["activate"].state())

    def test_640x480_at_large_tk_scale_keeps_footer_reachable(self):
        self.root.tk.call("tk", "scaling", 2.0)
        view = self.open()
        footer = view.dialog._jarvis_footer
        self.assertLessEqual(footer.winfo_y() + footer.winfo_height(), view.dialog.winfo_height())
        for button in view.buttons.values():
            self.assertGreater(button.winfo_width(), 1)
            self.assertGreaterEqual(button.winfo_x(), 0)
            self.assertLessEqual(button.winfo_x() + button.winfo_width(), footer.winfo_width())
            self.assertLessEqual(button.winfo_y() + button.winfo_height(), footer.winfo_height())
        canvases = [child for child in view.dialog.winfo_children() if isinstance(child, tk.Frame)]
        self.assertTrue(canvases)  # Shared host owns the vertically scrollable content.


if __name__ == "__main__":
    unittest.main()
