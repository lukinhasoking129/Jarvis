"""Tarefa 8: textos visíveis do Tk e da bandeja seguem o nome do assistente.

Parte sem Tk: TrayController e assistant_names.refresh_visible com objetos falsos.
Parte com Tk: app real pelo fixture de test_advanced_app_startup; pula se o Tcl não
inicializar (comum em shell com sandbox). Nesse caso o orquestrador roda no terminal real.
"""
from __future__ import annotations

import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import appearance
import assistant_names
import desktop
from tests import test_advanced_app_startup as startup


def _tray(name=None):
    args = (Mock(), Mock(), Mock(), Mock())
    return desktop.TrayController(*args) if name is None else desktop.TrayController(*args, name=name)


class TrayNameTests(unittest.TestCase):
    def test_default_name_is_jarvis(self):
        self.assertEqual(_tray().name, "Jarvis")

    def test_name_is_stored_without_icon(self):
        tray = _tray(name="Sexta")
        self.assertEqual(tray.name, "Sexta")
        self.assertIsNone(tray.icon)

    def test_set_name_without_icon_only_stores_the_name(self):
        tray = _tray(name="Sexta")
        tray.set_name("Ana")
        self.assertEqual(tray.name, "Ana")
        self.assertIsNone(tray.icon)

    def test_set_name_updates_title_and_menu_of_active_icon(self):
        tray = _tray(name="Jarvis")
        icon = SimpleNamespace(title="Jarvis", menu=None, update_menu=Mock())
        tray.icon = icon
        tray.set_name("Sexta")
        self.assertEqual(icon.title, "Sexta")
        labels = [getattr(item, "text", None) for item in icon.menu.items]
        self.assertIn("Abrir Sexta", labels)
        icon.update_menu.assert_called_once_with()

    def test_notify_defaults_to_current_name(self):
        tray = _tray(name="Sexta")
        tray.icon = Mock()
        self.assertTrue(tray.notify("Resposta pronta"))
        tray.icon.notify.assert_called_once_with("Resposta pronta", "Sexta")

    def test_notify_keeps_explicit_title(self):
        tray = _tray(name="Sexta")
        tray.icon = Mock()
        tray.notify("Mensagem", title="Outro")
        tray.icon.notify.assert_called_once_with("Mensagem", "Outro")


class RefreshVisibleTests(unittest.TestCase):
    def test_refresh_updates_title_tray_and_wake_button(self):
        root, tray, button = Mock(), Mock(), Mock()
        app = SimpleNamespace(root=root, tray=tray, _wake_train_button=button)
        assistant_names.refresh_visible(app, "Sexta")
        root.title.assert_called_once_with("Sexta • 0.15.2")
        tray.set_name.assert_called_once_with("Sexta")
        button.configure.assert_called_once_with(text="Gravar palavra de ativação (“Sexta”)")

    def test_destroyed_wake_button_does_not_block_title_and_tray(self):
        root, tray, button = Mock(), Mock(), Mock()
        button.configure.side_effect = RuntimeError("widget destruído")
        app = SimpleNamespace(root=root, tray=tray, _wake_train_button=button)
        assistant_names.refresh_visible(app, "Sexta")
        root.title.assert_called_once_with("Sexta • 0.15.2")
        tray.set_name.assert_called_once_with("Sexta")

    def test_refresh_tolerates_missing_tray_and_button(self):
        root = Mock()
        assistant_names.refresh_visible(SimpleNamespace(root=root), "Sexta")
        root.title.assert_called_once_with("Sexta • 0.15.2")

    def test_refresh_tolerates_tray_without_set_name(self):
        root = Mock()
        assistant_names.refresh_visible(SimpleNamespace(root=root, tray=SimpleNamespace()), "Sexta")
        root.title.assert_called_once_with("Sexta • 0.15.2")


class WakeWordNameTests(unittest.TestCase):
    """Nome da palavra gravada nos textos: só aceita texto; senão usa o nome do assistente."""

    def _app(self, trained):
        wake = SimpleNamespace(trained_name=trained)
        return SimpleNamespace(wake=wake, _central_appearance={'name': 'Sexta', 'user_name': ''})

    def test_trained_text_is_used(self):
        import assistente
        self.assertEqual('Ana', assistente.App._wake_word_name(self._app(lambda: 'Ana')))

    def test_none_falls_back_to_assistant_name(self):
        import assistente
        self.assertEqual('Sexta', assistente.App._wake_word_name(self._app(lambda: None)))

    def test_non_text_falls_back_to_assistant_name(self):
        # Um Mock (como nos testes da janela) não pode virar "<MagicMock …>" no rótulo.
        import assistente
        self.assertEqual('Sexta', assistente.App._wake_word_name(self._app(Mock())))

    def test_error_reading_falls_back_to_assistant_name(self):
        import assistente
        self.assertEqual('Sexta', assistente.App._wake_word_name(self._app(Mock(side_effect=OSError))))


class TkNameTests(unittest.TestCase):
    def setUp(self):
        try:
            probe = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível neste ambiente: {exc}")
        probe.destroy()

    def test_real_app_title_tray_and_wake_button_follow_the_name(self):
        helper = startup.AdvancedAppStartupTests()
        with patch.object(appearance, "_current", appearance.current()):
            with helper.host() as ctx:
                app = ctx.app
                tray = Mock()
                app.tray = tray
                with patch("appearance.save"):
                    appearance.apply(app, {"name": "Sexta"})
                self.assertEqual(app.root.title(), "Sexta • 0.15.2")
                tray.set_name.assert_called_with("Sexta")
                # O botão de gravar só existe com o diálogo de Preferências aberto.
                app.configure_experience()
                try:
                    self.assertIn("“Sexta”", app._wake_train_button.cget("text"))
                finally:
                    app._wake_train_button.winfo_toplevel().destroy()


if __name__ == "__main__":
    unittest.main()
