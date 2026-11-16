"""Synthetic-only HUD contracts: no App, native player, browser, network or child.

HTTP handlers are driven in memory; Tk/controller objects and native host/threads
are mocked. These tests do NOT certify WebView2, codecs, actual mute, YouTube or
internet playback. Local bytes are temporary synthetic fixtures, not user media.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
import socket
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import video_hud as hud


class ValidationTests(unittest.TestCase):
    def test_known_youtube_forms_canonicalize_official_embed(self):
        for url in ('https://youtu.be/abcdefghijk?si=untrusted',
                    'https://www.youtube.com/watch?v=abcdefghijk&list=discarded',
                    'https://m.youtube.com/shorts/abcdefghijk',
                    'https://youtube.com/live/abcdefghijk',
                    'https://www.youtube-nocookie.com/embed/abcdefghijk'):
            with self.subTest(url=url):
                source = hud.validate_source(url)
                self.assertEqual(source, hud.VideoSource('youtube', 'abcdefghijk',
                                                         'https://www.youtube-nocookie.com'))
                page, policy = hud._page(source, '/unused', 'nonce')
                self.assertIn(b'https://www.youtube-nocookie.com/embed/abcdefghijk?', page)
                self.assertIn(b'autoplay=1&amp;mute=1', page)
                self.assertIn(b'sandbox="allow-scripts allow-same-origin allow-presentation"', page)
                self.assertNotIn(b'allow-popups', page)
                self.assertNotIn(b'allow-top-navigation', page)
                self.assertIn("frame-src https://www.youtube-nocookie.com", policy)
                self.assertNotIn(b'list=discarded', page)

    def test_unsafe_urls_rejected_without_dns(self):
        urls = ['javascript:alert(1)', 'file:///C:/secret.mp4', 'data:text/html,hi',
                'http://example.com/movie.mp4', 'https://localhost/a',
                'https://sub.localhost/a', 'https://host.local/a', 'https://host.internal/a',
                'https://192.168.1.1/a', 'https://127.0.0.1/a', 'https://[::1]/a',
                'https://169.254.169.254/a', 'https://0.0.0.0/a',
                'https://[fc00::1]/a', 'https://224.0.0.1/a', 'https://2130706433/a',
                'https://0177.0.0.1/a', 'https://0x7f000001/a',
                'https://user:pass@example.com/a', 'https://example.com:444/a',
                'https://example.com:bad/a', 'https://example.com\\@127.0.0.1/a',
                'https://example.com/\nx', 'https://intranet/a',
                'https://youtube.com/watch?v=bad',
                'https://youtube.com/watch?v=abcdefghijk&v=01234567890',
                'https://youtube.com/playlist?list=abcdefghijk',
                '\\\\server\\share\\a.mp4', '//server/share/a.mp4']
        with patch('video_hud.socket.getaddrinfo', side_effect=AssertionError('no DNS')):
            for url in urls:
                with self.subTest(url=url), self.assertRaises((ValueError, OSError)):
                    hud.validate_source(url)

    def test_selected_local_file_only(self):
        with tempfile.TemporaryDirectory() as directory:
            selected = Path(directory) / 'selected video.mp4'
            selected.write_bytes(b'synthetic fixture')
            source = hud.validate_source(selected)
            self.assertEqual(source, hud.VideoSource('local', str(selected.resolve())))
            with self.assertRaises(ValueError):
                hud.validate_source(directory)
            text = Path(directory) / 'not-video.txt'
            text.write_text('synthetic only', encoding='utf-8')
            with self.assertRaises(ValueError):
                hud.validate_source(text)
            page, policy = hud._page(source, '/capability/media', 'nonce')
            self.assertIn(b'<video controls autoplay muted playsinline', page)
            self.assertIn(b'src="/capability/media"', page)
            self.assertNotIn(str(selected).encode(), page)
            self.assertIn("media-src 'self'", policy)
            self.assertIn("connect-src 'none'", policy)
            self.assertIn("default-src 'none'", policy)
            self.assertNotIn('https:', policy)

    def test_https_media_not_remote_page_iframe_or_js(self):
        source = hud.validate_source('https://media.example.com/a.mp4?q=%22%3E')
        page, policy = hud._page(source, '/unused', 'nonce')
        self.assertEqual(source.kind, 'https')
        self.assertIn(b'<video controls autoplay muted playsinline', page)
        self.assertNotIn(b'<iframe', page)
        self.assertNotIn(b'<script', page)
        self.assertIn("media-src https://media.example.com", policy)
        self.assertIn("frame-src 'none'", policy)

    def test_public_dns_checked_only_after_explicit_launch_in_child(self):
        source = hud.validate_source('https://media.example.com/a.mp4')
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.1', 443))]
        with patch('video_hud.socket.getaddrinfo', return_value=private):
            with self.assertRaises(ValueError):
                hud._check_public_dns(source)
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]
        with patch('video_hud.socket.getaddrinfo', return_value=public) as lookup:
            hud._check_public_dns(source)
            lookup.assert_called_once_with('media.example.com', 443, type=socket.SOCK_STREAM)
        with patch('video_hud.socket.getaddrinfo', side_effect=AssertionError('local must remain offline')):
            hud._check_public_dns(hud.VideoSource('local', 'unused'))

    def test_launch_fixed_module_and_data_argv(self):
        source = hud.validate_source('https://media.example.com/a.mp4?x=;&y=$(not-a-command)')
        command = hud.launch_command(source)
        self.assertEqual(command, [hud.sys.executable, '-m', 'video_hud', '--host',
                                   '--approved', '--source', source.value])
        with self.assertRaises(ValueError):
            hud.launch_command(hud.VideoSource('https', 'javascript:bad', 'https://example.com'))
        with patch('video_hud.importlib.util.find_spec', return_value=None):
            self.assertFalse(hud.dependency_available())
            self.assertFalse(hud.status()['remote_network_sandbox'])


class FakeDialog:
    def __init__(self, *_args):
        self.callbacks = {}
        self.destroy_callback = None
        self.cancelled = []
    def title(self, _value): pass
    def geometry(self, _value): pass
    def transient(self, _parent): pass
    def bind(self, _event, callback, **_kwargs): self.destroy_callback = callback
    def after(self, _delay, callback):
        token = f'timer-{len(self.callbacks)}'
        self.callbacks[token] = callback
        return token
    def after_cancel(self, token): self.cancelled.append(token)
    def destroy(self):
        if self.destroy_callback:
            self.destroy_callback(SimpleNamespace(widget=self))


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.parent = object()
        self.owner = SimpleNamespace(root=self.parent)
        self.dialog = FakeDialog()
        self.label = Mock()
        self.child = Mock()
        self.child.poll.return_value = None
        patches = {
            'top': patch('tkinter.Toplevel', return_value=self.dialog),
            'label': patch('tkinter.ttk.Label', return_value=self.label),
            'button': patch('tkinter.ttk.Button'),
            'confirm': patch('tkinter.messagebox.askyesno', return_value=True),
            'info': patch('tkinter.messagebox.showinfo'),
            'error': patch('tkinter.messagebox.showerror'),
            'dep': patch('video_hud.dependency_available', return_value=True),
            'process': patch('video_hud.subprocess.Popen', return_value=self.child),
            'dns': patch('video_hud.socket.getaddrinfo', side_effect=AssertionError('parent DNS forbidden')),
            'old': patch('video_hud._process', None),
            'browser': patch('webbrowser.open', side_effect=AssertionError('browser forbidden')),
        }
        self.mocks = {name: self.enterContext(value) for name, value in patches.items()}

    def open(self, **kwargs):
        return hud.open_video(self.owner, 'https://example.com/movie.mp4', **kwargs)

    def test_denied_no_spawn_or_placeholder(self):
        self.mocks['confirm'].return_value = False
        self.assertEqual(self.open().status, 'declined')
        self.mocks['process'].assert_not_called()
        self.mocks['top'].assert_not_called()

    def test_invalid_even_with_approval(self):
        result = hud.open_video(self.owner, 'javascript:bad', approved=True)
        self.assertEqual(result.status, 'invalid')
        self.mocks['process'].assert_not_called()
        self.mocks['confirm'].assert_not_called()

    def test_missing_dependency_actionable_placeholder_not_browser(self):
        self.mocks['dep'].return_value = False
        result = self.open(approved=True)
        self.assertEqual(result.status, 'dependency_missing')
        self.assertFalse(result.dependency_available)
        self.assertIs(result.dialog, self.dialog)
        self.assertIn('pywebview', result.message)
        self.assertIn('WebView2', result.message)
        self.mocks['process'].assert_not_called()
        self.mocks['browser'].assert_not_called()

    def test_launch_single_child_no_shell_and_destroy_terminates(self):
        result = self.open()
        self.assertEqual(result.status, 'launch_requested')
        self.mocks['confirm'].assert_called_once()
        args, kwargs = self.mocks['process'].call_args
        self.assertEqual(args[0][1:5], ['-m', 'video_hud', '--host', '--approved'])
        self.assertIs(kwargs['shell'], False)
        self.assertEqual(kwargs['stdin'], hud.subprocess.DEVNULL)
        self.assertEqual(kwargs['cwd'], str(Path(hud.__file__).resolve().parent))
        self.assertEqual(self.open(approved=True).status, 'already_open')
        self.assertEqual(self.mocks['process'].call_count, 1)
        self.dialog.destroy()
        self.child.terminate.assert_called_once()
        self.assertEqual(len(self.dialog.cancelled), 1)

    def test_modal_consent_reentrancy_cannot_open_second_child(self):
        other_child = Mock()
        other_child.poll.return_value = None
        def nested_callback(*_args, **_kwargs):
            hud._process = other_child
            return True
        self.mocks['confirm'].side_effect = nested_callback
        self.assertEqual(self.open().status, 'already_open')
        self.mocks['process'].assert_not_called()
        self.mocks['top'].assert_not_called()

    def test_not_truthy_approval_requires_consent(self):
        self.mocks['confirm'].return_value = False
        self.assertEqual(self.open(approved='yes').status, 'declined')
        self.mocks['process'].assert_not_called()

    def test_child_exit_failure_reported_not_playback_success(self):
        result = self.open(approved=True)
        self.assertEqual(result.status, 'launch_requested')
        self.mocks['confirm'].assert_not_called()
        self.child.poll.return_value = 1
        next(iter(self.dialog.callbacks.values()))()
        self.assertIn('não iniciou', self.label.configure.call_args.kwargs['text'])
        self.dialog.destroy()
        self.child.terminate.assert_not_called()

    def test_spawn_error_visible_no_fallback(self):
        self.mocks['process'].side_effect = OSError('synthetic spawn error')
        self.assertEqual(self.open(approved=True).status, 'launch_failed')
        self.mocks['browser'].assert_not_called()

    def test_worker_call_rejected_before_tk(self):
        errors = []
        def work():
            try:
                self.open(approved=True)
            except RuntimeError as exc:
                errors.append(str(exc))
        worker = threading.Thread(target=work)
        worker.start()
        worker.join(timeout=2)
        self.assertEqual(len(errors), 1)
        self.mocks['top'].assert_not_called()
        self.mocks['process'].assert_not_called()


class MemoryServerTests(unittest.TestCase):
    """Instantiate actual request handler without opening or binding a socket."""
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.file = Path(self.temp) / 'selected.mp4'
        self.file.write_bytes(b'0123456789')
        self.fake = Mock(server_port=45678)
        self.handler = None
        def make_server(address, handler):
            self.assertEqual(address, ('127.0.0.1', 0))
            self.handler = handler
            return self.fake
        self.enterContext(patch('video_hud.ThreadingHTTPServer', side_effect=make_server))
        self.thread = self.enterContext(patch('video_hud.threading.Thread'))
        self.server = self.enterContext(hud._MediaServer(hud.validate_source(self.file)))

    def request(self, path, headers=None, head=False):
        instance = object.__new__(self.handler)
        instance.path = path
        instance.headers = {'Host': '127.0.0.1:45678', **(headers or {})}
        instance.wfile = BytesIO()
        instance.send_response = Mock()
        instance.send_error = Mock()
        instance.send_header = Mock()
        instance.end_headers = Mock()
        (instance.do_HEAD if head else instance.do_GET)()
        return instance

    def test_only_capability_and_selected_file_are_served(self):
        response = self.request(self.server.media_path)
        response.send_response.assert_called_once_with(200)
        self.assertEqual(response.wfile.getvalue(), b'0123456789')
        for path in ('/', '/selected.mp4', self.server.token + '/../selected.mp4',
                     self.server.media_path + '?extra=1', '/etc/passwd'):
            with self.subTest(path=path):
                self.request(path).send_error.assert_called_once_with(404)
        page = self.request(self.server.token)
        self.assertIn(b'muted', page.wfile.getvalue())
        self.assertIn(('Content-Security-Policy',),
                      [tuple(call.args[:1]) for call in page.send_header.call_args_list])
        self.thread.return_value.start.assert_called_once()

    def test_range_and_head(self):
        for request, expected, content_range in [('bytes=2-5', b'2345', 'bytes 2-5/10'),
                                                ('bytes=-3', b'789', 'bytes 7-9/10'),
                                                ('bytes=8-', b'89', 'bytes 8-9/10')]:
            with self.subTest(request=request):
                response = self.request(self.server.media_path, {'Range': request})
                self.assertEqual(response.wfile.getvalue(), expected)
                response.send_response.assert_called_once_with(206)
                response.send_header.assert_any_call('Content-Range', content_range)
        response = self.request(self.server.media_path, head=True)
        self.assertEqual(response.wfile.getvalue(), b'')
        response.send_header.assert_any_call('Content-Length', '10')

    def test_bad_ranges_host_and_cross_site_denied(self):
        for requested in ('bytes=100-', 'bytes=5-3', 'bytes=-0'):
            self.request(self.server.media_path, {'Range': requested}).send_response.assert_called_once_with(416)
        for requested in ('bytes=1-2,4-5', 'bytes=-', 'invalid'):
            self.request(self.server.media_path, {'Range': requested}).send_error.assert_called_once_with(416)
        self.request(self.server.token, {'Host': 'evil.example'}).send_error.assert_called_once_with(403)
        self.request(self.server.token, {'Sec-Fetch-Site': 'cross-site'}).send_error.assert_called_once_with(403)

    def test_open_handle_pins_selection_not_subsequent_path(self):
        self.assertFalse(self.server.file.closed)
        self.assertEqual(self.server.file.name, str(self.file.resolve()))
        self.assertEqual(self.fake.serve_forever.call_count, 0)  # Mock thread never runs a network loop.


class HostTests(unittest.TestCase):
    def test_missing_flags_and_invalid_source_never_import_or_start_native(self):
        with patch('video_hud._MediaServer', side_effect=AssertionError('host forbidden')):
            self.assertEqual(hud.main(['--source', 'https://example.com/a.mp4']), 2)
            self.assertEqual(hud.main(['--host', '--approved', '--source', 'javascript:bad']), 1)

    def test_main_native_loop_is_only_in_fixed_child_entry(self):
        native = SimpleNamespace(create_window=Mock(), start=Mock(), settings={})
        server = Mock()
        server.__enter__ = Mock(return_value=SimpleNamespace(url='http://127.0.0.1:1/synthetic'))
        server.__exit__ = Mock(return_value=False)
        with patch.dict('sys.modules', {'webview': native}), \
                patch('video_hud._check_public_dns') as dns, \
                patch('video_hud._MediaServer', return_value=server):
            result = hud.main(['--host', '--approved', '--source', 'https://example.com/a.mp4'])
        self.assertEqual(result, 0)
        dns.assert_called_once()
        native.create_window.assert_called_once()
        self.assertIsNone(native.create_window.call_args.kwargs['js_api'])
        self.assertFalse(native.settings['ALLOW_DOWNLOADS'])
        self.assertFalse(native.settings['ALLOW_FILE_URLS'])
        native.start.assert_called_once_with(gui='edgechromium' if hud.sys.platform == 'win32' else None,
                                             http_server=False, private_mode=True, debug=False)
        server.__exit__.assert_called_once()


if __name__ == '__main__':
    unittest.main()
