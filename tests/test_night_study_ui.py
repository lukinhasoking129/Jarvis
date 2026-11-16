"""Real Tk with a bounded fake host: no App/model/index/network/user data.

The host snapshot changes under a plain lock to represent the independently
owned service. No worker is created by the dialog or by this fixture.
"""
from __future__ import annotations

import gc
import threading
import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from night_study_ui import (DEFAULT_CONFIG, NUMERIC_BOUNDS,
                            show_night_study_dialog, validate_night_study_config)


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


class OwnerTk:
    """Intercept the real Tcl boundary and reject every worker-thread access."""
    def __init__(self, interpreter, owner, errors):
        self.interpreter, self.owner, self.errors = interpreter, owner, errors

    def __getattr__(self, name):
        value = getattr(self.interpreter, name)
        if not callable(value):
            return value
        def checked(*args, **kwargs):
            if threading.get_ident() != self.owner:
                self.errors.append((name, threading.get_ident()))
                raise AssertionError("Tk accessed outside the creating thread")
            return value(*args, **kwargs)
        return checked


class FakeNightStudyApp:
    """Only the confirmed seven-field/callback API; no real service objects."""
    def __init__(self, root):
        self.root = root
        self._night_study_dialog = None
        self.config = dict(DEFAULT_CONFIG)
        self.running = False
        self.status_message = "Serviço sintético pronto"
        self.summary = "Resumo sintético"
        self.calls = []
        self.apply_result = (True, "Configuração sintética salva")
        self.start_result = (True, "Estudo sintético solicitado")
        self.stop_result = (True, "Parada sintética solicitada")
        self.configure_learning = Mock(return_value="review-controller")

    def night_study_snapshot(self):
        self.calls.append(("snapshot", threading.get_ident()))
        return {
            "config": dict(self.config),
            "status": {"running": self.running, "message": self.status_message},
            "latest": {"summary": self.summary},
        }

    def apply_night_study_config(self, config):
        self.calls.append(("apply", threading.get_ident(), dict(config)))
        if self.apply_result[0]:
            self.config = dict(config)
        return self.apply_result

    def start_night_study(self, manual=True):
        self.calls.append(("start", threading.get_ident(), manual))
        if self.start_result[0]:
            self.running = True
        return self.start_result

    def stop_night_study(self):
        self.calls.append(("stop", threading.get_ident()))
        if self.stop_result[0]:
            self.running = False
        return self.stop_result


