"""Real Tk with an in-memory fake host: no App, user config, audio or server."""
from __future__ import annotations

from copy import deepcopy
import gc
from types import SimpleNamespace
import threading
import tkinter as tk
import unittest
from unittest.mock import Mock, patch
import weakref

from voicestudio_ui import DEFAULT_CONFIG, INSTRUCTIONS, show


class OwnerTk:
    def __init__(self, interpreter, errors):
        self.interpreter = interpreter
        self.owner = threading.get_ident()
        self.errors = errors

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


class VoiceStudioUITests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.errors, self.unraisable = [], []
        self.root.tk = OwnerTk(self.root.tk, self.errors)
        self.root.report_callback_exception = lambda *args: self.errors.append(str(args[1]))
        self.apply = Mock(return_value=True)
        self.app = SimpleNamespace(root=self.root, tts_backend="piper",
                                   voicestudio_config=deepcopy(DEFAULT_CONFIG),
                                   apply_tts_preferences=self.apply)
        self.patches = [
            patch("voicestudio_ui.messagebox.showerror"),
            patch("socket.socket.connect", side_effect=AssertionError("network forbidden")),
            patch("socket.create_connection", side_effect=AssertionError("network forbidden")),
            patch("subprocess.Popen", side_effect=AssertionError("subprocess forbidden")),
            patch("sys.unraisablehook", side_effect=lambda event: self.unraisable.append(str(event.exc_value))),
        ]
        self.message, self.connect, self.connection, self.process, _ = [p.start() for p in self.patches]
        self.after_before = self.after_ids()

    def after_ids(self):
        return set(self.root.tk.splitlist(self.root.tk.call("after", "info")))

    def open(self, geometry="640x480"):
        dialog = show(self.app)
        dialog.geometry(geometry + "+20000+20000")
        self.root.update()
        return dialog._voicestudio_controller

    def tearDown(self):
        for child in list(self.root.winfo_children()):
            child.destroy()
        self.root.update()
        self.assertEqual(self.after_ids(), self.after_before)
        self.root.destroy()
        del self.root.report_callback_exception
        self.app = self.root = None
        gc.collect()
        for p in reversed(self.patches):
            p.stop()
        self.assertEqual(self.errors, [])
        self.assertEqual(self.unraisable, [])
        self.connect.assert_not_called()
        self.connection.assert_not_called()
        self.process.assert_not_called()

    def test_open_and_singleton_never_apply_or_start_worker(self):
        before = deepcopy(self.app.voicestudio_config)
        with patch("threading.Thread.start", side_effect=AssertionError("worker forbidden")):
            view = self.open()
            self.assertIs(show(self.app), view.dialog)
            self.root.update()
        self.apply.assert_not_called()
        self.assertEqual(self.app.tts_backend, "piper")
        self.assertEqual(self.app.voicestudio_config, before)
        self.assertEqual(self.after_ids(), self.after_before)

    def test_defaults_confirmed_and_existing_config_always_wins(self):
        self.app.voicestudio_config = {"base_url": "http://127.0.0.1:5555", "language": "pt"}
        view = self.open()
        self.assertEqual(view.fields["base_url"].get(), "http://127.0.0.1:5555")
        self.assertEqual(view.fields["language"].get(), "pt")
        self.assertEqual(view.fields["timeout_seconds"].get(), "180")
        self.assertEqual(view.fields["num_step"].get(), "16")
        self.assertEqual(DEFAULT_CONFIG["num_step"], 16)
        self.assertEqual(DEFAULT_CONFIG["base_url"], "http://127.0.0.1:3900")
        self.assertEqual(DEFAULT_CONFIG["language"], "Portuguese")

    def test_help_states_manual_external_server_engine_and_privacy_limits(self):
        self.assertIn("ambiente separado", INSTRUCTIONS)
        self.assertIn("selecione explicitamente o motor OmniVoice", INSTRUCTIONS)
        self.assertIn("perfil de voz autorizado e já salvo", INSTRUCTIONS)
        self.assertIn("não envia arquivos", INSTRUCTIONS)
        self.assertIn("clonagem", INSTRUCTIONS)
        self.assertIn("CPU pode ser lento", INSTRUCTIONS)
        self.assertIn("fallback automático para a nuvem", INSTRUCTIONS)
        self.assertIn("Econômico e Live usam esta saída externa", INSTRUCTIONS)
        self.assertIn("resposta completa é transcrita antes da síntese", INSTRUCTIONS)
        self.assertIn("áudio Gemini descartado pode ser cobrado", INSTRUCTIONS)
        self.assertIn("não baixa modelos", INSTRUCTIONS)

    def test_save_uses_exact_host_contract_and_closes_only_on_true(self):
        view = self.open()
        view.backend.set("voicestudio")
        view.fields["profile_id"].set(" authorized-profile ")
        view.fields["api_key_env"].set("VOICESTUDIO_API_KEY")
        view.fields["timeout_seconds"].set("240.5")
        view.fields["num_step"].set(" 8 ")
        view.buttons["save"].invoke()
        self.root.update()
        expected = dict(DEFAULT_CONFIG, profile_id="authorized-profile",
                        api_key_env="VOICESTUDIO_API_KEY", timeout_seconds=240.5, num_step=8)
        self.apply.assert_called_once_with("voicestudio", expected)
        self.assertTrue(view.closed)
        self.assertIsNone(self.app._voicestudio_dialog)
        self.assertEqual(self.app.tts_backend, "piper")  # UI never mutates host state itself.

    def test_false_none_and_host_errors_preserve_selection_and_all_edits(self):
        view = self.open()
        view.backend.set("voicestudio")
        view.fields["profile_id"].set("missing-profile")
        view.fields["base_url"].set("http://127.0.0.1:5555")
        before = deepcopy(self.app.voicestudio_config)
        for result in (False, None, ValueError("invalid config"), OSError("disk full")):
            with self.subTest(result=result):
                self.apply.side_effect = result if isinstance(result, Exception) else None
                self.apply.return_value = result
                view.buttons["save"].invoke()
                self.root.update()
                self.assertTrue(view.dialog.winfo_exists())
                self.assertEqual(view.backend.get(), "voicestudio")
                self.assertEqual(view.fields["profile_id"].get(), "missing-profile")
                self.assertEqual(view.fields["base_url"].get(), "http://127.0.0.1:5555")
                self.assertNotIn("disabled", view.buttons["save"].state())
                self.assertEqual(self.app.voicestudio_config, before)
        self.assertEqual(self.message.call_count, 4)

    def test_known_validation_errors_highlight_field_without_echoing_input(self):
        from local_providers.tts_voicestudio import validate_config, VoiceStudioConfigError
        view = self.open()
        cases = {
            'base_url': 'http://127.0.0.1:3900/profiles?token=private',
            'profile_id': '"private-profile"',
            'language': 'private-language',
            'timeout_seconds': float('inf'),
            'num_step': 33,
            'api_key_env': 'private.secret.token',
        }
        for field, value in cases.items():
            with self.subTest(field=field):
                try:
                    validate_config(dict(DEFAULT_CONFIG, profile_id='authorized', **{field: value})
                                    if field != 'profile_id' else dict(DEFAULT_CONFIG, profile_id=value))
                except VoiceStudioConfigError as exc:
                    self.apply.side_effect = exc
                else:
                    self.fail('Invalid field accepted')
                view.fields[field].set(str(value))
                # Timeout's nonfinite float reaches host validation, not parsing failure.
                view.save()
                text = self.message.call_args.args[1]
                self.assertNotIn('private', text)
                self.assertEqual(view.entries[field].index('sel.first'), 0)
                self.assertFalse(view.closed)
                view.fields[field].set(str(DEFAULT_CONFIG[field]))

    def test_unexpected_errors_never_leak_credentials_or_raw_exceptions(self):
        view = self.open()
        for exc in (ValueError('Bearer private-token'), OSError('secret-path'),
                    RuntimeError('http://private/?api_key=secret')):
            self.apply.side_effect = exc
            view.save()
            text = self.message.call_args.args[1]
            self.assertIn('falha inesperada', text)
            for secret in ('private', 'secret', 'Bearer'):
                self.assertNotIn(secret, text)
            self.assertFalse(view.closed)

    def test_invalid_number_stays_open_without_calling_host(self):
        view = self.open()
        view.backend.set("voicestudio")
        view.fields["timeout_seconds"].set("not a number")
        view.save()
        self.apply.assert_not_called()
        self.assertTrue(view.dialog.winfo_exists())
        self.assertEqual(view.backend.get(), "voicestudio")
        self.assertEqual(view.fields["timeout_seconds"].get(), "not a number")
        self.message.assert_called_once()

    def test_invalid_step_numbers_preserve_form_and_focus_without_echo_or_host_call(self):
        view = self.open()
        view.backend.set("voicestudio")
        for value in ("", "8.0", "1.5", "private-token", "True", "nan", "inf"):
            with self.subTest(value=value):
                view.fields["num_step"].set(value)
                view.save()
                self.apply.assert_not_called()
                self.assertFalse(view.closed)
                self.assertEqual(view.fields["num_step"].get(), value)
                self.assertIn("inteiro", self.message.call_args.args[1])
                self.assertNotIn("private", self.message.call_args.args[1])
                if value:
                    self.assertEqual(view.entries["num_step"].index("sel.first"), 0)
                self.assertNotIn("disabled", view.buttons["save"].state())

    def test_saved_num_step_wins_and_help_explains_cpu_trial_without_guarantee(self):
        self.app.voicestudio_config["num_step"] = 8
        view = self.open()
        self.assertEqual(view.fields["num_step"].get(), "8")
        labels = []
        def collect(widget):
            if widget.winfo_class() == "TLabel":
                labels.append(widget.cget("text"))
            for child in widget.winfo_children():
                collect(child)
        collect(view.dialog)
        self.assertIn("Etapas de síntese (menos = mais rápido)", labels)
        help_text = " ".join(labels)
        self.assertIn("Em CPU, experimente 8", help_text)
        self.assertIn("pode reduzir a qualidade", help_text)
        self.assertIn("Não há garantia de velocidade", help_text)

    def test_semantic_validation_belongs_to_host_not_ui(self):
        view = self.open()
        view.fields["base_url"].set("invalid-url")
        view.fields["timeout_seconds"].set("-1")
        view.fields["num_step"].set("33")
        self.apply.side_effect = ValueError("domain validation rejected")
        view.save()
        self.assertEqual(self.apply.call_args.args[1]["timeout_seconds"], -1.0)
        self.assertEqual(self.apply.call_args.args[1]["num_step"], 33)
        self.assertEqual(self.apply.call_args.args[1]["base_url"], "invalid-url")
        self.assertTrue(view.dialog.winfo_exists())

    def test_close_never_applies_and_reopen_has_saved_not_abandoned_values(self):
        view = self.open()
        view.backend.set("voicestudio")
        view.fields["profile_id"].set("abandoned")
        view.buttons["close"].invoke()
        self.root.update()
        self.apply.assert_not_called()
        self.assertIsNone(self.app._voicestudio_dialog)
        reopened = self.open()
        self.assertIsNot(reopened.dialog, view.dialog)
        self.assertEqual(reopened.backend.get(), "piper")
        self.assertEqual(reopened.fields["profile_id"].get(), "")

    def test_modal_handoff_restore_and_newer_modal_not_stolen(self):
        settings = tk.Toplevel(self.root)
        settings.geometry("400x300+20000+20000")
        self.root.update()
        settings.grab_set()
        view = self.open()
        self.assertIs(self.root.grab_current(), view.dialog)
        self.assertIs(show(self.app), view.dialog)
        view.dialog.destroy()
        self.root.update()
        self.assertIs(self.root.grab_current(), settings)
        view = self.open()
        newer = tk.Toplevel(self.root)
        self.root.update()
        newer.grab_set()
        view.dialog.destroy()
        self.root.update()
        self.assertIs(self.root.grab_current(), newer)
        newer.destroy()
        settings.destroy()

    def test_owner_destruction_releases_every_variable_even_with_controller_retained(self):
        view = self.open()
        references = [weakref.ref(variable) for variable in [view.backend, *view.fields.values()]]
        view.dialog.destroy()
        self.root.update()
        gc.collect()
        self.assertTrue(view.closed)
        self.assertIsNone(view.backend)
        self.assertEqual(view.fields, {})
        self.assertTrue(all(reference() is None for reference in references))
        self.assertEqual(self.after_ids(), self.after_before)

    def test_destroy_before_idle_cancels_shared_layout_timer(self):
        dialog = show(self.app)
        dialog.destroy()
        self.root.update()
        self.assertIsNone(self.app._voicestudio_dialog)
        self.assertEqual(self.after_ids(), self.after_before)

    def test_show_rejects_worker_before_accessing_tk(self):
        errors = []

        def worker():
            try:
                show(self.app)
            except RuntimeError as exc:
                errors.append(str(exc))
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.errors, [])
        self.apply.assert_not_called()

    def test_real_tk_layouts_keep_footer_reachable_and_content_scrollable(self):
        for geometry, scale in (("640x480", 2.0), ("900x700", 1.33)):
            with self.subTest(geometry=geometry, scale=scale):
                self.root.tk.call("tk", "scaling", scale)
                view = self.open(geometry)
                footer = view.dialog._jarvis_footer
                self.assertGreater(footer.winfo_height(), 1)
                self.assertLessEqual(footer.winfo_y() + footer.winfo_height(), view.dialog.winfo_height())
                for button in view.buttons.values():
                    self.assertGreater(button.winfo_width(), 1)
                    self.assertGreaterEqual(button.winfo_x(), 0)
                    self.assertGreaterEqual(button.winfo_y(), 0)
                    self.assertLessEqual(button.winfo_x() + button.winfo_width(), footer.winfo_width())
                    self.assertLessEqual(button.winfo_y() + button.winfo_height(), footer.winfo_height())
                viewport = next(child for child in view.dialog.winfo_children()
                                if isinstance(child, tk.Frame) and
                                any(isinstance(item, tk.Canvas) for item in child.winfo_children()))
                canvas = next(child for child in viewport.winfo_children() if isinstance(child, tk.Canvas))
                self.assertLess(canvas.yview()[1] - canvas.yview()[0], 1)
                canvas.yview_moveto(1)
                self.root.update()
                self.assertAlmostEqual(canvas.yview()[1], 1, places=2)
                self.assertTrue(view.entries["api_key_env"].winfo_ismapped())
                view.dialog.destroy()
                self.root.update()


if __name__ == "__main__":
    unittest.main()
