"""Focused real-Tk settings/layout tests; App fixtures use isolated temporary stores."""
from __future__ import annotations

from types import SimpleNamespace
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

import appearance
from desktop_theme import BG, PANEL, CYAN, install_theme
from settings_ui import SECTIONS, SettingsWindow, open_settings, settings_page


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.root.tk.call("tk", "scaling", 1.333333333)
        self.root_errors = []
        self.root.report_callback_exception = lambda *args: self.root_errors.append(args)
        self.root_errors.clear()
        self.calls = []
        self.app = SimpleNamespace(root=self.root, busy=False)
        for section, data in SECTIONS.items():
            setattr(self.app, data[2], lambda key=section: self.build(key))

    def tearDown(self):
        self.root.destroy()
        self.assertEqual(self.root_errors, [])

    def build(self, section):
        self.calls.append(section)
        dialog, frame, footer = settings_page(self.app, section)
        ttk.Label(frame, text="Formulário de teste, sem serviços externos.").pack(anchor="w")
        self.field = ttk.Entry(frame)
        self.field.pack(fill="x")
        row = ttk.Frame(footer)
        row.pack(fill="x")
        for label in ("Salvar configuração", "Salvar e testar microfone", "Testar voz Antônio", "Cancelar"):
            ttk.Button(row, text=label, command=dialog.destroy if label == "Cancelar" else lambda: None).pack(side="left")
        dialog.grab_set()
        return dialog, frame, footer

    def test_lazy_navigation_confirmation_and_single_shell(self):
        host = open_settings(self.app)
        self.root.update()
        self.assertEqual(self.calls, ["connection"])
        self.field.insert(0, "rascunho")
        with patch("settings_ui.messagebox.askyesno", return_value=False) as ask:
            self.assertFalse(host.navigate("knowledge"))
            ask.assert_called_once()
        self.assertEqual(self.field.get(), "rascunho")
        original = host.dialog
        with patch("settings_ui.messagebox.askyesno", return_value=True):
            self.assertTrue(host.navigate("knowledge"))
        self.root.update()
        self.assertIs(host.dialog, original)
        self.assertEqual(self.calls, ["connection", "knowledge"])
        self.assertEqual(host.section, "knowledge")
        self.assertEqual(self.field.get(), "")
        self.assertIs(open_settings(self.app, "knowledge"), host)
        self.assertEqual(self.calls, ["connection", "knowledge"])

    def test_failed_optional_adapter_preserves_form(self):
        host = open_settings(self.app)
        self.root.update()
        self.field.insert(0, "keep")
        self.app.configure_audio = lambda: None  # Simulates unavailable optional hardware library.
        with patch("settings_ui.messagebox.askyesno", return_value=True):
            self.assertFalse(host.navigate("audio"))
        self.assertEqual(host.section, "connection")
        self.assertEqual(self.field.get(), "keep")

    def test_busy_does_not_create_or_dispatch(self):
        self.app.busy = True
        self.assertIsNone(open_settings(self.app, "audio"))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.root.winfo_children(), [])

    def test_invalid_section_has_no_side_effects(self):
        with self.assertRaises(ValueError):
            settings_page(self.app, "not-a-section")
        self.assertEqual(self.root.winfo_children(), [])

    def test_destroy_cleans_owned_idle_and_reopens_fresh(self):
        host = open_settings(self.app)
        self.assertTrue(host._after_ids)
        host.dialog.destroy()  # Existing save callbacks use this exact contract.
        self.root.update()
        self.assertTrue(host.closed)
        self.assertFalse(host._after_ids)
        self.assertIsNone(self.app._settings_window)
        fresh = open_settings(self.app, "system")
        self.root.update()
        self.assertIsNot(fresh, host)
        self.assertEqual(fresh.section, "experience")

    def test_previous_modal_grab_restored(self):
        owner = tk.Toplevel(self.root)
        owner.grab_set()
        host = open_settings(self.app)
        self.root.update()
        host.close()
        self.assertIs(self.root.grab_current(), owner)

    def test_responsive_nav_scroll_and_pinned_footer_scalings(self):
        for scaling in (1.333333333, 1.666666667, 2.0):
            for width, height in ((640, 480), (740, 560), (1000, 680)):
                with self.subTest(scaling=scaling, size=(width, height)):
                    self.root.tk.call("tk", "scaling", scaling)
                    host = open_settings(self.app, "connection")
                    host.dialog.geometry(f"{width}x{height}")
                    for index in range(25):
                        ttk.Label(host.content, text=f"Opção {index} — texto que deve rolar sem cobrir os comandos.").pack(fill="x", pady=8)
                    self.root.update()
                    self.root.update_idletasks()
                    self.assertEqual(host._compact, width < 760)
                    self.assertGreater(host.footer.winfo_height(), 30)
                    self.assertGreater(host.canvas.winfo_height(), 20)
                    self.assertGreater(host.content.winfo_reqheight(), host.canvas.winfo_height())
                    for button in (*host.nav_buttons.values(), *[widget for widget in descendants(host.footer) if isinstance(widget, ttk.Button)]):
                        self.assertTrue(button.winfo_viewable())
                        self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth() - 1, button.cget("text"))
                        self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight() - 1, button.cget("text"))
                        parent = button.master
                        self.assertLessEqual(button.winfo_x() + button.winfo_width(), parent.winfo_width() + 1, button.cget("text"))
                        self.assertLessEqual(button.winfo_y() + button.winfo_height(), parent.winfo_height() + 1, button.cget("text"))
                    host.canvas.yview_moveto(1)
                    self.root.update_idletasks()
                    self.assertTrue(host.footer.winfo_viewable())
                    host.close()
                    self.root.update()

    def test_actual_connection_and_system_forms_narrow_high_scaling(self):
        """Actual App/builders, synthetic stores, no inference/OS/audio entry points."""
        from contextlib import ExitStack
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import os
        import gc
        with TemporaryDirectory(prefix="jarvis-settings-narrow-") as directory, ExitStack() as stack:
            data = Path(directory)
            stack.enter_context(patch.dict(os.environ, {
                "HOME": directory, "USERPROFILE": directory, "APPDATA": directory,
                "LOCALAPPDATA": directory, "JARVIS_DATA_DIR": str(data), "HF_HOME": str(data / "hf"),
                "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                "GOOGLE_CLOUD_PROJECT": "", "GOOGLE_APPLICATION_CREDENTIALS": "",
                "GEMINI_API_KEY": "", "VERTEX_API_KEY": ""}))
            stack.enter_context(patch.object(Path, "home", return_value=data))
            import assistente
            import central_web_host
            import core
            import local_providers.registry as registry
            stack.enter_context(patch.object(assistente, "DATA_DIR", data))
            # As métricas do sistema rodam PowerShell ao abrir o App; aqui processo externo é proibido.
            stack.enter_context(patch.object(central_web_host, "init_system_metrics", lambda *_args, **_kwargs: None))
            stack.enter_context(patch.object(registry, "_CACHE_DIR", data / "cache"))
            stack.enter_context(patch.object(registry, "_CACHE_FILE", data / "cache" / "fingerprints.json"))
            external = []
            for target in ("socket.socket.connect", "socket.create_connection", "subprocess.Popen"):
                external.append(stack.enter_context(patch(target, side_effect=AssertionError("External I/O forbidden"))))
            for name in ("Speaker", "VoiceInput", "WakeWordEngine", "LiveConversation", "GlobalHotkey"):
                stack.enter_context(patch.object(assistente, name))
            stack.enter_context(patch.object(assistente.StartupManager, "enabled", return_value=False))
            for name in ("ensure_tray", "refresh_wake_listener", "check_reminders", "_start_background_warmup"):
                stack.enter_context(patch.object(assistente.App, name, lambda *_args: None))
            providers = stack.enter_context(patch.object(core, "get_available_providers", return_value={}))
            devices = stack.enter_context(patch.object(assistente, "input_devices", return_value=[]))
            self.root.tk.call("tk", "scaling", 2.0)  # 150% of the 96-DPI baseline.
            app = assistente.App(self.root)
            identity = (id(app.chat), id(app.prompt), id(app.history), id(app._pipeline_runtime))
            try:
                self.assertEqual(app.memory.path.parent, data)
                self.assertEqual(app.ledger.path.parent, data)
                for section in ("connection", "experience"):
                    with self.subTest(section=section):
                        getattr(app, SECTIONS[section][2])()
                        host = app._settings_window
                        host.dialog.geometry("640x480")
                        self.root.update()
                        self.root.update_idletasks()
                        issues = []
                        for widget in descendants(host.content):
                            if isinstance(widget, (ttk.Entry, ttk.Combobox, ttk.Checkbutton, ttk.Button, ttk.Label)):
                                # Vertical overflow is intentional; every field/text must fit horizontally.
                                left = widget.winfo_rootx()
                                right = left + widget.winfo_width()
                                if left < host.canvas.winfo_rootx() or right > host.canvas.winfo_rootx() + host.canvas.winfo_width() + 1:
                                    issues.append(f"{widget.winfo_class()} {widget.cget('text') if 'text' in widget.keys() else ''}: outside canvas")
                                if isinstance(widget, (ttk.Checkbutton, ttk.Label, ttk.Button)) and widget.winfo_width() + 1 < widget.winfo_reqwidth():
                                    issues.append(f"{widget.winfo_class()} {widget.cget('text')}: text clipped")
                        self.assertEqual(issues, [])
                        self.assertGreater(host.canvas.winfo_height(), 35)
                        self.assertGreater(host.content.winfo_reqheight(), host.canvas.winfo_height())
                        for widget in (*host.nav_buttons.values(), *[child for child in descendants(host.footer) if isinstance(child, ttk.Button)]):
                            self.assertTrue(widget.winfo_viewable())
                            self.assertGreaterEqual(widget.winfo_width() + 1, widget.winfo_reqwidth(), widget.cget("text"))
                        host.canvas.yview_moveto(1)
                        self.root.update_idletasks()
                        self.assertTrue(host.footer.winfo_viewable())
                        self.assertEqual(identity, (id(app.chat), id(app.prompt), id(app.history), id(app._pipeline_runtime)))
                        host.close()
                        self.root.update()
                providers.assert_not_called()
                devices.assert_not_called()
                for entry in external:
                    entry.assert_not_called()
            finally:
                # App.close is exercised without destroying the test-owned interpreter.
                with patch.object(self.root, "destroy"):
                    app.close()
                app = None
                gc.collect()

    def test_theme_is_namespaced_and_memory_palette_shared(self):
        from memory_ui import COLORS, _style
        style = ttk.Style(self.root)
        style.configure("TButton", padding=37)
        before = style.lookup("TButton", "padding")
        theme = style.theme_use()
        install_theme(self.root)
        _style(self.root)
        self.assertEqual(style.theme_use(), theme)
        self.assertEqual(style.lookup("TButton", "padding"), before)
        self.assertEqual(COLORS["bg"], PANEL)
        self.assertEqual(COLORS["input"], BG)
        self.assertEqual(COLORS["accent"], CYAN)
        self.assertEqual(style.lookup("JarvisMemory.Treeview", "fieldbackground"), BG)

    def test_auxiliary_tools_keep_security_text_and_no_automatic_detection(self):
        from app_panels import analysis_dialog, jobs_dialog, phone_dialog
        from unittest.mock import Mock
        self.app.closed = False
        self.app.jobs = SimpleNamespace(list_jobs=lambda: [], submit=Mock(), get=Mock(), cancel=Mock())
        self.app.data_dir = "unused-by-construction"
        with patch("phone_link.detect_phone_link") as detect, patch("phone_link.open_phone_link") as launch:
            phone_dialog(self.app)
            self.root.update()
            dialog = self.root.winfo_children()[-1]
            contents = " ".join(widget.get("1.0", "end") for widget in descendants(dialog) if isinstance(widget, tk.Text))
            self.assertIn("não lê mensagens", contents)
            self.assertIn("Não pareie um PC compartilhado", contents)
            detect.assert_not_called()
            launch.assert_not_called()
            dialog.destroy()
            self.root.update()
        jobs_dialog(self.app)
        self.root.update()
        dialog = self.root.winfo_children()[-1]
        labels = " ".join(str(widget.cget("text")) for widget in descendants(dialog) if isinstance(widget, (ttk.Label, tk.Label)))
        self.assertIn("Não há agentes Codex/Claude", labels)
        self.assertIn("acessar arquivos e rede", labels)
        with patch("app_panels._project_manifest", return_value=SimpleNamespace(entries=[], sha256="fixture")), patch("app_panels.messagebox.askyesno", return_value=False) as ask:
            button = next(widget for widget in descendants(dialog) if isinstance(widget, ttk.Button) and widget.cget("text") == "Testes de " + appearance.assistant_name())
            button.invoke()
            ask.assert_called_once()
        self.app.jobs.submit.assert_not_called()
        dialog.destroy()
        self.root.update()
        analysis_dialog(self.app)
        self.root.update()
        dialog = self.root.winfo_children()[-1]
        labels = " ".join(str(widget.cget("text")) for widget in descendants(dialog) if isinstance(widget, (ttk.Label, tk.Label)))
        self.assertIn("sem descompilar", labels)
        self.assertIn("nunca executar o alvo", dialog.title())
        self.app.jobs.submit.assert_not_called()
        dialog.destroy()
        self.root.update()
        self.assertEqual(tuple(self.root.tk.call("after", "info")), ())

    def test_auxiliary_dialog_scroll_and_pinned_actions(self):
        from app_panels import _window
        dialog, frame = _window(self.app, "Ferramentas com confirmação", "820x600")
        for index in range(30):
            ttk.Label(frame, text=f"Aviso de segurança preservado {index}").pack()
        for label in ("Executar somente após confirmar", "Cancelar", "Fechar"):
            ttk.Button(dialog._jarvis_footer, text=label).pack(side="left")
        dialog.geometry("640x480")
        self.root.update()
        self.assertTrue(dialog._jarvis_footer.winfo_viewable())
        for button in dialog._jarvis_footer.winfo_children():
            self.assertEqual(button.winfo_manager(), "grid")
            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
        dialog.destroy()
        self.root.update()


if __name__ == "__main__":
    unittest.main()
