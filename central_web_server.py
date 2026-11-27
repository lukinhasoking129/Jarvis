"""Private, bounded loopback transport for an existing Jarvis session.

This module has no UI/model/session implementation. The owner publishes plain JSON
snapshots and drains commands on its own thread. Static assets are public; private
state is available only with the per-start capability in ``url``'s fragment.
"""
from __future__ import annotations

from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
import hmac
import json
import math
from pathlib import Path
import re
import secrets
import socket
import threading
from typing import Any

import settings_schema
from memory import KINDS as _MEMORY_KINDS


MAX_SNAPSHOT_BYTES = 1024 * 1024
MAX_COMMAND_BYTES = 8192
MAX_LOGO_BYTES = 512 * 1024   # o front reduz o PNG para 256 px antes de enviar
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_HEX_COLOR = re.compile(r"#[0-9a-f]{6}")
_APPEARANCE_COLORS = ("accent", "core", "typing", "listening", "speaking", "thinking", "background")
_APPEARANCE_FIELDS = {"type", "name", "user_name", "logo_tint", *_APPEARANCE_COLORS}
_HUB_ACTIONS = frozenset({"open_skills", "open_evolution", "open_specialists",
                          "study_start", "study_stop", "skill_new", "skill_scan", "skill_enable"})
# Troca do modo na barra da conversa: a mesma lista fechada do modo padrão do esquema.
_CONVERSATION_MODES = settings_schema.option("conversation_mode").choices
_SKILL_FILE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\.py")
_MAX_STATIC_BYTES = 16 * 1024 * 1024
_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
_ASSETS = {
    "/": ("central_web.html", "text/html; charset=utf-8"),
    "/central_web.js": ("central_web.js", "text/javascript; charset=utf-8"),
    "/central_web.css": ("central_web.css", "text/css; charset=utf-8"),
    # Tela de Configurações: módulo, estilo e um arquivo por seção.
    "/central_settings.js": ("central_settings.js", "text/javascript; charset=utf-8"),
    "/central_settings.css": ("central_settings.css", "text/css; charset=utf-8"),
    "/settings_permissoes.js": ("settings_permissoes.js", "text/javascript; charset=utf-8"),
    "/settings_sistema.js": ("settings_sistema.js", "text/javascript; charset=utf-8"),
    "/settings_ativacao.js": ("settings_ativacao.js", "text/javascript; charset=utf-8"),
    "/settings_memoria.js": ("settings_memoria.js", "text/javascript; charset=utf-8"),
    "/settings_voz.js": ("settings_voz.js", "text/javascript; charset=utf-8"),
    "/settings_conversa.js": ("settings_conversa.js", "text/javascript; charset=utf-8"),
    "/settings_conexoes.js": ("settings_conexoes.js", "text/javascript; charset=utf-8"),
    "/settings_voce.js": ("settings_voce.js", "text/javascript; charset=utf-8"),
    "/settings_aparencia.js": ("settings_aparencia.js", "text/javascript; charset=utf-8"),
    "/central_appearance.js": ("central_appearance.js", "text/javascript; charset=utf-8"),
    "/marca.png": ("marca.png", "image/png"),
    "/icone.ico": ("icone.ico", "image/x-icon"),
    "/vendor/three.module.min.js": ("vendor/three.module.min.js", "text/javascript; charset=utf-8"),
}
_DEFAULT_STATE = {
    "revision": 0, "nodes": [], "edges": [], "groups": [], "messages": [],
    "activity": {"mode": "idle", "input_level": 0, "output_level": 0},
    "connection": "...",
}


