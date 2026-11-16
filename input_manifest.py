"""Explicit, hash-checked inputs; this is NOT a filesystem sandbox.

No directory enumeration is used to select inputs. Symlinks/reparse points and
hardlinks are refused, including ancestors. Checks narrow accidental disclosure
and detect changes, but cannot promise isolation from a hostile concurrent writer.
JSON needs its own opt-in; allow_sensitive does not imply allow_json.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import Iterable


class ManifestError(ValueError):
    """An input is forbidden, missing, oversized, or changed."""


_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_DENIED_DIRS = {".git", "git", "node_modules", ".venv", "venv", "__pycache__"}
_JSON_SUFFIXES = {".json", ".jsonl", ".json5", ".ndjson"}
_SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"}
_SECRET_WORDS = re.compile(r"(^|[._\- ])(keys?|tokens?|secrets?)([._\- ]|$)", re.I)


def _check_names(parts: Iterable[str], *, allow_sensitive: bool, allow_json: bool) -> None:
    parts = tuple(parts)
    for part in parts:
        lower = part.casefold()
        if lower in _DENIED_DIRS:
            raise ManifestError(f"Forbidden input directory: {part}")
        if not allow_sensitive and (
            lower.startswith(".env") or "credential" in lower or "serviceaccount" in lower
            or "service_account" in lower or "private_key" in lower
            or lower.startswith(("id_rsa", "id_ed25519")) or _SECRET_WORDS.search(lower)
            or Path(lower).suffix in _SECRET_SUFFIXES
        ):
            raise ManifestError(f"Sensitive input name: {part}")
    last = parts[-1] if parts else ""
    if not allow_json and Path(last).suffix.casefold() in _JSON_SUFFIXES:
        raise ManifestError("Opaque JSON requires allow_json=True separately")


def _no_links(path: Path) -> os.stat_result:
    """lstat every ancestor before opening; reject Windows junctions too."""
    current = Path(path.anchor)
    info = None
    for part in path.parts[1:]:
        current /= part
        try:
            info = current.lstat()
        except OSError as exc:
            raise ManifestError(f"Cannot inspect input path: {current}") from exc
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE:
            raise ManifestError(f"Links/reparse points are forbidden: {current}")
    if info is None:
        info = path.lstat()
    return info


def _identity(info: os.stat_result) -> tuple:
    # Windows can lazily update creation-time metadata on the first handle open;
    # st_ctime is not a reliable change counter there (Python 3.14).
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns if os.name != "nt" else None)


def _relative(value: str | Path) -> str:
    text = str(value).replace("\\", "/")
    path = PurePosixPath(text)
    if (not text or path.is_absolute() or any(x in {"", ".", ".."} for x in text.split("/"))
            or any(":" in x for x in path.parts) or any(x.endswith((" ", ".")) for x in path.parts)):
        raise ManifestError("Input paths must be explicit relative file paths without traversal/ADS")
    return path.as_posix()


def _read_checked(root: Path, relative: str, expected: "ManifestEntry | None" = None,
                  *, cap: int) -> bytes:
    path = root.joinpath(*PurePosixPath(relative).parts)
    before = _no_links(path)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ManifestError("Only regular files without hardlinks are accepted")
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise ManifestError("Input escapes the approved root")
    if before.st_size > cap or (expected is not None and before.st_size != expected.size):
        raise ManifestError("Input size changed or exceeds its limit")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if _identity(opened) != _identity(before):
                raise ManifestError("Input changed before open")
            data = handle.read(cap + 1)
            after = os.fstat(handle.fileno())
            # Windows timestamps can remain identical across rapid same-size
            # writes, including writes after the first read. Re-read the same
            # bounded handle; metadata alone is not a reliable change counter.
            # This detects observed races, not a hostile writer's mutate/revert.
            handle.seek(0)
            verified_data = handle.read(cap + 1)
            verified = os.fstat(handle.fileno())
        final = _no_links(path)
    except OSError as exc:
        raise ManifestError("Input cannot be read safely") from exc
    if (len(data) > cap or len(data) != before.st_size or verified_data != data
            or _identity(before) != _identity(after) or _identity(before) != _identity(verified)
            or _identity(before) != _identity(final)):
        raise ManifestError("Input changed while reading")
    if expected is not None and hashlib.sha256(data).hexdigest() != expected.sha256:
        raise ManifestError("Input hash changed")
    return data


@dataclass(frozen=True)
class ManifestEntry:
    relative_path: str
    size: int
    sha256: str

    def __post_init__(self):
        object.__setattr__(self, "relative_path", _relative(self.relative_path))
        if not isinstance(self.size, int) or self.size < 0:
            raise ManifestError("Invalid manifest size")
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ManifestError("Invalid SHA-256")


@dataclass(frozen=True)
class InputManifest:
    root: Path
    entries: tuple[ManifestEntry, ...]

    def __post_init__(self):
        root = Path(os.path.abspath(self.root))
        _no_links(root)
        root = root.resolve(strict=True)
        if not root.is_dir():
            raise ManifestError("Manifest root must be a directory")
        entries = tuple(self.entries)
        names = [entry.relative_path.casefold() for entry in entries]
        if len(names) != len(set(names)):
            raise ManifestError("Duplicate manifest paths")
        object.__setattr__(self, "root", root)
        object.__setattr__(self, "entries", entries)

    @property
    def sha256(self) -> str:
        payload = [(entry.relative_path, entry.size, entry.sha256) for entry in self.entries]
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False,
                                         separators=(",", ":")).encode("utf-8")).hexdigest()

    @property
    def total_bytes(self) -> int:
        return sum(entry.size for entry in self.entries)

    def read_file(self, entry: ManifestEntry) -> bytes:
        if entry not in self.entries:
            raise ManifestError("Entry is not part of this manifest")
        return _read_checked(self.root, entry.relative_path, entry, cap=entry.size)

    def copy_to_snapshot(self, destination: str | Path) -> Path:
        """Copy verified bytes to an empty, caller-owned directory, never links."""
        destination = Path(os.path.abspath(destination))
        _no_links(destination.parent)
        destination.mkdir(exist_ok=True)
        _no_links(destination)
        if any(destination.iterdir()):
            raise ManifestError("Snapshot destination must be empty")
        for entry in self.entries:
            data = self.read_file(entry)
            target = destination.joinpath(*PurePosixPath(entry.relative_path).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            _no_links(target.parent)
            try:
                with target.open("xb") as handle:
                    handle.write(data)
            except OSError as exc:
                raise ManifestError("Cannot create snapshot file exclusively") from exc
            if target.lstat().st_nlink != 1 or hashlib.sha256(target.read_bytes()).hexdigest() != entry.sha256:
                raise ManifestError("Snapshot integrity check failed")
        return destination


def build_manifest(root: str | Path, paths: Iterable[str | Path], *, max_files: int = 500,
                   max_total_bytes: int = 50_000_000, max_text_bytes: int = 8_000_000,
                   max_binary_bytes: int = 32_000_000, allow_sensitive: bool = False,
                   allow_json: bool = False) -> InputManifest:
    """Hash explicit files only. Byte limits are cumulative for each category."""
    if isinstance(paths, (str, bytes, Path)):
        raise ManifestError("paths must be a collection of explicit files")
    limits = (max_files, max_total_bytes, max_text_bytes, max_binary_bytes)
    if any(not isinstance(x, int) or x < 0 for x in limits):
        raise ManifestError("Manifest limits must be nonnegative integers")
    root_path = Path(os.path.abspath(root))
    _no_links(root_path)
    root_path = root_path.resolve(strict=True)
    if not root_path.is_dir():
        raise ManifestError("Manifest root must be a directory")
    # Names are inspected before opening any input, including an opted-in root.
    _check_names(root_path.parts, allow_sensitive=allow_sensitive, allow_json=True)
    entries, seen = [], set()
    total = text_total = binary_total = 0
    for candidate in paths:
        if len(entries) >= max_files:
            raise ManifestError("Too many explicit input files")
        value = Path(candidate)
        if value.is_absolute():
            try:
                candidate = value.relative_to(root_path)
            except ValueError as exc:
                raise ManifestError("Absolute input escapes approved root") from exc
        relative = _relative(candidate)
        _check_names(PurePosixPath(relative).parts,
                     allow_sensitive=allow_sensitive, allow_json=allow_json)
        if relative.casefold() in seen:
            raise ManifestError("Duplicate explicit input")
        cap = min(max_total_bytes - total,
                  max(max_text_bytes - text_total, max_binary_bytes - binary_total))
        data = _read_checked(root_path, relative, cap=cap)
        try:
            data.decode("utf-8")
            is_text = b"\0" not in data
        except UnicodeDecodeError:
            is_text = False
        total += len(data)
        if is_text:
            text_total += len(data)
        else:
            binary_total += len(data)
        if text_total > max_text_bytes or binary_total > max_binary_bytes:
            raise ManifestError("Text/binary input category exceeds its byte limit")
        entries.append(ManifestEntry(relative, len(data), hashlib.sha256(data).hexdigest()))
        seen.add(relative.casefold())
    return InputManifest(root_path, tuple(sorted(entries, key=lambda entry: entry.relative_path.casefold())))
