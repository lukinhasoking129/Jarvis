"""Real Tk, synthetic temporary services only; no App/model/auth/network/OS jobs.

Only the real capabilities builder and shared scroll host are exercised. Dialogs,
file pickers and every external entry point used by this fixture are patched.
Tk scaling 2.0 represents 150% of the conventional 96-DPI Tk scale (4/3), not
native Windows per-monitor DPI certification.
"""
from __future__ import annotations

import gc
from pathlib import Path
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from capabilities_ui import show_capabilities


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


class OwnerTk:
    """Intercept the actual Tcl interpreter boundary, including worker calls."""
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


class TemporaryConnectors:
    """Blocking operations never touch OAuth, DPAPI, credentials or user data."""
    def __init__(self, directory):
        self.path = Path(directory) / "synthetic-oauth.json"
        self.path.write_text('{"installed": {"client_id": "synthetic-only"}}', encoding="utf-8")
        self.started, self.release = threading.Event(), threading.Event()
        self.calls, self.workers = [], []
        self.connected = False
        self.error = None
        self.service_busy = False
        self.lock = threading.Lock()

    def status(self):
        with self.lock:
            return {"connected": self.connected, "busy": self.service_busy,
                    "dependency_available": True, "token_storage": "synthetic temporary service"}

    def _operation(self, action, path=None):
        with self.lock:
            self.calls.append((action, path, threading.get_ident()))
            self.workers.append(threading.current_thread())
        self.started.set()
        if not self.release.wait(5):
            raise TimeoutError("synthetic connector was not released")
        if self.error:
            raise RuntimeError(self.error)
        with self.lock:
            self.connected = action == "connect"

    def connect(self, path):
        self._operation("connect", path)

    def disconnect(self):
        self._operation("disconnect")