def _snapshot_bytes(snapshot: dict) -> bytes:
    """Validate plain JSON data, then copy to immutable, size-capped wire bytes."""
    if type(snapshot) is not dict:
        raise ValueError("snapshot must be a JSON object")
    remaining = 100_000
    active: set[int] = set()

    def check(value: Any, depth: int = 0) -> None:
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > 64:
            raise ValueError("snapshot is too complex")
        kind = type(value)
        if value is None or kind is bool or kind is int:
            return
        if kind is str:
            if len(value) > MAX_SNAPSHOT_BYTES:
                raise ValueError("snapshot is too large")
            return
        if kind is float:
            if not math.isfinite(value):
                raise ValueError("snapshot contains a non-finite number")
            return
        if kind not in (dict, list):
            raise ValueError("snapshot must contain only plain JSON data")
        if len(value) > 100_000 or id(value) in active:
            raise ValueError("snapshot is cyclic or too complex")
        active.add(id(value))
        try:
            if kind is dict:
                for key, item in value.items():
                    if type(key) is not str:
                        raise ValueError("snapshot keys must be strings")
                    check(key, depth + 1)
                    check(item, depth + 1)
            else:
                for item in value:
                    check(item, depth + 1)
        finally:
            active.remove(id(value))

    try:
        check(snapshot)
        encoded = bytearray()
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        for part in encoder.iterencode(snapshot):
            chunk = part.encode("utf-8")
            if len(encoded) + len(chunk) > MAX_SNAPSHOT_BYTES:
                raise ValueError("snapshot is too large")
            encoded.extend(chunk)
        return bytes(encoded)
    except (TypeError, RuntimeError, RecursionError, UnicodeError, OverflowError) as exc:
        raise ValueError("snapshot is not valid bounded JSON data") from exc


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _settings_value(kind: str, value: Any, max_text: int) -> None:
    """Camada 1 de um valor de Configurações: só tipo, finitude, tamanho e UTF-8."""
    if kind == "bool":
        if type(value) is not bool:
            raise ValueError("invalid settings value")
    elif kind == "number":
        # Inteiro é sempre finito; float pode ser inf/nan vindo de 1e400.
        if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
            raise ValueError("invalid settings value")
    elif kind == "integer":
        if type(value) is not int:
            raise ValueError("invalid settings value")
    elif kind in ("choice", "text"):
        if type(value) is not str or len(value) > max_text:
            raise ValueError("invalid settings value")
        value.encode("utf-8")
    else:
        raise ValueError("invalid settings value")


def _settings_action_id(item: Any) -> None:
    """Id de ação: inteiro ≥ 1 (bool não vale) ou texto de 1 a 200 caracteres, UTF-8, sem controle."""
    if type(item) is int:
        if item < 1:
            raise ValueError("invalid settings_action id")
        return
    if type(item) is not str or not 1 <= len(item) <= 200:
        raise ValueError("invalid settings_action id")
    if any(ord(caractere) < 32 or ord(caractere) == 127 for caractere in item):
        raise ValueError("invalid settings_action id")
    try:
        item.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("invalid settings_action id") from None


# Memória pela Central: campos exatos e limites em caracteres; as regras do domínio ficam em memory.py.
_MEMORY_TEXT_LIMITS = {"title": 120, "content": 1000, "trigger_text": 200, "due_at": 16,
                       "schedule_time": 5, "watch_app": 120}
_MEMORY_FIELDS = {"memory_open": {"type", "id"},
                  "memory_create": {"type", "kind", *_MEMORY_TEXT_LIMITS},
                  "memory_update": {"type", "id", "kind", *_MEMORY_TEXT_LIMITS},
                  "memory_forget": {"type", "id", "confirmed"}}


def _memory_command_ok(command: dict) -> None:
    fields = _MEMORY_FIELDS[command["type"]]
    if set(command) != fields:
        raise ValueError("invalid memory command")
    if "id" in fields and (type(command["id"]) is not int or command["id"] < 1):
        raise ValueError("invalid memory id")
    if "confirmed" in fields and command["confirmed"] is not True:
        raise ValueError("memory_forget needs confirmed true")
    if "kind" in fields and (type(command["kind"]) is not str or command["kind"] not in _MEMORY_KINDS):
        raise ValueError("invalid memory kind")
    for field, limit in _MEMORY_TEXT_LIMITS.items():
        if field not in fields:
            continue
        value = command[field]
        minimum = 1 if field in ("title", "content") else 0
        if type(value) is not str or not minimum <= len(value) <= limit:
            raise ValueError("invalid memory field")
        value.encode("utf-8")


