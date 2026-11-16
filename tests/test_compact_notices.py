"""Silent notice gates and real Tk owner lifecycle; no network/model/audio calls."""
import ast
from pathlib import Path
from types import SimpleNamespace
import sys
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import compact_popup
from completion_notices import CompletionNotices, publish_notice


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


def fixture(**kwargs):
    fields = dict(completion_notices=CompletionNotices(), notifications_enabled=Value(True),
                  closed=False, _central_window_active=True, _central_layout="compact", tray=Mock())
    fields.update(kwargs)
    return SimpleNamespace(**fields)


class NoticeContracts(unittest.TestCase):
    def test_inbox_volatile_bounded_copies_and_dedup_preserved(self):
        notices = CompletionNotices(limit=2, clock=lambda: 7)
        first = notices.record("a", "generic")
        first["title"] = "mutated"
        self.assertIsNone(notices.record("a", "duplicate"))
        self.assertEqual(notices.snapshot()[0]["title"], "generic")
        notices.record("b", "x" * 200, success=False)
        notices.record("c", "last")
        self.assertEqual([item["id"] for item in notices.snapshot()], ["c", "b"])
        self.assertEqual(len(notices.snapshot()[1]["title"]), 160)
        self.assertEqual(CompletionNotices().snapshot(), [])

    def test_task_visual_gate_records_in_every_mode_no_tray(self):
        app = fixture()
        with patch("compact_popup.show_notice") as show:
            for mode in ("central", "panel", "compact", None):
                app._central_layout = mode
                item = publish_notice(app, str(mode), "Tarefa concluída")
                self.assertIsNotNone(item)
            show.assert_called_once()
            self.assertEqual(show.call_args.args[1]["id"], "compact")
            self.assertEqual(len(app.completion_notices.snapshot()), 4)
            app.tray.notify.assert_not_called()

    def test_missing_false_broken_gates_are_fail_closed_and_keep_inbox(self):
        cases = [dict(notifications_enabled=Value(False)), dict(notifications_enabled=None),
                 dict(closed=True), dict(_central_window_active=False)]
        for changes in cases:
            with self.subTest(changes=changes), patch("compact_popup.show_notice") as show:
                app = fixture(**changes)
                self.assertIsNotNone(publish_notice(app, "x", "Tarefa concluída"))
                show.assert_not_called()
                self.assertEqual(len(app.completion_notices.snapshot()), 1)
                app.tray.notify.assert_not_called()
        for missing in ("notifications_enabled", "_central_layout", "_central_window_active"):
            with self.subTest(missing=missing), patch("compact_popup.show_notice") as show:
                app = fixture()
                delattr(app, missing)
                publish_notice(app, "x", "Tarefa concluída")
                show.assert_not_called()
        app = fixture(notifications_enabled=SimpleNamespace(get=Mock(side_effect=tk.TclError())))
        self.assertFalse(compact_popup.eligible(app))

    def test_dedup_and_mode_return_never_replay(self):
        app = fixture(_central_layout="panel")
        with patch("compact_popup.show_notice") as show:
            publish_notice(app, "x", "Tarefa concluída")
            app._central_layout = "compact"
            self.assertIsNone(publish_notice(app, "x", "Tarefa concluída"))
            show.assert_not_called()
            publish_notice(app, "y", "Tarefa concluída")
            show.assert_called_once()

    def test_all_mode_eligibility_still_requires_visible_hud(self):
        app = fixture()
        for mode in ("central", "panel", "compact"):
            app._central_layout = mode
            self.assertTrue(compact_popup.eligible(app, compact_only=False))
        del app._central_window_active
        self.assertFalse(compact_popup.eligible(app, compact_only=False))

    def test_no_audio_tray_focus_or_root_reveal_calls_in_notice_sources(self):
        for module in (compact_popup, sys.modules["completion_notices"]):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                    self.assertNotIn(name, {"notify", "bell", "Beep", "PlaySound", "focus_force",
                                            "focus_set", "SetForegroundWindow", "SetFocus"})
                    if name == "deiconify":
                        self.assertNotEqual(ast.unparse(node.func.value), "app.root")


