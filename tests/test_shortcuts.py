"""Atalhos na área de trabalho e no menu Iniciar (Lote E, tarefa E2).

Todo teste usa pastas temporárias dentro de reports/tmp-tests, um write_link falso que só grava
bytes e uma pasta padrão falsa. Nunca chama o COM (win32com) nem cria atalho de verdade.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import desktop

ROOT = Path(__file__).resolve().parent.parent
TEMP_BASE = ROOT / "reports" / "tmp-tests"


class ShortcutCase(unittest.TestCase):
    def setUp(self):
        TEMP_BASE.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=str(TEMP_BASE))
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.app = self.base / "assistente.py"
        self.app.write_text("# teste", encoding="utf-8")
        self.icon = self.base / "icone.ico"
        self.icon.write_bytes(b"ico")
        self.desktop = self.base / "Desktop"
        self.menu = self.base / "Programs"
        self.desktop.mkdir()
        self.menu.mkdir()
        self.registry = self.base / "data" / "atalhos.json"
        self.links = []

    def fake_link(self, path, target, arguments, workdir, icon):
        self.links.append((Path(path), target, arguments, workdir, icon))
        Path(path).write_bytes(b"lnk-falso")

    def folders(self, place):
        return {"desktop": self.desktop, "start_menu": self.menu}[place]

    def manager(self, name="Assistente", icon=None):
        return desktop.ShortcutManager(self.app, self.registry, name=name,
                                       folders=self.folders, write_link=self.fake_link, icon=icon)


class CreateTests(ShortcutCase):
    def test_creates_link_and_records_it(self):
        manager = self.manager(icon=self.icon)
        manager.set_enabled("desktop", True)
        link = self.desktop / "Assistente.lnk"
        self.assertTrue(link.is_file())
        self.assertTrue(manager.enabled("desktop"))
        self.assertEqual(str(link), manager.path("desktop"))
        self.assertEqual(1, len(self.links))
        path, target, arguments, workdir, icon = self.links[0]
        self.assertEqual(link, path)
        self.assertEqual(desktop._python_launcher(), target)
        self.assertEqual(f'"{self.app.resolve()}"', arguments)
        self.assertEqual(self.base.resolve(), workdir.resolve())
        self.assertEqual(self.icon.resolve(), Path(icon).resolve())

    def test_registry_is_written_as_json(self):
        self.manager().set_enabled("start_menu", True)
        self.assertTrue(self.registry.is_file())
        self.assertIn("Assistente.lnk", self.registry.read_text(encoding="utf-8"))
        self.assertFalse(self.registry.with_name("atalhos.json.tmp").exists())

    def test_invalid_place_is_refused(self):
        with self.assertRaises(ValueError):
            self.manager().set_enabled("lixeira", True)


class RefuseForeignTests(ShortcutCase):
    def test_refuses_when_a_foreign_shortcut_has_the_same_name(self):
        foreign = self.desktop / "Assistente.lnk"
        foreign.write_bytes(b"alheio")
        manager = self.manager()
        with self.assertRaises(OSError) as ctx:
            manager.set_enabled("desktop", True)
        self.assertIn("não foi criado pelo programa", str(ctx.exception))
        self.assertEqual(b"alheio", foreign.read_bytes())
        self.assertEqual([], self.links)
        self.assertFalse(manager.enabled("desktop"))


class RemoveOnlyOwnTests(ShortcutCase):
    def test_removes_only_our_shortcut(self):
        manager = self.manager()
        manager.set_enabled("desktop", True)
        other = self.desktop / "Outro.lnk"
        other.write_bytes(b"outro")
        manager.set_enabled("desktop", False)
        self.assertFalse((self.desktop / "Assistente.lnk").exists())
        self.assertEqual(b"outro", other.read_bytes())
        self.assertFalse(manager.enabled("desktop"))
        self.assertEqual("", manager.path("desktop"))

    def test_removing_when_file_is_gone_only_clears_the_record(self):
        manager = self.manager()
        manager.set_enabled("desktop", True)
        (self.desktop / "Assistente.lnk").unlink()
        manager.set_enabled("desktop", False)
        self.assertNotIn("Assistente.lnk", self.registry.read_text(encoding="utf-8"))


class NoRecordTests(ShortcutCase):
    def test_without_record_nothing_is_ours_and_nothing_is_deleted(self):
        foreign = self.desktop / "Assistente.lnk"
        foreign.write_bytes(b"alheio")
        manager = self.manager()
        self.assertFalse(manager.enabled("desktop"))
        self.assertEqual("", manager.path("desktop"))
        manager.set_enabled("desktop", False)
        manager.set_name("Sexta")
        self.assertEqual(b"alheio", foreign.read_bytes())
        self.assertFalse((self.desktop / "Sexta.lnk").exists())
        self.assertEqual([], self.links)


class RenameTests(ShortcutCase):
    def test_set_name_renames_our_shortcut(self):
        manager = self.manager()
        manager.set_enabled("desktop", True)
        manager.set_name("Sexta")
        self.assertTrue((self.desktop / "Sexta.lnk").is_file())
        self.assertFalse((self.desktop / "Assistente.lnk").exists())
        self.assertEqual(str(self.desktop / "Sexta.lnk"), manager.path("desktop"))
        self.assertIn("Sexta.lnk", self.registry.read_text(encoding="utf-8"))

    def test_set_name_keeps_old_one_when_new_name_is_foreign(self):
        manager = self.manager()
        manager.set_enabled("desktop", True)
        foreign = self.desktop / "Sexta.lnk"
        foreign.write_bytes(b"alheio")
        manager.set_name("Sexta")  # sem erro
        self.assertEqual(b"alheio", foreign.read_bytes())
        self.assertTrue((self.desktop / "Assistente.lnk").is_file())
        self.assertEqual(str(self.desktop / "Assistente.lnk"), manager.path("desktop"))

    def test_set_name_does_nothing_for_disabled_places(self):
        manager = self.manager()
        manager.set_enabled("desktop", True)
        manager.set_name("Sexta")
        self.assertFalse((self.menu / "Sexta.lnk").exists())
        self.assertEqual("", manager.path("start_menu"))


class DefaultFolderTests(unittest.TestCase):
    def fake_winreg(self, values):
        class Key:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def open_key(_root, path):
            if values is None:
                raise OSError("chave ausente")
            self.assertEqual(desktop._SHELL_FOLDERS_KEY, path)
            return Key()

        def query(_key, name):
            return (values[name], 1)

        return types.SimpleNamespace(HKEY_CURRENT_USER=1, OpenKey=open_key, QueryValueEx=query)

    def test_reads_shell_folders_and_expands_onedrive(self):
        raw = {"Desktop": "%OneDrive%\\Área de Trabalho", "Programs": "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs"}
        env = {"OneDrive": "C:\\Users\\Teste\\OneDrive", "APPDATA": "C:\\Users\\Teste\\AppData\\Roaming"}
        with patch.dict(sys.modules, {"winreg": self.fake_winreg(raw)}), patch.dict(os.environ, env):
            desk = desktop.default_folder("desktop")
            menu = desktop.default_folder("start_menu")
            self.assertEqual(os.path.expandvars(raw["Desktop"]), str(desk))
            self.assertEqual(os.path.expandvars(raw["Programs"]), str(menu))
        self.assertTrue(str(desk).startswith(env["OneDrive"]))
        self.assertNotIn("%", str(desk))
        self.assertNotIn("%", str(menu))

    def test_falls_back_when_registry_fails(self):
        env = {"APPDATA": "C:\\Users\\Teste\\AppData\\Roaming"}
        with patch.dict(sys.modules, {"winreg": self.fake_winreg(None)}), patch.dict(os.environ, env):
            self.assertEqual(Path.home() / "Desktop", desktop.default_folder("desktop"))
            menu = desktop.default_folder("start_menu")
        self.assertEqual(Path(env["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs", menu)

    def test_falls_back_when_winreg_is_missing(self):
        with patch.dict(sys.modules, {"winreg": None}):
            self.assertEqual(Path.home() / "Desktop", desktop.default_folder("desktop"))


class RefreshVisibleHookTests(ShortcutCase):
    def test_refresh_visible_renames_shortcuts_and_swallows_os_error(self):
        from types import SimpleNamespace
        import assistant_names

        calls = []

        class Shortcuts:
            def set_name(self, name):
                calls.append(name)

        app = SimpleNamespace(root=None, tray=None, _wake_train_button=None, startup=None,
                              shortcuts=Shortcuts())
        assistant_names.refresh_visible(app, "Sexta")
        self.assertEqual(["Sexta"], calls)

        class Broken:
            def set_name(self, name):
                raise OSError("pasta bloqueada")

        app.shortcuts = Broken()
        assistant_names.refresh_visible(app, "Sexta")  # não levanta

        app.shortcuts = None
        assistant_names.refresh_visible(app, "Sexta")  # sem atalhos, sem erro


if __name__ == "__main__":
    unittest.main()
