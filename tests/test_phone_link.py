import importlib
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

import phone_link


class PhoneLinkTests(unittest.TestCase):
    def test_import_has_no_process_or_launch_side_effects(self):
        with patch("subprocess.run") as run, patch.object(phone_link.os, "startfile", create=True) as start:
            importlib.reload(phone_link)
        run.assert_not_called()
        start.assert_not_called()

    def test_non_windows_does_not_run_or_launch(self):
        with patch.object(phone_link.platform, "system", return_value="Linux"), patch.object(
                phone_link.subprocess, "run") as run, patch.object(
                    phone_link.os, "startfile", create=True) as start:
            result = phone_link.detect_phone_link()
            self.assertFalse(phone_link.open_phone_link())
        run.assert_not_called()
        start.assert_not_called()
        self.assertIsNone(result["installed"])
        self.assertEqual(result["status"], "não testado")

    def detected(self, payload, returncode=0):
        completed = Mock(returncode=returncode, stdout=json.dumps(payload))
        with patch.object(phone_link.platform, "system", return_value="Windows"), patch.object(
                phone_link.subprocess, "run", return_value=completed) as run, patch.object(
                    phone_link.os, "startfile", create=True) as start:
            result = phone_link.detect_phone_link()
        start.assert_not_called()
        return result, run

    def test_fixed_powershell_argv_bounded_timeout_no_shell_and_no_device_inventory(self):
        result, run = self.detected({"installed": True, "version": "1.25092.100.0", "ble_driver": True})
        argv = run.call_args.args[0]
        options = run.call_args.kwargs
        self.assertIsInstance(argv, list)
        self.assertTrue(argv[0].lower().endswith("system32\\windowspowershell\\v1.0\\powershell.exe"))
        self.assertEqual(argv[1:5], ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command"])
        self.assertEqual(argv[5], phone_link.DETECTION_SCRIPT)
        self.assertFalse(options["shell"])
        self.assertEqual(options["timeout"], 8)
        self.assertTrue(options["capture_output"])
        self.assertNotIn("Get-PnpDevice", argv[5])
        self.assertNotIn("Get-CimInstance", argv[5])
        self.assertNotIn("Get-ChildItem", argv[5])
        self.assertNotIn(".db", argv[5])
        self.assertEqual(result["version"], "1.25092.100.0")
        self.assertTrue(result["installed"])
        self.assertIn("não verificada", result["ble"])
        self.assertEqual(result["status"], "não testado")
        self.assertEqual(result["official_url"],
                         "https://support.microsoft.com/en-us/windows/apps/phonelink/phone-link-requirements-and-setup")
        self.assertIn("Windows 10", result["instructions"][0])
        self.assertIn("iOS 16", result["instructions"][0])
        self.assertGreaterEqual(len(result["instructions"]), 5)

    def test_not_installed_and_no_ble_remains_not_tested(self):
        result, _ = self.detected({"installed": False, "version": None, "ble_driver": False})
        self.assertFalse(result["installed"])
        self.assertIsNone(result["version"])
        self.assertIn("não detectado", result["ble"])
        self.assertIn("não foi encontrado", result["diagnostic"])
        self.assertEqual(result["status"], "não testado")

    def test_invalid_and_failed_responses_do_not_claim_installation(self):
        for payload in ({}, [], {"installed": "true"}, {"installed": True, "version": "private data"},
                        {"installed": True, "version": 123}):
            with self.subTest(payload=payload):
                result, _ = self.detected(payload)
                self.assertIsNone(result["installed"])
                self.assertEqual(result["status"], "não testado")
        result, _ = self.detected({"installed": True}, returncode=1)
        self.assertIsNone(result["installed"])

    def test_timeout_and_oserror_are_bounded_safe_failures(self):
        for error in (subprocess.TimeoutExpired("powershell", 8), OSError("not available")):
            with self.subTest(error=type(error).__name__), patch.object(
                    phone_link.platform, "system", return_value="Windows"), patch.object(
                        phone_link.subprocess, "run", side_effect=error):
                result = phone_link.detect_phone_link()
                self.assertIsNone(result["installed"])
                self.assertEqual(result["status"], "não testado")

    def test_malformed_and_oversized_output_not_exposed(self):
        for stdout in ("PRIVATE DATABASE", "x" * 5000):
            with patch.object(phone_link.platform, "system", return_value="Windows"), patch.object(
                    phone_link.subprocess, "run", return_value=Mock(returncode=0, stdout=stdout)):
                result = phone_link.detect_phone_link()
                self.assertIsNone(result["installed"])
                self.assertNotIn("PRIVATE", str(result))

    def test_open_is_explicit_fixed_uri_and_never_runs_detection(self):
        with patch.object(phone_link.platform, "system", return_value="Windows"), patch.object(
                phone_link.os, "startfile", create=True) as start, patch.object(
                    phone_link.subprocess, "run") as run:
            self.assertTrue(phone_link.open_phone_link())
        start.assert_called_once_with("ms-phone:")
        run.assert_not_called()

    def test_missing_uri_handler_returns_false(self):
        with patch.object(phone_link.platform, "system", return_value="Windows"), patch.object(
                phone_link.os, "startfile", create=True, side_effect=OSError("no handler")):
            self.assertFalse(phone_link.open_phone_link())


if __name__ == "__main__":
    unittest.main()
