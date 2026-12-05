"""Offline official-Electron regressions: all paths are TEMP; no host is executed."""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import native_wrapper as wrapper

ORIGINAL_BRANDED_EXE = wrapper._branded_exe
ORIGINAL_LAUNCH_SEA = wrapper._launch_sea

URL = 'http://127.0.0.1:43123/#token=' + 'a' * 43


@contextmanager
def runtime():
    """Patch EVERY project path, including legacy paths, before calling wrapper."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        build = root / 'electron_build'
        exe = build / 'node_modules' / 'electron' / 'dist' / 'electron.exe'
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b'not executable')
        package = build / 'package.json'
        package.write_text('{"main":"main.cjs","devDependencies":{"electron":"31.7.7"}}', encoding='utf-8')
        sources = root / 'native_hud'
        sources.mkdir()
        for name in wrapper.HUD_FILES:
            (sources / name).write_bytes(('fixture source ' + name).encode())
        legacy = root / 'legacy'
        legacy_json = legacy / 'resources' / 'app' / 'nativefier.json'
        legacy_json.parent.mkdir(parents=True)
        legacy_json.write_bytes(b'legacy config must remain byte-identical')
        build_json = build / 'nativefier.json'
        build_json.write_bytes(b'not JSON; must not even be read')
        launcher = root / 'Central.bat'
        launcher.write_bytes(b'@call "%~dp02_INICIAR.bat" %*\r\n')
        with patch.multiple(wrapper, ROOT=root, ELECTRON_BUILD_DIR=build,
                            ELECTRON_LAUNCHER=launcher, NATIVE_HUD_DIR=sources,
                            NATIVEFIER_APP_DIR=legacy,
                            NATIVEFIER_EXE=legacy / 'Jarvis Central.exe',
                            NATIVEFIER_JSON=legacy_json):
            yield SimpleNamespace(root=root, build=build, exe=exe, package=package,
                                  sources=sources, launcher=launcher,
                                  legacy_json=legacy_json, build_json=build_json,
                                  dist=build / 'dist' / 'win-unpacked' / 'resources' / 'app')


class NativeHUDTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.fx = self.stack.enter_context(runtime())
        # A forgotten mock must fail rather than execute Electron, SEA, npm, or sleep.
        for name in ('Popen', 'run', 'call', 'check_call', 'check_output'):
            self.stack.enter_context(patch.object(wrapper.subprocess, name,
                side_effect=AssertionError('real subprocess forbidden')))
        self.sleep = self.stack.enter_context(patch.object(wrapper.time, 'sleep'))
        self.stack.enter_context(patch.object(socket, 'socket',
            side_effect=AssertionError('network forbidden')))
        self.sea = self.stack.enter_context(patch.object(wrapper, '_launch_sea',
            side_effect=wrapper.NativeHUDUnavailable('legacy disabled in tests')))
        self.stack.enter_context(patch.dict(os.environ, {}, clear=True))
        self.brand = self.stack.enter_context(patch.object(wrapper, '_branded_exe',
            side_effect=lambda exe, name: exe))

    def snapshot(self):
        return {p.relative_to(self.fx.root): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.fx.root.rglob('*') if p.is_file()}

    def assert_no_token_on_disk(self):
        for path in self.fx.root.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'a' * 43, path.read_bytes())

    def test_validation_rejects_noncanonical_urls_without_disclosing_token(self):
        invalid = [None, '', 'http://localhost:1234/#token=' + 'a' * 43,
            URL.replace('127.0.0.1', '127.0.0.1.evil.test'),
            URL.replace('43123', '0'), URL.replace('43123', '65536'),
            URL.replace('43123', '043123'), URL.replace('http:', 'https:'),
            URL.replace('/#', '/?q=1#'), URL + '&more=1', URL + '\n',
            URL.replace('127.0.0.1', 'u:p@127.0.0.1'),
            URL.replace('/#', '/other#'), 'http://127.0.0.1:1234/#token=short']
        for url in invalid:
            with self.subTest(url=url), patch.object(wrapper, '_launch_custom') as custom:
                with self.assertRaises(wrapper.NativeHUDUnavailable) as raised:
                    wrapper.launch_native_app(url)
                self.assertNotIn('a' * 43, str(raised.exception))
                custom.assert_not_called()
        self.sea.assert_not_called()
        self.assertEqual(wrapper._validate_url(URL), URL)

    def test_availability_reads_only_runtime_and_sources_without_credentials_or_effects(self):
        before = self.snapshot()
        read_bytes = Path.read_bytes
        def read_source(path):
            self.assertIn(path, [self.fx.sources / name for name in wrapper.HUD_FILES])
            return read_bytes(path)
        with patch.object(Path, 'read_bytes', read_source), \
             patch.object(Path, 'read_text', side_effect=AssertionError('no config reads')), \
             patch.object(wrapper, '_atomic_write', side_effect=AssertionError('no writes')), \
             patch.object(Path, 'mkdir', side_effect=AssertionError('no directories')):
            info = wrapper.native_hud_availability()
        self.assertTrue(info['available'])
        self.assertEqual(info['runtime_declared'], 'electron 31')
        self.assertRegex(info['source_hash'], r'^[0-9a-f]{64}$')
        for feature in ('nativeHUD', 'transparent', 'alwaysOnTop', 'sameWindow', 'moveBy', 'shape'):
            self.assertTrue(info['features'][feature])
        self.assertEqual(self.snapshot(), before)
        self.sleep.assert_not_called()
        self.sea.assert_not_called()

    def test_availability_missing_runtime_or_source_is_sanitized(self):
        for target in (self.fx.exe, self.fx.sources / 'geometry.cjs'):
            data = target.read_bytes()
            target.unlink()
            info = wrapper.native_hud_availability()
            self.assertFalse(info['available'])
            self.assertIn('npm ci', info['reason'])
            target.write_bytes(data)
        with patch.object(wrapper, '_source_bundle', side_effect=OSError(URL)):
            self.assertNotIn('a' * 43, wrapper.native_hud_availability()['reason'])

    def test_deploy_fresh_clone_without_dist_is_idempotent_and_changes_only_cjs(self):
        before = self.snapshot()
        self.assertFalse((self.fx.build / 'dist').exists())
        self.assertEqual(wrapper.deploy_native_hud(), self.fx.launcher)
        after = self.snapshot()
        expected = {Path('electron_build') / name for name in wrapper.HUD_FILES}
        self.assertEqual(set(after) - set(before), expected)
        for path, value in before.items():
            self.assertEqual(after[path], value)
        for name in wrapper.HUD_FILES:
            self.assertEqual((self.fx.build / name).read_bytes(), (self.fx.sources / name).read_bytes())
        with patch.object(wrapper, '_atomic_write', side_effect=AssertionError('idempotent deploy wrote')):
            wrapper.deploy_native_hud()
        self.assertEqual(self.snapshot(), after)
        self.assertFalse((self.fx.build / 'dist').exists())
        self.assert_no_token_on_disk()

    def test_deploy_does_not_create_or_read_launcher_or_nativefier_config(self):
        self.fx.launcher.unlink()
        original_read = Path.read_bytes
        def read_source_or_deployed(path):
            self.assertIn(path.parent, (self.fx.sources, self.fx.build))
            self.assertIn(path.name, wrapper.HUD_FILES)
            return original_read(path)
        with patch.object(Path, 'read_bytes', read_source_or_deployed), \
             patch.object(Path, 'read_text', side_effect=AssertionError('no config reads')):
            self.assertEqual(wrapper.deploy_native_hud(), self.fx.launcher)
        self.assertFalse(self.fx.launcher.exists())
        self.assertEqual(self.fx.legacy_json.read_bytes(), b'legacy config must remain byte-identical')
        self.assertEqual(self.fx.build_json.read_bytes(), b'not JSON; must not even be read')

    def test_deploy_syncs_existing_optional_dist_and_repairs_changed_sources(self):
        self.fx.dist.mkdir(parents=True)
        sentinel = self.fx.dist / 'package.json'
        sentinel.write_bytes(b'package untouched')
        wrapper.deploy_native_hud()
        for name in wrapper.HUD_FILES:
            self.assertEqual((self.fx.dist / name).read_bytes(), (self.fx.sources / name).read_bytes())
        before = self.snapshot()
        with patch.object(wrapper, '_atomic_write', side_effect=AssertionError('unnecessary write')):
            wrapper.deploy_native_hud()
        self.assertEqual(self.snapshot(), before)
        (self.fx.sources / 'main.cjs').write_bytes(b'new source')
        wrapper.deploy_native_hud()
        self.assertEqual((self.fx.build / 'main.cjs').read_bytes(), b'new source')
        self.assertEqual((self.fx.dist / 'main.cjs').read_bytes(), b'new source')
        self.assertEqual(sentinel.read_bytes(), b'package untouched')

    def test_partial_dist_is_not_created(self):
        (self.fx.build / 'dist').mkdir()
        wrapper.deploy_native_hud()
        self.assertFalse(self.fx.dist.exists())

    def test_failed_atomic_deploy_is_sanitized_and_retryable(self):
        before = self.snapshot()
        with patch.object(wrapper.os, 'replace', side_effect=OSError(URL)):
            with self.assertRaises(wrapper.NativeHUDUnavailable) as raised:
                wrapper.deploy_native_hud()
        self.assertNotIn('a' * 43, str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(list(self.fx.build.glob('.jarvis-hud-*')), [])
        wrapper.deploy_native_hud()

    def test_missing_runtime_fails_without_build_or_real_legacy(self):
        self.fx.exe.unlink()
        with self.assertRaises(wrapper.NativeHUDUnavailable):
            wrapper.deploy_native_hud()
        with self.assertRaises(wrapper.NativeHUDUnavailable):
            wrapper.launch_native_app(URL)
        self.sea.assert_called_once_with(URL)
        self.sleep.assert_not_called()

    def test_get_or_build_validates_and_deploys_without_building(self):
        self.assertEqual(wrapper.get_or_build_native_app(URL), self.fx.launcher)
        self.assert_no_token_on_disk()

    def test_launch_uses_official_runtime_argv_without_url_and_cleans_env(self):
        process = Mock()
        process.poll.return_value = None
        polluted = dict(ELECTRON_RUN_AS_NODE='1', NODE_OPTIONS='unsafe', NODE_PATH='unsafe',
                        JARVIS_HUD_URL='stale credential', KEEP_ME='yes')
        with patch.dict(os.environ, polluted), \
             patch.object(wrapper.subprocess, 'Popen', return_value=process) as launch:
            self.assertIs(wrapper.launch_native_app(URL), process)
            argv = launch.call_args.args[0]
            self.assertEqual(argv, [str(self.fx.exe), str(self.fx.build), '--no-sandbox',
                '--in-process-gpu', f'--user-data-dir={self.fx.root / "data" / "electron-cache"}'])
            self.assertNotIn(URL, ' '.join(argv))
            self.assertNotIn('a' * 43, ' '.join(argv))
            options = launch.call_args.kwargs
            self.assertEqual(options['cwd'], str(self.fx.root))
            for name in ('ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'NODE_PATH'):
                self.assertNotIn(name, options['env'])
            self.assertEqual(options['env']['JARVIS_HUD_URL'], URL)
            # O Python que abre a Central é o dono: o vigia do HUD fecha junto com ele.
            self.assertEqual(options['env']['JARVIS_HUD_OWNER_PID'], str(os.getpid()))
            self.assertEqual(options['env']['KEEP_ME'], 'yes')
            self.assertEqual(os.environ['JARVIS_HUD_URL'], 'stale credential')
            self.assertEqual(os.environ['ELECTRON_RUN_AS_NODE'], '1')
            for name in ('stdin', 'stdout', 'stderr'):
                self.assertEqual(options[name], wrapper.subprocess.DEVNULL)
        self.assertIs(process._jarvis_native_hud, True)
        self.assertIs(process._jarvis_hud_custom, True)
        self.sea.assert_not_called()
        self.assertEqual(self.sleep.call_count, 15)
        self.assert_no_token_on_disk()

    def test_test_mode_flags_only_with_env_and_cdp_bound_to_localhost(self):
        process = Mock()
        process.poll.return_value = None
        cases = (({}, []),
                 ({'JARVIS_A11Y': '1', 'JARVIS_CDP_PORT': '9333'},
                  ['--force-renderer-accessibility', '--remote-debugging-port=9333',
                   '--remote-debugging-address=127.0.0.1']),
                 ({'JARVIS_A11Y': 'yes', 'JARVIS_CDP_PORT': '80'}, []),
                 ({'JARVIS_CDP_PORT': '9333 --x'}, []))
        for extra, flags in cases:
            clean = {k: v for k, v in os.environ.items() if k not in ('JARVIS_A11Y', 'JARVIS_CDP_PORT')}
            with self.subTest(extra=extra), patch.dict(os.environ, {**clean, **extra}, clear=True), \
                 patch.object(wrapper.subprocess, 'Popen', return_value=process) as launch:
                wrapper.launch_native_app(URL)
                self.assertEqual(launch.call_args.args[0][5:], flags)

    def test_legacy_sea_env_never_carries_owner_pid(self):
        wrapper.NATIVEFIER_EXE.write_bytes(b'legacy exe fixture')
        wrapper.NATIVEFIER_JSON.write_text('{"name":"legacy"}', encoding='utf-8')
        process = Mock()
        process.poll.return_value = None
        with patch.dict(os.environ, {'JARVIS_HUD_OWNER_PID': '999'}), \
             patch.object(wrapper.subprocess, 'Popen', return_value=process) as launch:
            self.assertIs(ORIGINAL_LAUNCH_SEA(URL), process)
        self.assertNotIn('JARVIS_HUD_OWNER_PID', launch.call_args.kwargs['env'])

    def test_launch_errors_are_sanitized_including_mocked_legacy_oserror(self):
        with patch.object(wrapper.subprocess, 'Popen', side_effect=OSError(URL)), \
             patch.object(wrapper, '_launch_sea', side_effect=OSError(URL)):
            with self.assertRaises(wrapper.NativeHUDUnavailable) as raised:
                wrapper.launch_native_app(URL)
        self.assertNotIn('a' * 43, str(raised.exception))
        self.assertTrue(raised.exception.__suppress_context__)
        self.assert_no_token_on_disk()

    def test_cache_directory_failure_is_sanitized(self):
        with patch.object(Path, 'mkdir', side_effect=OSError(URL)):
            with self.assertRaises(wrapper.NativeHUDUnavailable) as raised:
                wrapper.launch_native_app(URL)
        self.assertNotIn('a' * 43, str(raised.exception))
        self.sleep.assert_not_called()

    def test_early_exit_and_missing_package_do_not_report_native_success(self):
        process = Mock()
        process.poll.return_value = 1
        with patch.object(wrapper.subprocess, 'Popen', return_value=process):
            with self.assertRaises(wrapper.NativeHUDUnavailable):
                wrapper.launch_native_app(URL)
        self.assertEqual(self.sleep.call_count, 1)
        self.fx.package.unlink()
        self.assertIsNone(wrapper._launch_custom(URL))

    def test_launch_uses_branded_copy_when_name_is_set(self):
        copy = self.fx.exe.parent / 'Assistente-central.exe'
        self.brand.side_effect = lambda exe, name: copy
        process = Mock()
        process.poll.return_value = None
        with patch.object(wrapper, '_assistant_name_for_hud', return_value='Sexta'), \
             patch.object(wrapper.subprocess, 'Popen', return_value=process) as launch:
            self.assertIs(wrapper.launch_native_app(URL), process)
        self.assertEqual(launch.call_args.args[0][0], str(copy))
        self.brand.assert_called_once_with(self.fx.exe, 'Sexta')
        self.assertEqual(launch.call_args.kwargs['env']['JARVIS_HUD_NAME'], 'Sexta')
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(self.sleep.call_count, 15)

    def test_branded_copy_exiting_early_falls_back_to_original(self):
        copy = self.fx.exe.parent / 'Assistente-central.exe'
        self.brand.side_effect = lambda exe, name: copy
        dead = Mock()
        dead.poll.return_value = 1
        alive = Mock()
        alive.poll.return_value = None
        with patch.object(wrapper, '_assistant_name_for_hud', return_value='Sexta'), \
             patch.object(wrapper.subprocess, 'Popen', side_effect=[dead, alive]) as launch:
            self.assertIs(wrapper.launch_native_app(URL), alive)
        self.assertEqual(launch.call_args_list[0].args[0][0], str(copy))
        self.assertEqual(launch.call_args_list[1].args[0][0], str(self.fx.exe))
        self.assertEqual(self.sleep.call_count, 16)

    def test_no_name_skips_branding(self):
        process = Mock()
        process.poll.return_value = None
        with patch.object(wrapper, '_assistant_name_for_hud', return_value=''), \
             patch.object(wrapper.subprocess, 'Popen', return_value=process) as launch:
            self.assertIs(wrapper.launch_native_app(URL), process)
        self.brand.assert_not_called()
        self.assertEqual(launch.call_args.args[0][0], str(self.fx.exe))

    def test_branded_exe_helper_falls_back_on_error(self):
        failing = SimpleNamespace(branded_executable=Mock(side_effect=RuntimeError('x')))
        with patch.dict(sys.modules, {'branded_runtime': failing}):
            self.assertEqual(ORIGINAL_BRANDED_EXE(self.fx.exe, 'Sexta'), self.fx.exe)
        working = SimpleNamespace(branded_executable=Mock(return_value=Path('copia.exe')))
        with patch.dict(sys.modules, {'branded_runtime': working}):
            self.assertEqual(ORIGINAL_BRANDED_EXE(self.fx.exe, 'Sexta'), Path('copia.exe'))


class PanelMinimumTest(unittest.TestCase):
    def test_panel_minimum_shows_messages(self):
        main = Path(__file__).resolve().parents[1] / 'native_hud' / 'main.cjs'
        text = main.read_text(encoding='utf-8')
        self.assertIn('panel: { w: 300, h: 440 }', text)
        self.assertNotIn('h: 340', text)


if __name__ == '__main__':
    unittest.main()