class RealTkNotices(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.root.withdraw()
        self.app = fixture(root=self.root)
        self.errors = []
        self.root.report_callback_exception = lambda *args: self.errors.append(args)
        self.baseline = set(self.root.tk.splitlist(self.root.tk.call("after", "info")))

    def tearDown(self):
        compact_popup.dismiss(self.app)
        self.root.update_idletasks()
        self.assertEqual(set(self.root.tk.splitlist(self.root.tk.call("after", "info"))), self.baseline)
        self.assertEqual(self.errors, [])
        self.root.destroy()

    def pump(self, milliseconds):
        # Process actual Tk timers without a polling loop or external worker.
        variable = tk.BooleanVar(master=self.root, value=False)
        self.root.after(milliseconds, variable.set, True)
        self.root.wait_variable(variable)
        self.root.update_idletasks()

    def show(self, title="Tarefa concluída", **kwargs):
        return compact_popup.show_notice(self.app, {"title": title, "success": True,
                                                   "body": "PRIVATE BODY"}, **kwargs)

    def test_real_toplevel_small_dark_cyan_hidden_root_and_no_private_body(self):
        window = self.show()
        self.assertIsInstance(window, tk.Toplevel)
        self.root.update_idletasks()
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertLessEqual(window.winfo_width(), 340)
        self.assertLessEqual(window.winfo_height(), 132)
        self.assertTrue(window.overrideredirect())
        self.assertEqual(window.cget("bg"), compact_popup.CYAN)
        popup = self.app._compact_notice_popup
        self.assertNotIn("PRIVATE BODY", popup.title.cget("text") + popup.status.cget("text"))
        self.assertEqual(window.grab_current(), None)

    def test_pending_review_subtitle_requires_exact_true_and_latest_resets(self):
        for value, expected in ((True, "Aguarda sua revisão"), (False, "Concluído"),
                                ("pending", "Concluído"), (1, "Concluído"),
                                (None, "Concluído")):
            with self.subTest(value=value):
                window = compact_popup.show_notice(self.app, {
                    "title": "Novo nó", "success": True, "pending_review": value,
                    "body": "PRIVATE BODY"}, compact_only=False)
                self.assertIsNotNone(window)
                self.assertEqual(self.app._compact_notice_popup.status.cget("text"), expected)
        compact_popup.show_notice(self.app, {"title": "Falha", "success": False})
        self.assertEqual(self.app._compact_notice_popup.status.cget("text"), "Requer atenção")

    def test_latest_only_singleton_exactly_two_timers_and_idempotent_close(self):
        window = self.show()
        popup = self.app._compact_notice_popup
        first_ids = set(popup._after_ids)
        self.assertEqual(len(first_ids), 2)
        self.assertIs(self.show("Novo aviso " + "x" * 200), window)
        self.assertEqual(len(popup._after_ids), 2)
        self.assertLessEqual(len(popup.title.cget("text")), 96)
        compact_popup.dismiss(self.app)
        compact_popup.dismiss(self.app)
        self.assertFalse(window.winfo_exists())
        self.assertFalse(popup._after_ids)
        self.assertIsNone(self.app._compact_notice_popup)

    def test_guard_cancels_on_mode_change_no_replay_return(self):
        window = self.show()
        self.app._central_layout = "panel"
        self.pump(compact_popup.GUARD_MS + 40)
        self.assertFalse(window.winfo_exists())
        self.app._central_layout = "compact"
        self.pump(25)
        self.assertIsNone(self.app._compact_notice_popup)

    def test_guard_cancels_on_disabled_closed_or_lost_presence(self):
        for attr, value in (("notifications_enabled", Value(False)), ("closed", True),
                            ("_central_window_active", False)):
            with self.subTest(attr=attr):
                self.app.notifications_enabled = Value(True)
                self.app.closed = False
                self.app._central_window_active = True
                window = self.show()
                setattr(self.app, attr, value)
                self.pump(compact_popup.GUARD_MS + 40)
                self.assertFalse(window.winfo_exists())

    def test_autoexpire_timer_and_external_destroy_remove_all_after_callbacks(self):
        with patch.object(compact_popup, "EXPIRE_MS", 40):
            window = self.show()
            self.pump(70)
            self.assertFalse(window.winfo_exists())
        window = self.show()
        popup = self.app._compact_notice_popup
        window.destroy()
        self.assertFalse(popup._after_ids)
        self.assertIsNone(self.app._compact_notice_popup)

    def test_default_expiry_is_six_seconds_guard_250ms(self):
        self.assertEqual((compact_popup.EXPIRE_MS, compact_popup.GUARD_MS), (6000, 250))
        window = self.show()
        popup = self.app._compact_notice_popup
        self.assertEqual(len(popup._after_ids), 2)
        self.assertTrue(all(self.root.tk.call("after", "info", token) for token in popup._after_ids))
        self.pump(6050)  # Real production expiry, not just an accelerated constant.
        self.assertFalse(window.winfo_exists())
        self.assertFalse(popup._after_ids)

    def test_repeated_show_close_cycles_leave_no_timers_or_toplevels(self):
        for index in range(12):
            window = self.show(f"Aviso {index}")
            popup = self.app._compact_notice_popup
            compact_popup.dismiss(self.app)
            self.assertFalse(window.winfo_exists())
            self.assertFalse(popup._after_ids)
        self.assertEqual(self.root.winfo_children(), [])

    def test_new_node_all_modes_survives_change_and_filtered_dismiss(self):
        for mode in ("central", "panel", "compact"):
            self.app._central_layout = mode
            window = self.show("Novo nó criado", compact_only=False)
            self.assertIsNotNone(window)
            compact_popup.dismiss(self.app, compact_only=True)
            self.pump(compact_popup.GUARD_MS + 30)
            self.assertTrue(window.winfo_exists())
        self.assertFalse(self.app._compact_notice_popup.compact_only)
        compact_popup.dismiss(self.app)

    def test_latest_task_replaces_node_and_becomes_compact_guarded(self):
        window = self.show("Novo nó criado", compact_only=False)
        self.assertIs(self.show(), window)
        self.assertTrue(self.app._compact_notice_popup.compact_only)
        self.app._central_layout = "panel"
        compact_popup.dismiss(self.app, compact_only=True)
        self.assertFalse(window.winfo_exists())

    def test_task_rejected_in_panel_preserves_latest_node(self):
        window = self.show("Novo nó criado", compact_only=False)
        self.app._central_layout = "panel"
        self.assertIsNone(self.show("Tarefa concluída"))
        self.assertTrue(window.winfo_exists())
        self.assertFalse(self.app._compact_notice_popup.compact_only)

    def test_real_toplevel_does_not_take_focus_from_existing_toplevel(self):
        editor = tk.Toplevel(self.root)
        editor.geometry("240x100+40+40")
        entry = tk.Entry(editor)
        entry.pack()
        editor.update()
        entry.focus_force()  # Test setup only: simulate the user's current editor.
        editor.update()
        before = self.root.focus_get()
        self.assertIs(before, entry)
        window = self.show()
        self.root.update()
        self.assertIs(self.root.focus_get(), before)
        self.assertIsNot(self.root.focus_get(), window)
        self.assertEqual(self.root.state(), "withdrawn")
        editor.destroy()

    @unittest.skipUnless(sys.platform == "win32", "Win32 style evidence")
    def test_windows_native_style_noactivate_toolwindow(self):
        window = self.show()
        self.root.update()
        native = self.app._compact_notice_popup._native
        self.assertIsNotNone(native)
        user, handle = native
        style = user.GetWindowLongPtrW(handle, -20)
        self.assertTrue(style & 0x08000000)
        self.assertTrue(style & 0x00000080)
        self.assertTrue(window.winfo_exists())


if __name__ == "__main__":
    unittest.main()
