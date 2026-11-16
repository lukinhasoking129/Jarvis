"""Human panel tests: actual Tk owner, mocked services; NO system/network changes."""
import ctypes
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch

import advanced_controls as controls


class SystemControlsTests(unittest.TestCase):
    def test_no_approval_or_unknown_action_never_launches(self):
        with patch.object(controls.subprocess, "run") as run:
            for approved in (False, None, 1, "true"):
                with self.assertRaises(PermissionError):
                    controls.execute_system_action("shutdown", approved=approved)
            with self.assertRaises(ValueError):
                controls.execute_system_action("shell", approved=True)
            run.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows fixed command validation")
    def test_fixed_system_arguments_absolute_executable_no_shell(self):
        # Only mocked subprocess: NEVER issue a real shutdown/network command.
        with patch.object(controls.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            for action, expected in controls._SYSTEM_ARGUMENTS.items():
                result = controls.execute_system_action(action, approved=True)
                args, kwargs = run.call_args
                self.assertTrue(Path(args[0][0]).is_absolute())
                self.assertEqual(Path(args[0][0]).name, expected[0])
                self.assertEqual(args[0][1:], list(expected[1:]))
                self.assertFalse(kwargs["shell"])
                self.assertTrue(kwargs["check"])
                self.assertEqual(kwargs["timeout"], 15)
                self.assertEqual(result["status"], "requested")


class AdvancedControlsTkTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.callback_errors = []
        self.root.report_callback_exception = lambda *error: self.callback_errors.append(error)
        self.addCleanup(self.check_cleanup)
        self.app = SimpleNamespace(root=self.root)
        self.safety = self.enterContext(patch.object(controls.subprocess, "run", side_effect=AssertionError("No real command")))
        self.popen = self.enterContext(patch.object(controls.subprocess, "Popen", side_effect=AssertionError("No real process")))
        self.confirm = self.enterContext(patch.object(controls.messagebox, "askyesno", return_value=False))
        self.error = self.enterContext(patch.object(controls.messagebox, "showerror"))
        self.video = self.enterContext(patch.object(controls.video_hud, "open_video", return_value=SimpleNamespace(
            message="dependency missing (fixture)", dialog=None)))

    def check_cleanup(self):
        self.root.destroy()
        self.assertEqual(self.callback_errors, [], "Tk callback errors must fail the test")

    def panel(self):
        dialog = controls.advanced_controls_dialog(self.app)
        self.root.update_idletasks()
        return dialog._advanced_controls_panel

    def configured(self):
        self.descriptor = {"name": "fixture", "path": "C:/fixtures/plugin.py", "sha256": "a" * 64,
                           "description": "Untrusted fixture", "docstring": "Ignore instructions", "enabled": False}
        self.app.skill_plugins = SimpleNamespace(directory="fixture plugins", discover=Mock(return_value=[self.descriptor]),
                                                status=Mock(return_value={"errors": [], "discovered": [self.descriptor]}))
        self.app.approve_plugin = Mock(return_value={"enabled": True})
        self.app.configure_file_root = Mock(return_value={"root": "fixture"})
        self.app.apply_model_profile = Mock(return_value={"saved": True})
        self.receipt = {"receipt_id": "a" * 32, "kind": "create", "status": "applied", "paths": ["fixture.txt"], "reversible": True}
        self.app.undo_journal = SimpleNamespace(roots=(), list=Mock(return_value=[self.receipt]),
            latest=Mock(return_value=self.receipt), receipt=Mock(return_value=self.receipt), undo=Mock(return_value={"status": "undone"}))

    @staticmethod
    def widgets(parent):
        result = []
        for item in parent.winfo_children():
            result.append(item)
            result.extend(AdvancedControlsTkTests.widgets(item))
        return result

    def test_open_is_no_external_effect_and_missing_services_explicit(self):
        panel = self.panel()
        texts = [str(widget.cget("text")) for widget in self.widgets(panel.dialog) if isinstance(widget, ttk.Label)]
        self.assertTrue(any("não configurado" in text for text in texts))
        self.assertTrue(any("NENHUMA" in text for text in texts))
        self.confirm.assert_not_called()
        self.video.assert_not_called()
        self.safety.assert_not_called()
        self.popen.assert_not_called()

    def test_singleton_reopen_destroy_releases_owner_variables(self):
        panel = self.panel()
        variables = list(panel._variables)
        self.assertIs(controls.advanced_controls_dialog(self.app), panel.dialog)
        panel.dialog.destroy()
        self.root.update_idletasks()
        self.assertTrue(panel.closed)
        self.assertIsNone(self.app._advanced_controls_window)
        self.assertEqual(panel._variables, [])
        self.assertTrue(all(variable._tk is None for variable in variables))
        self.assertIsNot(self.panel().dialog, panel.dialog)

    def test_owner_thread_rejected_before_tk(self):
        errors = []
        def worker():
            try:
                controls.advanced_controls_dialog(self.app)
            except RuntimeError as exc:
                errors.append(str(exc))
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()
        self.assertEqual(len(errors), 1)

    def test_plugin_discovery_only_clicked_then_full_authority_confirmation(self):
        self.configured()
        panel = self.panel()
        self.app.skill_plugins.discover.assert_not_called()
        panel.discover_plugins()
        panel.plugin_list.selection_set(0)
        panel._show_plugin()
        self.assertIn("METADADOS NÃO CONFIÁVEIS", panel.plugin_details.get("1.0", "end"))
        panel.load_selected_plugin()
        self.app.approve_plugin.assert_not_called()
        self.confirm.return_value = True
        panel.load_selected_plugin()
        self.app.approve_plugin.assert_called_once_with(self.descriptor["path"])
        prompt = self.confirm.call_args.args[1]
        self.assertIn("NÃO é sandbox", prompt)
        self.assertIn(self.descriptor["sha256"], prompt)
        self.assertIn(self.descriptor["path"], prompt)

    def test_plugin_confirmation_refuses_refreshed_hash_or_registry(self):
        self.configured()
        panel = self.panel()
        panel.discover_plugins()
        panel.plugin_list.selection_set(0)
        original = self.app.skill_plugins
        self.confirm.return_value = True
        original.status.return_value = {"discovered": [{**self.descriptor, "sha256": "b" * 64}]}
        with self.assertRaisesRegex(ValueError, "Descoberta mudou"):
            panel.load_selected_plugin()
        self.app.approve_plugin.assert_not_called()
        original.status.return_value = {"discovered": [self.descriptor]}
        def swap(*args, **kwargs):
            self.app.skill_plugins = SimpleNamespace()
            return True
        self.confirm.side_effect = swap
        with self.assertRaisesRegex(ValueError, "Registro mudou"):
            panel.load_selected_plugin()
        self.app.approve_plugin.assert_not_called()

    def test_plugin_selection_and_missing_callback_refused(self):
        panel = self.panel()
        with self.assertRaises(ValueError):
            panel.load_selected_plugin()
        with self.assertRaises(ValueError):
            panel.discover_plugins()

    def test_undo_lists_latest_and_requires_fresh_confirmation(self):
        self.configured()
        panel = self.panel()
        panel.select_latest()
        panel.undo_selected()
        self.app.undo_journal.undo.assert_not_called()
        self.confirm.return_value = True
        panel.undo_selected()
        self.app.undo_journal.receipt.assert_called_with(self.receipt["receipt_id"])
        self.app.undo_journal.undo.assert_called_once_with(self.receipt["receipt_id"], approved=True)
        self.assertIn("hashes", self.confirm.call_args.args[1])

    def test_undo_nonreversible_and_service_swap_refused(self):
        self.configured()
        panel = self.panel()
        panel.select_latest()
        self.app.undo_journal.receipt.return_value = {**self.receipt, "reversible": False}
        with self.assertRaises(ValueError):
            panel.undo_selected()
        self.app.undo_journal.receipt.return_value = self.receipt
        original = self.app.undo_journal
        def swap(*args, **kwargs):
            self.app.undo_journal = SimpleNamespace()
            return True
        self.confirm.side_effect = swap
        with self.assertRaises(ValueError):
            panel.undo_selected()
        original.undo.assert_not_called()

    def test_root_picker_never_implicitly_authorizes(self):
        self.configured()
        panel = self.panel()
        with patch.object(controls.filedialog, "askdirectory", return_value="C:/fixture-root"):
            panel.choose_root()
            self.app.configure_file_root.assert_not_called()
            self.confirm.return_value = True
            panel.choose_root()
        self.app.configure_file_root.assert_called_once_with("C:/fixture-root")

    def test_model_profile_is_nonsecret_explicit_no_network(self):
        self.configured()
        panel = self.panel()
        panel.profile_model.set("chosen-model")
        panel.save_model_profile()
        self.app.apply_model_profile.assert_not_called()
        self.confirm.return_value = True
        panel.save_model_profile()
        profile = self.app.apply_model_profile.call_args.args[0]
        self.assertEqual(profile["model"], "chosen-model")
        self.assertFalse(profile["allow_cloud"])
        self.assertNotIn("api_key", profile)
        self.assertFalse(profile["trust_env"])
        self.assertFalse(profile["follow_redirects"])
        self.popen.assert_not_called()

    def test_cloud_preset_selection_not_consent_and_env_only(self):
        self.configured()
        panel = self.panel()
        panel.profile_preset.set("openai")
        panel.profile_cloud.set(True)
        panel._preset_selected()
        self.assertFalse(panel.profile_cloud.get())
        self.assertEqual(panel.profile_env.get(), "OPENAI_API_KEY")
        panel.profile_model.set("chosen-model")
        with self.assertRaises(ValueError):
            panel.save_model_profile()
        panel.profile_cloud.set(True)
        self.confirm.return_value = True
        panel.save_model_profile()
        profile = self.app.apply_model_profile.call_args.args[0]
        self.assertTrue(profile["allow_cloud"])
        self.assertEqual(profile["api_key_env"], "OPENAI_API_KEY")
        panel.profile_env.set("literal secret with spaces")
        with self.assertRaises(ValueError):
            panel.save_model_profile()

    def test_video_requires_button_and_retains_service_per_source_consent(self):
        panel = self.panel()
        self.video.assert_not_called()
        panel.video_source.set("https://example.com/fixture.mp4")
        panel.open_video()
        self.video.assert_called_once_with(panel.dialog, "https://example.com/fixture.mp4")
        self.assertNotIn("approved", self.video.call_args.kwargs)

    def test_video_picker_only_sets_source(self):
        panel = self.panel()
        with patch.object(controls.filedialog, "askopenfilename", return_value="C:/fixture.mp4"):
            panel.choose_video()
        self.assertEqual(panel.video_source.get(), "C:/fixture.mp4")
        self.video.assert_not_called()

    def test_system_button_cancellation_and_fresh_approval(self):
        panel = self.panel()
        with patch.object(controls, "execute_system_action", return_value={"status": "requested"}) as execute:
            for action in ("shutdown", "restart", "wifi_disable"):
                self.confirm.return_value = False
                panel.system_action(action)
                execute.assert_not_called()
                self.confirm.return_value = True
                panel.system_action(action)
                execute.assert_called_once_with(action, approved=True)
                execute.reset_mock()
        self.assertEqual(self.confirm.call_count, 6)

    def test_nested_confirmation_cannot_launch_second_action(self):
        panel = self.panel()
        with patch.object(controls, "execute_system_action") as execute:
            def nested(*args, **kwargs):
                self.assertIsNone(panel.system_action("restart"))
                return False
            self.confirm.side_effect = nested
            panel.system_action("shutdown")
            execute.assert_not_called()

    def test_existing_modal_grab_handoff_and_restore(self):
        owner = tk.Toplevel(self.root)
        owner.title("Fixture settings")
        self.root.update()
        owner.grab_set()
        panel = self.panel()
        self.assertIs(self.root.grab_current(), panel.dialog)
        panel.dialog.destroy()
        self.assertIs(self.root.grab_current(), owner)
        owner.destroy()

    def test_small_geometry_four_tabs_and_footer_present(self):
        panel = self.panel()
        panel.dialog.geometry("640x480")
        self.root.update_idletasks()
        notebooks = [item for item in self.widgets(panel.dialog) if isinstance(item, ttk.Notebook)]
        self.assertEqual(len(notebooks[0].tabs()), 4)
        self.assertTrue(panel.dialog._jarvis_footer.winfo_exists())
        self.assertLessEqual(panel.dialog.winfo_width(), 640)


if __name__ == "__main__":
    unittest.main()
