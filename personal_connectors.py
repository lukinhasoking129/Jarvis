"""Explicit personal Google OAuth; read-only by default, host-approved optional writes.

Only UI actions call connect/disconnect. Reads never start browser consent. Callers
must approve each read AND the destination (local model/cloud model) before invoking
it. Optional writes require distinct browser scope consent plus host-only per-call
approval; uncertain outcomes are never retried automatically. Private/untrusted
results must never be interpreted as instructions. Import,
construction and status do not contact any network. No account was tested here.

Optional dependency: google-auth-oauthlib (and its google-auth/requests dependencies).
Tokens are persisted only using Windows current-user DPAPI, never plaintext. Other
platforms fail closed. Local disconnect removes tokens, but does not revoke Google's
grant: the user can revoke it at https://myaccount.google.com/permissions.
"""
from __future__ import annotations

import base64
import ctypes
from copy import deepcopy
from email.message import EmailMessage
from email.policy import SMTP
import importlib.util
import json
import logging
from contextlib import contextmanager
import os
from pathlib import Path
import re
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener
import webbrowser

import appearance

GOOGLE_SCOPES = {
    "calendar": "https://www.googleapis.com/auth/calendar.readonly",
    "gmail": "https://www.googleapis.com/auth/gmail.readonly",
}
# Writes are a separate, explicit browser-consent choice; readonly tokens never
# acquire these scopes on refresh. gmail.modify permits send/draft/label changes,
# but not permanent delete (https://mail.google.com/ is deliberately forbidden).
GOOGLE_WRITE_SCOPES = {
    "calendar": ("https://www.googleapis.com/auth/calendar.events",),
    "gmail": ("https://www.googleapis.com/auth/gmail.modify",),
}
WRITE_TOOLS = frozenset({
    "google_calendar_create_event", "google_calendar_update_event",
    "google_gmail_create_draft", "google_gmail_send_message",
    "google_gmail_archive_message", "google_gmail_mark_read",
})
TOKEN_URI = "https://oauth2.googleapis.com/token"
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_SECRET_BYTES = 128 * 1024
HTTP_TIMEOUT = 15
TOKEN_FILE = "google-personal.dpapi"
# Marca vazia: o Google recusou o login salvo. Sem segredo; o token não é apagado por ela.
RECONNECT_FILE = "google-personal.reconectar"
CLIENT_FILE = "google-cliente.dpapi"


class ConnectorError(RuntimeError):
    """Public, sanitized error; never include token/HTTP/auth exception strings."""


class MutationOutcomeUnknown(ConnectorError):
    """A dispatched mutation may have succeeded. Never retry automatically."""

    outcome = "unknown"
    retry_safe = False


class WindowsDPAPI:
    """Current-user, no-UI DPAPI. No plaintext fallback or machine-wide flag."""

    @property
    def available(self):
        return os.name == "nt"

    def _crypt(self, data, decrypt=False):
        if not self.available:
            raise ConnectorError("Armazenamento seguro Windows DPAPI indisponível.")
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        if not isinstance(data, bytes) or not data or len(data) > MAX_SECRET_BYTES:
            raise ConnectorError("Registro de credenciais inválido.")
        buffer = ctypes.create_string_buffer(data)
        source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        target = Blob()
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        # CRYPTPROTECT_UI_FORBIDDEN = 1; current user, not LOCAL_MACHINE.
        if decrypt:
            fn = crypt32.CryptUnprotectData
            fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                           ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
            fn.restype = wintypes.BOOL
            ok = fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target))
        else:
            fn = crypt32.CryptProtectData
            fn.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p,
                           ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
            fn.restype = wintypes.BOOL
            ok = fn(ctypes.byref(source), "Jarvis personal Google", None,
                    None, None, 1, ctypes.byref(target))
        if not ok:
            raise ConnectorError("Não foi possível proteger/abrir credenciais com Windows DPAPI.")
        try:
            return ctypes.string_at(target.pbData, target.cbData)
        finally:
            kernel32.LocalFree(ctypes.cast(target.pbData, ctypes.c_void_p))

    def protect(self, data):
        return self._crypt(data)

    def unprotect(self, data):
        return self._crypt(data, decrypt=True)


class _SilentAuthLog(logging.Filter):
    def filter(self, record):
        return record.name != "root" and not record.name.startswith(
            ("google", "oauthlib", "requests", "requests_oauthlib", "urllib3"))


@contextmanager
def _quiet_auth_logs():
    # OAuth libraries debug-log request bodies and callback URLs. The installed
    # app WSGI callback handler logs through root itself, so suppress that too.
    # Do not change global logging levels or application logger settings.
    blocker = _SilentAuthLog()
    prefixes = ("google", "oauthlib", "requests", "requests_oauthlib", "urllib3")
    loggers = [logging.getLogger()]
    loggers.extend(logger for name, logger in list(logging.Logger.manager.loggerDict.items())
                   if isinstance(logger, logging.Logger) and name.startswith(prefixes))
    handlers = {handler for logger in loggers for handler in logger.handlers}
    for logger in loggers:
        logger.addFilter(blocker)
    for handler in handlers:
        handler.addFilter(blocker)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(blocker)
        for handler in handlers:
            handler.removeFilter(blocker)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward a bearer token to a redirect destination.
        return None


