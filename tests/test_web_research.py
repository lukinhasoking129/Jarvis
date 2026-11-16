"""Offline tests only. No DNS, HTTPS, browser, audio or model calls."""
from email.message import Message
from contextlib import closing
import io
import json
from pathlib import Path
import socket
import sqlite3
import ssl
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote

from operation_guard import OperationCancelled, run_guarded
from web_research import (HTTPSPinnedFetcher, WebResearch, WebResearchError,
                          _DeadlineSocket, _PinnedHTTPSConnection, validate_url)


PUBLIC = "93.184.216.34"


def search_html(*urls):
    return "".join(
        '<div><a class="result__a" href="//duckduckgo.com/l/?uddg='
        + quote(url, safe="") + '">Fonte <b>' + str(i)
        + '</b></a><div class="result__snippet">Texto verificado ' + str(i)
        + '</div></div>' for i, url in enumerate(urls))


class Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now

    def advance(self, seconds=2):
        self.now += seconds


class FakeFetcher:
    def __init__(self, text=None):
        self.calls = []
        self.text = text if text is not None else search_html("https://example.org/a")
        self.error = None

    def read(self, url):
        self.calls.append(url)
        if self.error:
            raise self.error
        return url, self.text


class FakeResponse:
    def __init__(self, body=b"Hello", status=200, headers=None):
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = "text/html; charset=utf-8"
        for key, value in (headers or []):
            if key.lower() == "content-type":
                del self.headers["Content-Type"]
            self.headers[key] = str(value)
        self.body = io.BytesIO(body)
        self.closed = False

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read(self, size=-1):
        return self.body.read(size)

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, response):
        self.response = response
        self.request_args = None
        self.closed = False

    def request(self, method, target, headers):
        self.request_args = method, target, headers

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


class FakeTLSSocket:
    """In-memory wire, exercising real HTTPResponse without TCP/DNS/TLS I/O."""
    def __init__(self, response, *, failure=None, max_receive=17):
        self.response = io.BytesIO(response)
        self.failure = failure
        self.max_receive = max_receive
        self.closed = 0
        self.handshakes = 0
        self.sent = bytearray()
        self.timeouts = []

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def do_handshake(self):
        self.handshakes += 1
        if self.failure is not None:
            raise self.failure

    def send(self, data):
        # Partial sends also exercise the wrapper's sendall implementation.
        size = min(23, len(data))
        self.sent.extend(data[:size])
        return size

    def recv_into(self, buffer):
        data = self.response.read(min(len(buffer), self.max_receive))
        buffer[:len(data)] = data
        return len(data)

    def close(self):
        self.closed += 1


