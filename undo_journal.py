"""Host-approved, bounded local file commands with durable undo receipts.

The host MUST own the journal directory (ACLs are the host's responsibility),
configure explicit trusted local roots, and supply approval out of band. Empty
roots authorize NOTHING. Settings roots are separate and only host write_bytes /
write_json(settings=True) can reach them; they are not exposed by tool schemas.

SQLite FULL-synchronous transactions store bounded before/after bytes AND an
intent before touching files. FS and SQLite are NOT one atomic transaction.
Reopen reconciles unfinished forward/undo intents against existence + SHA-256:
exact before/after means not-applied/applied; anything else becomes ambiguous.
Ambiguous receipts block all further mutations until a human resolves them
outside this service. Recovery never replays a filesystem operation. Backups
remain in SQLite, including bytes removed when undoing a managed creation.
An OS crash may leave a .jarvis-undo-* staging file in the approved parent;
it is never treated as a receipt or automatically replayed/deleted on restart.

This is not an OS sandbox or a filesystem compare-and-swap primitive. Repeated
lstat/fstat, link checks and hash preconditions reject observed races, but an
adversary able to change directory entries during a syscall can race portable
path APIs. Use host-owned roots, not directories concurrently writable by
untrusted processes. No directory operations, shell, remote paths, arbitrary
delete, cross-volume move, metadata/ACL restoration or automatic retry.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import threading
import time
import uuid

from operation_guard import checkpoint


class JournalError(ValueError):
    """Rejected command or conflicting current filesystem state."""


def declarations() -> list[dict]:
    def tool(name, description, properties=None, required=()):
        schema = {"type": "object", "properties": properties or {},
                  "additionalProperties": False}
        if required:
            schema["required"] = list(required)
        return {"name": name, "description": description, "parameters": schema}
    path = {"type": "string"}
    text = {"path": path, "text": {"type": "string"}}
    return [
        tool("file_create", "Criar arquivo UTF-8 local após confirmação humana; gera recibo reversível.", text, ("path", "text")),
        tool("file_write", "Substituir arquivo UTF-8 existente após confirmação humana; guarda backup limitado.", text, ("path", "text")),
        tool("file_move", "Mover/renomear arquivo local sem sobrescrever destino, após confirmação humana.",
             {"source": path, "destination": path}, ("source", "destination")),
        tool("file_rename", "Renomear arquivo por caminhos completos após confirmação humana, sem sobrescrever.",
             {"source": path, "destination": path}, ("source", "destination")),
        tool("undo_list", "Listar recibos locais (sem conteúdo dos backups).", {"limit": {"type": "integer"}}),
        tool("undo_latest", "Consultar último recibo reversível, sem executar undo."),
        tool("undo_apply", "Após confirmação humana, desfazer recibo se existência e SHA ainda conferirem.",
             {"receipt_id": {"type": "string"}}, ("receipt_id",)),
    ]


def _lexical(value) -> Path:
    if not isinstance(value, (str, Path)):
        raise JournalError("Expected an explicit absolute local path")
    raw = str(value)
    path = Path(raw)
    if (not raw or len(raw) > 2048 or not path.is_absolute()
            or raw.startswith(("\\\\", "//")) or any(ord(c) < 32 for c in raw)
            or ":" in raw[len(path.anchor):] or (os.name != "nt" and "\\" in raw)):
        raise JournalError("Invalid local path (UNC/device/ADS/relative paths forbidden)")
    parts = re.split(r"[/\\]", raw[len(path.anchor):])
    reserved = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)
    if any(p in {".", ".."} or p.endswith((" ", ".")) or reserved.match(p)
           or any(c in p for c in '<>"|?*') for p in parts if p):
        raise JournalError("Traversal, device names and ambiguous path components forbidden")
    return path


def _no_links(path: Path, *, missing=False):
    """Inspect every ancestor without resolve() following an unsafe link first."""
    for part in reversed((path, *path.parents)):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if missing and part == path:
                return None
            raise JournalError("Parent directory must already exist") from None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise JournalError("Symlink/reparse paths forbidden")
        if part != path and not stat.S_ISDIR(info.st_mode):
            raise JournalError("Parent is not a directory")
    return info


def _inside(path, root):
    return path == root or root in path.parents


def _sha(data):
    return hashlib.sha256(data).hexdigest()


class UndoJournal:
    """Single-owner journal; public mutators require approved is True, not truthy."""

    def __init__(self, journal_dir, *, roots=(), settings_roots=(),
                 max_bytes=1024 * 1024, max_journal_bytes=64 * 1024 * 1024,
                 max_entries=1000):
        for value, upper in ((max_bytes, 16 * 1024 * 1024),
                             (max_journal_bytes, 512 * 1024 * 1024), (max_entries, 10000)):
            if type(value) is not int or not 1 <= value <= upper:
                raise JournalError("Invalid configured bound")
        self.max_bytes, self.max_journal_bytes, self.max_entries = max_bytes, max_journal_bytes, max_entries
        self._mutex = threading.RLock()
        self._db = self._lock_fd = None
        self.directory = _lexical(journal_dir)
        _no_links(self.directory, missing=True)
        self.directory = self.directory.resolve(strict=False)
        self.roots = self._roots(roots)
        self.settings_roots = self._roots(settings_roots)
        for root in self.roots + self.settings_roots:
            if _inside(self.directory, root) or _inside(root, self.directory):
                raise JournalError("Private journal must be disjoint from all authorized roots")
        if any(_inside(a, b) or _inside(b, a) for a in self.roots for b in self.settings_roots):
            raise JournalError("Settings roots must be separate from tool-accessible roots")
        info = _no_links(self.directory, missing=True)
        if info is None:
            self.directory.mkdir(mode=0o700)
        elif not stat.S_ISDIR(info.st_mode):
            raise JournalError("Journal path must be a private directory")
        try:
            self._check_private()
            self._lock_fd = os.open(self.directory / "owner.lock", os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            if os.name == "nt":
                import msvcrt
                # A persistent byte makes the lock portable across Windows versions.
                if os.fstat(self._lock_fd).st_size == 0:
                    os.write(self._lock_fd, b"0")
                os.lseek(self._lock_fd, 0, os.SEEK_SET)
                msvcrt.locking(self._lock_fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._check_private()
            self._db = sqlite3.connect(self.directory / "journal.sqlite3", check_same_thread=False)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA synchronous=FULL")
            self._db.execute("PRAGMA journal_mode=DELETE")
            self._db.execute("CREATE TABLE IF NOT EXISTS receipts (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                             "id TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, "
                             "paths TEXT NOT NULL, before_state TEXT NOT NULL, after_state TEXT NOT NULL, "
                             "before_bytes BLOB, after_bytes BLOB, settings INTEGER NOT NULL, created REAL NOT NULL)")
            self._db.commit()
            self._reconcile()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _roots(values):
        if not isinstance(values, (list, tuple)):
            raise JournalError("Roots must be an explicit list/tuple")
        result = []
        for value in values:
            path = _lexical(value)
            if not stat.S_ISDIR(_no_links(path).st_mode):
                raise JournalError("Authorized root must exist and be a directory")
            result.append(path.resolve(strict=True))
        return tuple(result)

    def _check_private(self):
        if not stat.S_ISDIR(_no_links(self.directory).st_mode):
            raise JournalError("Private journal directory changed")
        allowed = {"owner.lock", "journal.sqlite3", "journal.sqlite3-journal"}
        for child in self.directory.iterdir():
            info = _no_links(child)
            if child.name not in allowed or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise JournalError("Private journal contains unsafe or unexpected entries")

    def _path(self, value, settings=False):
        path = _lexical(value)
        info = _no_links(path, missing=True)
        path = path.resolve(strict=False)
        roots = self.settings_roots if settings else self.roots
        if not any(path != root and _inside(path, root) for root in roots):
            raise JournalError("Path is outside explicitly authorized roots")
        if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise JournalError("Only regular files without hardlinks are supported")
        return path

    def _read_bytes(self, path):
        info = _no_links(path, missing=True)
        if info is None:
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > self.max_bytes:
            raise JournalError("File is not a single-link regular file within byte limit")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or opened.st_nlink != 1:
                raise JournalError("File identity changed while opening")
            data = stream.read(self.max_bytes + 1)
            ended = os.fstat(stream.fileno())
        current = _no_links(path)
        if (len(data) > self.max_bytes or (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
                != (ended.st_dev, ended.st_ino, ended.st_size, ended.st_mtime_ns)
                or (current.st_dev, current.st_ino, current.st_nlink) != (opened.st_dev, opened.st_ino, 1)):
            raise JournalError("File changed during bounded snapshot")
        return data

    def _state(self, paths, settings=False):
        result = []
        for name in paths:
            data = self._read_bytes(self._path(name, settings))
            result.append(None if data is None else _sha(data))
        return result

    def _require(self, paths, expected, settings=False):
        if self._state(paths, settings) != expected:
            raise JournalError("Conflict: file existence or SHA-256 changed; nothing overwritten")

    def _set_status(self, identifier, status):
        with self._db:
            self._db.execute("UPDATE receipts SET status=? WHERE id=?", (status, identifier))

    def _reconcile_row(self, row):
        forward = row["status"] == "intent"
        before, after = json.loads(row["before_state"]), json.loads(row["after_state"])
        try:
            current = self._state(json.loads(row["paths"]), bool(row["settings"]))
            if before == after:  # No-op commands are rejected; corruption is ambiguous.
                status = "ambiguous"
            elif current == after:
                status = "applied"
            elif current == before:
                status = "not_applied" if forward else "undone"
            else:
                status = "ambiguous"
        except (OSError, ValueError):
            status = "ambiguous"
        self._set_status(row["id"], status)

    def _reconcile(self):
        for row in self._db.execute("SELECT * FROM receipts WHERE status IN ('intent','undo_intent')").fetchall():
            self._reconcile_row(row)

    def _ready(self, approved):
        if approved is not True:
            raise JournalError("Explicit host human approval required")
        if self._db is None:
            raise JournalError("Journal is closed")
        self._check_private()
        if self._db.execute("SELECT 1 FROM receipts WHERE status IN ('intent','undo_intent','ambiguous') LIMIT 1").fetchone():
            raise JournalError("Unresolved journal outcome; manual inspection required")
        checkpoint()

    def _intent(self, kind, paths, before, after, old, new, settings):
        count, size = self._db.execute("SELECT COUNT(*), COALESCE(SUM(COALESCE(length(before_bytes),0)+COALESCE(length(after_bytes),0)),0) FROM receipts").fetchone()
        if count >= self.max_entries or size + len(old or b"") + len(new or b"") > self.max_journal_bytes:
            raise JournalError("Journal backup quota reached; no mutation performed")
        identifier = uuid.uuid4().hex
        with self._db:
            self._db.execute("INSERT INTO receipts(id,kind,status,paths,before_state,after_state,before_bytes,after_bytes,settings,created) VALUES(?,?,'intent',?,?,?,?,?,?,?)",
                             (identifier, kind, json.dumps(paths), json.dumps(before), json.dumps(after), old, new, int(settings), time.time()))
        return identifier

    @staticmethod
    def _sync_directory(path):
        if os.name != "nt":
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def _publish(self, path, data, expected, *, settings=False):
        """Stage+fsync replacement; existence/hash rechecked immediately before effect."""
        fd, temporary = tempfile.mkstemp(prefix=".jarvis-undo-", dir=path.parent)
        temporary = Path(temporary)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            self._require([str(path)], [expected], settings)
            checkpoint()
            if expected is None:
                # Windows rename fails rather than clobbers an existing target.
                # POSIX exclusive creation is streamed, so crash partials reconcile ambiguous.
                if os.name == "nt":
                    os.rename(temporary, path)
                else:
                    out = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
                    with os.fdopen(out, "wb") as stream:
                        stream.write(data)
                        stream.flush()
                        os.fsync(stream.fileno())
            else:
                os.replace(temporary, path)
            self._sync_directory(path.parent)
        finally:
            # Only our freshly-created staging path, never a caller-selected deletion.
            if temporary.exists():
                temporary.unlink()

    def _perform(self, identifier, action, paths, after, settings):
        try:
            action()
            self._require(paths, after, settings)
            self._set_status(identifier, "applied")
        except BaseException:
            # Record what is observable, never replay. A killed process reaches this on reopen.
            row = self._db.execute("SELECT * FROM receipts WHERE id=?", (identifier,)).fetchone()
            self._reconcile_row(row)
            raise
        return self.receipt(identifier)

    def write_bytes(self, path, data, *, approved=False, create=False, settings=False):
        with self._mutex:
            self._ready(approved)
            if type(create) is not bool or type(settings) is not bool or not isinstance(data, bytes) or len(data) > self.max_bytes:
                raise JournalError("Expected bounded bytes and boolean modes")
            target = self._path(path, settings)
            old = self._read_bytes(target)
            if create != (old is None):
                raise JournalError("Create requires absence; write requires an existing file")
            if old == data:
                raise JournalError("No-op write rejected (no receipt necessary)")
            paths, before, after = [str(target)], [None if old is None else _sha(old)], [_sha(data)]
            identifier = self._intent("settings" if settings else ("create" if create else "write"), paths, before, after, old, data, settings)
            return self._perform(identifier, lambda: self._publish(target, data, before[0], settings=settings), paths, after, settings)

    def write_json(self, path, value, *, approved=False, create=False, settings=True):
        # Serialization has no disk effects; NaN is deliberately not accepted as JSON.
        data = (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
        return self.write_bytes(path, data, approved=approved, create=create, settings=settings)

    def create(self, path, text, *, approved=False):
        return self._text(path, text, approved, True)

    def write(self, path, text, *, approved=False):
        return self._text(path, text, approved, False)

    def _text(self, path, text, approved, create):
        if not isinstance(text, str) or len(text) > self.max_bytes:
            raise JournalError("Expected bounded UTF-8 text")
        return self.write_bytes(path, text.encode("utf-8"), approved=approved, create=create)

    def _move(self, source, destination, expected, settings=False):
        self._require([str(source), str(destination)], [expected, None], settings)
        if source.stat().st_dev != destination.parent.stat().st_dev:
            raise JournalError("Cross-volume move is not supported")
        checkpoint()
        if os.name == "nt":
            os.rename(source, destination)  # Windows guarantees no overwrite.
        else:
            # No portable POSIX no-replace rename; fail closed rather than clobber.
            raise JournalError("No-overwrite move is supported only on Windows")
        self._sync_directory(source.parent)
        if source.parent != destination.parent:
            self._sync_directory(destination.parent)

    def move(self, source, destination, *, approved=False):
        with self._mutex:
            self._ready(approved)
            src, dst = self._path(source), self._path(destination)
            if src == dst:
                raise JournalError("Source and destination must differ")
            old = self._read_bytes(src)
            if old is None:
                raise JournalError("Source must exist")
            paths, before, after = [str(src), str(dst)], [_sha(old), None], [None, _sha(old)]
            self._require(paths, before)
            if os.name != "nt" or src.stat().st_dev != dst.parent.stat().st_dev:
                raise JournalError("Same-volume Windows no-overwrite move required")
            identifier = self._intent("move", paths, before, after, old, None, False)
            return self._perform(identifier, lambda: self._move(src, dst, before[0]), paths, after, False)

    rename = move

    def receipt(self, receipt_id):
        if not isinstance(receipt_id, str) or not re.fullmatch(r"[a-f0-9]{32}", receipt_id):
            raise JournalError("Invalid receipt ID")
        with self._mutex:
            if self._db is None:
                raise JournalError("Journal is closed")
            row = self._db.execute("SELECT * FROM receipts WHERE id=?", (receipt_id,)).fetchone()
            if row is None:
                raise JournalError("Unknown receipt ID")
            return {"receipt_id": row["id"], "id": row["id"], "kind": row["kind"], "status": row["status"],
                    "paths": json.loads(row["paths"]), "created": row["created"], "reversible": row["status"] == "applied"}

    def list(self, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise JournalError("List limit must be 1..100")
        with self._mutex:
            if self._db is None:
                raise JournalError("Journal is closed")
            return [self.receipt(row[0]) for row in self._db.execute("SELECT id FROM receipts ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()]

    def latest(self):
        with self._mutex:
            if self._db is None:
                raise JournalError("Journal is closed")
            row = self._db.execute("SELECT id FROM receipts WHERE status='applied' ORDER BY seq DESC LIMIT 1").fetchone()
            return self.receipt(row[0]) if row else None

    def undo(self, receipt_id=None, *, approved=False):
        with self._mutex:
            self._ready(approved)
            if receipt_id is None:
                latest = self.latest()
                if latest is None:
                    raise JournalError("No reversible receipt")
                receipt_id = latest["receipt_id"]
            self.receipt(receipt_id)
            row = self._db.execute("SELECT * FROM receipts WHERE id=?", (receipt_id,)).fetchone()
            if row["status"] != "applied":
                raise JournalError("Receipt is not reversible")
            paths, before, after = (json.loads(row[key]) for key in ("paths", "before_state", "after_state"))
            settings = bool(row["settings"])
            self._require(paths, after, settings)
            # Validate retained backup against hash before trusting it. For a
            # managed creation, removal is allowed only while its bytes survive.
            if before[0] is not None and (row["before_bytes"] is None or _sha(row["before_bytes"]) != before[0]):
                raise JournalError("Corrupt backup; undo refused")
            if before[0] is None and (row["after_bytes"] is None or _sha(row["after_bytes"]) != after[0]):
                raise JournalError("Corrupt creation backup; undo refused")
            self._set_status(receipt_id, "undo_intent")
            try:
                if row["kind"] == "move":
                    self._move(Path(paths[1]), Path(paths[0]), after[1], settings)
                elif before[0] is None:
                    self._require(paths, after, settings)
                    checkpoint()
                    Path(paths[0]).unlink()  # Managed creation only; bytes retained in journal.
                    self._sync_directory(Path(paths[0]).parent)
                else:
                    self._publish(Path(paths[0]), row["before_bytes"], after[0], settings=settings)
                self._require(paths, before, settings)
                self._set_status(receipt_id, "undone")
            except BaseException:
                self._reconcile_row(self._db.execute("SELECT * FROM receipts WHERE id=?", (receipt_id,)).fetchone())
                raise
            return self.receipt(receipt_id)

    def execute_tool(self, name, args, approved=False):
        try:
            schemas = {item["name"]: item["parameters"] for item in declarations()}
            if name not in schemas or not isinstance(args, dict):
                raise JournalError("Unknown file/undo command or invalid arguments")
            schema = schemas[name]
            if set(args) - set(schema["properties"]) or set(schema.get("required", ())) - set(args):
                raise JournalError("Unknown/missing arguments (approval cannot come from a model)")
            if name == "undo_list":
                return {"receipts": self.list(**args)}
            if name == "undo_latest":
                return {"receipt": self.latest()}
            if name == "undo_apply":
                return self.undo(**args, approved=approved)
            function = {"file_create": self.create, "file_write": self.write,
                        "file_move": self.move, "file_rename": self.rename}[name]
            return function(**args, approved=approved)
        except (OSError, ValueError, TypeError, sqlite3.Error):
            # No contents/backup bytes or raw OS errors in model-facing failure text.
            return {"status": "rejected", "error": "Comando recusado: autorização, caminho, limite, conflito ou diário pendente. Consulte o host."}

    def close(self):
        with self._mutex:
            if self._db is not None:
                self._db.close()
                self._db = None
            if self._lock_fd is not None:
                os.close(self._lock_fd)
                self._lock_fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
