"""Pasta de dados: sempre <projeto>\\data, salvo JARVIS_DATA_DIR. Sem fallback silencioso."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import assistente

PROJECT_ROOT = Path(assistente.__file__).resolve().parent


class ResolveDataDirTests(unittest.TestCase):
    def test_override_env_var_is_used_when_set(self):
        with tempfile.TemporaryDirectory(prefix="jarvis-datadir-") as tmp:
            target = str(Path(tmp) / "meus-dados")
            with mock.patch.dict(os.environ, {"JARVIS_DATA_DIR": target}):
                self.assertEqual(assistente._resolve_data_dir(), Path(target))

    def test_default_is_project_data_folder_and_ignores_localappdata(self):
        with tempfile.TemporaryDirectory(prefix="jarvis-datadir-") as tmp:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
                os.environ.pop("JARVIS_DATA_DIR", None)
                self.assertEqual(assistente._resolve_data_dir(), PROJECT_ROOT / "data")
                self.assertFalse((Path(tmp) / "JarvisLucas").exists())

    def test_empty_override_is_treated_as_unset(self):
        with mock.patch.dict(os.environ, {"JARVIS_DATA_DIR": ""}):
            self.assertEqual(assistente._resolve_data_dir(), PROJECT_ROOT / "data")


class DataDirProblemTests(unittest.TestCase):
    def test_writable_folder_returns_empty_text_and_leaves_no_probe_file(self):
        with tempfile.TemporaryDirectory(prefix="jarvis-datadir-") as tmp:
            folder = Path(tmp) / "data"
            self.assertEqual(assistente.data_dir_problem(folder), "")
            self.assertTrue(folder.is_dir())
            self.assertFalse((folder / ".write_test").exists())

    def test_write_failure_returns_message_with_path(self):
        with tempfile.TemporaryDirectory(prefix="jarvis-datadir-") as tmp:
            folder = Path(tmp) / "data"
            with mock.patch.object(Path, "write_text", side_effect=PermissionError("negado")):
                problem = assistente.data_dir_problem(folder)
            self.assertEqual(
                problem,
                f"Não consigo gravar em {folder}. As mudanças desta sessão não serão salvas.")

    def test_mkdir_failure_returns_message_with_path(self):
        with tempfile.TemporaryDirectory(prefix="jarvis-datadir-") as tmp:
            folder = Path(tmp) / "data"
            with mock.patch.object(Path, "mkdir", side_effect=PermissionError("negado")):
                problem = assistente.data_dir_problem(folder)
            self.assertEqual(
                problem,
                f"Não consigo gravar em {folder}. As mudanças desta sessão não serão salvas.")


if __name__ == "__main__":
    unittest.main()
