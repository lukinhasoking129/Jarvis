"""Opt-in, local-private conversation checkpoints, never provider resumption.

The host must disclose that enabled=True stores conversation text on this device
in plaintext (not DPAPI/encrypted). No credential discovery, audio/image storage,
network, model invocation, tool execution or automatic restore occurs here. The
host supplies an authorized appdata directory, not a path from model arguments.
Hashes detect accidental corruption, not adversarial tampering. Text can itself
contain private information: this is not a universal secret/PII detector.

Load returns portable historical messages only. Rebuild the current system prompt
and do not replay tool calls/results. Even an explicitly approved migration is
history transfer, not reuse of a Gemini handle or a restored authorization grant.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import threading

from reasoning_filter import strip_reasoning

SCHEMA_VERSION = 1
DATABASE_FILE = "conversation-checkpoints.sqlite3"
MAX_CHECKPOINT_BYTES = 512 * 1024
MAX_MESSAGES = 256
MAX_TEXT_CHARS = 32000
MAX_SESSIONS = 50
MAX_DATABASE_BYTES = 40 * 1024 * 1024
_SECRET_KEYS = frozenset({
    "token", "access_token", "refresh_token", "id_token", "api_key", "apikey",
    "authorization", "password", "client_secret", "secret", "cookie", "cookies",
    "audio", "images", "image", "raw_audio", "audio_data", "image_data",
    "reasoning", "reasoning_content", "thinking", "analysis", "resumption_handle",
})
_METADATA_KEYS = frozenset({"session_id", "route", "provider", "privacy_domain", "security_snapshot"})


class ContinuityError(RuntimeError):
    """Sanitized local error; never interpolate conversation/credential values."""


class ContinuityConsentRequired(ContinuityError):
    """Current route/policy/privacy differs; host confirmation is required."""


def _label(value, maximum=128):
    if (not isinstance(value, str) or not 1 <= len(value) <= maximum
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/@-]*", value)):
        raise ContinuityError("Identificador de continuidade inválido.")
    return value


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":"))


def _tree(value, *, redact=True, depth=0, budget=None):
    if budget is None:
        budget = [8192]
    budget[0] -= 1
    if depth > 16 or budget[0] < 0:
        raise ContinuityError("Checkpoint excede limites estruturais.")
    if isinstance(value, dict):
        if len(value) > 256 or any(not isinstance(key, str) or len(key) > 128 for key in value):
            raise ContinuityError("Objeto de checkpoint inválido.")
        return {key: ("[omitido]" if redact and key.lower().replace("-", "_") in _SECRET_KEYS
                      else _tree(item, redact=redact, depth=depth + 1, budget=budget))
                for key, item in value.items()}
    if isinstance(value, list):
        if len(value) > 512:
            raise ContinuityError("Lista de checkpoint excede limite.")
        return [_tree(item, redact=redact, depth=depth + 1, budget=budget) for item in value]
    if isinstance(value, str):
        if len(value) > MAX_TEXT_CHARS or any(0xd800 <= ord(c) <= 0xdfff for c in value):
            raise ContinuityError("Texto de checkpoint excede limite ou é inválido.")
        return value
    if value is None or type(value) in (bool, int):
        if type(value) is int and value.bit_length() > 64:
            raise ContinuityError("Número de checkpoint excede limite.")
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise ContinuityError("Checkpoint aceita somente valores JSON limitados, sem dados binários.")


def _metadata(metadata):
    if not isinstance(metadata, dict) or set(metadata) != _METADATA_KEYS:
        raise ContinuityError("Metadados exigem session_id, route, provider, privacy_domain e security_snapshot.")
    result = {key: _label(metadata[key]) for key in _METADATA_KEYS - {"security_snapshot"}}
    snapshot = metadata["security_snapshot"]
    if not isinstance(snapshot, dict) or not snapshot:
        raise ContinuityError("Snapshot de segurança explícito é obrigatório.")
    result["security_snapshot"] = _tree(snapshot)
    if len(_json(result["security_snapshot"]).encode("utf-8")) > 16384:
        raise ContinuityError("Snapshot de segurança excede limite.")
    # Silently redacting policy would make distinct policies compare equal.
    if result["security_snapshot"] != snapshot:
        raise ContinuityError("Snapshot de segurança não pode conter credenciais ou conteúdo privado.")
    return result


def _portable_history(history):
    if not isinstance(history, (list, tuple)) or len(history) > MAX_MESSAGES:
        raise ContinuityError("Histórico deve ser uma lista limitada de mensagens.")
    output = []
    pending = []
    for source in history:
        if isinstance(source, dict):
            get = source.get
            if set(source) - {"role", "text", "tool_calls", "tool_results", "images", "audio", "meta"}:
                raise ContinuityError("Mensagem possui campos não portáveis.")
        elif all(hasattr(source, key) for key in ("role", "text", "tool_calls", "tool_results")):
            get = lambda key, default=None: getattr(source, key, default)
        else:
            raise ContinuityError("Mensagem não portável.")
        role = get("role")
        if role == "system":
            continue  # The host must rebuild the current policy/system prompt.
        if role not in ("user", "model", "tool"):
            raise ContinuityError("Papel de mensagem não suportado.")
        text = get("text")
        if text is not None:
            text = _tree(text)
            if not isinstance(text, str):
                raise ContinuityError("Texto de mensagem inválido.")
            if role == "model":
                text = strip_reasoning(text)
        calls, results = get("tool_calls"), get("tool_results")
        if calls is not None and (role != "model" or not isinstance(calls, list) or not 1 <= len(calls) <= 32):
            raise ContinuityError("Chamadas históricas de ferramenta inválidas.")
        if results is not None and (role != "tool" or not isinstance(results, list) or not 1 <= len(results) <= 32):
            raise ContinuityError("Resultados históricos de ferramenta inválidos.")
        if pending and role != "tool":
            raise ContinuityError("Checkpoint não pode conter chamadas de ferramenta sem resultado.")
        message = {"role": role, "text": text}
        for field, entries in (("tool_calls", calls), ("tool_results", results)):
            if entries is None:
                continue
            cleaned = []
            for entry in entries:
                value_key = "args" if field == "tool_calls" else "result"
                if (not isinstance(entry, dict) or set(entry) - {"id", "name", value_key}
                        or not {"name", value_key} <= set(entry)):
                    raise ContinuityError("Estrutura histórica de ferramenta inválida.")
                name = _label(entry["name"])
                identity = _label(entry["id"]) if "id" in entry else None
                if value_key == "args" and not isinstance(entry[value_key], dict):
                    raise ContinuityError("Argumentos históricos devem ser objeto JSON.")
                item = {"name": name, value_key: _tree(entry[value_key])}
                if identity is not None:
                    item["id"] = identity
                key = (identity, name)
                if field == "tool_calls":
                    if key in pending or (identity is not None and any(p[0] == identity for p in pending)):
                        raise ContinuityError("ID de chamada histórica duplicado.")
                    pending.append(key)
                elif key not in pending:
                    raise ContinuityError("Resultado histórico não corresponde a uma chamada.")
                else:
                    pending.remove(key)
                cleaned.append(item)
            message[field] = cleaned
        if role == "tool" and results is None:
            raise ContinuityError("Mensagem tool exige resultados correspondentes.")
        output.append(message)
    if pending:
        raise ContinuityError("Checkpoint não pode conter chamadas de ferramenta sem resultado.")
    if not output:
        raise ContinuityError("Histórico portátil vazio.")
    return output


class SessionContinuityStore:
    """Explicit local text persistence; construction never touches the filesystem.

    enabled must be exactly True, after human opt-in to local-private plaintext
    storage. Approval flags on load are host-only and must never come from models.
    Separate instances/processes use SQLite transactions; all failures are sanitized.
    """

    def __init__(self, base_dir, *, enabled=False):
        self._base_dir = Path(base_dir).absolute()
        self._path = self._base_dir / DATABASE_FILE
        self._enabled = enabled is True
        self._lock = threading.RLock()

    @contextmanager
    def _connection(self, *, create=False):
        if not self._enabled:
            raise ContinuityError("Persistência de conversa desativada; requer opt-in humano explícito.")
        with self._lock:
            connection = None
            try:
                if self._base_dir.is_symlink() or self._path.is_symlink():
                    raise ContinuityError("Diretório de continuidade não pode ser link simbólico.")
                if not self._path.exists() and not create:
                    yield None
                    return
                if self._path.exists() and self._path.stat().st_size > MAX_DATABASE_BYTES:
                    raise ContinuityError("Banco de continuidade excede limite local.")
                if create:
                    self._base_dir.mkdir(parents=True, exist_ok=True)
                connection = sqlite3.connect(self._path, timeout=5)
                connection.execute("PRAGMA trusted_schema=OFF")
                connection.execute("PRAGMA secure_delete=ON")
                connection.execute("PRAGMA journal_mode=DELETE")
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("CREATE TABLE IF NOT EXISTS checkpoints (session_id TEXT PRIMARY KEY, updated_at TEXT NOT NULL, payload BLOB NOT NULL, sha256 TEXT NOT NULL)")
                yield connection
                connection.commit()
            except ContinuityError:
                if connection is not None:
                    connection.rollback()
                raise
            except Exception:
                if connection is not None:
                    connection.rollback()
                raise ContinuityError("Não foi possível ler/gravar o checkpoint local; nenhum conteúdo foi restaurado.") from None
            finally:
                if connection is not None:
                    connection.close()

    @staticmethod
    def _decode(row):
        raw, digest = row
        if (not isinstance(raw, bytes) or len(raw) > MAX_CHECKPOINT_BYTES
                or not isinstance(digest, str) or hashlib.sha256(raw).hexdigest() != digest):
            raise ContinuityError("Checkpoint corrompido ou excede limite.")
        try:
            data = json.loads(raw)
            if (not isinstance(data, dict) or set(data) != {"version", "metadata", "history", "updated_at"}
                    or type(data["version"]) is not int or data["version"] != SCHEMA_VERSION):
                raise ValueError("schema")
            metadata = _metadata(data["metadata"])
            history = _portable_history(data["history"])
            if metadata != data["metadata"] or history != data["history"]:
                raise ValueError("noncanonical")
            stamp = data["updated_at"]
            if not isinstance(stamp, str) or len(stamp) > 40 or datetime.fromisoformat(stamp).tzinfo is None:
                raise ValueError("timestamp")
            return data
        except Exception:
            raise ContinuityError("Esquema de checkpoint inválido; histórico não restaurado.") from None

    @staticmethod
    def _summary(data):
        return {"session_id": data["metadata"]["session_id"], "metadata": data["metadata"],
                "updated_at": data["updated_at"], "message_count": len(data["history"]),
                "local_private": True, "encrypted": False, "history_only": True}

    def checkpoint(self, history, metadata):
        """Atomically replace one complete portable checkpoint; no auto eviction."""
        metadata = _metadata(metadata)
        data = {"version": SCHEMA_VERSION, "metadata": metadata, "history": _portable_history(history),
                "updated_at": datetime.now(timezone.utc).isoformat()}
        raw = _json(data).encode("utf-8")
        if len(raw) > MAX_CHECKPOINT_BYTES:
            raise ContinuityError("Checkpoint excede limite serializado; nada foi gravado.")
        with self._connection(create=True) as connection:
            identity = metadata["session_id"]
            exists = connection.execute("SELECT 1 FROM checkpoints WHERE session_id=?", (identity,)).fetchone()
            if not exists and connection.execute("SELECT count(*) FROM checkpoints").fetchone()[0] >= MAX_SESSIONS:
                raise ContinuityError("Limite de sessões persistidas atingido; exclua uma sessão explicitamente.")
            connection.execute("INSERT OR REPLACE INTO checkpoints VALUES(?,?,?,?)",
                               (identity, data["updated_at"], raw, hashlib.sha256(raw).hexdigest()))
        return self._summary(data)

    def load(self, session_id, *, current_metadata, migration_approved=False, remote_transfer_approved=False):
        """Return history only; mismatched route/policy or privacy needs HOST consent.

        Cross-privacy transfer needs BOTH strict approvals, including local->remote.
        The host must use a new provider conversation and never replay saved tools.
        """
        session_id = _label(session_id)
        current = _metadata(current_metadata)
        with self._connection() as connection:
            row = None if connection is None else connection.execute(
                "SELECT payload,sha256 FROM checkpoints WHERE session_id=?", (session_id,)).fetchone()
            if row is None:
                raise ContinuityError("Checkpoint local não encontrado.")
            data = self._decode(row)
        old = data["metadata"]
        if old["session_id"] != session_id:
            raise ContinuityError("Identidade de checkpoint inválida.")
        changed = any(old[key] != current[key] for key in ("route", "provider", "privacy_domain", "security_snapshot"))
        if changed and migration_approved is not True:
            raise ContinuityConsentRequired("Rota, provedor ou política mudou; migração do histórico exige aprovação humana explícita.")
        if old["privacy_domain"] != current["privacy_domain"] and remote_transfer_approved is not True:
            raise ContinuityConsentRequired("Transferência entre domínios de privacidade exige consentimento humano separado.")
        return {**self._summary(data), "history": data["history"], "current_metadata": current,
                "migration": changed, "tools_replayed": False, "provider_resumption": False}

    def list_sessions(self):
        """Bounded validated summaries, never message text or tool arguments."""
        with self._connection() as connection:
            if connection is None:
                return []
            rows = connection.execute("SELECT session_id,payload,sha256 FROM checkpoints ORDER BY updated_at DESC LIMIT ?",
                                      (MAX_SESSIONS + 1,)).fetchall()
            if len(rows) > MAX_SESSIONS:
                raise ContinuityError("Banco contém sessões além do limite.")
            output = []
            for identity, raw, digest in rows:
                data = self._decode((raw, digest))
                if data["metadata"]["session_id"] != identity:
                    raise ContinuityError("Identidade de checkpoint inválida.")
                output.append(self._summary(data))
            return output

    def delete(self, session_id):
        """Delete one local row; no cloud deletion or secure-erasure guarantee."""
        session_id = _label(session_id)
        with self._connection() as connection:
            count = 0 if connection is None else connection.execute(
                "DELETE FROM checkpoints WHERE session_id=?", (session_id,)).rowcount
        return {"session_id": session_id, "deleted": bool(count), "remote_deleted": False,
                "secure_erasure_guaranteed": False}
