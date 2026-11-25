"""Entrada de inicialização do Windows segue o nome do assistente (tarefa A2).

Todo teste roda com APPDATA apontando para uma pasta temporária dentro do projeto
(reports/tmp-tests): a pasta Startup real do usuário nunca é tocada.
"""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import assistant_names
import desktop

ROOT = Path(__file__).resolve().parent.parent
TEMP_BASE = ROOT / "reports" / "tmp-tests"
MARKER = "REM criado-pelo-assistente"
LEGACY_NAME = "JarvisLucas.cmd"


class StartupFolderCase(unittest.TestCase):
    """Cria APPDATA temporário, um assistente.py falso e a pasta Startup dentro dele."""

    def setUp(self):
        TEMP_BASE.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=str(TEMP_BASE))
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.app = self.base / "assistente.py"
        self.app.write_text("# test", encoding="utf-8")
        patcher = patch.dict(os.environ, {"APPDATA": str(self.base)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.startup_dir = (self.base / "Microsoft" / "Windows" / "Start Menu" /
                            "Programs" / "Startup")

    def write(self, name, text):
        self.startup_dir.mkdir(parents=True, exist_ok=True)
        path = self.startup_dir / name
        path.write_bytes(text.encode("utf-8"))
        return path

    def read(self, path):
        return path.read_bytes().decode("utf-8")

    def ours_text(self):
        return (f'@echo off\r\n{MARKER}\r\n'
                f'start "" "C:\\Python\\pythonw.exe" "{self.app.resolve()}"\r\n')

    def legacy_text(self, interpreter="pythonw.exe"):
        return (f'@echo off\r\n'
                f'start "" "C:\\Python\\{interpreter}" "C:\\Jarvis\\jarvis.py"\r\n')


class StartupFileNameTests(unittest.TestCase):
    def test_normal_names_are_kept(self):
        self.assertEqual("Jarvis", desktop.startup_file_name("Jarvis"))
        self.assertEqual("Sexta", desktop.startup_file_name("Sexta"))
        self.assertEqual("Ana Lú", desktop.startup_file_name("Ana Lú"))

    def test_forbidden_characters_are_removed(self):
        self.assertEqual("abcdefghij", desktop.startup_file_name('a<b>c:d"e/f\\g|h?i*j'))

    def test_control_characters_are_removed(self):
        self.assertEqual("Jarvis", desktop.startup_file_name("Ja\x00rv\x1fis"))

    def test_repeated_spaces_collapse_after_removals(self):
        self.assertEqual("Ana Lú", desktop.startup_file_name("Ana    Lú"))
        self.assertEqual("a b", desktop.startup_file_name("a < b"))

    def test_dots_and_spaces_at_the_edges_are_stripped(self):
        self.assertEqual("Sexta", desktop.startup_file_name(" ..Sexta. "))

    def test_empty_after_cleaning_becomes_default(self):
        for value in ("", "   ", "...", "<>|", " . "):
            with self.subTest(value=value):
                self.assertEqual("Assistente", desktop.startup_file_name(value))

    def test_reserved_windows_names_get_suffix(self):
        for value in ("CON", "prn", "Aux", "nul", "COM1", "com9", "LPT1", "lpt9", "CON."):
            with self.subTest(value=value):
                expected = value.rstrip(".") + " (assistente)"
                self.assertEqual(expected, desktop.startup_file_name(value))

    def test_names_that_only_look_reserved_are_kept(self):
        for value in ("COM0", "CONTA", "NULO", "LPT10"):
            with self.subTest(value=value):
                self.assertEqual(value, desktop.startup_file_name(value))


class StartupPathTests(StartupFolderCase):
    def test_path_follows_the_assistant_name(self):
        manager = desktop.StartupManager(self.app)
        self.assertEqual(self.startup_dir / "Jarvis.cmd", manager.path)
        named = desktop.StartupManager(self.app, name="Ana Lú")
        self.assertEqual(self.startup_dir / "Ana Lú.cmd", named.path)

    def test_path_is_none_without_appdata(self):
        with patch.dict(os.environ, {"APPDATA": ""}):
            manager = desktop.StartupManager(self.app)
            self.assertIsNone(manager.path)
            self.assertFalse(manager.enabled())


class StartupEnableTests(StartupFolderCase):
    def test_enable_writes_named_cmd_with_marker_and_script(self):
        manager = desktop.StartupManager(self.app, name="Sexta")
        self.assertTrue(manager.set_enabled(True))
        path = self.startup_dir / "Sexta.cmd"
        self.assertTrue(path.is_file())
        lines = self.read(path).split("\r\n")
        self.assertEqual("@echo off", lines[0])
        self.assertEqual(MARKER, lines[1])
        self.assertTrue(lines[2].startswith('start "" "'))
        self.assertIn(str(self.app.resolve()), lines[2])
        self.assertTrue(manager.enabled())

    def test_enable_removes_other_own_cmd_and_keeps_foreign_cmd(self):
        self.write("Antigo.cmd", self.ours_text())
        foreign = self.write("Outro.cmd", "@echo off\r\n")
        manager = desktop.StartupManager(self.app)
        manager.set_enabled(True)
        self.assertFalse((self.startup_dir / "Antigo.cmd").exists())
        self.assertTrue((self.startup_dir / "Jarvis.cmd").is_file())
        self.assertEqual("@echo off\r\n", self.read(foreign))

    def test_enable_removes_legacy_with_old_content(self):
        self.write(LEGACY_NAME, self.legacy_text())
        desktop.StartupManager(self.app).set_enabled(True)
        self.assertFalse((self.startup_dir / LEGACY_NAME).exists())
        self.assertTrue((self.startup_dir / "Jarvis.cmd").is_file())

    def test_enable_removes_legacy_with_plain_python_exe(self):
        self.write(LEGACY_NAME, self.legacy_text("python.exe"))
        desktop.StartupManager(self.app, name="Sexta").set_enabled(True)
        self.assertFalse((self.startup_dir / LEGACY_NAME).exists())

    def test_enable_keeps_unknown_jarvislucas(self):
        strange = self.write(LEGACY_NAME, "@echo off\r\necho meu script\r\n")
        desktop.StartupManager(self.app).set_enabled(True)
        self.assertEqual("@echo off\r\necho meu script\r\n", self.read(strange))

    def test_marker_only_counts_in_the_first_three_lines(self):
        late = self.write("Quase.cmd", "@echo off\r\n@echo off\r\n@echo off\r\n" + MARKER + "\r\n")
        desktop.StartupManager(self.app).set_enabled(True)
        self.assertTrue(late.is_file())


class StartupDisableTests(StartupFolderCase):
    def test_disable_removes_own_and_keeps_foreign_files(self):
        ollama = self.write("Ollama.lnk", "atalho")
        desktop_ini = self.write("desktop.ini", "[.ShellClassInfo]")
        outro = self.write("Outro.cmd", "@echo off\r\n")
        manager = desktop.StartupManager(self.app, name="Sexta")
        manager.set_enabled(True)
        self.write("Antigo.cmd", self.ours_text())
        self.assertFalse(manager.set_enabled(False))
        self.assertFalse((self.startup_dir / "Sexta.cmd").exists())
        self.assertFalse((self.startup_dir / "Antigo.cmd").exists())
        self.assertFalse(manager.enabled())
        self.assertTrue(outro.is_file())
        self.assertTrue(ollama.is_file())
        self.assertTrue(desktop_ini.is_file())

    def test_disable_removes_legacy_with_old_content(self):
        self.write(LEGACY_NAME, self.legacy_text())
        desktop.StartupManager(self.app).set_enabled(False)
        self.assertFalse((self.startup_dir / LEGACY_NAME).exists())

    def test_disable_keeps_unknown_jarvislucas(self):
        strange = self.write(LEGACY_NAME, "@echo off\r\necho meu script\r\n")
        desktop.StartupManager(self.app).set_enabled(False)
        self.assertTrue(strange.is_file())

    def test_disable_with_nothing_installed_is_quiet(self):
        manager = desktop.StartupManager(self.app)
        self.assertFalse(manager.set_enabled(False))
        self.assertFalse(manager.enabled())


class StartupRenameTests(StartupFolderCase):
    def test_rename_while_enabled_creates_new_and_removes_old(self):
        manager = desktop.StartupManager(self.app)
        manager.set_enabled(True)
        manager.set_name("Sexta")
        self.assertEqual(self.startup_dir / "Sexta.cmd", manager.path)
        self.assertTrue((self.startup_dir / "Sexta.cmd").is_file())
        self.assertFalse((self.startup_dir / "Jarvis.cmd").exists())
        self.assertTrue(manager.enabled())

    def test_rename_while_disabled_only_changes_the_path(self):
        manager = desktop.StartupManager(self.app)
        self.assertIsNone(manager.set_name("Sexta"))
        self.assertEqual(self.startup_dir / "Sexta.cmd", manager.path)
        self.assertFalse((self.startup_dir / "Sexta.cmd").exists())
        self.assertFalse(manager.enabled())
        self.assertFalse(self.startup_dir.exists())

    def test_rename_while_enabled_under_legacy_name_replaces_it(self):
        self.write(LEGACY_NAME, self.legacy_text())
        manager = desktop.StartupManager(self.app)
        manager.set_name("Sexta")
        self.assertTrue((self.startup_dir / "Sexta.cmd").is_file())
        self.assertFalse((self.startup_dir / LEGACY_NAME).exists())


class StartupRefreshTests(StartupFolderCase):
    def test_refresh_rewrites_content_when_enabled(self):
        manager = desktop.StartupManager(self.app)
        manager.set_enabled(True)
        stale = f'@echo off\r\n{MARKER}\r\nstart "" "C:\\velho\\pythonw.exe" "C:\\velho\\jarvis.py"\r\n'
        manager.path.write_bytes(stale.encode("utf-8"))
        self.assertTrue(manager.refresh())
        content = self.read(manager.path)
        self.assertIn(MARKER, content)
        self.assertIn(str(self.app.resolve()), content)
        self.assertNotIn("velho", content)

    def test_refresh_returns_false_when_disabled(self):
        manager = desktop.StartupManager(self.app)
        self.assertFalse(manager.refresh())
        self.assertFalse(manager.path.exists())


class RefreshVisibleStartupTests(unittest.TestCase):
    def test_refresh_visible_calls_startup_set_name(self):
        startup = Mock()
        app = SimpleNamespace(root=Mock(), tray=Mock(), startup=startup)
        assistant_names.refresh_visible(app, "Sexta")
        startup.set_name.assert_called_once_with("Sexta")

    def test_startup_error_does_not_block_title_and_tray(self):
        root, tray, startup = Mock(), Mock(), Mock()
        startup.set_name.side_effect = OSError("pasta bloqueada")
        app = SimpleNamespace(root=root, tray=tray, startup=startup)
        assistant_names.refresh_visible(app, "Sexta")
        root.title.assert_called_once_with("Sexta • 0.15.2")
        tray.set_name.assert_called_once_with("Sexta")

    def test_missing_startup_is_tolerated(self):
        root = Mock()
        assistant_names.refresh_visible(SimpleNamespace(root=root), "Sexta")
        root.title.assert_called_once_with("Sexta • 0.15.2")


if __name__ == "__main__":
    unittest.main()