class HTTPSWireTests(unittest.TestCase):
    """Do NOT replace HTTPConnection/HTTPResponse with FakeConnection here.

    Previous unit tests mocked getresponse and could not detect adapter/parser
    incompatibility. Only the OS sockets, DNS and TLS handshake are replaced.
    """
    def wire_fetcher(self, response, *, handshake_failure=None):
        self.tcp = Mock()
        self.tls = FakeTLSSocket(response, failure=handshake_failure)
        self.context = Mock()
        self.context.wrap_socket.return_value = self.tls
        # A DNS mock injected directly, plus a fail-fast guard on the real API.
        self.resolver = Mock(return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', (PUBLIC, 443))])
        for target, options in (
                ('web_research.socket.socket', {'return_value': self.tcp}),
                ('web_research.socket.getaddrinfo', {'side_effect': AssertionError('No real DNS allowed')}),
                ('web_research.ssl.create_default_context', {'return_value': self.context})):
            patcher = patch(target, **options)
            patcher.start()
            self.addCleanup(patcher.stop)
        return HTTPSPinnedFetcher(resolver=self.resolver)

    def test_real_http_response_parses_length_chunked_and_eof_wire(self):
        variants = (
            b'Content-Length: 5\r\nConnection: close\r\n\r\nHello',
            b'Content-Length: 5\r\n\r\nHello',
            b'Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n5\r\nHello\r\n0\r\n\r\n',
            b'Connection: close\r\n\r\nHello',
        )
        for suffix in variants:
            with self.subTest(suffix=suffix):
                fetcher = self.wire_fetcher(
                    b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n' + suffix)
                url, text = fetcher.read('https://example.com/')
                self.assertEqual((url, text), ('https://example.com/', 'Hello'))
                self.assertEqual(self.tls.closed, 1)
                self.assertEqual(self.tls.handshakes, 1)
                self.tcp.connect.assert_called_once_with((PUBLIC, 443))
                self.context.wrap_socket.assert_called_once_with(
                    self.tcp, server_hostname='example.com', do_handshake_on_connect=False)
                self.assertIn(b'Host: example.com\r\n', self.tls.sent)
                self.assertIn(b'Accept-Encoding: identity\r\n', self.tls.sent)
                self.assertTrue(all(0 < timeout <= 8 for timeout in self.tls.timeouts))

    def test_certificate_verification_failure_explains_generic_live_result(self):
        failure = ssl.SSLCertVerificationError(1, 'Synthetic certificate failure')
        fetcher = self.wire_fetcher(b'', handshake_failure=failure)
        with self.assertRaises(ssl.SSLCertVerificationError):
            fetcher.read('https://example.com/')
        self.assertEqual(self.tls.sent, b'')  # No HTTP if certificate fails.
        self.assertEqual(self.tls.closed, 1)

        web = WebResearch(enabled=True, fetcher=fetcher, min_interval=0)
        value = web.read_authorized_page('https://example.com/', authorized=True)
        self.assertEqual(value['code'], 'fetch_failed')
        self.assertEqual(web.session_requests, 1)
        self.assertNotIn('Synthetic', value['erro'])
        # Same as the live report: subsequent probes do not reach HTTP/DNS.
        value = web.read_authorized_page('https://docs.python.org/robots.txt', authorized=True)
        self.assertEqual(value['code'], 'cooldown')
        self.assertEqual(web.session_requests, 1)

    def test_dns_failure_produces_same_fetch_failed_without_connect(self):
        fetcher = self.wire_fetcher(b'')
        self.resolver.side_effect = socket.gaierror(11001, 'Synthetic host failure')
        web = WebResearch(enabled=True, fetcher=fetcher, min_interval=0)
        value = web.read_authorized_page('https://example.com/', authorized=True)
        self.assertEqual(value['code'], 'fetch_failed')
        self.assertEqual(web.session_requests, 1)
        self.tcp.connect.assert_not_called()
        self.assertEqual(self.tls.handshakes, 0)
        self.assertEqual(self.tls.sent, b'')

    def test_remote_disconnect_produces_same_fetch_failed_after_handshake(self):
        fetcher = self.wire_fetcher(b'')
        web = WebResearch(enabled=True, fetcher=fetcher, min_interval=0)
        value = web.read_authorized_page('https://example.com/', authorized=True)
        self.assertEqual(value['code'], 'fetch_failed')
        self.assertEqual(self.tls.handshakes, 1)
        self.assertIn(b'GET / HTTP/1.1\r\n', self.tls.sent)
        self.assertEqual(self.tls.closed, 1)
        self.assertEqual(web.session_requests, 1)


class FetcherTests(unittest.TestCase):
    def make_fetcher(self, *responses, resolver=None, **kwargs):
        self.connections = []
        self.destinations = []
        sequence = iter(responses)

        def factory(host, answer, deadline, stop_event):
            self.destinations.append((host, answer))
            conn = FakeConnection(next(sequence))
            self.connections.append(conn)
            return conn

        self.resolver = resolver or Mock(return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443))])
        return HTTPSPinnedFetcher(resolver=self.resolver, connection_factory=factory, **kwargs)

    def test_rejects_unsafe_urls_without_dns_or_connect(self):
        invalid = ["http://example.org", "file:///etc/passwd", "https://user:pass@example.org",
                   "https://example.org:444/", "https://example.org/a#fragment",
                   "https://127.0.0.1/", "https://10.0.0.1/", "https://169.254.169.254/",
                   "https://[::1]/", "https://[::ffff:127.0.0.1]/", "https://localhost/",
                   "https://server.local/", "https://host.internal/", "https://example.test/",
                   "https://2130706433/", "https://0177.0.0.1/", "https://example.org./",
                   "https://example.org\\@127.0.0.1/", "https://example.org/\r\nx",
                   "https://[2002:7f00:1::]/", "https://[64:ff9b::7f00:1]/"]
        fetcher = self.make_fetcher(FakeResponse())
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(WebResearchError):
                fetcher.read(url)
        self.resolver.assert_not_called()
        self.assertEqual(self.connections, [])

    def test_expired_operation_after_dns_never_opens_connection(self):
        expired = threading.Event()

        def resolver(*_args):
            expired.set()
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443))]

        fetcher = self.make_fetcher(FakeResponse(), resolver=resolver)
        with self.assertRaises(OperationCancelled):
            run_guarded(expired.is_set, fetcher.read, "https://example.org/")
        self.assertEqual(self.connections, [])
        self.assertEqual(self.destinations, [])

    def test_all_dns_answers_must_be_public(self):
        resolver = Mock(return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))])
        fetcher = self.make_fetcher(FakeResponse(), resolver=resolver)
        with self.assertRaises(WebResearchError):
            fetcher.read("https://example.org/")
        self.assertEqual(self.connections, [])

    def test_pinned_destination_host_and_identity_no_cookie(self):
        fetcher = self.make_fetcher(FakeResponse(b"Ol\xc3\xa1", headers=[("Content-Length", 4)]))
        url, text = fetcher.read("https://example.org/a?q=x")
        self.assertEqual(text, "Olá")
        self.assertEqual(url, "https://example.org/a?q=x")
        self.assertEqual(self.destinations, [("example.org", (socket.AF_INET, PUBLIC))])
        method, target, headers = self.connections[0].request_args
        self.assertEqual((method, target), ("GET", "/a?q=x"))
        self.assertEqual(headers["Host"], "example.org")
        self.assertEqual(headers["Accept-Encoding"], "identity")
        self.assertNotIn("Cookie", headers)
        self.assertNotIn("Authorization", headers)
        self.assertTrue(self.connections[0].closed)

    def test_redirects_revalidate_all_hops_and_reserve_each(self):
        fetcher = self.make_fetcher(
            FakeResponse(status=302, headers=[("Location", "https://other.org/final")]),
            FakeResponse(b"Done"))
        reserve = Mock()
        url, text = fetcher.read("https://example.org/start", before_request=reserve)
        self.assertEqual(url, "https://other.org/final")
        self.assertEqual(text, "Done")
        self.assertEqual(reserve.call_count, 2)
        self.assertEqual(self.resolver.call_count, 2)

    def test_private_redirect_never_connects_to_private_target(self):
        fetcher = self.make_fetcher(FakeResponse(status=302, headers=[("Location", "https://127.0.0.1/")]))
        with self.assertRaises(WebResearchError):
            fetcher.read("https://example.org/")
        self.assertEqual(len(self.connections), 1)

    def test_max_two_redirects(self):
        fetcher = self.make_fetcher(*[
            FakeResponse(status=302, headers=[("Location", "/next")]) for _ in range(3)])
        with self.assertRaises(WebResearchError) as error:
            fetcher.read("https://example.org/")
        self.assertEqual(error.exception.code, "redirect")
        self.assertEqual(len(self.connections), 3)

    def test_reject_content_encoding_type_disposition_and_ambiguous_length(self):
        for headers in ([('Content-Encoding', 'gzip')], [('Content-Type', 'application/pdf')],
                        [('Content-Disposition', 'attachment; filename=a.txt')],
                        [('Content-Length', '-1')], [('Content-Length', '5,5')],
                        [('Content-Length', '5'), ('Content-Length', '5')],
                        [('Content-Length', '5'), ('Transfer-Encoding', 'chunked')],
                        [('Transfer-Encoding', 'gzip, chunked')]):
            with self.subTest(headers=headers):
                fetcher = self.make_fetcher(FakeResponse(headers=headers))
                with self.assertRaises(WebResearchError):
                    fetcher.read("https://example.org/")

    def test_declared_and_streamed_size_and_truncation(self):
        for body, headers in [(b"12345", [('Content-Length', '5')]),
                              (b"12345", []), (b"12", [('Content-Length', '4')])]:
            with self.subTest(body=body, headers=headers):
                fetcher = self.make_fetcher(FakeResponse(body, headers=headers), max_body_bytes=4)
                with self.assertRaises(WebResearchError):
                    fetcher.read("https://example.org/")

    def test_429_and_cancellation(self):
        fetcher = self.make_fetcher(FakeResponse(status=429))
        with self.assertRaises(WebResearchError) as error:
            fetcher.read("https://example.org/")
        self.assertEqual(error.exception.code, "rate_limited")
        event = threading.Event()
        event.set()
        fetcher = self.make_fetcher(FakeResponse())
        with self.assertRaises(WebResearchError):
            fetcher.read("https://example.org/", stop_event=event)
        self.resolver.assert_not_called()

    def test_expired_dns_result_never_connects(self):
        def resolver(*args):
            clock[0] = 20
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443))]
        clock = [0]
        fetcher = self.make_fetcher(FakeResponse(), resolver=resolver)
        with patch('web_research.time.monotonic', side_effect=lambda: clock[0]):
            with self.assertRaises(WebResearchError) as error:
                fetcher.read("https://example.org/")
        self.assertEqual(error.exception.code, "timeout")
        self.assertEqual(self.connections, [])

    def test_real_connection_class_uses_numeric_ip_and_original_tls_sni(self):
        raw, tls, context = Mock(), Mock(), Mock()
        context.wrap_socket.return_value = tls
        with patch('web_research.socket.socket', return_value=raw), \
             patch('web_research.ssl.create_default_context', return_value=context):
            connection = _PinnedHTTPSConnection("example.org", (socket.AF_INET, PUBLIC),
                                                time.monotonic() + 15, None)
            connection.connect()
        raw.connect.assert_called_once_with((PUBLIC, 443))
        context.wrap_socket.assert_called_once_with(raw, server_hostname="example.org",
                                                   do_handshake_on_connect=False)
        tls.do_handshake.assert_called_once()
        connection.close()

    def test_deadline_refreshes_every_receive_and_reader_owns_lifetime(self):
        raw = Mock()
        raw.recv_into.return_value = 1
        wrapped = _DeadlineSocket(raw, 15, None)
        with patch('web_research.time.monotonic', side_effect=[0, 10, 16]):
            reader = wrapped.makefile("rb")
            self.assertEqual(reader.raw.readinto(bytearray(1)), 1)
            self.assertEqual(reader.raw.readinto(bytearray(1)), 1)
            self.assertEqual(raw.settimeout.call_args_list[0].args[0], 8)
            self.assertEqual(raw.settimeout.call_args_list[1].args[0], 5)
            with self.assertRaises(WebResearchError):
                reader.raw.readinto(bytearray(1))
        wrapped.close()
        raw.close.assert_not_called()
        reader.close()
        raw.close.assert_called_once()