def _command(body: bytes) -> dict:
    try:
        command = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object,
                             parse_constant=lambda value: (_ for _ in ()).throw(ValueError("non-finite JSON")))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("invalid JSON") from exc
    if type(command) is not dict or type(command.get("type")) is not str:
        raise ValueError("command must have a string type")
    kind = command["type"]
    if kind in ("send", "draft"):
        if set(command) != {"type", "text"} or type(command["text"]) is not str:
            raise ValueError("invalid text command")
        text = command["text"]
        if len(text) > 6000 or (kind == "send" and not text.strip()):
            raise ValueError("invalid text length")
        # Reject lone surrogate escapes, which are not Unicode scalar data.
        text.encode("utf-8")
    elif kind == "select":
        if set(command) != {"type", "key"} or type(command["key"]) is not str:
            raise ValueError("invalid select command")
        if len(command["key"]) > 180:
            raise ValueError("invalid selection key")
        command["key"].encode("utf-8")
    elif kind == "layout":
        if (set(command) != {"type", "mode"} or type(command["mode"]) is not str
                or command["mode"] not in ("central", "panel", "compact")):
            raise ValueError("invalid layout command")
    elif kind == "presence":
        if set(command) != {"type", "active"} or type(command["active"]) is not bool:
            raise ValueError("invalid presence command")
    elif kind == "conversation_mode":
        if (set(command) != {"type", "mode"} or type(command["mode"]) is not str
                or command["mode"] not in _CONVERSATION_MODES):
            raise ValueError("invalid conversation_mode command")
    elif kind == "appearance":
        # Nome e cores; qualquer subconjunto, mas ao menos um campo além de "type".
        if not set(command) <= _APPEARANCE_FIELDS or len(command) < 2:
            raise ValueError("invalid appearance command")
        if "name" in command:
            if type(command["name"]) is not str or len(command["name"]) > 200:
                raise ValueError("invalid appearance name")
            command["name"].encode("utf-8")
        # Nome do usuário: texto de até 200 caracteres; "" é válido (sem nome).
        if "user_name" in command:
            if type(command["user_name"]) is not str or len(command["user_name"]) > 200:
                raise ValueError("invalid appearance user name")
            command["user_name"].encode("utf-8")
        for key in _APPEARANCE_COLORS:
            if key in command and (type(command[key]) is not str
                                   or not _HEX_COLOR.fullmatch(command[key].strip().lower())):
                raise ValueError("invalid appearance color")
        # Cor do logo é opcional: string vazia volta ao logo original.
        tint = command.get("logo_tint")
        if "logo_tint" in command and (type(tint) is not str
                                       or (tint != "" and not _HEX_COLOR.fullmatch(tint.strip().lower()))):
            raise ValueError("invalid logo tint")
    elif kind in ("refresh", "review", "panel", "listen", "stop", "logo_reset", "wake_train"):
        if set(command) != {"type"}:
            raise ValueError("unexpected command fields")
    elif kind == "hub":
        action = command.get("action")
        expected = {"type", "action"} | ({"file"} if action == "skill_enable" else set())
        if set(command) != expected or action not in _HUB_ACTIONS:
            raise ValueError("invalid hub command")
        if action == "skill_enable" and (type(command["file"]) is not str
                                         or not _SKILL_FILE.fullmatch(command["file"])):
            raise ValueError("invalid skill file")
    elif kind == "link":
        if set(command) != {"type", "source_id", "target_id", "label"}:
            raise ValueError("invalid link command")
        if type(command["source_id"]) is not int or command["source_id"] < 1:
            raise ValueError("invalid source_id")
        if type(command["target_id"]) is not int or command["target_id"] < 1:
            raise ValueError("invalid target_id")
        if type(command["label"]) is not str or not 1 <= len(command["label"]) <= 80:
            raise ValueError("invalid label")
        command["label"].encode("utf-8")
    elif kind == "unlink":
        if set(command) != {"type", "relation_id"}:
            raise ValueError("invalid unlink command")
        if type(command["relation_id"]) is not int or command["relation_id"] < 1:
            raise ValueError("invalid relation_id")
    elif kind in ("group_update", "subgroup_create", "subgroup_delete", "node_subgroup"):
        fields = {"group_update": {"type", "key", "name", "description"},
                  "subgroup_create": {"type", "parent_key", "name", "description"},
                  "subgroup_delete": {"type", "key"},
                  "node_subgroup": {"type", "node_key", "subgroup_key"}}[kind]
        if set(command) != fields:
            raise ValueError("invalid group command")
        for field in fields - {"type"}:
            value = command[field]
            if type(value) is not str:
                raise ValueError("invalid group field")
            limit = 500 if field == "description" else 180
            if field == "name":
                limit = 80
            if len(value) > limit:
                raise ValueError("group field too long")
            value.encode("utf-8")
        for field in ("key", "parent_key", "node_key"):
            if field in command and not command[field]:
                raise ValueError("missing group key")
        if kind == "subgroup_create" and not command["name"].strip():
            raise ValueError("missing subgroup name")
    elif kind == "node_proposal_approve":
        if set(command) != {"type", "proposal_id", "action"}:
            raise ValueError("invalid node_proposal_approve command")
        if type(command["proposal_id"]) is not int or command["proposal_id"] < 1:
            raise ValueError("invalid proposal_id")
        if command["action"] not in ("approve", "wait", "reject"):
            raise ValueError("invalid action")
    elif kind == "settings_view":
        if set(command) not in ({"type", "open"}, {"type", "open", "section"}):
            raise ValueError("invalid settings_view command")
        if type(command["open"]) is not bool:
            raise ValueError("invalid settings_view command")
        if "section" in command and (type(command["section"]) is not str
                                     or command["section"] not in settings_schema.SECTIONS):
            raise ValueError("invalid settings_view section")
    elif kind == "settings_set":
        if set(command) not in ({"type", "key", "value"}, {"type", "key", "value", "confirmed"}):
            raise ValueError("invalid settings_set command")
        if "confirmed" in command and type(command["confirmed"]) is not bool:
            raise ValueError("invalid settings_set command")
        key = command["key"]
        if type(key) is not str or len(key) > 64:
            raise ValueError("invalid settings_set key")
        option = settings_schema.option(key)
        if option is None:
            raise ValueError("unknown settings_set key")
        _settings_value(option.kind, command["value"], 500)
    elif kind == "settings_group":
        if set(command) not in ({"type", "group", "values"},
                                {"type", "group", "values", "confirmed"}):
            raise ValueError("invalid settings_group command")
        if "confirmed" in command and type(command["confirmed"]) is not bool:
            raise ValueError("invalid settings_group command")
        name = command["group"]
        grupo = settings_schema.group(name) if type(name) is str else None
        if grupo is None:
            raise ValueError("unknown settings_group group")
        values = command["values"]
        if type(values) is not dict:
            raise ValueError("invalid settings_group values")
        campos = {campo.name: campo for campo in grupo.fields}
        for nome, valor in values.items():
            campo = campos.get(nome)
            if campo is None:
                raise ValueError("unknown settings_group field")
            limite = campo.max_length if campo.max_length > 0 else 500
            _settings_value(campo.kind, valor, limite)
    elif kind == "settings_action":
        action = command.get("action")
        if type(action) is not str or action not in settings_schema.ACTIONS:
            raise ValueError("unknown settings_action action")
        _, takes_id = settings_schema.ACTIONS[action]
        base = {"type", "action", "id"} if takes_id else {"type", "action"}
        if set(command) not in (base, base | {"confirmed"}):
            raise ValueError("invalid settings_action command")
        if "confirmed" in command and type(command["confirmed"]) is not bool:
            raise ValueError("invalid settings_action command")
        if takes_id:
            _settings_action_id(command["id"])
    elif kind in _MEMORY_FIELDS:
        _memory_command_ok(command)
    else:
        raise ValueError("unknown command")
    return command


