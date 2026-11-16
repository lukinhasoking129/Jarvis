"""Curated-source/secret-check contracts using synthetic temporary files only.

No Git staging, project data reads, credential files, network or external tools.
Secret-shaped fixtures are assembled at runtime so this source is publishable.
"""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools import version_guard as guard


class VersionGuardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="jarvis-version-guard-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        # An unexpected real Git/subprocess invocation must fail closed.
        process = patch.object(guard.subprocess, "run",
                               side_effect=AssertionError("external process forbidden"))
        self.process = process.start()
        self.addCleanup(process.stop)

    def write_file(self, relative, content=b"synthetic source\n"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def cli_result(self, names, findings):
        output = io.StringIO()
        with patch.object(sys, "argv", ["version_guard.py"]), \
                patch.object(guard, "check", return_value=(names, findings)), \
                redirect_stdout(output):
            code = guard.main()
        self.process.assert_not_called()
        return code, output.getvalue()

    def test_candidates_include_only_curated_roots_trees_and_exact_files_sorted(self):
        expected = {"app.py", "README.md", "START.BAT", "style.css", "app.js", "index.html",
                    "requirements.txt", "requirements.lock", "icon.ico", "brand.png",
                    ".gitignore", ".gitattributes", "pytest.ini",
                    "tools/check.py", "tests/test_sample.py", "tests/check.js", "tests/check.cjs",
                    "local_providers/provider.py", "native_hud/main.cjs", "native_hud/README.md",
                    "vendor/library.js", "vendor/LICENSE.txt", ".github/workflows/check.yml",
                    ".github/workflows/other.yaml", "electron_build/package.json",
                    "electron_build/package-lock.json"}
        for name in expected:
            self.write_file(name)
        actual = [path.relative_to(self.root).as_posix() for path in guard.candidates(self.root)]
        self.assertEqual(actual, sorted(expected))
        self.assertEqual(len(actual), len(set(actual)))

    def test_candidates_exclude_personal_data_env_secrets_reports_models_and_builds(self):
        included = self.write_file("safe.py")
        excluded = (".venv/Lib/private.py", "venv/Lib/private.py", "data/private.py",
                    "data/private.json", "credentials.json", "settings.JSON", "token.json",
                    ".env", ".env.local", "secrets/private.py", "secrets/key.pem",
                    "reports/private.py", "reports/result.md", "report/private.py",
                    "models/private.py", "build/private.py", "dist/private.py",
                    "electron_build/nativefier.json", "electron_build/node_modules/private.js",
                    "electron_build/dist/private.js", "node_modules/private.js",
                    "tools/nested/private.py", "tests/fixtures/private.py",
                    "native_hud/private.json", "tools/private.json", "unknown/private.py")
        for name in excluded:
            self.write_file(name, b"synthetic personal bytes; must never be opened")
        original_read = Path.read_bytes
        read_paths = []

        def safe_read(path):
            self.assertEqual(path, included, "excluded path was read")
            read_paths.append(path)
            return original_read(path)

        with patch.object(Path, "read_bytes", safe_read):
            names, findings = guard.check(self.root)
        self.assertEqual(names, ["safe.py"])
        self.assertEqual(findings, [])
        self.assertEqual(read_paths, [included])
        self.process.assert_not_called()

    def test_symlink_and_junction_sources_are_not_followed(self):
        regular = self.write_file("regular.py")
        link = self.write_file("linked.py")
        tools_file = self.write_file("tools/linked.py")
        tests_file = self.write_file("tests/test_hidden.py")
        tools = tools_file.parent
        tests = tests_file.parent
        # Model links without OS privileges or creating a real junction.
        with patch.object(Path, "is_symlink", lambda path: path in {link, tools}), \
                patch.object(Path, "is_junction", lambda path: path == tests):
            self.assertEqual(guard.candidates(self.root), [regular])
        self.process.assert_not_called()

    def test_google_api_key_literal_fails_with_redacted_diagnostics_and_exit_code(self):
        secret = b"AI" + b"za" + b"A" * 35
        self.write_file("unsafe.py", b"API_KEY = '" + secret + b"'\n")
        names, findings = guard.check(self.root)
        self.assertEqual(names, ["unsafe.py"])
        self.assertEqual(len(findings), 1)
        self.assertIn("unsafe.py:", findings[0])
        self.assertIn("potential literal credential/session token", findings[0])
        code, output = self.cli_result(names, findings)
        self.assertEqual(code, 1)
        self.assertIn("unsafe.py:", output)
        self.assertNotIn(secret.decode(), output)
        self.assertNotIn("API_KEY =", output)
        self.assertNotIn(secret.decode(), repr(findings))

    def test_other_high_confidence_token_shapes_are_rejected_without_echoing_values(self):
        tokens = (b"gh" + b"p_" + b"A" * 30,
                  b"s" + b"k-" + b"A" * 32,
                  b"s" + b"k-proj-" + b"A" * 32,
                  b"#to" + b"ken=" + b"A" * 32)
        for token in tokens:
            with self.subTest(kind=token[:4]):
                self.write_file("unsafe.py", b"value = '" + token + b"'\n")
                names, findings = guard.check(self.root)
                self.assertEqual(len(findings), 1)
                code, output = self.cli_result(names, findings)
                self.assertEqual(code, 1)
                self.assertNotIn(token.decode(), output)
                self.assertNotIn(token.decode(), repr(findings))

    def test_private_key_header_only_rejection_fixtures_are_accepted(self):
        for kind in (b"", b"RSA ", b"EC ", b"OPENSSH "):
            with self.subTest(kind=kind):
                header = b"-----BEGIN " + kind + b"PRIVATE KEY-----"
                self.write_file("tests/test_rejection.py", b"invalid = '" + header + b"'\n")
                names, findings = guard.check(self.root)
                self.assertEqual(findings, [])
                code, output = self.cli_result(names, findings)
                self.assertEqual(code, 0)
                self.assertIn("PASS:", output)
                self.assertNotIn(header.decode(), output)

    def test_private_key_body_is_blocked_even_inside_test_fixture(self):
        for kind in (b"", b"RSA ", b"EC ", b"OPENSSH "):
            with self.subTest(kind=kind):
                header = b"-----BEGIN " + kind + b"PRIVATE KEY-----"
                body = b"A" * 32
                self.write_file("tests/test_rejection.py", header + b"\n" + body + b"\n")
                names, findings = guard.check(self.root)
                self.assertEqual(len(findings), 1)
                code, output = self.cli_result(names, findings)
                self.assertEqual(code, 1)
                self.assertIn("tests/test_rejection.py:", output)
                self.assertNotIn(header.decode(), output)
                self.assertNotIn(body.decode(), output)

    def test_binary_brand_assets_are_candidates_but_not_read_as_text(self):
        assets = [self.write_file("brand.png"), self.write_file("icon.ico")]
        with patch.object(Path, "read_bytes", side_effect=AssertionError("binary asset was read")):
            names, findings = guard.check(self.root)
        self.assertEqual(names, sorted(path.name for path in assets))
        self.assertEqual(findings, [])

    def test_oversized_source_is_rejected_with_path_only(self):
        self.write_file("oversized.py", b"x" * 5_000_001)
        names, findings = guard.check(self.root)
        self.assertEqual(names, ["oversized.py"])
        self.assertEqual(findings, ["oversized.py: source exceeds 5 MB review limit"])
        code, output = self.cli_result(names, findings)
        self.assertEqual(code, 1)
        self.assertNotIn("x" * 100, output)

    def test_empty_curated_manifest_is_safe_and_does_not_stage(self):
        names, findings = guard.check(self.root)
        self.assertEqual((names, findings), ([], []))
        code, output = self.cli_result(names, findings)
        self.assertEqual(code, 0)
        self.assertIn("0 curated source files", output)
        self.assertIn("Manual review still required", output)


class VersionGuardIndexTests(unittest.TestCase):
    setUp = VersionGuardTests.setUp
    write_file = VersionGuardTests.write_file

    @staticmethod
    def index_record(name, *, mode="100644", stage="0"):
        return f"{mode} {'a' * 40} {stage}\t{name}".encode() + b"\0"

    def test_unapproved_index_path_is_rejected_before_any_blob_is_read(self):
        self.write_file("safe.py")
        for name in ("credentials.json", "data/private.json", ".venv/Lib/private.py",
                     "secrets/private.py", "reports/private.py"):
            with self.subTest(name=name):
                # Even the safe blob preceding the forbidden path must not be read.
                self.process.reset_mock()
                self.process.side_effect = None
                self.process.return_value = Mock(stdout=self.index_record("safe.py")
                                                  + self.index_record(name))
                findings = guard.check_index(self.root)
                self.assertEqual(len(findings), 1)
                self.assertIn(name + ": unapproved path", findings[0])
                self.process.assert_called_once_with(["git", "ls-files", "--stage", "-z"],
                                                     cwd=self.root, check=True, capture_output=True)

    def test_index_link_mode_and_unresolved_stage_are_rejected_before_blob_reads(self):
        self.write_file("safe.py")
        for mode, stage in (("120000", "0"), ("160000", "0"), ("100644", "1")):
            with self.subTest(mode=mode, stage=stage):
                self.process.reset_mock()
                self.process.side_effect = None
                self.process.return_value = Mock(stdout=self.index_record("safe.py", mode=mode, stage=stage))
                findings = guard.check_index(self.root)
                self.assertEqual(len(findings), 1)
                self.assertIn("unapproved path, link or unresolved index entry", findings[0])
                self.assertEqual(self.process.call_count, 1)

    def test_index_checks_staged_blob_not_clean_worktree_and_redacts_secret(self):
        self.write_file("safe.py", b"clean worktree\n")
        secret = b"AI" + b"za" + b"A" * 35
        self.process.side_effect = [Mock(stdout=self.index_record("safe.py")), Mock(stdout=secret)]
        findings = guard.check_index(self.root)
        self.assertEqual(findings, ["safe.py: indexed content needs local secret/size review"])
        self.assertNotIn(secret.decode(), repr(findings))
        self.assertEqual(self.process.call_count, 2)
        self.assertEqual(self.process.call_args.args[0], ["git", "cat-file", "blob", "a" * 40])
        self.assertEqual(self.process.call_args.kwargs,
                         {"cwd": self.root, "check": True, "capture_output": True})

    def test_normal_staged_source_passes(self):
        self.write_file("safe.py")
        self.process.side_effect = [Mock(stdout=self.index_record("safe.py")),
                                    Mock(stdout=b"print('safe source')\n")]
        self.assertEqual(guard.check_index(self.root), [])
        self.assertEqual(self.process.call_count, 2)

    def test_staged_binary_assets_are_not_read_as_text(self):
        self.write_file("brand.png")
        self.process.side_effect = [Mock(stdout=self.index_record("brand.png"))]
        self.assertEqual(guard.check_index(self.root), [])
        self.assertEqual(self.process.call_count, 1)

    def test_index_cli_returns_success_or_failure_without_worktree_scan(self):
        for findings in ([], ["safe.py: indexed content needs local secret/size review"]):
            with self.subTest(findings=findings):
                output = io.StringIO()
                with patch.object(sys, "argv", ["version_guard.py", "--index"]), \
                        patch.object(guard, "check_index", return_value=findings) as check_index, \
                        patch.object(guard, "check", side_effect=AssertionError("worktree scan forbidden")), \
                        redirect_stdout(output):
                    code = guard.main()
                self.assertEqual(code, int(bool(findings)))
                check_index.assert_called_once_with()
                self.assertIn("safe.py:" if findings else "PASS: curated Git index", output.getvalue())
                self.process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
