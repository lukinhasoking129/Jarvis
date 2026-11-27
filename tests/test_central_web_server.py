"""Isolated real ephemeral-loopback transport tests; no app/model/Tk/user files."""
import contextlib
import http.client
import io
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, urlsplit

from central_web_server import CentralWebServer, MAX_SNAPSHOT_BYTES


class CentralWebServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        (self.root / "vendor").mkdir()
        self.assets = {
            "/": b'<!doctype html><script type="module" src="/central_web.js"></script>',
            "/central_web.js": b'const token = new URLSearchParams(location.hash.slice(1)).get("token");',
            "/central_web.css": b"canvas { display:block; }",
            "/marca.png": b"\x89PNG\r\n\x1a\nbrand-fixture",
            "/icone.ico": b"\x00\x00\x01\x00icon-fixture",
            "/vendor/three.module.min.js": b"export const localFixture = true;",
        }
        names = {"/": "central_web.html"}
        for route, data in self.assets.items():
            (self.root / names.get(route, route.lstrip("/"))).write_bytes(data)
        (self.root / "private.json").write_text('{"secret":"not-a-public-asset"}', encoding="utf-8")
        self.server = CentralWebServer(self.root, command_limit=2)
        self.start()

    def tearDown(self):
        self.server.close()
        self.temp.cleanup()

    def start(self):
        self.url = self.server.start()
        parsed = urlsplit(self.url)
        self.host = parsed.netloc
        self.port = parsed.port
        self.token = parse_qs(parsed.fragment)["token"][0]

    def request(self, method="GET", path="/api/state", body=None, *, token=True, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        request_headers = {"Host": self.host}
        if token:
            request_headers["X-Jarvis-Token"] = self.token
        if body is not None:
            request_headers["Content-Type"] = "application/json"
            if isinstance(body, dict):
                body = json.dumps(body).encode("utf-8")
        request_headers.update(headers or {})
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def raw(self, request):
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as connection:
            connection.sendall(request)
            connection.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                part = connection.recv(65536)
                if not part:
                    break
                chunks.append(part)
        response = b"".join(chunks)
        return int(response.split(b" ", 2)[1]), response

    def raw_post(self, headers="", body=b'{}'):
        request = (f"POST /api/command HTTP/1.1\r\nHost: {self.host}\r\n"
                   f"X-Jarvis-Token: {self.token}\r\n{headers}\r\n").encode("ascii") + body
        return self.raw(request)

    def test_url_idempotence_and_default_state(self):
        self.assertEqual(self.url, self.server.url)
        self.assertEqual(self.url, self.server.start())
        self.assertTrue(self.url.startswith("http://127.0.0.1:"))
        self.assertGreaterEqual(len(self.token), 40)
        self.assertEqual("", urlsplit(self.url).query)
        status, _, body = self.request()
        self.assertEqual(200, status)
        self.assertEqual({"revision": 0, "nodes": [], "edges": [], "groups": [], "messages": [],
                          "activity": {"mode": "idle", "input_level": 0, "output_level": 0},
                          "connection": "..."}, json.loads(body))

    def test_auth_required_and_wrong_tokens_rejected(self):
        for headers, token in [({}, False), ({"X-Jarvis-Token": "wrong"}, True),
                               ({"X-Jarvis-Token": self.token + "x"}, True)]:
            with self.subTest(headers=headers):
                self.assertEqual(403, self.request(token=token, headers=headers)[0])
                self.assertEqual(403, self.request("POST", "/api/command", {"type": "stop"},
                                                  token=token, headers=headers)[0])
        status, _ = self.raw_post(f"X-Jarvis-Token: {self.token}\r\nContent-Type: application/json\r\nContent-Length: 2\r\n")
        self.assertEqual(403, status)

    def test_exact_host_required_for_public_and_private_routes(self):
        for host in ("localhost:" + str(self.port), "evil.example", self.host + ".evil", "127.0.0.1",
                     "127.0.0.1:" + str(self.port + 1)):
            for path in ("/", "/api/state"):
                self.assertEqual(403, self.request(path=path, headers={"Host": host})[0])
            self.assertEqual(403, self.request("POST", "/api/command", {"type": "stop"},
                                              headers={"Host": host})[0])
        for host_line in ("", f"Host: {self.host}\r\nHost: {self.host}\r\n"):
            status, _ = self.raw((f"GET / HTTP/1.1\r\n{host_line}\r\n").encode("ascii"))
            self.assertEqual(403, status)

    def test_post_origin_exact_if_present(self):
        for origin in ("null", "https://" + self.host, "http://localhost:" + str(self.port),
                       "http://" + self.host + "/", "http://evil.example"):
            self.assertEqual(403, self.request("POST", "/api/command", {"type": "stop"},
                                              headers={"Origin": origin})[0])
        self.assertEqual(202, self.request("POST", "/api/command", {"type": "stop"},
                                          headers={"Origin": "http://" + self.host})[0])
        self.server.drain_commands()
        self.assertEqual(202, self.request("POST", "/api/command", {"type": "stop"})[0])
        status, _ = self.raw_post(f"Origin: http://{self.host}\r\nOrigin: http://{self.host}\r\n"
                                  "Content-Type: application/json\r\nContent-Length: 2\r\n")
        self.assertEqual(403, status)

    def test_body_framing_and_content_type_strict(self):
        cases = [
            ("Content-Type: application/json\r\n", b"{}", 411),
            ("Content-Length: 2\r\n", b"{}", 415),
            ("Content-Type: text/plain\r\nContent-Length: 2\r\n", b"{}", 415),
            ("Content-Type: application/json; charset=utf-8\r\nContent-Length: 2\r\n", b"{}", 415),
            ("Content-Type: application/json\r\nContent-Length: -1\r\n", b"", 400),
            ("Content-Type: application/json\r\nContent-Length: +2\r\n", b"{}", 400),
            ("Content-Type: application/json\r\nContent-Length: 2x\r\n", b"{}", 400),
            ("Content-Type: application/json\r\nContent-Length: 2\r\nContent-Length: 2\r\n", b"{}", 400),
            ("Content-Type: application/json\r\nContent-Length: 8193\r\n", b"", 413),
            ("Content-Type: application/json\r\nContent-Length: 100\r\n", b"{}", 400),
            ("Content-Type: application/json\r\nContent-Length: 0\r\n", b"", 400),
            ("Content-Type: application/json\r\nTransfer-Encoding: chunked\r\n", b"0\r\n\r\n", 400),
            ("Content-Type: application/json\r\nTransfer-Encoding: identity\r\nContent-Length: 2\r\n", b"{}", 400),
            ("Content-Type: application/json\r\nExpect: 100-continue\r\nContent-Length: 2\r\n", b"{}", 400),
            ("Content-Type: application/json\r\nContent-Type: application/json\r\nContent-Length: 2\r\n", b"{}", 415),
        ]
        for headers, body, expected in cases:
            with self.subTest(headers=headers):
                self.assertEqual(expected, self.raw_post(headers, body)[0])
        self.assertEqual([], self.server.drain_commands())

    def test_strict_json_and_schema_rejections(self):
        invalid = [b"not JSON", b"[]", b"null", b'{}', b'{"type":null}', b'{"type":4}',
                   b'{"type":"stop","type":"refresh"}', b'{"type":"send","text":"x","unknown":true}',
                   b'{"type":"send","text":null}', b'{"type":"send","text":3}',
                   b'{"type":"send","text":""}', b'{"type":"send","text":"  \\n"}',
                   b'{"type":"draft"}', b'{"type":"select","key":false}',
                   b'{"type":"select"}', b'{"type":"stop","extra":0}', b'{"type":"evil"}',
                   b'{"type":"refresh","n":NaN}', b'{"type":"draft","text":"\\ud800"}',
                   b'{"type":"draft","text":"\xff"}',
                   json.dumps({"type": "send", "text": "x" * 6001}).encode(),
                   json.dumps({"type": "draft", "text": "x" * 6001}).encode(),
                   json.dumps({"type": "select", "key": "x" * 181}).encode(),
                   b"[" * 1200 + b"]" * 1200]
        for body in invalid:
            with self.subTest(body=body[:80]):
                self.assertEqual(400, self.request("POST", "/api/command", body)[0])
        self.assertEqual([], self.server.drain_commands())

    def test_presence_requires_exact_boolean_schema_and_never_enqueues_rejections(self):
        invalid = [
            b'{"type":"presence"}',
            b'{"type":"presence","active":null}',
            b'{"type":"presence","active":0}',
            b'{"type":"presence","active":1}',
            b'{"type":"presence","active":0.0}',
            b'{"type":"presence","active":"true"}',
            b'{"type":"presence","active":"false"}',
            b'{"type":"presence","active":[]}',
            b'{"type":"presence","active":{}}',
            b'{"type":"presence","active":true,"extra":false}',
            b'{"type":"presence","active":true,"active":false}',
            b'{"type":"presence","active":NaN}',
        ]
        for body in invalid:
            with self.subTest(body=body):
                self.assertEqual(400, self.request("POST", "/api/command", body)[0])
                self.assertEqual([], self.server.drain_commands())
        # Both boolean values survive validation, rather than false being omitted
        # or Python's bool/int relationship admitting 0 and 1.
        for active in (True, False):
            command = {"type": "presence", "active": active}
            self.assertEqual(202, self.request("POST", "/api/command", command)[0])
            received = self.server.drain_commands()
            self.assertEqual(received, [command])
            self.assertIs(received[0]["active"], active)

    def test_presence_is_authenticated_host_and_origin_bound_like_other_commands(self):
        for active in (True, False):
            command = {"type": "presence", "active": active}
            for token, headers in (
                    (False, {}),
                    (True, {"X-Jarvis-Token": "wrong"}),
                    (True, {"X-Jarvis-Token": self.token + "x"}),
                    (True, {"Host": "evil.example"}),
                    (True, {"Origin": "null"}),
                    (True, {"Origin": "http://evil.example"})):
                with self.subTest(active=active, token=token, headers=headers):
                    self.assertEqual(403, self.request("POST", "/api/command", command,
                                                      token=token, headers=headers)[0])
                    self.assertEqual([], self.server.drain_commands())
            body = json.dumps(command).encode("ascii")
            duplicate = (f"X-Jarvis-Token: {self.token}\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {len(body)}\r\n")
            self.assertEqual(403, self.raw_post(duplicate, body)[0])
            self.assertEqual([], self.server.drain_commands())
            self.assertEqual(202, self.request("POST", "/api/command", command,
                                              headers={"Origin": "http://" + self.host})[0])
            self.assertEqual([command], self.server.drain_commands())

    def test_all_commands_and_length_boundaries(self):
        commands = [{"type": "send", "text": "x" * 6000}, {"type": "draft", "text": ""},
                    {"type": "draft", "text": "x" * 6000}, {"type": "select", "key": "x" * 180},
                    {"type": "select", "key": ""}]
        commands += [{"type": "presence", "active": active} for active in (True, False)]
        commands += [{"type": kind} for kind in ("refresh", "review", "panel", "listen", "stop")]
        for command in commands:
            with self.subTest(command=command["type"]):
                self.assertEqual(202, self.request("POST", "/api/command", command)[0])
                self.assertEqual([command], self.server.drain_commands())
        # The limit is bytes as well as schema character count.
        body = json.dumps({"type": "send", "text": "é" * 5000}, ensure_ascii=False).encode("utf-8")
        self.assertEqual(413, self.request("POST", "/api/command", body)[0])

    def test_memory_commands_exact_fields_and_limits(self):
        base = {"type": "memory_create", "kind": "preferencia", "title": "T", "content": "C",
                "trigger_text": "", "due_at": "", "schedule_time": "", "watch_app": ""}
        aceitos = [
            {"type": "memory_open", "id": 1},
            base,
            {**base, "title": "t" * 120, "content": "é" * 1000, "kind": "rotina",
             "trigger_text": "g" * 200, "schedule_time": "08:30", "watch_app": "a" * 120},
            {**base, "kind": "lembrete", "due_at": "2026-12-01T09:00"},
            {**base, "type": "memory_update", "id": 3},
            {"type": "memory_forget", "id": 9, "confirmed": True},
        ]
        for command in aceitos:
            with self.subTest(command=command["type"]):
                self.assertEqual(202, self.request("POST", "/api/command", command)[0])
                self.assertEqual([command], self.server.drain_commands())
        recusados = [
            {**base, "extra": 1},
            {"type": "memory_open", "id": True},
            {"type": "memory_open", "id": 0},
            {"type": "memory_open", "id": "3"},
            {"type": "memory_open", "id": 1, "confirmed": True},
            {**base, "title": ""},
            {**base, "title": "t" * 121},
            {**base, "content": "c" * 1001},
            {**base, "kind": "turbo"},
            {**base, "kind": 1},
            {**base, "due_at": "2" * 17},
            {**base, "title": "\ud800"},
            {**base, "type": "memory_update", "id": False},
            {**base, "type": "memory_update"},
            {"type": "memory_forget", "id": 9},
            {"type": "memory_forget", "id": 9, "confirmed": False},
            {"type": "memory_forget", "id": 9, "confirmed": 1},
            {"type": "memory_forget", "id": 0, "confirmed": True},
        ]
        for command in recusados:
            with self.subTest(command=command):
                self.assertEqual(400, self.request("POST", "/api/command", command)[0])
        self.assertEqual([], self.server.drain_commands())

    def test_conversation_mode_closed_list_exact_fields(self):
        for mode in ("economico", "ao_vivo", "local"):
            command = {"type": "conversation_mode", "mode": mode}
            with self.subTest(mode=mode):
                self.assertEqual(202, self.request("POST", "/api/command", command)[0])
                self.assertEqual([command], self.server.drain_commands())
        recusados = [
            {"type": "conversation_mode"},
            {"type": "conversation_mode", "mode": "local", "confirmed": True},
            {"type": "conversation_mode", "mode": "local", "save": False},
            {"type": "conversation_mode", "mode": "turbo"},
            {"type": "conversation_mode", "mode": ""},
            {"type": "conversation_mode", "mode": "Local"},
            {"type": "conversation_mode", "mode": "Pipeline local — STT→LLM→TTS (offline)"},
            {"type": "conversation_mode", "mode": 2},
            {"type": "conversation_mode", "mode": None},
            {"type": "conversation_mode", "mode": ["local"]},
            {"type": "conversation_mode", "mode": True},
        ]
        for command in recusados:
            with self.subTest(command=command):
                self.assertEqual(400, self.request("POST", "/api/command", command)[0])
        self.assertEqual(400, self.request("POST", "/api/command",
                                           b'{"type":"conversation_mode","mode":"local","mode":"ao_vivo"}')[0])
        self.assertEqual([], self.server.drain_commands())

    def test_hub_open_study_left_for_the_settings_screen(self):
        # "Configurar" do Estudo abre a seção Memória na própria Central; a janela Tk não abre mais por aqui.
        self.assertEqual(400, self.request("POST", "/api/command", {"type": "hub", "action": "open_study"})[0])
        self.assertEqual([], self.server.drain_commands())

    def test_settings_action_confirmed_and_text_id_rules(self):
        aceitos = [
            {"type": "settings_action", "action": "devices_refresh", "confirmed": True},
            {"type": "settings_action", "action": "continuity_delete", "id": 3, "confirmed": False},
            {"type": "settings_action", "action": "weather_city_search", "id": "Sao Paulo"},
            {"type": "settings_action", "action": "test_search", "id": "é" * 200},
        ]
        for command in aceitos:
            with self.subTest(command=command):
                self.assertEqual(202, self.request("POST", "/api/command", command)[0])
                self.assertEqual([command], self.server.drain_commands())
        recusados = [
            {"type": "settings_action", "action": "devices_refresh", "confirmed": "sim"},
            {"type": "settings_action", "action": "devices_refresh", "confirmed": 1},
            {"type": "settings_action", "action": "devices_refresh", "id": "x"},
            {"type": "settings_action", "action": "test_search", "id": ""},
            {"type": "settings_action", "action": "test_search", "id": "a\nb"},
            {"type": "settings_action", "action": "test_search", "id": "x\x7f"},
            {"type": "settings_action", "action": "test_search", "id": "x" * 201},
            {"type": "settings_action", "action": "test_search", "id": "\ud800"},
            {"type": "settings_action", "action": "continuity_delete", "id": True},
            {"type": "settings_action", "action": "continuity_delete", "id": 0},
        ]
        for command in recusados:
            with self.subTest(command=command):
                self.assertEqual(400, self.request("POST", "/api/command", command)[0])
        self.assertEqual([], self.server.drain_commands())

    def test_queue_fifo_no_overwrite_and_drain_limit(self):
        first = {"type": "send", "text": "first"}
        second = {"type": "draft", "text": "second"}
        for command in (first, second):
            self.assertEqual(202, self.request("POST", "/api/command", command)[0])
        self.assertEqual(429, self.request("POST", "/api/command", {"type": "stop"})[0])
        self.assertEqual([], self.server.drain_commands(0))
        self.assertEqual([first], self.server.drain_commands(1))
        self.assertEqual(202, self.request("POST", "/api/command", {"type": "stop"})[0])
        self.assertEqual([second, {"type": "stop"}], self.server.drain_commands())
        self.assertEqual([], self.server.drain_commands())
        for value in (-1, True, "2", 1.2):
            with self.assertRaises(ValueError):
                self.server.drain_commands(value)

    def test_snapshot_deep_copy_opaque_and_atomic_on_invalid(self):
        snapshot = {"private": [{"messages": ["real-session-only"]}], "revision": 8}
        self.server.publish(snapshot)
        snapshot["private"][0]["messages"][0] = "mutated"
        expected = {"private": [{"messages": ["real-session-only"]}], "revision": 8}
        self.assertEqual(expected, json.loads(self.request()[2]))
        cyclic = {}
        cyclic["self"] = cyclic
        deep = {}
        current = deep
        for _ in range(70):
            current["a"] = {}
            current = current["a"]
        invalid = [[], None, {"nan": float("nan")}, {"inf": float("inf")}, {1: "key"},
                   {"object": object()}, {"tuple": (1, 2)}, {"bad": "\ud800"}, cyclic, deep,
                   {"huge": "x" * MAX_SNAPSHOT_BYTES}]
        for value in invalid:
            with self.subTest(type=type(value)):
                with self.assertRaises(ValueError):
                    self.server.publish(value)
                self.assertEqual(expected, json.loads(self.request()[2]))

    def test_snapshot_exact_one_mib_limit(self):
        overhead = len(b'{"x":""}')
        self.server.publish({"x": "a" * (MAX_SNAPSHOT_BYTES - overhead)})
        status, _, body = self.request()
        self.assertEqual(200, status)
        self.assertEqual(MAX_SNAPSHOT_BYTES, len(body))
        with self.assertRaises(ValueError):
            self.server.publish({"x": "a" * (MAX_SNAPSHOT_BYTES - overhead + 1)})
        self.assertEqual(body, self.request()[2])

    def test_static_exact_allowlist_security_headers_and_no_private_data(self):
        self.server.publish({"messages": ["private-session-content"]})
        for path, expected in self.assets.items():
            status, headers, body = self.request(path=path, token=False)
            self.assertEqual(200, status)
            self.assertEqual(expected, body)
            self.assertNotIn(self.token.encode(), body)
            self.assertNotIn(b"private-session-content", body)
            self.assertEqual("no-store", headers["Cache-Control"])
            self.assertEqual("no-referrer", headers["Referrer-Policy"])
            self.assertEqual("nosniff", headers["X-Content-Type-Options"])
            self.assertNotIn("Access-Control-Allow-Origin", headers)
            for directive in ("default-src 'self'", "script-src 'self'", "style-src 'self'",
                              "img-src 'self' data:", "connect-src 'self'"):
                self.assertIn(directive, headers["Content-Security-Policy"])
            self.assertNotIn("unsafe", headers["Content-Security-Policy"])
        for path in ("/private.json", "/central_web.html", "/../private.json", "/%2e%2e/private.json",
                     "/vendor/", "/central_web.js?token=" + self.token, "/?x=1", "/api/state?x=1",
                     "/vendor/../private.json", "/central_web.js/", "/favicon.ico"):
            with self.subTest(path=path):
                self.assertEqual(404, self.request(path=path)[0])

    def test_request_target_is_not_normalized_into_allowlist(self):
        for target in ("//", "//api/state", "//central_web.js", "http://" + self.host + "/"):
            request = (f"GET {target} HTTP/1.1\r\nHost: {self.host}\r\n"
                       f"X-Jarvis-Token: {self.token}\r\n\r\n").encode("ascii")
            self.assertEqual(400, self.raw(request)[0])

    def test_static_does_not_follow_symlinks(self):
        target = self.root / "private.json"
        asset = self.root / "central_web.css"
        # Symlink creation can be forbidden on Windows; mock resolution in that case.
        from unittest.mock import patch
        real_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            return target if path == asset else real_resolve(path, *args, **kwargs)

        with patch.object(Path, "resolve", resolve):
            self.assertEqual(404, self.request(path="/central_web.css", token=False)[0])

    def test_missing_assets_and_unsupported_methods(self):
        (self.root / "central_web.css").unlink()
        self.assertEqual(404, self.request(path="/central_web.css")[0])
        for method in ("HEAD", "OPTIONS", "PUT", "DELETE", "TRACE", "PATCH"):
            status, headers, _ = self.request(method, "/api/command")
            self.assertEqual(405, status)
            self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.assertEqual(404, self.request("POST", "/", {"type": "stop"})[0])

    def test_no_request_or_capability_logging(self):
        capture = io.StringIO()
        with contextlib.redirect_stderr(capture), contextlib.redirect_stdout(capture):
            self.request(path="/?token=" + self.token)
            self.request(token=False)
            self.raw(b"BOGUS request\r\n\r\n")
        self.assertEqual("", capture.getvalue())

    def test_close_interrupts_partial_request_and_joins_worker(self):
        worker = self.server._thread
        pending = socket.create_connection(("127.0.0.1", self.port), timeout=2)
        try:
            pending.sendall(b"POST /api/command HTTP/1.1\r\nHost: ")
            # Wait only for the server to accept this socket; bounded rendezvous,
            # not an arbitrary server shutdown sleep.
            deadline = time.monotonic() + 1
            while self.server._server.client is None and time.monotonic() < deadline:
                threading.Event().wait(0.005)
            started = time.monotonic()
            self.server.close()
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertFalse(worker.is_alive())
            self.assertEqual("", self.server.url)
            self.server.close()
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2)
        finally:
            pending.close()

    def test_restart_rotates_token_discards_commands_preserves_snapshot(self):
        self.server.publish({"revision": 9})
        self.request("POST", "/api/command", {"type": "stop"})
        old_token = self.token
        old_worker = self.server._thread
        self.server.close()
        self.assertFalse(old_worker.is_alive())
        self.start()
        self.assertNotEqual(old_token, self.token)
        self.assertEqual([], self.server.drain_commands())
        self.assertEqual({"revision": 9}, json.loads(self.request()[2]))
        self.assertEqual(403, self.request(headers={"X-Jarvis-Token": old_token})[0])

    def test_concurrent_publication_reads_never_observe_partial_snapshot(self):
        failures = []
        self.server.publish({"revision": 0, "values": [0] * 200})

        def publish():
            try:
                for revision in range(1, 100):
                    self.server.publish({"revision": revision, "values": [revision] * 200})
            except Exception as exc:
                failures.append(exc)

        worker = threading.Thread(target=publish)
        worker.start()
        try:
            for _ in range(15):
                status, _, body = self.request()
                state = json.loads(body)
                self.assertEqual(200, status)
                self.assertEqual([state["revision"]] * 200, state["values"])
        finally:
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual([], failures)

    def test_constructor_validates_queue_bound(self):
        for value in (0, -1, True, 1.2, "32"):
            with self.assertRaises(ValueError):
                CentralWebServer(self.root, command_limit=value)


if __name__ == "__main__":
    unittest.main()