class WebResearchTests(unittest.TestCase):
    def make_web(self, fetcher=None, **kwargs):
        self.clock = Clock()
        self.fetcher = fetcher or FakeFetcher()
        return WebResearch(enabled=True, fetcher=self.fetcher, clock=self.clock,
                           min_interval=0, **kwargs)

    def test_disabled_cancelled_unknown_and_invalid_no_network(self):
        fetcher = FakeFetcher()
        web = WebResearch(fetcher=fetcher)
        self.assertFalse(web.execute_tool('pesquisar_web', {'consulta': 'teste'})['ok'])
        web.enabled = True
        self.assertFalse(web.execute_tool('pesquisar_web', {'consulta': ''})['ok'])
        self.assertFalse(web.execute_tool('other', {})['ok'])
        event = threading.Event()
        event.set()
        web.stop_event = event
        self.assertEqual(web.execute_tool('pesquisar_web', {'consulta': 'teste'})['code'], 'cancelled')
        self.assertEqual(fetcher.calls, [])

    def test_declarations_exact_names_and_arguments(self):
        decls = WebResearch.declarations()
        self.assertEqual([item['name'] for item in decls], ['pesquisar_web', 'ler_pagina_web'])
        self.assertEqual(decls[0]['parameters']['required'], ['consulta'])
        self.assertEqual(decls[1]['parameters']['required'], ['url'])

    def test_search_unwrap_filter_dedup_three_sources_under_3000(self):
        urls = ['https://example.org/a', 'https://127.0.0.1/', 'http://example.org/',
                'https://example.org/a', 'https://other.org/b', 'https://third.org/c',
                'https://fourth.org/d']
        web = self.make_web(FakeFetcher(search_html(*urls)))
        value = web.execute_tool('pesquisar_web', {'consulta': 'pergunta privada'})
        self.assertTrue(value['ok'])
        self.assertTrue(value['untrusted'])
        self.assertEqual(len(value['fontes']), 3)
        self.assertEqual(value['fontes'][0]['url'], urls[0])
        self.assertIn('Texto verificado', value['fontes'][0]['trecho'])
        self.assertLessEqual(len(json.dumps(value, ensure_ascii=False)), 3000)
        self.assertNotIn('pergunta privada', repr(web.audit))

    def test_only_returned_urls_can_be_read_and_html_sanitized(self):
        web = self.make_web()
        self.assertEqual(web.execute_tool('ler_pagina_web', {'url': 'https://example.org/a'})['code'], 'not_returned')
        self.assertEqual(self.fetcher.calls, [])
        web.execute_tool('pesquisar_web', {'consulta': 'teste'})
        self.fetcher.text = ('<head>hiddenhead</head><nav>hiddennav</nav>'
                             '<form>hiddenform</form><script>hiddenjs</script>'
                             '<style>hiddencss</style><p>Visible &amp; safe</p>')
        value = web.execute_tool('ler_pagina_web', {'url': 'https://example.org/a'})
        self.assertTrue(value['ok'])
        self.assertEqual(value['fontes'][0]['trecho'], 'Visible & safe')
        self.assertEqual(web.turn_requests, 2)

    def test_direct_url_requires_human_receipt_and_does_not_extend_model_allowlist(self):
        web = self.make_web()
        url = 'https://example.org/direct'
        self.assertEqual(web.read_authorized_page(url)['code'], 'not_authorized')
        self.assertEqual(self.fetcher.calls, [])
        self.fetcher.text = '<p>Only authorized public text.</p>'
        result = web.read_authorized_page(url, authorized=True)
        self.assertTrue(result['ok'])
        self.assertTrue(result['untrusted'])
        self.assertEqual(len(self.fetcher.calls), 1)
        self.assertNotIn(url, web._allowed_urls)
        self.assertEqual(web.execute_tool('ler_pagina_web', {'url': url})['code'], 'not_returned')
        cached = web.read_authorized_page(url, authorized=True)
        self.assertTrue(cached['cache'])
        self.assertEqual(len(self.fetcher.calls), 1)

    def test_direct_url_invalid_disabled_cancelled_never_grants_model_access(self):
        for url in ('http://example.org/', 'https://127.0.0.1/', 'https://user:pass@example.org/'):
            web = self.make_web()
            self.assertEqual(web.read_authorized_page(url, authorized=True)['code'], 'arguments')
            self.assertFalse(web._allowed_urls)
            self.assertEqual(self.fetcher.calls, [])
        web = self.make_web()
        web.enabled = False
        self.assertEqual(web.read_authorized_page('https://example.org/a', authorized=True)['code'], 'disabled')
        self.assertFalse(web._allowed_urls)
        self.assertEqual(self.fetcher.calls, [])
        web.enabled = True
        web.stop_event = threading.Event()
        web.stop_event.set()
        self.assertEqual(web.read_authorized_page('https://example.org/a', authorized=True)['code'], 'cancelled')
        self.assertFalse(web._allowed_urls)
        self.assertEqual(self.fetcher.calls, [])

    def test_direct_url_keeps_existing_search_grant_and_charges_same_quota(self):
        web = self.make_web()
        web.execute_tool('pesquisar_web', {'consulta': 'teste'})
        url = 'https://example.org/a'
        self.fetcher.text = '<p>Public text.</p>'
        self.assertTrue(web.read_authorized_page(url, authorized=True)['ok'])
        self.assertIn(url, web._allowed_urls)
        self.assertEqual(web.turn_requests, 2)
        self.assertEqual(web.read_authorized_page('https://example.org/new', authorized=True)['code'], 'quota')
        self.assertNotIn('https://example.org/new', web._allowed_urls)

    def test_turn_quota_and_cache_hit_no_network_no_shared_mutation(self):
        web = self.make_web()
        first = web.execute_tool('pesquisar_web', {'consulta': 'primeira'})
        first['fontes'][0]['url'] = 'https://malicious.org/'
        cached = web.execute_tool('pesquisar_web', {'consulta': 'primeira'})
        self.assertTrue(cached['cache'])
        self.assertEqual(cached['fontes'][0]['url'], 'https://example.org/a')
        web.execute_tool('pesquisar_web', {'consulta': 'segunda'})
        self.assertEqual(web.execute_tool('pesquisar_web', {'consulta': 'terceira'})['code'], 'quota')
        self.assertEqual(len(self.fetcher.calls), 2)
        web.reset_turn()
        self.assertTrue(web.execute_tool('pesquisar_web', {'consulta': 'terceira'})['ok'])

    def test_session_quota_twelve_and_persistent_daily_twentyfour(self):
        with tempfile.TemporaryDirectory() as temp:
            budget = Path(temp) / 'web.sqlite3'
            for session in range(2):
                web = self.make_web(budget_path=budget)
                for index in range(12):
                    web.reset_turn()
                    self.assertTrue(web.execute_tool('pesquisar_web', {'consulta': f'teste {session} {index}'})['ok'])
                web.reset_turn()
                self.assertEqual(web.execute_tool('pesquisar_web', {'consulta': 'mais um'})['code'], 'quota')
            web = self.make_web(budget_path=budget)
            self.assertEqual(web.execute_tool('pesquisar_web', {'consulta': 'novo dia não'})['code'], 'quota')
            self.assertEqual(self.fetcher.calls, [])
            with closing(sqlite3.connect(budget)) as db:
                self.assertEqual(db.execute('SELECT used FROM web_budget').fetchone()[0], 24)

    def test_failure_consumes_quota_and_cooldown_429_five_minutes(self):
        for error, delay in [(OSError('network'), 30),
                             (WebResearchError('quota server', 'rate_limited'), 300)]:
            with self.subTest(error=error):
                web = self.make_web()
                self.fetcher.error = error
                self.assertFalse(web.execute_tool('pesquisar_web', {'consulta': 'teste'})['ok'])
                self.assertEqual(web.turn_requests, 1)
                self.assertEqual(web.execute_tool('pesquisar_web', {'consulta': 'novo'})['code'], 'cooldown')
                self.clock.advance(delay + 1)
                self.fetcher.error = None
                self.assertTrue(web.execute_tool('pesquisar_web', {'consulta': 'novo'})['ok'])

    def test_cache_ttl_and_success_interval_without_sleep(self):
        web = self.make_web()
        web.min_interval = 1
        self.assertTrue(web.execute_tool('pesquisar_web', {'consulta': 'teste'})['ok'])
        self.assertEqual(web.execute_tool('pesquisar_web', {'consulta': 'outra'})['code'], 'cooldown')
        self.clock.advance(601)
        web.reset_turn()
        self.assertFalse(web.execute_tool('pesquisar_web', {'consulta': 'teste'})['cache'])
        self.assertEqual(len(self.fetcher.calls), 2)

    def test_network_failure_is_not_cached_or_leaked(self):
        web = self.make_web()
        self.fetcher.error = OSError('secret DNS detail')
        value = web.execute_tool('pesquisar_web', {'consulta': 'teste'})
        self.assertNotIn('secret', value['erro'])
        self.assertEqual(len(web._cache), 0)

    def test_real_fetcher_redirect_cannot_exceed_turn_budget(self):
        connections = []
        def factory(*_args):
            conn = FakeConnection(FakeResponse(status=302, headers=[('Location', '/next')]))
            connections.append(conn)
            return conn
        fetcher = HTTPSPinnedFetcher(
            resolver=lambda *_args: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (PUBLIC, 443))],
            connection_factory=factory)
        web = WebResearch(enabled=True, fetcher=fetcher, min_interval=0)
        result = web.execute_tool('pesquisar_web', {'consulta': 'teste'})
        self.assertEqual(result['code'], 'quota')
        self.assertEqual(len(connections), 2)
        self.assertEqual(web.turn_requests, 2)


if __name__ == '__main__':
    unittest.main()