class NightStudyUITests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.owner = threading.get_ident()
        self.tk_errors, self.callback_errors, self.unraisable = [], [], []
        self.root.tk = OwnerTk(self.root.tk, self.owner, self.tk_errors)
        self.root.report_callback_exception = lambda *args: self.callback_errors.append(args)
        self.app = FakeNightStudyApp(self.root)
        self.messages = []
        self.patches = [
            patch("night_study_ui.messagebox.showerror", side_effect=self.message),
            patch("sys.unraisablehook", side_effect=lambda event: self.unraisable.append(str(event.exc_value))),
            patch("socket.socket.connect", side_effect=AssertionError("network forbidden")),
            patch("socket.create_connection", side_effect=AssertionError("network forbidden")),
            patch("subprocess.Popen", side_effect=AssertionError("subprocess forbidden")),
        ]
        for mocker in self.patches:
            mocker.start()
        self.baseline_after = self.after_ids()
        self.dialogs = []

    def message(self, *args, **kwargs):
        self.assertEqual(threading.get_ident(), self.owner)
        self.assertTrue(kwargs["parent"].winfo_exists())
        self.messages.append((args, kwargs["parent"]))

    def after_ids(self):
        return set(self.root.tk.splitlist(self.root.tk.call("after", "info")))

    def open(self, owner=None):
        dialog = show_night_study_dialog(self.app, owner)
        if dialog not in self.dialogs:
            self.dialogs.append(dialog)
        dialog.geometry("880x680+20000+20000")
        self.root.update()
        return dialog

    def controller(self, dialog):
        return dialog._night_study_controller

    def button(self, dialog, text):
        return next(widget for widget in descendants(dialog)
                    if isinstance(widget, ttk.Button) and widget.cget("text") == text)

    def labels(self, dialog):
        return "\n".join(str(widget.cget("text")) for widget in descendants(dialog)
                         if isinstance(widget, ttk.Label))

    def pump(self, seconds=0.03):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.002)
        self.root.update()

    def tearDown(self):
        for child in list(self.root.winfo_children()):
            child.destroy()
        self.root.update()
        self.assertEqual(self.after_ids(), self.baseline_after, "dialog left after callbacks")
        self.root.destroy()
        del self.root.report_callback_exception
        self.dialogs.clear()
        self.app = self.root = None
        gc.collect()
        for mocker in reversed(self.patches):
            mocker.stop()
        self.assertEqual(self.tk_errors, [], "wrong-thread Tcl access")
        self.assertEqual(self.callback_errors, [])
        self.assertEqual(self.unraisable, [])

    def test_defaults_limits_and_time_validation(self):
        self.assertFalse(DEFAULT_CONFIG["enabled"])
        self.assertEqual(NUMERIC_BOUNDS, {
            "max_minutes": (1, 180), "max_documents": (1, 32),
            "max_pending": (1, 24), "max_db_mb": (4, 128)})
        valid = dict(DEFAULT_CONFIG, start="23:30", end="01:15", enabled=True)
        parsed = validate_night_study_config(valid)
        self.assertEqual(parsed, valid)
        self.assertIsNot(parsed, valid)
        for key, bad in (("start", "24:00"), ("end", "02:60"), ("start", "2:00"),
                         ("start", ""), ("end", None)):
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                validate_night_study_config(dict(valid, **{key: bad}))
        with self.assertRaisesRegex(ValueError, "24 horas"):
            validate_night_study_config(dict(valid, start="02:00", end="02:00"))
        for key, (minimum, maximum) in NUMERIC_BOUNDS.items():
            for bad in (minimum - 1, maximum + 1, "1.5", "", True, None, "1e2"):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    validate_night_study_config(dict(valid, **{key: bad}))
            for good in (minimum, maximum, str(minimum)):
                with self.subTest(key=key, good=good):
                    self.assertEqual(validate_night_study_config(dict(valid, **{key: good}))[key],
                                     int(good))

    def test_singleton_real_host_defaults_copy_and_bounded_polling(self):
        dialog = self.open()
        self.assertIs(show_night_study_dialog(self.app), dialog)
        self.assertEqual(sum(isinstance(child, tk.Toplevel) for child in self.root.winfo_children()), 1)
        controller = self.controller(dialog)
        self.assertFalse(controller.vars["enabled"].get())
        self.assertEqual(len(controller.spinboxes), 4)
        for key, (minimum, maximum) in NUMERIC_BOUNDS.items():
            spinbox = controller.spinboxes[key]
            self.assertEqual((int(float(spinbox.cget("from"))), int(float(spinbox.cget("to")))),
                             (minimum, maximum))
        text = self.labels(dialog)
        for expected in ("KnowledgeBase", "autorizado", "web, nuvem, ferramentas, ações",
                         "pendente de revisão humana", "modelo local é descarregado"):
            self.assertIn(expected, text)
        self.assertIn("Resumo sintético", text)
        self.pump(1.05)
        self.assertGreaterEqual(sum(call[0] == "snapshot" for call in self.app.calls), 2)
        self.assertTrue(all(call[1] == self.owner for call in self.app.calls))
        dialog.destroy()
        self.root.update()
        self.assertIsNone(self.app._night_study_dialog)
        self.assertIsNone(dialog._night_study_controller)
        self.assertEqual(self.after_ids(), self.baseline_after)
        self.assertIsNot(self.open(), dialog)

    def test_modal_handoff_and_review_passes_real_owner(self):
        settings = tk.Toplevel(self.root)
        settings.geometry("400x300+20000+20000")
        self.root.update()
        settings.grab_set()
        dialog = self.open(owner=settings)
        self.assertIs(self.root.grab_current(), dialog)
        self.assertEqual(str(dialog.transient()), str(settings))
        # ttk.Button.invoke() exposes Tcl's empty return; use the real button for
        # dispatch and inspect its exact Python host call separately.
        self.button(dialog, "Revisar propostas").invoke()
        self.app.configure_learning.assert_called_once_with(owner=dialog)
        self.app.configure_learning.reset_mock()
        self.assertEqual(self.controller(dialog).review(), "review-controller")
        self.app.configure_learning.assert_called_once_with(owner=dialog)
        dialog.destroy()
        self.root.update()
        self.assertIs(self.root.grab_current(), settings)
        settings.destroy()

    def test_closing_child_does_not_take_grab_from_newer_modal(self):
        settings = tk.Toplevel(self.root)
        self.root.update()
        settings.grab_set()
        dialog = self.open(owner=settings)
        newer = tk.Toplevel(self.root)
        self.root.update()
        newer.grab_set()
        dialog.destroy()
        self.root.update()
        self.assertIs(self.root.grab_current(), newer)
        newer.destroy()
        settings.destroy()

    def test_save_exact_config_and_study_now_never_implicitly_saves(self):
        dialog = self.open()
        controller = self.controller(dialog)
        expected = {
            "enabled": True, "start": "23:45", "end": "01:05", "max_minutes": 180,
            "max_documents": 32, "max_pending": 24, "max_db_mb": 128,
        }
        for key, value in expected.items():
            controller.vars[key].set(value)
        self.assertTrue(self.button(dialog, "Salvar").invoke())
        apply_calls = [call for call in self.app.calls if call[0] == "apply"]
        self.assertEqual(len(apply_calls), 1)
        self.assertEqual(apply_calls[0][2], expected)
        self.assertTrue(all(type(apply_calls[0][2][key]) is int for key in NUMERIC_BOUNDS))
        self.app.calls.clear()
        controller.vars["max_documents"].set("7")  # unsaved edit
        self.assertTrue(self.button(dialog, "Estudar agora").invoke())
        self.assertEqual([call for call in self.app.calls if call[0] == "apply"], [])
        starts = [call for call in self.app.calls if call[0] == "start"]
        self.assertEqual(starts, [("start", self.owner, True)])
        self.assertTrue(self.app.running)
        self.assertIn("disabled", self.button(dialog, "Estudar agora").state())
        self.root.tk.call(str(self.button(dialog, "Estudar agora").cget("command")))
        self.assertEqual(len([call for call in self.app.calls if call[0] == "start"]), 1)

    def test_validation_and_every_host_failure_keep_dialog_and_edits(self):
        dialog = self.open()
        controller = self.controller(dialog)
        controller.vars["max_minutes"].set("181")
        self.assertFalse(self.button(dialog, "Salvar").invoke())
        self.assertEqual([call for call in self.app.calls if call[0] == "apply"], [])
        self.assertTrue(dialog.winfo_exists())
        self.assertEqual(controller.vars["max_minutes"].get(), "181")
        controller.vars["max_minutes"].set("45")
        for failure in ((False, "host recusou"), "invalid", None):
            with self.subTest(failure=failure):
                self.app.apply_result = failure
                before = len(self.messages)
                self.assertFalse(self.button(dialog, "Salvar").invoke())
                self.assertTrue(dialog.winfo_exists())
                self.assertEqual(controller.vars["max_minutes"].get(), "45")
                self.assertEqual(len(self.messages), before + 1)
                self.assertNotIn("disabled", self.button(dialog, "Salvar").state())
        def raises(_config):
            raise RuntimeError("synthetic-only backend error")
        self.app.apply_night_study_config = raises
        self.assertFalse(self.button(dialog, "Salvar").invoke())
        self.assertTrue(dialog.winfo_exists())
        self.assertEqual(controller.vars["max_minutes"].get(), "45")

    def test_close_while_running_never_stops_service_and_cancels_poll(self):
        dialog = self.open()
        self.button(dialog, "Estudar agora").invoke()
        self.assertTrue(self.app.running)
        self.app.summary = "Atualização posterior do serviço"
        before_stops = len([call for call in self.app.calls if call[0] == "stop"])
        self.button(dialog, "Fechar").invoke()
        self.root.update()
        self.pump(1.05)
        self.assertTrue(self.app.running)
        self.assertEqual(len([call for call in self.app.calls if call[0] == "stop"]), before_stops)
        self.assertEqual(self.after_ids(), self.baseline_after)
        self.assertEqual(self.messages, [])
        fresh = self.open()
        self.assertTrue(self.app.running)
        self.assertIn("Em execução", self.labels(fresh))
        self.assertIn("Atualização posterior do serviço", self.labels(fresh))
        self.assertTrue(self.button(fresh, "Parar").invoke())
        self.assertFalse(self.app.running)

    def test_worker_attempt_is_rejected_before_any_tk_or_host_callback(self):
        errors = []
        def worker():
            try:
                show_night_study_dialog(self.app)
            except Exception as exc:
                errors.append(exc)
        thread = threading.Thread(target=worker, name="night-study-forbidden-ui-worker")
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RuntimeError)
        self.assertIsNone(self.app._night_study_dialog)
        self.assertEqual(self.app.calls, [])
        self.assertEqual(self.root.winfo_children(), [])

    def test_snapshot_data_is_bounded_and_non_dict_cannot_be_rendered(self):
        class HostObject:
            def __str__(self):
                raise AssertionError("arbitrary object repr forbidden")
        self.app.status_message = HostObject()
        self.app.summary = "x" * 5000
        dialog = self.open()
        text = self.labels(dialog)
        self.assertIn("x" * 1600, text)
        self.assertNotIn("x" * 1601, text)
        self.assertNotIn("HostObject", text)


if __name__ == "__main__":
    unittest.main()
