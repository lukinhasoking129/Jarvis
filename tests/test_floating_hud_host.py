"""Floating modes require the offline native host, never a normal browser tab."""
from unittest import TestCase
from unittest.mock import Mock, patch

import central_web_host as bridge
from types import SimpleNamespace


class FloatingHUDLaunchTests(TestCase):
    def test_only_tagged_exited_native_process_bypasses_presence_lease(self):
        for tagged, exited, recovery in [(True, 1, True), (True, None, False),
                                         (False, 1, False), (Mock(), 1, False)]:
            with self.subTest(tagged=tagged, exited=exited):
                process = Mock(_jarvis_native_hud=tagged)
                process.poll.return_value = exited
                server = Mock()
                server.drain_commands.return_value = []
                app = SimpleNamespace(_central_server=server, closed=False,
                    _central_process=process, _central_window_active=True,
                    _central_presence_at=100, _central_departure_at=None,
                    _central_last_publish=100, show_recovery=Mock())
                with patch.object(bridge.time, 'monotonic', return_value=100):
                    bridge.tick(app)
                self.assertEqual(app.show_recovery.called, recovery)
                self.assertEqual(app._central_window_active, not recovery)

    def test_launch_uses_dedicated_native_process(self):
        process = Mock()
        with patch.object(bridge, 'launch_native_app', return_value=process) as launch:
            self.assertIs(bridge._launch('http://127.0.0.1:12345/#token=synthetic'), process)
            launch.assert_called_once_with('http://127.0.0.1:12345/#token=synthetic')

    def test_unavailable_host_does_not_silently_substitute_browser(self):
        with patch.object(bridge, 'launch_native_app', return_value=None), \
                patch('webbrowser.open') as browser:
            with self.assertRaisesRegex(RuntimeError, 'Host nativo'):
                bridge._launch('http://127.0.0.1:12345/#token=synthetic')
            browser.assert_not_called()

    def test_native_failure_propagates_without_browser_or_token_disclosure(self):
        with patch.object(bridge, 'launch_native_app', side_effect=RuntimeError('Native host unavailable')), \
                patch('webbrowser.open') as browser:
            with self.assertRaisesRegex(RuntimeError, '^Native host unavailable$'):
                bridge._launch('http://127.0.0.1:12345/#token=synthetic')
            browser.assert_not_called()