class CapabilitiesUITests(unittest.TestCase):
    def setUp(self):
        gc.collect()  # Collect older Tk cycles on their owner before workers start.
        self.temp = tempfile.TemporaryDirectory(prefix="jarvis-capabilities-test-")
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.temp.cleanup()
            self.skipTest(str(exc))
        self.root.withdraw()
        self.owner = threading.get_ident()
        self.tk_errors, self.callback_errors, self.unraisable = [], [], []
        self.root.tk = OwnerTk(self.root.tk, self.owner, self.tk_errors)
        self.root.report_callback_exception = lambda *args: self.callback_errors.append(str(args[1]))
        self.service = TemporaryConnectors(self.temp.name)
        self.creative = Mock(return_value=[{"id": "blender-synthetic", "installed": False}])
        self.specialists = Mock(return_value=[{"id": "review-synthetic", "installed": True}])
        self.notices = Mock(return_value=[{"title": f"Entrega sintética {index:02d}"} for index in range(12)])
        self.app = SimpleNamespace(root=self.root, personal_connectors=self.service,
            creative_tasks=SimpleNamespace(list_agents=self.creative),
            specialist_agents=SimpleNamespace(agents=self.specialists),
            completion_notices=SimpleNamespace(snapshot=self.notices))
        self.messages = []
        self.patches = [
            patch("capabilities_ui.filedialog.askopenfilename", side_effect=self.choose_file),
            patch("capabilities_ui.messagebox.askyesno", side_effect=self.confirm),
            patch("capabilities_ui.messagebox.showinfo", side_effect=self.message),
            patch("capabilities_ui.messagebox.showerror", side_effect=self.message),
            patch("webbrowser.open", side_effect=AssertionError("real browser forbidden")),
            patch("subprocess.Popen", side_effect=AssertionError("OS subprocess forbidden")),
            patch("socket.create_connection", side_effect=AssertionError("network forbidden")),
            patch("socket.socket.connect", side_effect=AssertionError("network forbidden")),
            patch("sys.unraisablehook", side_effect=lambda event: self.unraisable.append(str(event.exc_value))),
        ]
        self.mocks = [mocker.start() for mocker in self.patches]
        self.baseline_after = self.after_ids()
        self.dialogs = []

    def choose_file(self, *args, **kwargs):
        self.assertEqual(threading.get_ident(), self.owner)
        return str(self.service.path)

    def confirm(self, *args, **kwargs):
        self.assertEqual(threading.get_ident(), self.owner)
        return True

    def message(self, *args, **kwargs):
        self.assertEqual(threading.get_ident(), self.owner)
        self.assertTrue(kwargs["parent"].winfo_exists())
        self.messages.append((args, kwargs["parent"]))

    def after_ids(self):
        return set(self.root.tk.splitlist(self.root.tk.call("after", "info")))

    def open(self, size="900x680"):
        dialog = show_capabilities(self.app)
        if dialog not in self.dialogs:
            self.dialogs.append(dialog)
        dialog.geometry(size + "+20000+20000")
        self.root.update()
        return dialog

    def button(self, dialog, text):
        return next(widget for widget in descendants(dialog)
                    if isinstance(widget, ttk.Button) and widget.cget("text") == text)

    def labels(self, dialog):
        return "\n".join(str(widget.cget("text")) for widget in descendants(dialog)
                         if isinstance(widget, ttk.Label))

    def pump_until(self, condition, timeout=3):
        deadline = time.monotonic() + timeout
        while not condition() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.005)
        self.root.update()
        self.assertTrue(condition(), "real Tk queue did not settle before timeout")

    def finish_worker(self):
        self.service.release.set()
        for worker in self.service.workers:
            worker.join(2)
            self.assertFalse(worker.is_alive(), "synthetic connector worker leaked")

    def tearDown(self):
        self.finish_worker()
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
        self.temp.cleanup()
        self.assertEqual(self.tk_errors, [], "wrong-thread Tcl access")
        self.assertEqual(self.callback_errors, [])
        self.assertEqual(self.unraisable, [])

    def test_singleton_real_host_and_destroy_release(self):
        first = self.open()
        self.assertIs(show_capabilities(self.app), first)
        self.assertEqual(sum(isinstance(child, tk.Toplevel) for child in self.root.winfo_children()), 1)
        self.creative.assert_called_once()
        self.specialists.assert_called_once()
        first.destroy()
        self.root.update()
        self.assertIsNone(self.app._capabilities_dialog)
        self.assertEqual(self.after_ids(), self.baseline_after)
        self.assertIsNot(self.open(), first)

    def test_child_receives_existing_settings_grab_and_restores_on_close(self):
        settings = tk.Toplevel(self.root)
        settings.geometry('400x300+20000+20000')
        self.root.update()
        settings.grab_set()
        dialog = self.open()
        self.assertIs(self.root.grab_current(), dialog)
        self.assertEqual(str(dialog.transient()), str(settings))
        dialog.destroy()
        self.root.update()
        self.assertIs(self.root.grab_current(), settings)
        settings.destroy()

    def test_closing_child_does_not_take_grab_from_newer_modal(self):
        settings = tk.Toplevel(self.root)
        self.root.update()
        settings.grab_set()
        dialog = self.open()
        newer = tk.Toplevel(self.root)
        self.root.update()
        newer.grab_set()
        dialog.destroy()
        self.root.update()
        self.assertIs(self.root.grab_current(), newer)
        newer.destroy()
        settings.destroy()

    def test_reopen_while_connect_blocked_prevents_duplicate_consent(self):
        first = self.open()
        self.button(first, "Autorizar Google…").invoke()
        self.assertTrue(self.service.started.wait(1))
        operation = self.app._connector_operation
        first.destroy()
        second = self.open()
        self.assertIs(self.app._connector_operation, operation)
        button = self.button(second, "Autorizar Google…")
        self.assertIn("disabled", button.state())
        # Even direct invocation of the Tcl command bypassing the disabled widget
        # must reject before opening a file picker or asking for fresh consent.
        self.root.tk.call(str(button.cget("command")))
        self.button(second, "Desconectar token local").invoke()
        self.assertEqual(self.mocks[0].call_count, 1)
        self.assertEqual(self.mocks[1].call_count, 1)
        self.assertEqual(len(self.service.calls), 1)
        self.assertTrue(operation["busy"])
        self.assertIn("em andamento", self.labels(second))
        self.finish_worker()
        self.pump_until(lambda: not operation["busy"])
        self.assertNotIn("disabled", button.state())
        self.assertEqual(len(self.messages), 1)
        self.assertIs(self.messages[0][1], second)
        self.assertIn("presente", self.labels(second))
        self.assertNotEqual(self.service.calls[0][2], self.owner)

    def test_close_before_completion_keeps_result_until_reopen(self):
        dialog = self.open()
        self.button(dialog, "Autorizar Google…").invoke()
        self.assertTrue(self.service.started.wait(1))
        dialog.destroy()
        self.root.update()
        self.assertEqual(self.after_ids(), self.baseline_after)
        self.finish_worker()
        self.assertEqual(self.app._connector_operation["results"].qsize(), 1)
        self.assertEqual(self.messages, [])
        self.assertTrue(self.app._connector_operation["busy"])
        fresh = self.open()
        self.pump_until(lambda: not self.app._connector_operation["busy"])
        self.assertEqual(self.app._connector_operation["results"].qsize(), 0)
        self.assertEqual(len(self.messages), 1)
        self.assertIs(self.messages[0][1], fresh)

    def test_disconnect_is_nonblocking_and_result_updates_current_view(self):
        self.service.connected = True
        dialog = self.open()
        self.button(dialog, "Desconectar token local").invoke()
        # Returning here while the worker is blocked proves the UI callback does
        # not wait for disk/service completion; no fragile elapsed-time budget.
        self.assertTrue(self.service.started.wait(1))
        self.assertFalse(self.service.release.is_set())
        self.assertTrue(self.app._connector_operation["busy"])
        heartbeat = []
        self.root.after(0, lambda: heartbeat.append(True))
        self.root.update()
        self.assertEqual(heartbeat, [True])
        self.assertEqual(self.service.calls[0][0], "disconnect")
        self.assertNotEqual(self.service.calls[0][2], self.owner)
        self.finish_worker()
        self.pump_until(lambda: not self.app._connector_operation["busy"])
        self.assertIn("Token local: ausente", self.labels(dialog))
        self.assertIn("Revogue", self.messages[0][0][1])

    def test_worker_error_is_queued_without_exception_object_or_lost_busy(self):
        self.service.error = "synthetic consent rejected"
        dialog = self.open()
        self.button(dialog, "Autorizar Google…").invoke()
        self.assertTrue(self.service.started.wait(1))
        self.finish_worker()
        queued = self.app._connector_operation["results"].get_nowait()
        self.assertEqual(queued, (False, "synthetic consent rejected"))
        self.assertTrue(all(isinstance(item, (bool, str)) for item in queued))
        self.app._connector_operation["results"].put(queued)
        self.pump_until(lambda: not self.app._connector_operation["busy"])
        self.assertEqual(self.messages[0][0], ("Conexão não concluída", self.service.error))
        self.assertNotIn("disabled", self.button(dialog, "Autorizar Google…").state())

    def test_cancelled_picker_declined_consent_and_service_busy_have_no_worker(self):
        dialog = self.open()
        button = self.button(dialog, "Autorizar Google…")
        self.mocks[0].side_effect = None
        self.mocks[0].return_value = ""
        button.invoke()
        self.mocks[1].assert_not_called()
        self.mocks[0].return_value = str(self.service.path)
        self.mocks[1].side_effect = None
        self.mocks[1].return_value = False
        button.invoke()
        self.assertEqual(self.service.calls, [])
        self.service.service_busy = True
        self.mocks[0].reset_mock()
        button.invoke()
        self.mocks[0].assert_not_called()
        self.assertFalse(self.app._connector_operation["busy"])
        self.assertEqual(self.service.calls, [])

    def test_google_write_checkboxes_default_off_preserve_legacy_readonly_connect(self):
        dialog = self.open()
        checkboxes = [widget for widget in descendants(dialog)
                      if isinstance(widget, ttk.Checkbutton)]
        self.assertEqual(len(checkboxes), 2)
        self.assertTrue(all(not dialog.getboolean(dialog.getvar(widget.cget("variable")))
                            for widget in checkboxes))
        # This fixture deliberately retains connect(path), without **kwargs or any
        # model-supplied approved argument. Default UI must preserve that contract.
        with patch.object(self.service, "connect", wraps=self.service.connect) as connect:
            self.button(dialog, "Autorizar Google…").invoke()
            self.assertTrue(self.service.started.wait(1))
            connect.assert_called_once_with(str(self.service.path))
            self.assertIn("Somente leitura", self.mocks[1].call_args.args[1])
            self.finish_worker()
            self.pump_until(lambda: not self.app._connector_operation["busy"])
        self.assertNotEqual(self.service.calls[0][2], self.owner)

    def test_google_explicit_write_scope_list_is_frozen_before_human_consent(self):
        for selected in (("calendar",), ("gmail",), ("calendar", "gmail")):
            with self.subTest(selected=selected):
                dialog = self.open()
                checkboxes = [widget for widget in descendants(dialog)
                              if isinstance(widget, ttk.Checkbutton)]
                self.assertEqual(len(checkboxes), 2)
                for name, checkbox in zip(("calendar", "gmail"), checkboxes):
                    self.assertFalse(dialog.getboolean(dialog.getvar(checkbox.cget("variable"))))
                    if name in selected:
                        checkbox.invoke()
                def consent(*args, **kwargs):
                    self.assertEqual(threading.get_ident(), self.owner)
                    self.assertFalse(self.app._connector_operation["busy"])
                    self.assertEqual(self.service.calls, [])  # no worker before consent
                    self.assertIn("Permissões ADICIONAIS de escrita: " + ", ".join(selected), args[1])
                    self.assertIn("Cada operação exige nova confirmação", args[1])
                    # A modal can process UI events. Later changes cannot broaden
                    # the scopes captured in the exact request being approved.
                    for checkbox in checkboxes:
                        checkbox.invoke()
                    return True
                self.mocks[1].side_effect = consent
                def connect(path, *, write_scopes):
                    self.assertIs(type(write_scopes), list)
                    self.assertEqual(write_scopes, list(selected))
                    self.service._operation("connect", path)
                with patch.object(self.service, "connect", side_effect=connect) as called:
                    self.button(dialog, "Autorizar Google…").invoke()
                    self.assertTrue(self.service.started.wait(1))
                    called.assert_called_once_with(str(self.service.path), write_scopes=list(selected))
                    self.finish_worker()
                    self.pump_until(lambda: not self.app._connector_operation["busy"])
                self.assertNotEqual(self.service.calls[0][2], self.owner)
                dialog.destroy()
                self.root.update()
                self.assertEqual(self.after_ids(), self.baseline_after)
                self.service.calls.clear()
                self.service.started.clear()

    def test_google_selected_write_denial_starts_no_auth_and_reopen_resets_opt_in(self):
        dialog = self.open()
        checkboxes = [widget for widget in descendants(dialog)
                      if isinstance(widget, ttk.Checkbutton)]
        for checkbox in checkboxes:
            checkbox.invoke()
        self.mocks[1].side_effect = None
        self.mocks[1].return_value = False
        with patch.object(self.service, "connect", wraps=self.service.connect) as connect:
            self.button(dialog, "Autorizar Google…").invoke()
            connect.assert_not_called()
        self.assertEqual(self.service.calls, [])
        self.assertFalse(self.service.started.is_set())
        self.assertFalse(self.app._connector_operation["busy"])
        self.assertIn("calendar, gmail", self.mocks[1].call_args.args[1])
        dialog.destroy()
        self.root.update()
        self.assertEqual(self.after_ids(), self.baseline_after)
        reopened = self.open()
        fresh = [widget for widget in descendants(reopened)
                 if isinstance(widget, ttk.Checkbutton)]
        self.assertEqual(len(fresh), 2)
        self.assertTrue(all(not reopened.getboolean(reopened.getvar(widget.cget("variable")))
                            for widget in fresh))

    def test_agents_notices_and_explicit_capability_limits(self):
        dialog = self.open()
        self.pump_until(lambda: self.notices.call_count > 0)
        text = self.labels(dialog)
        for expected in ("blender-synthetic", "review-synthetic", "MESMO", "não executam a entrega",
                         "sem conectores de leitura autenticados", "Não informe senha", "Entrega sintética 09"):
            self.assertIn(expected, text)
        self.assertNotIn("Entrega sintética 10", text)
        self.notices.return_value = []
        self.pump_until(lambda: "Nenhuma conclusão nesta execução." in self.labels(dialog))

    def test_destroy_before_initial_idle_and_poll_cancels_all_after_ids(self):
        dialog = show_capabilities(self.app)  # Deliberately do not update/finish idle.
        self.dialogs.append(dialog)
        self.assertTrue(self.after_ids() - self.baseline_after)
        dialog.destroy()
        self.root.update()
        self.assertEqual(self.after_ids(), self.baseline_after)
        self.assertIsNone(self.app._capabilities_dialog)
        self.assertIsNone(dialog._jarvis_after(0, lambda: self.fail("closed callback ran")))

    def test_real_scroll_bounds_and_pinned_footer_at_150_percent_tk(self):
        for scaling in (4 / 3, 2.0):
            for size in ("900x680", "640x480"):
                with self.subTest(scaling=scaling, size=size):
                    self.root.tk.call("tk", "scaling", scaling)
                    dialog = self.open(size)
                    self.pump_until(lambda: self.notices.call_count > 0)
                    self.root.update_idletasks()
                    canvas = next(widget for widget in descendants(dialog) if isinstance(widget, tk.Canvas))
                    footer = dialog._jarvis_footer
                    frame = self.root.nametowidget(canvas.itemcget(canvas.find_all()[0], "window"))
                    self.assertEqual((dialog.winfo_width(), dialog.winfo_height()), tuple(map(int, size.split("x"))))
                    self.assertGreater(canvas.winfo_height(), 30)
                    self.assertGreater(frame.winfo_reqheight(), canvas.winfo_height())
                    self.assertLess(canvas.yview()[1], 1)
                    # Content is intentionally taller than its scroll viewport;
                    # all its own children must still fit their content parent.
                    for widget in (*frame.winfo_children(), footer, self.button(dialog, "Fechar")):
                        parent = widget.master
                        self.assertGreaterEqual(widget.winfo_x(), -1)
                        self.assertGreaterEqual(widget.winfo_y(), -1)
                        self.assertLessEqual(widget.winfo_x() + widget.winfo_width(), parent.winfo_width() + 1)
                        self.assertLessEqual(widget.winfo_y() + widget.winfo_height(), parent.winfo_height() + 1)
                        if isinstance(widget, ttk.Button):
                            self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth() - 1)
                            self.assertGreaterEqual(widget.winfo_height(), widget.winfo_reqheight() - 1)
                    footer_y = footer.winfo_rooty()
                    canvas.yview_moveto(1)
                    self.root.update_idletasks()
                    self.assertAlmostEqual(canvas.yview()[1], 1, places=4)
                    self.assertEqual(footer.winfo_rooty(), footer_y)
                    self.assertTrue(self.button(dialog, "Fechar").winfo_viewable())
                    self.assertLessEqual(canvas.winfo_rooty() + canvas.winfo_height(), footer_y)
                    dialog.destroy()
                    self.root.update()


if __name__ == "__main__":
    unittest.main()