def _logo_command(body: bytes) -> dict:
    """O corpo é um PNG cru; o dono (Tk) revalida e reencoda com Pillow."""
    if not body.startswith(_PNG_SIGNATURE):
        raise ValueError("logo must be a PNG")
    return {"type": "logo", "png": bytes(body)}


class _LoopbackHTTPServer(HTTPServer):
    allow_reuse_address = False
    request_queue_size = 8

    def __init__(self, owner: CentralWebServer):
        self.owner = owner
        self.stopping = threading.Event()
        self.client_lock = threading.Lock()
        self.client: socket.socket | None = None
        super().__init__(("127.0.0.1", 0), _Handler)

    def get_request(self):
        client, address = super().get_request()
        client.settimeout(1.0)
        with self.client_lock:
            if self.stopping.is_set():
                client.close()
                raise OSError("server is closing")
            self.client = client
        return client, address

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self.client_lock:
                if self.client is request:
                    self.client = None

    def interrupt_client(self) -> None:
        self.stopping.set()
        with self.client_lock:
            if self.client is not None:
                try:
                    self.client.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def handle_error(self, request, client_address):
        # No request targets, tokens, headers or session data in stderr/logs.
        pass


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # One bounded request per connection; no pipelining.
    server_version = "JarvisLoopback"
    sys_version = ""

    def log_message(self, format, *args):
        pass

    def parse_request(self):
        if not super().parse_request():
            return False
        # BaseHTTPRequestHandler normalizes a leading // to /. Do not let that
        # broaden the exact static/API allowlist or accept absolute-form URLs.
        target = self.requestline.split()[1]
        if target != self.path or not target.startswith("/") or target.startswith("//"):
            self._reply(400)
            return False
        return True

    def send_error(self, code, message=None, explain=None):
        self._reply(code, b'{"error":"request rejected"}', "application/json")

    def _reply(self, status: int, body: bytes = b"", content_type: str = "application/json") -> None:
        self.close_connection = True
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.send_header("Content-Security-Policy", _CSP)
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (OSError, ValueError):
            pass  # A disconnected client must not leak data into logs.

    def _header(self, name: str) -> str | None:
        values = self.headers.get_all(name, [])
        return values[0] if len(values) == 1 else None

    def _host_ok(self) -> bool:
        if self._header("Host") != self.server.owner._host:
            self._reply(403)
            return False
        return True

    def _authorized(self) -> bool:
        supplied = self._header("X-Jarvis-Token")
        # compare_digest(bytes, bytes) also handles non-ASCII headers safely.
        if supplied is None or not hmac.compare_digest(supplied.encode("utf-8"),
                                                      self.server.owner._token.encode("ascii")):
            self._reply(403)
            return False
        return True

    def do_GET(self):
        if not self._host_ok():
            return
        if self.path == "/api/state":
            if self._authorized():
                with self.server.owner._data_lock:
                    body = self.server.owner._state
                self._reply(200, body)
            return
        if self.path == "/api/logo":
            if self._authorized():
                with self.server.owner._data_lock:
                    logo = self.server.owner._logo
                if logo is None:
                    self._reply(404)
                else:
                    self._reply(200, logo, "image/png")
            return
        if self.path not in _ASSETS:
            self._reply(404)
            return
        relative, content_type = _ASSETS[self.path]
        root = self.server.owner.asset_dir
        candidate = root / relative
        try:
            # Reject symlink/junction redirects as well as traversal. The allowlist
            # is exact: no URL decoding, query strings, directory listing or proxy.
            if candidate.resolve() != candidate or not candidate.is_file():
                self._reply(404)
                return
            with candidate.open("rb") as stream:
                body = stream.read(_MAX_STATIC_BYTES + 1)
            if len(body) > _MAX_STATIC_BYTES:
                self._reply(413)
                return
        except (OSError, RuntimeError, ValueError):
            self._reply(404)
            return
        self._reply(200, body, content_type)

    def do_POST(self):
        if not self._host_ok():
            return
        if self.path not in ("/api/command", "/api/logo"):
            self._reply(404)
            return
        is_logo = self.path == "/api/logo"
        if not self._authorized():
            return
        origins = self.headers.get_all("Origin", [])
        if origins and (len(origins) != 1 or origins[0] != "http://" + self.server.owner._host):
            self._reply(403)
            return
        if (self.headers.get_all("Transfer-Encoding", []) or self.headers.get_all("Expect", [])):
            self._reply(400)
            return
        content_type = self._header("Content-Type")
        expected_type = "image/png" if is_logo else "application/json"
        if content_type is None or content_type.lower().strip() != expected_type:
            self._reply(415)
            return
        length = self._header("Content-Length")
        if length is None:
            self._reply(411 if not self.headers.get_all("Content-Length", []) else 400)
            return
        if not length or len(length) > 10 or not length.isascii() or not length.isdecimal():
            self._reply(400)
            return
        size = int(length)
        if size > (MAX_LOGO_BYTES if is_logo else MAX_COMMAND_BYTES):
            self._reply(413)
            return
        try:
            body = self.rfile.read(size)
            if len(body) != size:
                self._reply(400)
                return
            command = _logo_command(body) if is_logo else _command(body)
        except (ValueError, UnicodeError, OSError):
            self._reply(400)
            return
        owner = self.server.owner
        with owner._data_lock:
            full = len(owner._commands) >= owner.command_limit
            if not full:
                owner._commands.append(command)
        if full:
            self._reply(429)
            return
        self._reply(202, b'{"accepted":true}')

    def _unsupported(self):
        if self._host_ok():
            self._reply(405)

    do_HEAD = do_OPTIONS = do_PUT = do_PATCH = do_DELETE = do_TRACE = do_CONNECT = _unsupported


