"""Seção Sistema da Central: opções de atalho pelo settings_host (Lote E, tarefa E2).

App falso (SimpleNamespace) com um app.shortcuts falso em memória. Nenhum atalho real é criado.
"""
from __future__ import annotations

from types import SimpleNamespace
import unittest

import settings_host
import settings_sistema


class FakeShortcuts:
    def __init__(self):
        self.on = {"desktop": False, "start_menu": False}
        self.paths = {"desktop": "", "start_menu": ""}
        self.error = None

    def enabled(self, place):
        return self.on[place]

    def set_enabled(self, place, value):
        if self.error is not None:
            raise self.error
        self.on[place] = value
        self.paths[place] = f"C:\\Atalhos\\{place}\\Assistente.lnk" if value else ""

    def path(self, place):
        return self.paths[place]


class SistemaOptionsTests(unittest.TestCase):
    def app(self, shortcuts=None):
        return SimpleNamespace(shortcuts=shortcuts, startup=None)

    def test_both_shortcut_options_round_trip_through_settings_host(self):
        shortcuts = FakeShortcuts()
        app = self.app(shortcuts)
        for key, place in (("desktop_shortcut", "desktop"), ("start_menu_shortcut", "start_menu")):
            with self.subTest(key=key):
                result = settings_host.set_value(app, key, True)
                self.assertTrue(result["ok"], result["message"])
                self.assertTrue(shortcuts.enabled(place))
                result = settings_host.set_value(app, key, False)
                self.assertTrue(result["ok"], result["message"])
                self.assertFalse(shortcuts.enabled(place))

    def test_snapshot_reads_the_current_state_and_paths(self):
        shortcuts = FakeShortcuts()
        app = self.app(shortcuts)
        settings_host.set_value(app, "desktop_shortcut", True)
        settings_host.view(app, True, "sistema")
        snap = settings_host.snapshot(app)
        self.assertTrue(snap["values"]["desktop_shortcut"])
        self.assertFalse(snap["values"]["start_menu_shortcut"])
        self.assertEqual(shortcuts.path("desktop"), snap["section_data"]["shortcuts"]["desktop"])
        self.assertEqual("", snap["section_data"]["shortcuts"]["start_menu"])
        self.assertEqual("", snap["section_data"]["shortcuts"]["startup"])

    def test_section_snapshot_carries_the_paths(self):
        shortcuts = FakeShortcuts()
        settings_host.set_value(self.app(shortcuts), "start_menu_shortcut", True)
        data = settings_sistema.snapshot(self.app(shortcuts))
        self.assertEqual(set(data), {"shortcuts"})
        self.assertEqual({"desktop", "start_menu", "startup"}, set(data["shortcuts"]))
        self.assertEqual(shortcuts.path("start_menu"), data["shortcuts"]["start_menu"])

    def test_without_shortcuts_the_error_message_reaches_the_result(self):
        app = self.app(None)
        result = settings_host.set_value(app, "desktop_shortcut", True)
        self.assertFalse(result["ok"])
        self.assertEqual(settings_sistema.NO_SHORTCUTS, result["message"])
        self.assertEqual(False, settings_sistema.OPTIONS["desktop_shortcut"][0](app))

    def test_os_error_from_the_manager_is_shown_in_portuguese(self):
        shortcuts = FakeShortcuts()
        shortcuts.error = OSError("Já existe um atalho com esse nome que não foi criado pelo programa.")
        result = settings_host.set_value(self.app(shortcuts), "desktop_shortcut", True)
        self.assertFalse(result["ok"])
        self.assertEqual(str(shortcuts.error), result["message"])

    def test_section_is_registered_in_settings_host(self):
        self.assertIs(settings_sistema, settings_host.SECTION_MODULES["sistema"])
        self.assertEqual({}, settings_sistema.GROUPS)
        self.assertEqual({}, settings_sistema.ACTIONS)


if __name__ == "__main__":
    unittest.main()
