import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import branded_runtime


class FakeRunner:
    """Runner falso: registra as chamadas e grava a 'cópia' com o nome pedido."""

    def __init__(self, returncode=0, write_tmp=True, error=None):
        self.calls = []
        self.returncode = returncode
        self.write_tmp = write_tmp
        self.error = error

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if self.error is not None:
            raise self.error
        if self.write_tmp:
            Path(argv[3]).write_bytes(b'branded:' + argv[4].encode())
        return SimpleNamespace(returncode=self.returncode)


class BrandedRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dist = Path(self.temp.name) / 'dist'
        self.dist.mkdir()
        self.exe = self.dist / 'electron.exe'
        self.exe.write_bytes(b'ELECTRON-ORIGINAL' * 10)
        self.copy = self.dist / branded_runtime.BRANDED_EXE_NAME
        self.stamp = self.dist / branded_runtime.STAMP_NAME
        self.tmp = self.dist / (branded_runtime.BRANDED_EXE_NAME + '.tmp')

    def tearDown(self):
        self.temp.cleanup()

    def read_stamp(self):
        return json.loads(self.stamp.read_text(encoding='utf-8'))

    def test_empty_name_returns_original_without_running(self):
        runner = FakeRunner()
        result = branded_runtime.branded_executable(self.exe, '  ', runner=runner)
        self.assertEqual(result, self.exe)
        self.assertEqual(runner.calls, [])

    def test_first_call_brands_copy_and_writes_stamp(self):
        runner = FakeRunner()
        with patch.dict(os.environ, {'NODE_OPTIONS': 'x'}):
            result = branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)

        self.assertEqual(result, self.copy)
        self.assertEqual(self.copy.read_bytes(), b'branded:Sexta')
        self.assertEqual(self.read_stamp()['nome'], 'Sexta')
        self.assertEqual(len(runner.calls), 1)

        argv, kwargs = runner.calls[0]
        self.assertEqual(
            argv,
            [str(self.exe), str(branded_runtime.BRAND_SCRIPT), str(self.exe), str(self.tmp), 'Sexta'],
        )
        self.assertEqual(kwargs['env']['ELECTRON_RUN_AS_NODE'], '1')
        self.assertNotIn('NODE_OPTIONS', kwargs['env'])
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertTrue(kwargs['capture_output'])
        self.assertEqual(kwargs['timeout'], 60.0)

        self.assertFalse(self.tmp.exists())
        self.assertEqual(self.exe.read_bytes(), b'ELECTRON-ORIGINAL' * 10)

    def test_same_name_reuses_copy_without_running(self):
        runner = FakeRunner()
        branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)
        result = branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)
        self.assertEqual(result, self.copy)
        self.assertEqual(len(runner.calls), 1)

    def test_name_change_rebrands(self):
        runner = FakeRunner()
        branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)
        result = branded_runtime.branded_executable(self.exe, 'Friday', runner=runner)
        self.assertEqual(result, self.copy)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(self.read_stamp()['nome'], 'Friday')
        self.assertEqual(self.copy.read_bytes(), b'branded:Friday')

    def test_source_change_rebrands(self):
        runner = FakeRunner()
        branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)
        self.exe.write_bytes(b'ELECTRON-NOVO-MAIOR' * 10)
        branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)
        self.assertEqual(len(runner.calls), 2)

    def test_long_name_is_cut_to_24(self):
        runner = FakeRunner()
        branded_runtime.branded_executable(self.exe, 'A' * 40, runner=runner)
        argv, _ = runner.calls[-1]
        self.assertEqual(argv[-1], 'A' * 24)
        self.assertEqual(self.read_stamp()['nome'], 'A' * 24)

    def test_runner_failure_returns_original_and_cleans_tmp(self):
        runner = FakeRunner(returncode=1, write_tmp=True)
        result = branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)
        self.assertEqual(result, self.exe)
        self.assertFalse(self.tmp.exists())
        self.assertFalse(self.copy.exists())
        self.assertFalse(self.stamp.exists())

    def test_timeout_returns_original(self):
        runner = FakeRunner(error=subprocess.TimeoutExpired(['x'], 60))
        result = branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)
        self.assertEqual(result, self.exe)
        self.assertFalse(self.tmp.exists())

    def test_copy_in_use_returns_original(self):
        runner = FakeRunner()
        with patch('branded_runtime.os.replace', side_effect=PermissionError('em uso')):
            result = branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)
        self.assertEqual(result, self.exe)
        self.assertFalse(self.tmp.exists())
        self.assertFalse(self.stamp.exists())

    def test_corrupt_stamp_rebrands(self):
        runner = FakeRunner()
        branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)
        self.stamp.write_text('não é json', encoding='utf-8')
        result = branded_runtime.branded_executable(self.exe, 'Sexta', runner=runner)
        self.assertEqual(result, self.copy)
        self.assertEqual(len(runner.calls), 2)

    def test_missing_original_returns_original(self):
        runner = FakeRunner()
        missing = self.dist / 'nao-existe.exe'
        result = branded_runtime.branded_executable(missing, 'Sexta', runner=runner)
        self.assertEqual(result, missing)
        self.assertEqual(runner.calls, [])


if __name__ == '__main__':
    unittest.main()