class CentralWebServer:
    """Single-worker, IPv4-loopback-only mirror transport.

    ``start`` is idempotent. ``close`` interrupts even a partial HTTP request and
    joins the worker. A later start creates a fresh token and discards old queued
    commands. ``publish`` is allowed before start and after close, never fabricates
    session content, and raises ValueError without replacing state on invalid data.
    Callers must not mutate a snapshot concurrently with publication.
    """

    def __init__(self, asset_dir: Path, command_limit: int = 32):
        if type(command_limit) is not int or command_limit < 1:
            raise ValueError("command_limit must be a positive integer")
        self.asset_dir = Path(asset_dir).resolve()
        self.command_limit = command_limit
        self._data_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._state = _snapshot_bytes(_DEFAULT_STATE)
        self._logo: bytes | None = None
        self._commands: deque[dict] = deque()
        self._server: _LoopbackHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._token = ""
        self._host = ""
        self._url = ""

    @property
    def url(self) -> str:
        return self._url

    def start(self) -> str:
        with self._lifecycle_lock:
            if self._server is not None:
                return self._url
            server = _LoopbackHTTPServer(self)
            self._token = secrets.token_urlsafe(32)
            self._host = "127.0.0.1:" + str(server.server_port)
            self._url = "http://" + self._host + "/#token=" + self._token
            with self._data_lock:
                self._commands.clear()
            thread = threading.Thread(target=server.serve_forever,
                                      kwargs={"poll_interval": 0.05},
                                      name="JarvisCentralWeb", daemon=True)
            self._server, self._thread = server, thread
            try:
                thread.start()
            except BaseException:
                server.server_close()
                self._server = self._thread = None
                self._url = self._host = self._token = ""
                raise
            return self._url

    def close(self) -> None:
        with self._lifecycle_lock:
            server, thread = self._server, self._thread
            if server is None:
                return
            server.interrupt_client()
            server.shutdown()
            server.server_close()
            thread.join()
            self._server = self._thread = None
            self._url = self._host = self._token = ""
            with self._data_lock:
                self._commands.clear()

    def publish(self, snapshot: dict) -> None:
        body = _snapshot_bytes(snapshot)
        with self._data_lock:
            self._state = body

    def set_logo(self, data: bytes | None) -> None:
        """PNG já validado pelo dono; None volta ao ícone orbital padrão."""
        if data is not None and (type(data) is not bytes or len(data) > MAX_LOGO_BYTES * 2):
            raise ValueError("invalid logo")
        with self._data_lock:
            self._logo = data or None

    def drain_commands(self, limit: int = 16) -> list[dict]:
        if type(limit) is not int or limit < 0:
            raise ValueError("limit must be a nonnegative integer")
        with self._data_lock:
            return [self._commands.popleft() for _ in range(min(limit, len(self._commands)))]