def _http_get(url, token):
    """Fixed Google origins only, no environment proxies, bounded body/time."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc not in ("www.googleapis.com", "gmail.googleapis.com"):
        raise ConnectorError("Destino de leitura não permitido.")
    opener = build_opener(ProxyHandler({}), HTTPSHandler(), _NoRedirect())
    request = Request(url, headers={"Authorization": "Bearer " + token,
                                    "Accept": "application/json"}, method="GET")
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ValueError("oversize")
        value = json.loads(body)
        if not isinstance(value, dict):
            raise ValueError("shape")
        return value
    except Exception:
        raise ConnectorError("Leitura Google falhou; confira conexão, permissões e autorização.") from None


def _http_mutate(url, token, method, payload):
    """Exactly one HTTPS mutation attempt; no proxies, redirects or retry loops."""
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != "www.googleapis.com"
            or method not in ("POST", "PATCH")):
        raise ConnectorError("Destino de escrita não permitido.")
    raw = json.dumps(payload, ensure_ascii=True).encode("utf-8")
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ConnectorError("Conteúdo de escrita excede o limite.")
    opener = build_opener(ProxyHandler({}), HTTPSHandler(), _NoRedirect())
    request = Request(url, data=raw, headers={"Authorization": "Bearer " + token,
                      "Accept": "application/json", "Content-Type": "application/json"}, method=method)
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ValueError("oversize")
        value = json.loads(body)
        if not isinstance(value, dict) or "error" in value:
            raise ValueError("shape")
        return value
    except Exception:
        # Even timeout/invalid response after dispatch is NOT proof of failure.
        raise MutationOutcomeUnknown(
            "Resultado da escrita Google desconhecido; confira a conta antes de repetir. "
            "Nenhuma repetição automática foi feita.") from None


def _selected_scopes(scopes):
    if scopes is None:
        return list(GOOGLE_SCOPES.values())
    if not isinstance(scopes, (list, tuple)) or not 1 <= len(scopes) <= 2:
        raise ConnectorError("Selecione Calendar e/ou Gmail somente leitura.")
    selected = []
    for scope in scopes:
        if not isinstance(scope, str):
            raise ConnectorError("Escopo OAuth inválido.")
        value = GOOGLE_SCOPES.get(scope, scope)
        if value not in GOOGLE_SCOPES.values():
            raise ConnectorError("Somente escopos Google somente leitura são permitidos.")
        if value not in selected:
            selected.append(value)
    return selected


def _consent_scopes(scopes, write_scopes):
    selected = _selected_scopes(scopes)
    if write_scopes is None:
        return selected
    if (not isinstance(write_scopes, (list, tuple)) or len(write_scopes) > 2
            or any(not isinstance(service, str) or service not in GOOGLE_WRITE_SCOPES
                   for service in write_scopes)):
        raise ConnectorError("Selecione explicitamente os serviços de escrita Calendar e/ou Gmail.")
    for service in write_scopes:
        if GOOGLE_SCOPES[service] not in selected:
            raise ConnectorError("Escrita exige selecionar também a leitura do mesmo serviço.")
        for scope in GOOGLE_WRITE_SCOPES[service]:
            if scope not in selected:
                selected.append(scope)
    return selected


def _stored_scopes(scopes):
    allowed = set(GOOGLE_SCOPES.values()) | {s for items in GOOGLE_WRITE_SCOPES.values() for s in items}
    if (not isinstance(scopes, list) or not scopes or len(scopes) > len(allowed)
            or any(not isinstance(s, str) or s not in allowed for s in scopes)
            or len(set(scopes)) != len(scopes)):
        raise ConnectorError("Escopos armazenados inválidos; conecte novamente.")
    for service, writes in GOOGLE_WRITE_SCOPES.items():
        if any(s in scopes for s in writes) and GOOGLE_SCOPES[service] not in scopes:
            raise ConnectorError("Escopos armazenados inválidos; conecte novamente.")
    return list(scopes)


def _strict_text(value, maximum, name, *, empty=False, multiline=False):
    if (not isinstance(value, str) or len(value) > maximum
            or (not empty and not value.strip())
            or any(ord(c) < 32 and not (multiline and c in "\n\t\r") for c in value)
            or any(0x7f <= ord(c) <= 0x9f or 0xd800 <= ord(c) <= 0xdfff for c in value)):
        raise ConnectorError(f"{name} inválido ou excede o limite de {maximum} caracteres.")
    return value


def _identity(value, name):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", value):
        raise ConnectorError(f"{name} inválido.")
    return value


def _event_datetime(value, name):
    if (not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:0\d|1[0-4]):[0-5]\d)", value)):
        raise ConnectorError(f"{name} exige data/hora RFC3339 com fuso explícito.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if abs(parsed.utcoffset()) > timedelta(hours=14):
            raise ValueError("offset")
        return parsed
    except ValueError:
        raise ConnectorError(f"{name} inválido.") from None


def _check_cancelled(cancelled):
    if cancelled is None:
        return
    if not callable(cancelled):
        raise ConnectorError("Verificador de cancelamento inválido.")
    try:
        stopped = cancelled()
    except Exception:
        raise ConnectorError("Escrita cancelada; autorização não verificada.") from None
    if stopped:
        raise ConnectorError("Escrita cancelada antes do envio ao Google.")


def _bounded_int(value, minimum, maximum, name):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ConnectorError(f"{name} deve ser inteiro entre {minimum} e {maximum}.")
    return value


def _text(value, limit):
    # Content remains untrusted, even after control-character filtering/truncation.
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value if c in "\n\t" or ord(c) >= 32)[:limit]


class GooglePersonalConnector:
    """UI-managed installed-app OAuth; no default/Vertex/service-account lookup.

    ``base_dir`` must be an explicit application data directory. Injection hooks
    are for offline tests, never configuration from a prompt. One lock serializes
    connect/read/disconnect, so an in-flight read finishes before local disconnect.
    """

    def __init__(self, base_dir, *, protector=None, flow_factory=None,
                 credentials_factory=None, transport=None, refresher=None, mutation_transport=None):
        self._base_dir = Path(base_dir).absolute()
        self._token_path = self._base_dir / TOKEN_FILE
        self._reconnect_path = self._base_dir / RECONNECT_FILE
        self._client_path = self._base_dir / CLIENT_FILE
        self._protector = protector if protector is not None else WindowsDPAPI()
        self._flow_factory = flow_factory
        self._credentials_factory = credentials_factory
        self._transport = transport if transport is not None else _http_get
        self._mutation_transport = mutation_transport if mutation_transport is not None else _http_mutate
        self._refresher = refresher
        self._lock = threading.RLock()
        # Busy status uses only cached, non-secret metadata: no filesystem,
        # credential decryption or optional-import discovery on the UI thread.
        self._busy_metadata = {
            "dependency_available": self._dependencies_available(),
            "token_storage": "windows-dpapi" if self._protector.available else "unavailable",
        }

    @staticmethod
    def _dependencies_available():
        try:
            return importlib.util.find_spec("google_auth_oauthlib") is not None
        except (ImportError, ValueError):
            return False

    def status(self):
        """Local-only, nonblocking snapshot; not remote grant/account validation."""
        if not self._lock.acquire(blocking=False):
            return {
                "configured": False, "connected": False, "needs_reconnect": False, "scopes": [], "busy": True,
                **self._busy_metadata, "read_only": True, "write_scopes": [], "remote_verified": False,
                "status": "operação Google em andamento", "disconnect_revokes_remote": False,
            }
        try:
            present = self._token_path.is_file()
            scopes = []
            write_scopes = []
            readable = False
            if present and self._protector.available:
                try:
                    record = self._load_record()
                    scopes = [key for key, scope in GOOGLE_SCOPES.items() if scope in record["scopes"]]
                    write_scopes = [key for key, values in GOOGLE_WRITE_SCOPES.items()
                                    if all(scope in record["scopes"] for scope in values)]
                    readable = True
                except ConnectorError:
                    pass
            needs_reconnect = readable and self._reconnect_path.is_file()
            if needs_reconnect:
                texto = "o Google recusou a autorização salva; reconecte"
            elif readable:
                texto = "conectado localmente; autorização remota não verificada"
            else:
                texto = "não conectado"
            return {
                "configured": present, "connected": readable and not needs_reconnect,
                "needs_reconnect": needs_reconnect, "scopes": scopes, "busy": False,
                "dependency_available": self._dependencies_available(),
                "token_storage": "windows-dpapi" if self._protector.available else "unavailable",
                "read_only": not bool(write_scopes), "write_scopes": write_scopes, "remote_verified": False,
                "status": texto,
                "disconnect_revokes_remote": False,
                "client_saved": self._client_path.is_file(),
            }
        finally:
            self._lock.release()

    def _read_json_file(self, path):
        try:
            with Path(path).open("rb") as handle:
                raw = handle.read(MAX_SECRET_BYTES + 1)
            if len(raw) > MAX_SECRET_BYTES:
                raise ValueError("oversize")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("shape")
            return data
        except Exception:
            raise ConnectorError("Arquivo de configuração OAuth Desktop inválido ou ilegível.") from None

    @staticmethod
    def _validate_config(config):
        installed = config.get("installed")
        if not isinstance(installed, dict) or "web" in config:
            raise ConnectorError("Use um cliente OAuth do tipo Aplicativo para computador (Desktop).")
        if installed.get("auth_uri") != AUTH_URI or installed.get("token_uri") != TOKEN_URI:
            raise ConnectorError("Endpoints OAuth Google inválidos.")
        client_id = installed.get("client_id")
        secret = installed.get("client_secret")
        if not isinstance(client_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", client_id):
            raise ConnectorError("Cliente OAuth Desktop inválido.")
        if not isinstance(secret, str) or not 1 <= len(secret) <= 4096:
            raise ConnectorError("Cliente OAuth Desktop inválido.")
        # Only pass the fixed supported endpoints; discard arbitrary config fields.
        return {"installed": {"client_id": client_id, "client_secret": secret,
                               "auth_uri": AUTH_URI, "token_uri": TOKEN_URI,
                               "redirect_uris": ["http://localhost"]}}

    @staticmethod
    def _validate_record(record):
        if not isinstance(record, dict) or record.get("version") != 1:
            raise ConnectorError("Registro de credenciais inválido; conecte novamente.")
        scopes = _stored_scopes(record.get("scopes", []))
        info = record.get("credentials")
        if not isinstance(info, dict) or info.get("token_uri") != TOKEN_URI:
            raise ConnectorError("Registro de credenciais inválido; conecte novamente.")
        # Reject tampered or broader tokens rather than silently narrowing claims.
        stored_scopes = info.get("scopes")
        if not isinstance(stored_scopes, list) or set(stored_scopes) != set(scopes):
            raise ConnectorError("Escopos armazenados inválidos; conecte novamente.")
        if (not isinstance(info.get("client_id"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", info["client_id"])
                or not isinstance(info.get("client_secret"), str)
                or not isinstance(info.get("refresh_token"), str) or not info["refresh_token"]):
            raise ConnectorError("Registro de credenciais inválido; conecte novamente.")
        # Ignore quota projects, custom universes, account metadata and id tokens.
        info = {key: value for key, value in info.items() if key in {
            "token", "refresh_token", "token_uri", "client_id", "client_secret", "scopes", "expiry"}}
        return {"version": 1, "scopes": scopes, "credentials": info}

    def _load_record(self):
        try:
            with self._token_path.open("rb") as handle:
                encrypted = handle.read(MAX_SECRET_BYTES + 1)
            if not encrypted or len(encrypted) > MAX_SECRET_BYTES:
                raise ValueError("size")
            plain = self._protector.unprotect(encrypted)
            if len(plain) > MAX_SECRET_BYTES:
                raise ValueError("size")
            return self._validate_record(json.loads(plain))
        except Exception:
            raise ConnectorError("Credenciais locais ausentes ou inválidas; conecte Google pela interface.") from None

    def _save_credentials(self, credentials, scopes):
        temporary = None
        try:
            info = json.loads(credentials.to_json())
            granted = getattr(credentials, "granted_scopes", None)
            if granted is not None and set(granted) != set(scopes):
                raise ValueError("unexpected granted scopes")
            record = self._validate_record({"version": 1, "scopes": scopes, "credentials": info})
            raw = json.dumps(record, ensure_ascii=True).encode("utf-8")
            encrypted = self._protector.protect(raw)
            if not encrypted or len(encrypted) > MAX_SECRET_BYTES:
                raise ValueError("size")
            self._base_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="wb", dir=self._base_dir, prefix=".google-", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(encrypted)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._token_path)
        except Exception:
            raise ConnectorError("Não foi possível salvar credenciais protegidas; conexão não concluída.") from None
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    def save_client(self, client_secrets_path):
        """Guarda o cliente OAuth Desktop protegido com DPAPI; o JSON original nunca fica em texto puro."""
        with self._lock:
            if not self._protector.available:
                raise ConnectorError("Conexão requer armazenamento seguro Windows DPAPI.")
            config = self._validate_config(self._read_json_file(client_secrets_path))
            temporary = None
            try:
                raw = json.dumps(config, ensure_ascii=True).encode("utf-8")
                encrypted = self._protector.protect(raw)
                if not encrypted or len(encrypted) > MAX_SECRET_BYTES:
                    raise ValueError("size")
                self._base_dir.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode="wb", dir=self._base_dir, prefix=".google-", delete=False) as handle:
                    temporary = Path(handle.name)
                    handle.write(encrypted)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self._client_path)
            except Exception:
                raise ConnectorError("Não foi possível guardar o cliente OAuth protegido.") from None
            finally:
                if temporary is not None and temporary.exists():
                    temporary.unlink()

    def has_client(self):
        return self._client_path.is_file()

    def _load_client(self):
        try:
            with self._client_path.open("rb") as handle:
                encrypted = handle.read(MAX_SECRET_BYTES + 1)
            if not encrypted or len(encrypted) > MAX_SECRET_BYTES:
                raise ValueError("size")
            plain = self._protector.unprotect(encrypted)
            if len(plain) > MAX_SECRET_BYTES:
                raise ValueError("size")
            return self._validate_config(json.loads(plain))
        except Exception:
            raise ConnectorError("Cliente OAuth salvo ausente ou inválido; escolha o arquivo do cliente de novo.") from None

    def connect(self, client_secrets_path=None, scopes=None, *, write_scopes=None):
        """UI-only: opens Google browser consent; bounded localhost OAuth callback.

        The original Desktop JSON is user-supplied; this module never copies it
        plaintext. None uses the client saved by save_client. The returned status
        never includes credentials or account data.
        """
        with self._lock:
            if not self._protector.available:
                raise ConnectorError("Conexão requer armazenamento seguro Windows DPAPI.")
            selected = _consent_scopes(scopes, write_scopes)
            if client_secrets_path is None:
                config = self._load_client()
            else:
                config = self._validate_config(self._read_json_file(client_secrets_path))
            try:
                factory = self._flow_factory
                if factory is None:
                    from google_auth_oauthlib.flow import InstalledAppFlow
                    factory = InstalledAppFlow.from_client_config
                flow = factory(config, scopes=selected, autogenerate_code_verifier=True)
                session = flow.oauth2session
                session.trust_env = False
                original_request = session.request
                def bounded_oauth_request(method, url, **kwargs):
                    if url != TOKEN_URI:
                        raise ConnectorError("Endpoint OAuth não permitido.")
                    kwargs["timeout"] = HTTP_TIMEOUT
                    kwargs["allow_redirects"] = False
                    return original_request(method, url, **kwargs)
                session.request = bounded_oauth_request
                with _quiet_auth_logs():
                    credentials = flow.run_local_server(
                        host="127.0.0.1", port=0, open_browser=True, timeout_seconds=180,
                        authorization_prompt_message="",  # never print authorization URL/codes
                        success_message=f"Autorização recebida. Pode fechar esta janela e voltar para {appearance.assistant_name()}.",
                        access_type="offline", prompt="consent", include_granted_scopes="false",
                    )
                self._save_credentials(credentials, selected)
                self._clear_reconnect()
            except ConnectorError:
                raise
            except ImportError:
                raise ConnectorError(f"Dependência opcional google-auth-oauthlib indisponível; instale-a no ambiente de {appearance.assistant_name()}.") from None
            except Exception:
                raise ConnectorError("OAuth Google não concluído (cancelado, expirado ou indisponível).") from None
            return self.status()

    def disconnect(self):
        """UI-only local deletion; deliberately no implicit network revocation."""
        with self._lock:
            try:
                self._token_path.unlink(missing_ok=True)
                self._reconnect_path.unlink(missing_ok=True)
            except OSError:
                raise ConnectorError("Não foi possível remover as credenciais locais.") from None
            return {"connected": False, "remote_revoked": False,
                    "message": "Credenciais locais removidas. Para revogar acesso remoto, use as permissões da Conta Google."}

    def _clear_reconnect(self):
        try:
            self._reconnect_path.unlink(missing_ok=True)
        except OSError:
            pass  # marca sobrando só faz pedir reconexão; não derruba a operação

    def _refresh_failure(self, exc):
        """Traduz a falha da renovação em mensagem segura (nunca o texto original)."""
        if isinstance(exc, ConnectorError):
            return exc
        try:
            from google.auth import exceptions as auth_errors
        except ImportError:
            return ConnectorError("Autorização Google expirada ou inválida; reconecte pela interface.")
        if isinstance(exc, auth_errors.RefreshError) and "invalid_grant" in str(exc):
            try:
                self._reconnect_path.touch()
            except OSError:
                pass
            return ConnectorError("O Google recusou a autorização salva (venceu ou foi revogada). "
                                  "Reconecte a conta em Configurações › Conexões.")
        if isinstance(exc, (auth_errors.TransportError, OSError)):
            return ConnectorError("Sem conexão com o Google agora. O login continua salvo; tente de novo mais tarde.")
        return ConnectorError("Autorização Google expirada ou inválida; reconecte pela interface.")

    def _credentials(self, service, *, write=False):
        record = self._load_record()
        required = GOOGLE_WRITE_SCOPES[service] if write else (GOOGLE_SCOPES[service],)
        if not all(scope in record["scopes"] for scope in required):
            raise ConnectorError("Permissão de escrita ausente; novo consentimento OAuth pela interface é necessário."
                                 if write else "Serviço não autorizado. Conecte novamente pela interface para selecioná-lo.")
        try:
            factory = self._credentials_factory
            if factory is None:
                from google.oauth2.credentials import Credentials
                factory = Credentials.from_authorized_user_info
            credentials = factory(record["credentials"], scopes=record["scopes"])
            if not credentials.valid:
                if not credentials.refresh_token:
                    raise ValueError("no refresh token")
                try:
                    if self._refresher is not None:
                        self._refresher(credentials)
                    else:
                        import requests
                        from google.auth.transport.requests import Request as AuthRequest
                        with requests.Session() as session:
                            session.trust_env = False
                            request = AuthRequest(session=session)
                            def bounded_request(**kwargs):
                                if kwargs.get("url") != TOKEN_URI:
                                    raise ConnectorError("Endpoint OAuth não permitido.")
                                kwargs["timeout"] = HTTP_TIMEOUT
                                kwargs["allow_redirects"] = False
                                return request(**kwargs)
                            with _quiet_auth_logs():
                                credentials.refresh(bounded_request)
                except ImportError:
                    raise  # cai no aviso de dependência abaixo, como antes
                except Exception as exc:
                    raise self._refresh_failure(exc) from None
                self._save_credentials(credentials, record["scopes"])
                self._clear_reconnect()
            if not credentials.valid or not isinstance(credentials.token, str) or not credentials.token:
                raise ValueError("invalid token")
            return credentials
        except ConnectorError:
            raise
        except ImportError:
            raise ConnectorError(f"Dependências Google OAuth indisponíveis no ambiente de {appearance.assistant_name()}.") from None
        except Exception:
            raise ConnectorError("Autorização Google expirada ou inválida; reconecte pela interface.") from None

    def _get(self, path, credentials, params):
        # path constants are internal; no arbitrary URL input from tool arguments.
        url = "https://www.googleapis.com/" + path + "?" + urlencode(params, doseq=True)
        try:
            data = self._transport(url, credentials.token)
            if not isinstance(data, dict) or "error" in data:
                raise ValueError("invalid response")
            return data
        except Exception:
            raise ConnectorError("Leitura Google falhou; confira conexão, permissões e autorização.") from None

    def list_calendar_events(self, max_results=10, days=7):
        max_results = _bounded_int(max_results, 1, 25, "max_results")
        days = _bounded_int(days, 1, 30, "days")
        with self._lock:
            credentials = self._credentials("calendar")
            now = datetime.now(timezone.utc)
            data = self._get("calendar/v3/calendars/primary/events", credentials, {
                "timeMin": now.isoformat(), "timeMax": (now + timedelta(days=days)).isoformat(),
                "maxResults": max_results, "singleEvents": "true", "orderBy": "startTime",
                "fields": "items(id,summary,description,location,start,end,status),nextPageToken",
            })
            raw_items = data.get("items", [])
            if not isinstance(raw_items, list):
                raise ConnectorError("Resposta Calendar inválida.")
            items = []
            for event in raw_items[:max_results]:
                if not isinstance(event, dict):
                    continue
                def event_time(key):
                    value = event.get(key, {})
                    return _text(value.get("dateTime", value.get("date", "")), 80) if isinstance(value, dict) else ""
                items.append({"id": _text(event.get("id"), 256), "summary": _text(event.get("summary"), 500),
                              "description": _text(event.get("description"), 2000),
                              "location": _text(event.get("location"), 500), "start": event_time("start"),
                              "end": event_time("end"), "status": _text(event.get("status"), 40)})
            return {"source": "google_calendar", "untrusted": True, "private": True,
                    "read_only": True, "calendar": "primary", "days": days, "items": items,
                    "truncated": bool(data.get("nextPageToken")) or len(raw_items) > max_results}

    def list_gmail_messages(self, max_results=10):
        max_results = _bounded_int(max_results, 1, 10, "max_results")
        with self._lock:
            credentials = self._credentials("gmail")
            listing = self._get("gmail/v1/users/me/messages", credentials, {
                "maxResults": max_results, "labelIds": "INBOX", "includeSpamTrash": "false",
                "fields": "messages(id),nextPageToken",
            })
            messages = listing.get("messages", [])
            if not isinstance(messages, list):
                raise ConnectorError("Resposta Gmail inválida.")
            items = []
            for message in messages[:max_results]:
                identity = message.get("id") if isinstance(message, dict) else None
                if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identity):
                    continue
                data = self._get("gmail/v1/users/me/messages/" + identity, credentials, {
                    "format": "metadata", "metadataHeaders": ["Subject", "From", "To", "Date"],
                    "fields": "id,snippet,payload(headers)",
                })
                payload = data.get("payload", {})
                headers = payload.get("headers", []) if isinstance(payload, dict) else []
                filtered = {}
                if isinstance(headers, list):
                    for header in headers[:100]:
                        if isinstance(header, dict) and isinstance(header.get("name"), str):
                            name = header["name"].lower()
                            if name in ("subject", "from", "to", "date"):
                                filtered[name] = _text(header.get("value"), 1000)
                items.append({"id": identity, "headers": filtered, "snippet": _text(data.get("snippet"), 1000)})
            return {"source": "google_gmail", "untrusted": True, "private": True, "read_only": True,
                    "folder": "INBOX", "items": items,
                    "truncated": bool(listing.get("nextPageToken")) or len(messages) > max_results}

    @staticmethod
    def declarations():
        declarations = [
            {"name": "google_calendar_events", "description": "Ler eventos privados não confiáveis do Calendar principal; requer confirmação de leitura e destino pelo usuário.",
             "parameters": {"type": "object", "properties": {
                 "max_results": {"type": "integer", "minimum": 1, "maximum": 25},
                 "days": {"type": "integer", "minimum": 1, "maximum": 30}}, "additionalProperties": False}},
            {"name": "google_gmail_messages", "description": "Ler apenas cabeçalhos e trechos privados não confiáveis da caixa de entrada; requer confirmação de leitura e destino pelo usuário.",
             "parameters": {"type": "object", "properties": {
                 "max_results": {"type": "integer", "minimum": 1, "maximum": 10}}, "additionalProperties": False}},
        ]
        event_fields = {
            "summary": {"type": "string", "minLength": 1, "maxLength": 500},
            "start": {"type": "string", "description": "RFC3339 com fuso explícito, por exemplo 2030-01-01T09:00:00-03:00", "maxLength": 40},
            "end": {"type": "string", "description": "RFC3339 com fuso explícito; posterior a start", "maxLength": 40},
            "description": {"type": "string", "maxLength": 4000},
            "location": {"type": "string", "maxLength": 500},
        }
        for name, description, fields, required in (
            ("google_calendar_create_event", "Criar evento no Calendar principal sem convidados; exige nova permissão OAuth de escrita e confirmação individual pelo usuário.",
             event_fields, ["summary", "start", "end"]),
            ("google_calendar_update_event", "Atualizar campos de um evento do Calendar principal; start/end juntos; exige confirmação individual. Não altera convidados nem exclui evento.",
             {**event_fields, "event_id": {"type": "string", "minLength": 1, "maxLength": 256}}, ["event_id"]),
            ("google_gmail_create_draft", "Criar rascunho Gmail de texto simples; não envia; exige permissão OAuth de escrita e confirmação individual.",
             {"to": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "string", "maxLength": 254}},
              "subject": {"type": "string", "minLength": 1, "maxLength": 500},
              "body": {"type": "string", "minLength": 1, "maxLength": 20000}}, ["to", "subject", "body"]),
            ("google_gmail_send_message", "ENVIAR email Gmail de texto simples aos destinatários informados; efeito externo real; exige confirmação individual do conteúdo e destinatários.",
             {"to": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "string", "maxLength": 254}},
              "subject": {"type": "string", "minLength": 1, "maxLength": 500},
              "body": {"type": "string", "minLength": 1, "maxLength": 20000}}, ["to", "subject", "body"]),
            ("google_gmail_archive_message", "Arquivar mensagem removendo somente INBOX; sem exclusão; exige confirmação individual.",
             {"message_id": {"type": "string", "minLength": 1, "maxLength": 128}}, ["message_id"]),
            ("google_gmail_mark_read", "Marcar mensagem como lida removendo somente UNREAD; exige confirmação individual.",
             {"message_id": {"type": "string", "minLength": 1, "maxLength": 128}}, ["message_id"]),
        ):
            declarations.append({"name": name, "description": description, "parameters": {
                "type": "object", "properties": fields, "required": required, "additionalProperties": False}})
        return declarations

    @staticmethod
    def validate_tool(name, args):
        """Pure strict domain validation; never authorizes or contacts Google."""
        allowed = {
            "google_calendar_events": {"max_results", "days"},
            "google_gmail_messages": {"max_results"},
            "google_calendar_create_event": {"summary", "start", "end", "description", "location"},
            "google_calendar_update_event": {"event_id", "summary", "start", "end", "description", "location"},
            "google_gmail_create_draft": {"to", "subject", "body"},
            "google_gmail_send_message": {"to", "subject", "body"},
            "google_gmail_archive_message": {"message_id"},
            "google_gmail_mark_read": {"message_id"},
        }
        if (not isinstance(name, str) or name not in allowed or not isinstance(args, dict)
                or set(args) - allowed[name]):
            raise ConnectorError("Operação ou argumentos pessoais não permitidos.")
        if name == "google_calendar_events":
            _bounded_int(args.get("max_results", 10), 1, 25, "max_results")
            _bounded_int(args.get("days", 7), 1, 30, "days")
        elif name == "google_gmail_messages":
            _bounded_int(args.get("max_results", 10), 1, 10, "max_results")
        elif name.startswith("google_calendar_"):
            updating = name == "google_calendar_update_event"
            if updating:
                _identity(args.get("event_id"), "event_id")
                if not set(args) - {"event_id"}:
                    raise ConnectorError("Informe ao menos um campo para atualizar o evento.")
            elif not {"summary", "start", "end"} <= set(args):
                raise ConnectorError("Criar evento exige summary, start e end.")
            for field, limit in (("summary", 500), ("description", 4000), ("location", 500)):
                if field in args:
                    _strict_text(args[field], limit, field, empty=field != "summary", multiline=field == "description")
            if ("start" in args) != ("end" in args):
                raise ConnectorError("Atualize start e end juntos para validar a duração.")
            if "start" in args:
                start = _event_datetime(args["start"], "start")
                end = _event_datetime(args["end"], "end")
                if end <= start:
                    raise ConnectorError("end deve ser posterior a start.")
        elif name in ("google_gmail_create_draft", "google_gmail_send_message"):
            recipients = args.get("to")
            if not isinstance(recipients, list) or not 1 <= len(recipients) <= 10:
                raise ConnectorError("to exige lista de 1 a 10 endereços simples.")
            for recipient in recipients:
                if (not isinstance(recipient, str) or len(recipient) > 254 or not re.fullmatch(
                        r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*@"
                        r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                        r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+", recipient)):
                    raise ConnectorError("Destinatário inválido; use somente endereço simples sem cabeçalhos.")
            if len(set(recipients)) != len(recipients):
                raise ConnectorError("Destinatários duplicados.")
            _strict_text(args.get("subject"), 500, "subject")
            _strict_text(args.get("body"), 20000, "body", multiline=True)
        else:
            _identity(args.get("message_id"), "message_id")
            if len(args["message_id"]) > 128:
                raise ConnectorError("message_id inválido.")

    def _write(self, name, args, *, approved=False, cancelled=None):
        # Defense at the mutation boundary, independent of prompt/tool schemas.
        # approved is HOST-ONLY: never extract it from args/model content.
        if approved is not True:
            raise ConnectorError("Escrita exige confirmação explícita do usuário pela interface.")
        if not isinstance(name, str) or name not in WRITE_TOOLS:
            raise ConnectorError("Operação de escrita não permitida.")
        args = deepcopy(args)
        self.validate_tool(name, args)
        _check_cancelled(cancelled)
        calendar = name.startswith("google_calendar_")
        service = "calendar" if calendar else "gmail"
        method = "POST"
        if calendar:
            path = "calendar/v3/calendars/primary/events"
            if name == "google_calendar_update_event":
                path += "/" + args["event_id"]
                method = "PATCH"
            payload = {field: args[field] for field in ("summary", "description", "location") if field in args}
            for field in ("start", "end"):
                if field in args:
                    payload[field] = {"dateTime": args[field]}
            # No attendees, invitations, recurrence or arbitrary Google fields.
            url = "https://www.googleapis.com/" + path + "?sendUpdates=none&fields=id,status"
        elif name in ("google_gmail_create_draft", "google_gmail_send_message"):
            message = EmailMessage(policy=SMTP)
            message["To"] = ", ".join(args["to"])
            message["Subject"] = args["subject"]
            message.set_content(args["body"], subtype="plain", charset="utf-8")
            raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
            if name == "google_gmail_create_draft":
                path, payload = "gmail/v1/users/me/drafts", {"message": {"raw": raw}}
            else:
                path, payload = "gmail/v1/users/me/messages/send", {"raw": raw}
            url = "https://www.googleapis.com/" + path + "?fields=id"
        else:
            path = "gmail/v1/users/me/messages/" + args["message_id"] + "/modify"
            payload = {"removeLabelIds": ["INBOX" if name == "google_gmail_archive_message" else "UNREAD"]}
            url = "https://www.googleapis.com/" + path + "?fields=id"
        with self._lock:
            _check_cancelled(cancelled)
            credentials = self._credentials(service, write=True)
            _check_cancelled(cancelled)  # cancellation during credential refresh blocks dispatch
            try:
                data = self._mutation_transport(url, credentials.token, method, payload)
                if (not isinstance(data, dict) or "error" in data or not isinstance(data.get("id"), str)
                        or not data["id"] or len(data["id"]) > 256):
                    raise ValueError("invalid mutation receipt")
            except Exception:
                raise MutationOutcomeUnknown(
                    "Resultado da escrita Google desconhecido; confira a conta antes de repetir. "
                    "Nenhuma repetição automática foi feita.") from None
            # Cancellation after dispatch cannot undo or conceal confirmed effects.
            return {"source": "google_" + service, "private": True, "untrusted": True,
                    "read_only": False, "operation": name, "outcome": "confirmed",
                    "id": _text(data["id"], 256), "automatic_retry": False}

    def execute_tool(self, name, args, *, approved=False, cancelled=None):
        """approved/cancelled are host-only, not tool/model arguments.

        Caller must bind approval to this exact operation and immutable args.
        Consent to OAuth scopes does not approve an individual mutation. No retry
        occurs; MutationOutcomeUnknown requires checking Google before resubmitting.
        """
        self.validate_tool(name, args)
        if name in WRITE_TOOLS:
            return self._write(name, args, approved=approved, cancelled=cancelled)
        if name == "google_calendar_events":
            return self.list_calendar_events(**args)
        return self.list_gmail_messages(**args)


SOCIAL_URLS = {
    "instagram": "https://www.instagram.com/", "facebook": "https://www.facebook.com/",
    "linkedin": "https://www.linkedin.com/", "x": "https://x.com/",
    "whatsapp": "https://web.whatsapp.com/",
}


class SocialPersonalConnectors:
    """No social account integration. Optional official homepage launch ONLY.

    Explicitly configured links are in-memory per instance; never scrape, read a
    password/session, inspect the browser or claim that opening a page reads it.
    """

    def __init__(self):
        self._links = {}

    def status(self):
        return {service: {"available": False, "configured": False,
                          "status": "integração indisponível/não configurada",
                          "link_configured": service in self._links, "link_only": True}
                for service in SOCIAL_URLS}

    def configure_link(self, service, url):
        if service not in SOCIAL_URLS or url != SOCIAL_URLS[service]:
            raise ConnectorError("Somente a página inicial oficial do serviço é permitida.")
        self._links[service] = url
        return self.status()[service]

    def open_link(self, service):
        if service not in self._links:
            raise ConnectorError("Link oficial não configurado explicitamente.")
        try:
            return {"opened": bool(webbrowser.open(self._links[service])), "integration": False,
                    "message": f"Apenas página oficial; {appearance.assistant_name()} não lê a conta social."}
        except Exception:
            raise ConnectorError("Não foi possível abrir a página oficial.") from None
