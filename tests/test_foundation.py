"""Offline foundation contracts: stdlib only, synthetic files and mocked processes.

Run explicitly with ``python -m unittest tests.test_foundation``. Never install
packages, import the assistant, read project data, or launch a GUI/model here.
"""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from tools import foundation


HASH = "a" * 64


def lock_line(name="example", version="1.2.3"):
    return f"{name}=={version} --hash=sha256:{HASH}\n"


class TemporaryRootTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="jarvis-foundation-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.lock = self.root / foundation.LOCK
        self.bootstrap = self.root / foundation.BOOTSTRAP
        self.lock.write_text(lock_line(), encoding="utf-8")
        self.bootstrap.write_text(lock_line("pip", "25.0"), encoding="utf-8")

    def create_python(self):
        python = self.root / ".venv" / "Scripts" / "python.exe"
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_bytes(b"synthetic executable; never run")
        return python

    def probe_info(self):
        return {"prefix": str(self.root / ".venv"),
                "base_prefix": str(self.root / "global-python"),
                "version": [3, 14, 0], "bits": 64,
                "packages": {"example": "1.2.3", "pip": "25.0"}}


class ReadLockTests(TemporaryRootTests):
    def test_valid_lock_normalizes_names_and_ignores_comments_and_blank_lines(self):
        self.lock.write_text("# Generated lock\n\n" + lock_line("Example_Package.Name")
                             + lock_line("Other-Package", "2.0rc1"), encoding="utf-8")
        self.assertEqual(foundation.read_lock(self.lock),
                         {"example-package-name": "1.2.3", "other-package": "2.0rc1"})

    def test_invalid_lock_lines_are_rejected(self):
        cases = ("example>=1.0\n", "example==1.0\n",
                 f"example==1.0 --hash=sha256:{'a' * 63}\n",
                 f"example==1.0 --hash=sha256:{'g' * 64}\n",
                 lock_line().rstrip() + " --extra-index-url https://invalid.example\n",
                 "-r other.txt\n", " " + lock_line())
        for content in cases:
            with self.subTest(content=content):
                self.lock.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Lock invalido"):
                    foundation.read_lock(self.lock)

    def test_empty_or_comments_only_lock_is_rejected(self):
        for content in ("", "\n# no packages\n"):
            with self.subTest(content=content):
                self.lock.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Lock vazio"):
                    foundation.read_lock(self.lock)

    def test_duplicate_normalized_names_are_rejected(self):
        self.lock.write_text(lock_line("Example_Package")
                             + lock_line("example.package", "2.0"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Pacote duplicado"):
            foundation.read_lock(self.lock)

    def test_missing_lock_is_not_silently_accepted(self):
        with self.assertRaises(FileNotFoundError):
            foundation.read_lock(self.root / "missing.lock")


class ChildEnvironmentTests(unittest.TestCase):
    def test_python_pip_and_virtualenv_injection_is_removed_without_mutating_parent(self):
        original = {"PATH": "synthetic-path", "SYSTEMROOT": "synthetic-windows",
                    "PYTHONPATH": "synthetic-private-python-path",
                    "PYTHONHOME": "synthetic-home", "PYTHONSTARTUP": "synthetic-startup",
                    "PIP_INDEX_URL": "https://synthetic-secret@invalid.example",
                    "PIP_CONFIG_FILE": "synthetic-private-pip-config",
                    "VIRTUAL_ENV": "synthetic-old-venv"}
        with patch.dict(os.environ, original, clear=True):
            before = dict(os.environ)
            actual = foundation.child_env()
            self.assertEqual(dict(os.environ), before)
        self.assertEqual(actual["PATH"], original["PATH"])
        self.assertEqual(actual["SYSTEMROOT"], original["SYSTEMROOT"])
        self.assertEqual(actual["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertEqual(actual["PYTHONUTF8"], "1")
        self.assertNotIn("VIRTUAL_ENV", actual)
        self.assertFalse(any(key.upper().startswith("PIP_") for key in actual))
        self.assertEqual({key for key in actual if key.upper().startswith("PYTHON")},
                         {"PYTHONDONTWRITEBYTECODE", "PYTHONUTF8"})
        self.assertNotIn("synthetic-secret", repr(actual))

    def test_environment_names_are_filtered_case_insensitively(self):
        with patch.dict(os.environ, {"pythonpath": "bad", "pip_index_url": "bad",
                                     "virtual_env": "bad"}, clear=True):
            actual = foundation.child_env()
        self.assertEqual({key.upper(): value for key, value in actual.items()},
                         {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"})

    def test_run_uses_sanitized_environment_explicit_root_and_timeout(self):
        with patch.object(foundation, "child_env", return_value={"SAFE": "1"}), \
                patch.object(foundation.subprocess, "run") as execute:
            foundation.run(["synthetic-python", "-I"], root=Path("synthetic-root"), timeout=7)
        execute.assert_called_once_with(["synthetic-python", "-I"], cwd=Path("synthetic-root"),
                                        env={"SAFE": "1"}, check=True, timeout=7)


class DoctorTests(TemporaryRootTests):
    def test_missing_venv_never_falls_back_to_global_or_runs_smoke(self):
        with patch.object(foundation, "environment_probe") as probe, \
                patch.object(foundation.subprocess, "run") as execute:
            report = foundation.doctor(self.root, smoke=True)
        self.assertFalse(report["ok"])
        self.assertEqual(report["checks"][0]["name"], "python_executable")
        self.assertFalse(report["checks"][0]["ok"])
        self.assertFalse(report["desktop_runtime_available"])
        probe.assert_not_called()
        execute.assert_not_called()

    def test_probe_uses_isolated_interpreter_and_parses_versions(self):
        python = self.root / "synthetic-python.exe"
        info = self.probe_info()
        with patch.object(foundation, "child_env", return_value={"SAFE": "1"}), \
                patch.object(foundation.subprocess, "run",
                             return_value=Mock(stdout=json.dumps(info))) as execute:
            self.assertEqual(foundation.environment_probe(python, self.root), info)
        args, kwargs = execute.call_args
        self.assertEqual(args[0][:4], [str(python), "-I", "-B", "-c"])
        self.assertEqual(kwargs["cwd"], self.root)
        self.assertEqual(kwargs["env"], {"SAFE": "1"})
        self.assertTrue(kwargs["check"])
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(kwargs["timeout"], 90)

    def test_matching_versions_run_only_safe_pip_check_without_smoke(self):
        python = self.create_python()
        with patch.object(foundation, "environment_probe", return_value=self.probe_info()) as probe, \
                patch.object(foundation.subprocess, "run", return_value=Mock(returncode=0)) as execute:
            report = foundation.doctor(self.root)
        self.assertTrue(report["ok"])
        probe.assert_called_once_with(python, self.root)
        execute.assert_called_once()
        args, kwargs = execute.call_args
        self.assertEqual(args[0], [str(python), "-I", "-m", "pip", "--isolated", "check"])
        self.assertEqual(kwargs["cwd"], self.root)
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(kwargs["timeout"], 90)

    def test_wrong_or_missing_package_version_fails_without_disclosing_values(self):
        self.create_python()
        for packages in ({"example": "synthetic-private-version", "pip": "25.0"},
                         {"pip": "25.0"}):
            with self.subTest(packages=packages):
                info = self.probe_info()
                info["packages"] = packages
                with patch.object(foundation, "environment_probe", return_value=info), \
                        patch.object(foundation.subprocess, "run", return_value=Mock(returncode=0)):
                    report = foundation.doctor(self.root)
                self.assertFalse(report["ok"])
                check = next(c for c in report["checks"] if c["name"] == "locked_packages")
                self.assertEqual(check["detail"]["mismatches"], ["example"])
                self.assertNotIn("synthetic-private-version", json.dumps(report))

    def test_wrong_python_prefix_version_or_architecture_fails(self):
        self.create_python()
        for overrides, check_name in (({"prefix": str(self.root)}, "isolated_venv"),
                                      ({"base_prefix": str(self.root / ".venv")}, "isolated_venv"),
                                      ({"version": [3, 13, 0]}, "supported_python"),
                                      ({"bits": 32}, "supported_python")):
            with self.subTest(overrides=overrides):
                info = {**self.probe_info(), **overrides}
                with patch.object(foundation, "environment_probe", return_value=info), \
                        patch.object(foundation.subprocess, "run", return_value=Mock(returncode=0)):
                    report = foundation.doctor(self.root)
                self.assertFalse(report["ok"])
                self.assertFalse(next(c["ok"] for c in report["checks"] if c["name"] == check_name))

    def test_probe_errors_are_reported_without_exception_secrets_or_process_fallback(self):
        self.create_python()
        for error in (OSError("synthetic-secret"), ValueError("synthetic-secret"),
                      subprocess.TimeoutExpired("synthetic-secret", 90), KeyError("synthetic-secret")):
            with self.subTest(error=type(error).__name__):
                with patch.object(foundation, "environment_probe", side_effect=error), \
                        patch.object(foundation.subprocess, "run") as execute:
                    report = foundation.doctor(self.root, smoke=True)
                self.assertFalse(report["ok"])
                self.assertNotIn("synthetic-secret", json.dumps(report))
                self.assertIn("--recreate", report["checks"][-1]["detail"])
                execute.assert_not_called()

    def test_pip_failure_marks_diagnostic_failed(self):
        self.create_python()
        with patch.object(foundation, "environment_probe", return_value=self.probe_info()), \
                patch.object(foundation.subprocess, "run", return_value=Mock(returncode=1)):
            report = foundation.doctor(self.root)
        self.assertFalse(report["ok"])
        self.assertFalse(next(c["ok"] for c in report["checks"] if c["name"] == "pip_check"))

    def test_smoke_is_explicit_isolated_and_failure_is_reported(self):
        python = self.create_python()
        for code in (0, 1):
            with self.subTest(returncode=code):
                with patch.object(foundation, "environment_probe", return_value=self.probe_info()), \
                        patch.object(foundation.subprocess, "run",
                                     side_effect=[Mock(returncode=0), Mock(returncode=code)]) as execute:
                    report = foundation.doctor(self.root, smoke=True)
                self.assertEqual(report["ok"], code == 0)
                self.assertEqual(execute.call_count, 2)
                args, kwargs = execute.call_args
                self.assertEqual(args[0], [str(python), "-I", "-B",
                                          str(self.root / "tools" / "foundation.py"), "smoke"])
                self.assertEqual(kwargs["cwd"], self.root)
                self.assertEqual(kwargs["timeout"], 120)


class OfflineSmokeTests(TemporaryRootTests):
    def test_smoke_redirects_homes_and_blocks_external_events_without_real_imports(self):
        tkinter = ModuleType("tkinter")
        tkinter.Tcl = Mock()
        assistente = ModuleType("assistente")
        assistente.App = Mock()
        providers = ModuleType("local_providers")
        providers.__path__ = []
        pipeline = ModuleType("local_providers.engine_pipeline")
        providers.engine_pipeline = pipeline
        modules = {"tkinter": tkinter, "assistente": assistente, "local_providers": providers,
                   "local_providers.engine_pipeline": pipeline,
                   "specialist_agents": ModuleType("specialist_agents"),
                   "personal_connectors": ModuleType("personal_connectors")}
        original_path = list(sys.path)
        seen = {}

        def capture_audit(hook):
            seen["hook"] = hook
            seen["environment"] = {key: os.environ[key] for key in
                                   ("JARVIS_DATA_DIR", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA")}
            seen["directory_exists"] = Path(os.environ["JARVIS_DATA_DIR"]).is_dir()

        # Do not install a permanent audit hook into the unittest interpreter.
        with patch.dict(sys.modules, modules), patch.dict(os.environ), \
                patch.object(sys, "path", original_path.copy()), \
                patch.object(sys, "addaudithook", side_effect=capture_audit) as add_hook, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(foundation.offline_smoke(self.root), 0)
        add_hook.assert_called_once()
        self.assertTrue(seen["directory_exists"])
        self.assertEqual(len(set(seen["environment"].values())), 1)
        isolated = Path(seen["environment"]["JARVIS_DATA_DIR"])
        self.assertNotEqual(isolated, self.root)
        self.assertFalse(isolated.exists())
        self.assertEqual(sys.path, original_path)
        tkinter.Tcl.assert_called_once_with()
        tkinter.Tcl.return_value.eval.assert_called_once_with("info patchlevel")
        assistente.App.assert_not_called()
        for event in ("socket.connect", "socket.bind", "socket.getaddrinfo", "subprocess.Popen", "os.system"):
            with self.subTest(event=event):
                with self.assertRaisesRegex(RuntimeError, "I/O externo bloqueado"):
                    seen["hook"](event, ())
        seen["hook"]("import", ())


class InstallRecoveryTests(TemporaryRootTests):
    def setUp(self):
        super().setUp()
        self.target = self.root / ".venv"
        self.create_python()
        self.previous = self.target / "previous-environment.txt"
        self.previous.write_bytes(b"old environment must survive")
        data = self.root / "data"
        data.mkdir()
        self.personal = {data / "synthetic-notes.txt": b"private synthetic notes",
                         self.root / "synthetic-settings.txt": b"private synthetic settings"}
        for path, content in self.personal.items():
            path.write_bytes(content)
        self.lock_bytes = self.lock.read_bytes()
        self.bootstrap_bytes = self.bootstrap.read_bytes()
        self.addCleanup(patch.stopall)
        patch.object(foundation, "ROOT", self.root).start()
        patch.object(foundation, "supported", return_value=True).start()
        self.doctor = patch.object(foundation, "doctor", return_value={"ok": True}).start()
        self.run = patch.object(foundation, "run").start()
        # Fail closed if any code bypasses the mocked command wrapper.
        self.process = patch.object(foundation.subprocess, "run",
                                    side_effect=AssertionError("real process forbidden")).start()

    def fake_build(self, command, *, root):
        self.assertEqual(root, self.root)
        if command[1:4] == ["-I", "-m", "venv"]:
            self.assertEqual(command[-1], str(self.target))
            self.create_python()
            (self.target / "new-environment.txt").write_bytes(b"partial new environment")

    def assert_personal_data_unchanged(self):
        for path, content in self.personal.items():
            self.assertEqual(path.read_bytes(), content)
        self.assertEqual(self.lock.read_bytes(), self.lock_bytes)
        self.assertEqual(self.bootstrap.read_bytes(), self.bootstrap_bytes)
        self.process.assert_not_called()

    def assert_rollback(self, *, partial=True, failures=1):
        self.assertEqual(self.previous.read_bytes(), b"old environment must survive")
        self.assertFalse((self.target / "new-environment.txt").exists())
        self.assertEqual(list(self.root.glob(".venv-backup-*")), [])
        failed = list(self.root.glob(".venv-failed-*"))
        self.assertEqual(len(failed), failures if partial else 0)
        if partial:
            self.assertEqual((failed[0] / "new-environment.txt").read_bytes(), b"partial new environment")
        self.assert_personal_data_unchanged()

    def test_failed_commands_preserve_attempt_and_restore_previous_environment(self):
        # Test venv creation, bootstrap pip, then application lock pip failures.
        for fail_at in (1, 2, 3):
            with self.subTest(fail_at=fail_at):
                count = 0

                def fail(command, *, root):
                    nonlocal count
                    count += 1
                    self.fake_build(command, root=root)
                    if count == fail_at:
                        raise subprocess.CalledProcessError(1, command)

                self.run.side_effect = fail
                with redirect_stdout(io.StringIO()), self.assertRaises(subprocess.CalledProcessError):
                    foundation.install(self.root, recreate=True)
                self.assertEqual(count, fail_at)
                self.assert_rollback(failures=fail_at)
        self.doctor.assert_not_called()

    def test_failure_before_new_target_exists_still_restores_backup(self):
        self.run.side_effect = OSError("synthetic venv failure")
        with redirect_stdout(io.StringIO()), self.assertRaises(OSError):
            foundation.install(self.root, recreate=True)
        self.assert_rollback(partial=False)
        self.doctor.assert_not_called()

    def test_failed_post_install_doctor_rolls_back(self):
        self.run.side_effect = self.fake_build
        self.doctor.return_value = {"ok": False}
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, "pos-instalacao"):
            foundation.install(self.root, recreate=True)
        self.doctor.assert_called_once_with(self.root, smoke=True)
        self.assert_rollback()

    def test_interrupted_install_rolls_back_too(self):
        def interrupt(command, *, root):
            self.fake_build(command, root=root)
            raise KeyboardInterrupt()

        self.run.side_effect = interrupt
        with redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
            foundation.install(self.root, recreate=True)
        self.assert_rollback()

    def test_failed_first_install_preserves_attempt_without_creating_old_environment(self):
        # Only this test's synthetic old environment is moved, never project .venv.
        saved = self.root / "synthetic-old-venv"
        self.target.rename(saved)

        def fail(command, *, root):
            self.fake_build(command, root=root)
            raise subprocess.CalledProcessError(1, command)

        self.run.side_effect = fail
        with redirect_stdout(io.StringIO()), self.assertRaises(subprocess.CalledProcessError):
            foundation.install(self.root)
        self.assertFalse(self.target.exists())
        self.assertEqual(len(list(self.root.glob(".venv-failed-*"))), 1)
        self.assertEqual(list(self.root.glob(".venv-backup-*")), [])
        self.assertEqual((saved / "previous-environment.txt").read_bytes(), b"old environment must survive")
        self.assert_personal_data_unchanged()

    def test_success_preserves_backup_and_uses_hashed_isolated_local_pip(self):
        self.run.side_effect = self.fake_build
        with redirect_stdout(io.StringIO()):
            self.assertEqual(foundation.install(self.root, recreate=True), 0)
        backup, = self.root.glob(".venv-backup-*")
        self.assertEqual((backup / "previous-environment.txt").read_bytes(), b"old environment must survive")
        self.assertEqual(list(self.root.glob(".venv-failed-*")), [])
        self.assertEqual(self.run.call_count, 3)
        for invocation, lock in zip(self.run.call_args_list[1:], (self.bootstrap, self.lock)):
            command = invocation.args[0]
            self.assertEqual(command[:6], [str(self.target / "Scripts" / "python.exe"),
                                          "-I", "-m", "pip", "--isolated", "--disable-pip-version-check"])
            self.assertIn("--require-hashes", command)
            self.assertIn("--no-deps", command)
            self.assertEqual(command[-2:], ["-r", str(lock)])
            self.assertEqual(invocation.kwargs, {"root": self.root})
        self.assertIn("--no-build-isolation", self.run.call_args_list[-1].args[0])
        state = json.loads((self.target / "jarvis-environment.json").read_text(encoding="utf-8"))
        self.assertEqual(state["schema"], 1)
        self.assertEqual(state["platform"], "win-amd64")
        self.assertEqual(len(state["lock_sha256"]), 64)
        self.assertEqual(len(state["bootstrap_sha256"]), 64)
        self.doctor.assert_called_once_with(self.root, smoke=True)
        self.assert_personal_data_unchanged()

    def test_matching_existing_environment_is_idempotent(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(foundation.install(self.root), 0)
        self.run.assert_not_called()
        self.doctor.assert_called_once_with(self.root)
        self.assertEqual(list(self.root.glob(".venv-backup-*")), [])
        self.assert_rollback(partial=False)

    def test_unsupported_python_refuses_before_any_process_or_rename(self):
        with patch.object(foundation, "supported", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "CPython 3.14"):
                foundation.install(self.root, recreate=True)
        self.run.assert_not_called()
        self.assert_rollback(partial=False)

    def test_unexpected_root_refuses_before_rename(self):
        with patch.object(foundation, "ROOT", self.root / "different-project"):
            with self.assertRaisesRegex(RuntimeError, "Raiz inesperada"):
                foundation.install(self.root, recreate=True)
        self.run.assert_not_called()
        self.assert_rollback(partial=False)

    def test_link_or_junction_target_is_refused_without_modifying_files(self):
        for method in ("is_symlink", "is_junction"):
            with self.subTest(method=method):
                with patch.object(Path, method, return_value=True):
                    with self.assertRaisesRegex(RuntimeError, "link/junction"):
                        foundation.install(self.root, recreate=True)
                self.run.assert_not_called()
                self.assert_rollback(partial=False)

    def test_invalid_lock_refuses_before_any_rename(self):
        self.lock.write_text("example>=1.0\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            foundation.install(self.root, recreate=True)
        self.assertEqual(self.previous.read_bytes(), b"old environment must survive")
        self.assertEqual(list(self.root.glob(".venv-backup-*")), [])
        self.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
