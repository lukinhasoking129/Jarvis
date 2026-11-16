"""Bounded, offline static analysis of an explicitly authorized InputManifest.

No analyzed module is imported, compiled for execution, evaluated, or launched.
Resource isolation (512 MB / 60 s on Windows) belongs to the caller's supervisor.
Cancellation here is cooperative, including between parser checkpoints; it cannot
interrupt a library call already in progress. All reported behavior is static.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass, field
import hashlib
from html.parser import HTMLParser
import io
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import sysconfig
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import zipfile

# Analysis supervisors launch this trusted script with ``python -I scriptABS``.
# Isolated mode excludes cwd, PYTHONPATH, user-site and even the script directory.
# Add back ONLY the trusted application directory, never the input snapshot cwd.
if __name__ == "__main__":
    _TRUSTED_APPLICATION = str(Path(__file__).resolve(strict=True).parent)
    if _TRUSTED_APPLICATION not in sys.path:
        sys.path.insert(0, _TRUSTED_APPLICATION)

from input_manifest import InputManifest, ManifestError, build_manifest


AnalysisKind = Literal["code", "document", "interface", "binary", "protocol"]
AnalysisStatus = Literal["success", "partial", "error", "unsupported", "cancelled"]
KINDS = frozenset(("code", "document", "interface", "binary", "protocol"))
MAX_FILES = 500
MAX_TOTAL_BYTES = 50_000_000
MAX_TEXT_BYTES = 8_000_000
MAX_BINARY_BYTES = 32_000_000
MAX_EXTRACTED_CHARS = 200_000
MAX_RESULT_BYTES = 20_000_000
MAX_EVIDENCE = 5000
MAX_AST_NODES = 25_000
MAX_ITEMS = 200
MAX_REQUEST_BYTES = 128_000


class CancelEvent(Protocol):
    def is_set(self) -> bool: ...


@dataclass(frozen=True)
class AnalysisRequest:
    kind: AnalysisKind
    root: str | Path
    paths: tuple[str, ...]
    objective: str
    allow_json: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or self.kind not in KINDS:
            raise ValueError("Invalid analysis kind.")
        if not isinstance(self.root, (str, Path)) or not str(self.root).strip():
            raise ValueError("An explicit manifest root is required.")
        if not isinstance(self.paths, (list, tuple)) or not self.paths:
            raise ValueError("Explicit, nonempty paths are required.")
        if len(self.paths) > MAX_FILES:
            raise ValueError("Too many requested paths.")
        if any(not isinstance(p, str) or not p.strip() or len(p) > 4096 for p in self.paths):
            raise ValueError("Invalid explicit path.")
        if not isinstance(self.objective, str) or not self.objective.strip() or len(self.objective) > 4000:
            raise ValueError("A nonempty objective of at most 4000 characters is required.")
        if type(self.allow_json) is not bool:
            raise ValueError("allow_json must be an explicit boolean.")
        object.__setattr__(self, "paths", tuple(self.paths))

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> AnalysisRequest:
        required = {"kind", "root", "paths", "objective"}
        if not isinstance(value, dict) or not required.issubset(value) or set(value) - required - {"allow_json"}:
            raise ValueError("Invalid request fields.")
        return cls(**value)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "root": str(self.root), "paths": list(self.paths),
                "objective": self.objective, "allow_json": self.allow_json}


@dataclass
class AnalysisReport:
    status: AnalysisStatus
    evidence: list[dict[str, Any]] = field(default_factory=list)
    inference: list[dict[str, Any]] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    next_steps: list[str] = field(default_factory=list)
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        # Round-trip makes a detached JSON-compatible copy and rejects NaN.
        value = {"status": self.status, "evidence": self.evidence, "inference": self.inference,
                 "limitations": self.limitations, "next_steps": self.next_steps, "summary": self.summary}
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode("utf-8")) > MAX_RESULT_BYTES:
            return {"status": "error", "evidence": [], "inference": [],
                    "limitations": ["Result exceeds the 20 MB serialization limit."],
                    "next_steps": ["Select fewer files."], "summary": "Result rejected by output limit."}
        return json.loads(encoded)

    def to_json(self, *, indent: int | None = 2) -> str:
        value = self.to_dict()
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=indent)
        if len(encoded.encode("utf-8")) > MAX_RESULT_BYTES:
            return json.dumps(AnalysisReport("error", limitations=["Formatted result exceeds 20 MB."],
                                             summary="Result rejected by output limit.").to_dict())
        return encoded


class _Cancelled(Exception):
    pass


class _Malformed(Exception):
    pass


class _Unsupported(Exception):
    pass


_SECRET_KEY = re.compile(r"authorization|proxy.?authorization|cookie|password|passwd|secret|token|api.?key|credential|session.?id", re.I)
_SECRET_ASSIGN = re.compile(r"(?i)[\"']?\b(authorization|proxy-authorization|cookie|set-cookie|password|passwd|secret|[\w-]*token|api[_-]?key)\b[\"']?\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;}]+)")
_SECRET_HEADER = re.compile(r"(?im)\b((?:proxy-)?authorization|(?:set-)?cookie)\s*:\s*[^\r\n]*")
_BEARER = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9+/_.=~-]+")
_URL = re.compile(r"https?://[^\s<>\"']+", re.I)
_QUERY_SECRET = re.compile(r"(?i)([?&](?:[^\s=&#]*(?:token|password|secret|key|auth)[^\s=&#]*)=)[^\s&#]*")


def _safe_url(value: str) -> dict[str, str]:
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return {"domain": "", "path": "[invalid or relative URL]"}
        # Omit ALL query, fragment, userinfo and port; never echo credentials.
        return {"domain": parsed.hostname[:253], "path": _scrub_text(parsed.path[:2048] or "/", urls=False)}
    except (ValueError, UnicodeError):
        return {"domain": "", "path": "[invalid URL]"}


def _scrub_text(value: str, *, urls: bool = True) -> str:
    value = _SECRET_HEADER.sub(lambda m: m.group(1) + ": [REDACTED]", value)
    value = _BEARER.sub("[REDACTED]", value)
    value = _SECRET_ASSIGN.sub(lambda m: m.group(1) + "=[REDACTED]", value)
    value = _QUERY_SECRET.sub(lambda m: m.group(1) + "[REDACTED]", value)
    if urls:
        value = _URL.sub(lambda m: "https://" + _safe_url(m.group(0))["domain"] + _safe_url(m.group(0))["path"], value)
    return value


def _scrub(value: Any, depth: int = 0) -> Any:
    if depth > 12:
        return "[depth limit]"
    if isinstance(value, str):
        return _scrub_text(value[:MAX_EXTRACTED_CHARS])
    if isinstance(value, dict):
        return {_scrub_text(str(k)[:160]): ("[REDACTED]" if _SECRET_KEY.search(str(k)) else _scrub(v, depth + 1))
                for k, v in list(value.items())[:MAX_ITEMS]}
    if isinstance(value, (tuple, list)):
        return [_scrub(v, depth + 1) for v in value[:MAX_ITEMS]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return "[unsupported value]"


class _Context:
    def __init__(self, report: AnalysisReport, cancel: CancelEvent | None):
        self.report, self.cancel = report, cancel
        self.remaining = MAX_EXTRACTED_CHARS
        self.strings = 0
        self.file = ""
        self.digest = ""
        self.data = b""
        self.truncated = False
        self.current_text_truncated = False
        self.result_bytes = 0

    def checkpoint(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise _Cancelled()

    def limit(self, message: str) -> None:
        self.truncated = True
        if message not in self.report.limitations:
            self.report.limitations.append(message)

    def text(self, text: str) -> str:
        self.checkpoint()
        take = min(len(text), self.remaining)
        self.remaining -= take
        if take < len(text):
            self.current_text_truncated = True
            self.limit("Global text extraction truncated at 200,000 characters.")
        return text[:take]

    def evidence(self, kind: str, details: Any, *, line: int | None = None,
                 offset: int | None = None) -> None:
        self.checkpoint()
        if len(self.report.evidence) >= MAX_EVIDENCE:
            self.limit("Evidence truncated at 5,000 records.")
            return
        record = {"file": self.file, "line": line, "offset": offset,
                  "sha256": self.digest, "type": kind, "details": _scrub(details)}
        size = len(json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        # Keep serialized reports well below the hard 20 MB output ceiling,
        # even with indentation and the separately bounded inference list.
        if self.result_bytes + size > MAX_RESULT_BYTES // 3:
            self.limit("Evidence truncated by the bounded result budget.")
            return
        self.result_bytes += size
        self.report.evidence.append(record)

    def infer(self, description: str) -> None:
        if len(self.report.inference) < MAX_ITEMS:
            self.report.inference.append({"file": self.file, "basis": "static observations only",
                                          "description": _scrub_text(description), "inferred": True})
        else:
            self.limit("Inferences truncated at 200 records.")


def _decode(ctx: _Context) -> str:
    if len(ctx.data) > MAX_TEXT_BYTES:
        raise _Malformed("Text exceeds the 8 MB file limit.")
    try:
        text = ctx.data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _Unsupported("Only UTF-8 text is supported; no encoding is guessed.") from None
    return ctx.text(text)


def _byte_offset(ctx: _Context, text: str, start: int) -> int:
    return len(text[:start].encode("utf-8")) + (3 if ctx.data.startswith(b"\xef\xbb\xbf") else 0)


def _offsets(text: str) -> list[int]:
    offsets, position = [0], 0
    for line in text.splitlines(keepends=True):
        position += len(line.encode("utf-8"))
        offsets.append(position)
    return offsets


def _ref(ctx: _Context, node: ast.AST, offsets: list[int]) -> dict[str, int | None]:
    line = getattr(node, "lineno", None)
    offset = offsets[line - 1] + getattr(node, "col_offset", 0) if line and line <= len(offsets) else None
    if offset is not None and ctx.data.startswith(b"\xef\xbb\xbf"):
        offset += 3
    return {"line": line, "offset": offset}


def _name(node: ast.AST) -> str:
    parts: list[str] = []
    for _ in range(16):
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return ".".join(reversed(parts))
        if isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        else:
            break
    return "<dynamic expression>"


def _code(ctx: _Context, suffix: str) -> None:
    text = _decode(ctx)
    if not text:
        ctx.limit("No text remains within the global extraction budget.")
        return
    if suffix != ".py":
        patterns = [("symbol", r"\b(?:function|class|interface|struct|def|fn)\s+([A-Za-z_$][\w$]*)"),
                    ("import", r"^\s*(?:import|from|#include|require)\b[^\r\n]{0,160}"),
                    ("sql_object", r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW|PROCEDURE|FUNCTION|PACKAGE)\s+[\w.]+")]
        count = 0
        for label, pattern in patterns:
            for match in re.finditer(pattern, text, flags=re.M | re.I):
                ctx.checkpoint()
                if count >= MAX_ITEMS:
                    ctx.limit("Heuristic code matches truncated at 200 per file.")
                    break
                ctx.evidence("lexical_match", {"category": label, "text": match.group(0), "heuristic": True},
                             line=text.count("\n", 0, match.start()) + 1,
                             offset=_byte_offset(ctx, text, match.start()))
                count += 1
        ctx.infer("Non-Python patterns suggest candidate symbols/imports only; no language parser, call graph or behavior validation was performed.")
        return
    # Parse only; never compile(), eval(), exec(), importlib, or import input.
    try:
        tree = ast.parse(text, filename="<authorized-static-input>")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        if ctx.current_text_truncated:
            ctx.limit("Truncated Python text is not syntactically complete; no AST facts emitted.")
            return
        raise _Malformed("Python syntax could not be parsed.") from None
    offsets = _offsets(text)
    counts = {"symbol": 0, "import": 0, "entry": 0, "call": 0}
    stack = [tree]
    visited = 0
    while stack:
        ctx.checkpoint()
        node = stack.pop()
        visited += 1
        if visited > MAX_AST_NODES:
            ctx.limit("AST traversal truncated at 25,000 nodes.")
            break
        category, details = "", {}
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            category = "symbol"
            details = {"name": node.name, "kind": type(node).__name__,
                       "end_line": getattr(node, "end_lineno", None)}
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            category = "import"
            details = {"module": getattr(node, "module", None), "level": getattr(node, "level", 0),
                       "names": [{"name": a.name, "alias": a.asname} for a in node.names[:MAX_ITEMS]]}
        elif isinstance(node, ast.Call):
            category, details = "call", {"target": _name(node.func), "resolved": False}
        elif (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
              and isinstance(node.test.left, ast.Name) and node.test.left.id == "__name__"
              and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq)
              and len(node.test.comparators) == 1 and isinstance(node.test.comparators[0], ast.Constant)
              and node.test.comparators[0].value == "__main__"):
            category, details = "entry", {"guard": "__name__ == '__main__'"}
        if category:
            if counts[category] < MAX_ITEMS:
                ctx.evidence("python_" + category, details, **_ref(ctx, node, offsets))
                counts[category] += 1
            else:
                ctx.limit("Python symbols/imports/entries/calls capped at 200 each per file.")
        stack.extend(reversed(list(ast.iter_child_nodes(node))))
    ctx.infer("AST call sites are lexical references, not proof that a target resolves, executes, is reachable or is safe.")


class _DOM(HTMLParser):
    def __init__(self, ctx: _Context, text: str):
        super().__init__(convert_charrefs=True)
        self.ctx, self.offsets = ctx, _offsets(text)
        self.lines = text.splitlines(keepends=True)
        self.stack: list[str] = []
        self.count = 0
        self.hidden = 0
        self.visible: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.ctx.checkpoint()
        if tag in ("script", "style"):
            self.hidden += 1
        if self.count >= 400:
            self.ctx.limit("DOM observations truncated at 400 elements per file.")
            return
        line, col = self.getpos()
        offset = self.offsets[line - 1] + len(self.lines[line - 1][:col].encode("utf-8"))
        if self.ctx.data.startswith(b"\xef\xbb\xbf"):
            offset += 3
        attrs = attrs[:80]
        values = {k: (v or "")[:512] for k, v in attrs}
        details: dict[str, Any] = {"tag": tag, "depth": min(len(self.stack), 100),
                                   "parent": self.stack[-1] if self.stack else None}
        for key in ("id", "class", "name", "type", "role", "aria-label"):
            if key in values:
                details[key] = values[key]
        if tag == "form":
            details["method"] = values.get("method", "get")
            details["action"] = _scrub_text(values.get("action", ""))
        assets = {k: _scrub_text(v) for k, v in values.items() if k in ("src", "href", "poster")}
        if assets:
            details["assets"] = assets
        events = [key for key in values if key.startswith("on")]
        if events:
            details["event_attributes"] = events  # Handler source is deliberately not copied.
        self.ctx.evidence("html_element", details, line=line, offset=offset)
        self.count += 1
        if tag not in ("area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr") and len(self.stack) < 100:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        if tag in self.stack:
            self.stack = self.stack[:len(self.stack) - 1 - self.stack[::-1].index(tag)]

    def handle_data(self, data: str) -> None:
        self.ctx.checkpoint()
        if not self.hidden and len(self.visible) < MAX_ITEMS and data.strip():
            self.visible.append(data.strip()[:512])


def _interface(ctx: _Context, suffix: str) -> None:
    text = _decode(ctx)
    if suffix in (".html", ".htm"):
        parser = _DOM(ctx, text)
        try:
            parser.feed(text)
            parser.close()
        except (ValueError, RecursionError):
            raise _Malformed("HTML could not be parsed.") from None
        if parser.visible:
            ctx.evidence("html_visible_text", {"text": "\n".join(parser.visible)[:20_000]}, line=1, offset=0)
        ctx.infer("Candidate reconstruction: map observed forms, controls and semantic elements to components; layout, state, JS events and accessibility behavior require manual validation. HTMLParser is tolerant, not a conformance validator.")
    elif suffix == ".css":
        for index, match in enumerate(re.finditer(r"([^{}]{1,512})\{([^{}]{0,4096})\}", text)):
            if index >= MAX_ITEMS:
                ctx.limit("CSS rules truncated at 200 per file.")
                break
            ctx.evidence("css_rule", {"selector": match.group(1).strip(),
                                       "properties": re.findall(r"([\w-]+)\s*:", match.group(2))[:80],
                                       "heuristic": True},
                         line=text.count("\n", 0, match.start()) + 1,
                         offset=_byte_offset(ctx, text, match.start()))
        ctx.infer("CSS rule matching is heuristic (nested rules are not resolved). Rebuild suggestions are inferred; no browser, computed layout, assets or JavaScript was executed.")
    else:
        raise _Unsupported("Interface analysis supports HTML/HTM/CSS only.")


def _trusted_pdf_reader() -> Any:
    """Never allow snapshot/cwd pypdf.py to shadow the installed dependency."""
    try:
        spec = importlib.util.find_spec("pypdf")
        if spec is None or spec.origin is None:
            raise ImportError()
        origin = Path(spec.origin).resolve(strict=True)
        trusted = {Path(sysconfig.get_path(key)).resolve() for key in ("purelib", "platlib")}
        if not any(origin.is_relative_to(root) for root in trusted):
            raise ImportError()
        from pypdf import PdfReader  # Trusted installed library, never input/cwd.
        return PdfReader
    except (ImportError, OSError, ValueError):
        raise _Unsupported("PDF support requires the trusted installed optional pypdf library.") from None


def _document(ctx: _Context, suffix: str) -> None:
    if suffix in (".txt", ".md", ".sql", ".csv", ".rst"):
        text = _decode(ctx)
        ctx.evidence("document_text", {"text": text}, line=1, offset=0)
    elif suffix == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(ctx.data)) as archive:
                # OOXML is untrusted: no extraction to disk, links, macros, or relationships.
                if len(archive.infolist()) > 2000:
                    raise _Malformed("DOCX archive member limit exceeded.")
                info = archive.getinfo("word/document.xml")
                if info.file_size > MAX_TEXT_BYTES or info.compress_size > MAX_TEXT_BYTES:
                    raise _Malformed("DOCX document XML exceeds 8 MB.")
                with archive.open(info) as source:
                    xml = source.read(MAX_TEXT_BYTES + 1)
                if len(xml) > MAX_TEXT_BYTES or re.search(br"<!\s*(?:DOCTYPE|ENTITY)", xml, re.I):
                    raise _Malformed("DOCX XML entities/oversized XML are not allowed.")
                root = ET.fromstring(xml)
                parts: list[str] = []
                for index, node in enumerate(root.iter()):
                    ctx.checkpoint()
                    if index >= MAX_AST_NODES:
                        ctx.limit("DOCX XML traversal truncated at 25,000 nodes.")
                        break
                    if node.tag == "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t" and node.text:
                        parts.append(node.text)
                text = ctx.text("\n".join(parts))
        except (zipfile.BadZipFile, KeyError, ET.ParseError, RuntimeError, OSError, NotImplementedError):
            raise _Malformed("DOCX package or document XML is malformed/unsupported.") from None
        ctx.evidence("docx_text", {"part": "word/document.xml", "text": text}, offset=0)
        ctx.limit("DOCX extraction covers document body text only; headers, drawings, embedded objects and layout are not reconstructed.")
    elif suffix == ".pdf":
        PdfReader = _trusted_pdf_reader()
        try:
            reader = PdfReader(io.BytesIO(ctx.data), strict=True)
            if reader.is_encrypted:
                raise _Unsupported("Encrypted PDFs are not decrypted.")
            pages = len(reader.pages)
            if pages > 200:
                ctx.limit("PDF extraction truncated at 200 pages.")
            for index in range(min(pages, 200)):
                ctx.checkpoint()
                if ctx.remaining == 0:
                    ctx.limit("Global text extraction truncated at 200,000 characters.")
                    break
                text = ctx.text(reader.pages[index].extract_text() or "")
                ctx.evidence("pdf_text", {"page": index + 1, "text": text}, offset=0)
        except _Unsupported:
            raise
        except _Cancelled:
            raise
        except Exception:
            raise _Malformed("PDF parser rejected malformed/unsupported data.") from None
        ctx.limit("PDF text extraction is not OCR and does not reconstruct visual layout or execute PDF actions.")
    else:
        raise _Unsupported("Unsupported document format.")


class _PE:
    def __init__(self, ctx: _Context):
        self.ctx, self.data = ctx, ctx.data
        self.sections: list[dict[str, Any]] = []
        self.header_size = 0

    def unpack(self, fmt: str, offset: int) -> tuple[Any, ...]:
        size = struct.calcsize(fmt)
        if offset < 0 or offset + size > len(self.data):
            raise _Malformed("PE structure is outside the file bounds.")
        return struct.unpack_from(fmt, self.data, offset)

    def rva(self, value: int, size: int = 1) -> int:
        if value < 0 or size < 0 or value + size > 0x1_0000_0000:
            raise _Malformed("Invalid PE RVA range.")
        if value < self.header_size and value + size <= min(self.header_size, len(self.data)):
            return value
        for section in self.sections:
            delta = value - section["virtual_address"]
            if delta >= 0 and delta + size <= section["raw_size"]:
                offset = section["raw_offset"] + delta
                if offset + size <= len(self.data):
                    return offset
        raise _Malformed("PE RVA has no bounded raw-file mapping.")

    def string(self, rva: int, *, end_rva: int | None = None) -> tuple[str, int]:
        offset = self.rva(rva)
        end = offset
        # No string may cross its mapped raw section or the 160-byte cap.
        for _ in range(161):
            if end_rva is not None and rva + end - offset >= end_rva:
                raise _Malformed("PE forwarder string exceeds its export-directory bounds.")
            position = self.rva(rva + end - offset)
            if position != end:
                raise _Malformed("PE string crosses a noncontiguous RVA mapping.")
            if self.data[position] == 0:
                return self.ctx.text(self.data[offset:end].decode("ascii", errors="replace")), offset
            end += 1
        self.ctx.limit("PE name strings truncated at 160 bytes.")
        return self.ctx.text(self.data[offset:offset + 160].decode("ascii", errors="replace")), offset

    def parse(self) -> None:
        if len(self.data) < 64 or self.data[:2] != b"MZ":
            raise _Malformed("Missing or truncated DOS header.")
        pe = self.unpack("<I", 0x3C)[0]
        if pe < 64 or self.data[pe:pe + 4] != b"PE\0\0":
            raise _Malformed("Invalid DOS e_lfanew or PE signature.")
        machine, count, timestamp, _, _, optional_size, flags = self.unpack("<HHIIIHH", pe + 4)
        if count > 96:
            raise _Malformed("PE section count exceeds the safe 96-section limit.")
        optional = pe + 24
        self.unpack(f"<{optional_size}s", optional)
        if optional_size < 2:
            raise _Malformed("Missing PE optional-header magic.")
        magic = self.unpack("<H", optional)[0]
        if magic not in (0x10B, 0x20B):
            raise _Unsupported("Only PE32 and PE32+ optional headers are supported.")
        minimum = 96 if magic == 0x10B else 112
        if optional_size < minimum:
            raise _Malformed("Truncated PE optional header.")
        entry = self.unpack("<I", optional + 16)[0]
        image_base = self.unpack("<I" if magic == 0x10B else "<Q", optional + (28 if magic == 0x10B else 24))[0]
        self.header_size = self.unpack("<I", optional + 60)[0]
        if self.header_size > len(self.data) or self.header_size < optional + optional_size + 40 * count:
            raise _Malformed("PE SizeOfHeaders does not bound its headers.")
        self.ctx.evidence("pe_header", {"format": "PE32" if magic == 0x10B else "PE32+",
                                       "machine": machine, "section_count": count, "timestamp": timestamp,
                                       "characteristics": flags, "entry_rva": entry, "image_base": image_base}, offset=pe)
        table = optional + optional_size
        for index in range(count):
            self.ctx.checkpoint()
            offset = table + index * 40
            name, virtual_size, va, raw_size, raw_offset, _, _, _, _, characteristics = self.unpack("<8sIIIIIIHHI", offset)
            if raw_size and (raw_offset < self.header_size or raw_offset + raw_size > len(self.data)):
                raise _Malformed("PE section raw range is outside the file.")
            if va + max(virtual_size, raw_size) > 0x1_0000_0000:
                raise _Malformed("PE section virtual range overflows.")
            section = {"name": self.ctx.text(name.rstrip(b"\0").decode("ascii", errors="replace")),
                       "virtual_size": virtual_size, "virtual_address": va,
                       "raw_size": raw_size, "raw_offset": raw_offset, "characteristics": characteristics}
            # Ambiguous mappings are rejected instead of guessing an RVA target.
            for prior in self.sections:
                if raw_size and prior["raw_size"] and max(va, prior["virtual_address"]) < min(va + raw_size, prior["virtual_address"] + prior["raw_size"]):
                    raise _Malformed("Overlapping PE RVA mappings are ambiguous.")
            self.sections.append(section)
            self.ctx.evidence("pe_section", section, offset=offset)
        directories = self.unpack("<I", optional + minimum - 4)[0]
        available = (optional_size - minimum) // 8
        if min(directories, 16) > available:
            raise _Malformed("PE data directories exceed optional-header bounds.")
        if directories > 16:
            self.ctx.limit("Only the first 16 PE data directories are recognized.")
        for index in (0, 1):
            if index >= directories:
                continue
            rva, size = self.unpack("<II", optional + minimum + index * 8)
            if not rva and not size:
                continue
            if not rva or not size:
                raise _Malformed("Incomplete PE data-directory range.")
            if size > MAX_TEXT_BYTES:
                raise _Malformed("PE import/export directory exceeds 8 MB.")
            self.rva(rva, size)
            if index == 1:
                self.imports(rva, size, magic == 0x20B)
            else:
                self.exports(rva, size)
        self.ctx.infer("PE imports, exports, sections and strings are file observations, not evidence of runtime behavior, malware, function semantics or safety. No disassembly or execution was performed.")

    def imports(self, rva: int, size: int, wide: bool) -> None:
        terminated = False
        for index in range(min(size // 20, 128)):
            self.ctx.checkpoint()
            offset = self.rva(rva + index * 20, 20)
            original, timestamp, chain, name_rva, first = self.unpack("<IIIII", offset)
            if not any((original, timestamp, chain, name_rva, first)):
                terminated = True
                break
            dll, name_offset = self.string(name_rva)
            names: list[dict[str, Any]] = []
            thunk = original or first
            if thunk:
                for number in range(128):
                    self.ctx.checkpoint()
                    value = self.unpack("<Q" if wide else "<I", self.rva(thunk + number * (8 if wide else 4), 8 if wide else 4))[0]
                    if value == 0:
                        break
                    if value & (1 << (63 if wide else 31)):
                        names.append({"ordinal": value & 0xFFFF})
                    else:
                        self.rva(value, 2)
                        symbol, symbol_offset = self.string(value + 2)
                        names.append({"name": symbol, "offset": symbol_offset})
                else:
                    self.ctx.limit("PE import thunks truncated at 128 per DLL.")
            self.ctx.evidence("pe_import", {"dll": dll, "name_offset": name_offset, "symbols": names}, offset=offset)
        if not terminated:
            if size // 20 > 128:
                self.ctx.limit("PE import descriptors truncated at 128.")
            else:
                raise _Malformed("PE import directory has no bounded terminator.")

    def exports(self, rva: int, size: int) -> None:
        if size < 40:
            raise _Malformed("Truncated PE export directory.")
        offset = self.rva(rva, 40)
        _, _, _, _, name_rva, base, functions, names, address_table, name_table, ordinal_table = self.unpack("<IIHHIIIIIII", offset)
        if names > functions or functions > 1_000_000:
            raise _Malformed("Invalid PE export counts.")
        if functions:
            self.rva(address_table, functions * 4)
        if names:
            self.rva(name_table, names * 4)
            self.rva(ordinal_table, names * 2)
        dll, _ = self.string(name_rva)
        self.ctx.evidence("pe_export_directory", {"dll": dll, "ordinal_base": base,
                                                 "function_count": functions, "name_count": names}, offset=offset)
        for index in range(min(names, 256)):
            self.ctx.checkpoint()
            pointer = self.rva(name_table + index * 4, 4)
            symbol_rva = self.unpack("<I", pointer)[0]
            ordinal = self.unpack("<H", self.rva(ordinal_table + index * 2, 2))[0]
            if ordinal >= functions:
                raise _Malformed("PE export ordinal exceeds its address table.")
            target = self.unpack("<I", self.rva(address_table + ordinal * 4, 4))[0]
            symbol, symbol_offset = self.string(symbol_rva)
            details: dict[str, Any] = {"name": symbol, "ordinal": base + ordinal, "target_rva": target}
            if rva <= target < rva + size:
                details["forwarder"] = self.string(target, end_rva=rva + size)[0]
            self.ctx.evidence("pe_export", details, offset=symbol_offset)
        if names > 256:
            self.ctx.limit("PE named exports truncated at 256.")
        if functions > names:
            self.ctx.limit("Ordinal-only PE exports are counted but not enumerated.")


def _binary(ctx: _Context) -> None:
    data = ctx.data
    if len(data) > MAX_BINARY_BYTES:
        raise _Malformed("Binary exceeds the 32 MB file limit.")
    if data.startswith(b"\x7fELF"):
        ctx.evidence("binary_format", {"format": "ELF", "class": data[4] if len(data) > 4 else None,
                                       "endianness": data[5] if len(data) > 5 else None}, offset=0)
        raise _Unsupported("ELF identified; ELF headers, symbols and relocations are not supported.")
    if data[:4] in (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"):
        ctx.evidence("binary_format", {"format": "Mach-O / universal", "magic": data[:4].hex()}, offset=0)
        raise _Unsupported("Mach-O identified; load commands and symbols are not supported.")
    if not data.startswith(b"MZ"):
        raise _Unsupported("Unknown binary format; only PE is parsed.")
    _PE(ctx).parse()
    for index, match in enumerate(re.finditer(rb"[\x20-\x7e]{4,}", data)):
        ctx.checkpoint()
        if ctx.strings >= 200 or ctx.remaining == 0:
            ctx.limit("Printable strings truncated at 200 strings globally (160 characters each) or global extraction budget.")
            break
        ctx.strings += 1
        if match.end() - match.start() > 160:
            ctx.limit("Printable string text truncated at 160 characters per string.")
        text = ctx.text(data[match.start():min(match.end(), match.start() + 160)].decode("ascii"))
        ctx.evidence("binary_string", {"text": text, "truncated": match.end() - match.start() > 160}, offset=match.start())


def _schema(value: Any, depth: int = 0) -> Any:
    # Values (including body credentials) never leave this function.
    if depth >= 5:
        return {"type": "truncated"}
    if isinstance(value, dict):
        properties = {}
        for key, child in list(value.items())[:40]:
            name = str(key)[:80]
            if _SECRET_KEY.search(name):
                continue
            if name.startswith(("http://", "https://")):
                safe = _safe_url(name)
                name = safe["domain"] + safe["path"]
            else:
                name = name.split("?", 1)[0].split("#", 1)[0]
            properties[_scrub_text(name)] = _schema(child, depth + 1)
        return {"type": "object", "properties": properties}
    if isinstance(value, list):
        return {"type": "array", "sample_item": _schema(value[0], depth + 1) if value else None}
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, (int, float)):
        return {"type": "number"}
    return {"type": "string"}


def _json_loads(text: str) -> Any:
    def reject_constant(_: str) -> None:
        raise ValueError("Non-finite JSON constant.")
    try:
        return json.loads(text, parse_constant=reject_constant)
    except (ValueError, RecursionError, MemoryError):
        raise _Malformed("Malformed or excessively nested JSON.") from None


def _response_schema(response: dict[str, Any]) -> dict[str, Any]:
    content = response.get("content", {})
    if not isinstance(content, dict):
        return {"type": "unknown"}
    text = content.get("text")
    if isinstance(text, str) and len(text) <= 50_000 and content.get("encoding") != "base64":
        try:
            return _schema(_json_loads(text))
        except _Malformed:
            pass
    return {"type": "unparsed", "mime_type": str(content.get("mimeType", ""))[:100]}


def _protocol(ctx: _Context, suffix: str, allow_json: bool) -> None:
    text = _decode(ctx)
    if suffix in (".json", ".har"):
        if not allow_json:
            raise _Unsupported("JSON/HAR protocol parsing requires allow_json=True.")
        if ctx.current_text_truncated:
            ctx.limit("Truncated JSON/HAR is not parsed; no request facts emitted.")
            return
        value = _json_loads(text)
        if not isinstance(value, dict):
            raise _Malformed("Protocol JSON must be an object (HAR or a static schema/specification).")
        if "log" not in value:
            ctx.evidence("protocol_schema", _schema(value), line=1, offset=0)
            ctx.infer("This JSON shape is a static specification/schema candidate, not an observed exchange or proof of server behavior.")
            return
        log = value["log"]
        if not isinstance(log, dict) or not isinstance(log.get("entries"), list):
            raise _Malformed("HAR log.entries must be a list.")
        entries = log["entries"]
        if len(entries) > MAX_ITEMS:
            ctx.limit("HAR requests truncated at 200 entries.")
        for index, entry in enumerate(entries[:MAX_ITEMS]):
            ctx.checkpoint()
            if not isinstance(entry, dict) or not isinstance(entry.get("request"), dict) or not isinstance(entry.get("response"), dict):
                raise _Malformed("HAR entries require request and response objects.")
            request, response = entry["request"], entry["response"]
            method, url, status = request.get("method"), request.get("url"), response.get("status")
            if not isinstance(method, str) or not re.fullmatch(r"[A-Za-z]{1,24}", method) or not isinstance(url, str) or type(status) is not int:
                raise _Malformed("HAR method, URL or response status is invalid.")
            safe = _safe_url(url)
            if not safe["domain"]:
                raise _Malformed("HAR requires a valid HTTP(S) URL.")
            # Do not copy request headers, cookies, query values, bodies or raw URLs.
            details = {"entry_index": index, "method": method.upper(), **safe,
                       "response_status": status, "response_schema": _response_schema(response)}
            post = request.get("postData")
            if isinstance(post, dict) and isinstance(post.get("text"), str) and len(post["text"]) <= 50_000:
                try:
                    details["request_schema"] = _schema(_json_loads(post["text"]))
                except _Malformed:
                    details["request_schema"] = {"type": "unparsed"}
            ctx.evidence("har_request", _scrub(details), line=1, offset=0)
        ctx.infer("HAR entries are supplied static records, not live traffic or independently verified transactions. Rebuild endpoint contracts only after human confirmation of the inferred schema.")
    elif suffix in (".txt", ".md"):
        count = 0
        # Raw specification text is never echoed; only method and credential-free URL components.
        for match in re.finditer(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(https?://[^\s<>\"']+|/[^\s<>\"']*)", text, re.I):
            ctx.checkpoint()
            if count >= MAX_ITEMS:
                ctx.limit("Protocol specification endpoints truncated at 200.")
                break
            raw = match.group(2)
            safe = _safe_url(raw) if raw.lower().startswith(("http://", "https://")) else {"domain": "", "path": _scrub_text(raw.split("?", 1)[0].split("#", 1)[0])}
            ctx.evidence("protocol_endpoint_text", {"method": match.group(1).upper(), **safe, "heuristic": True},
                         line=text.count("\n", 0, match.start()) + 1,
                         offset=_byte_offset(ctx, text, match.start()))
            count += 1
        if not count:
            ctx.limit("No supported METHOD /path or METHOD https://domain/path patterns found in the supplied specification.")
        ctx.infer("Text endpoint matches are heuristic specification observations only; no Bluetooth, wiretap, network capture, request or replay was performed.")
    else:
        raise _Unsupported("Protocol analysis supports opt-in HAR/JSON and TXT/MD specifications only.")


def run_analysis(request: AnalysisRequest, cancel_event: CancelEvent | None = None) -> AnalysisReport:
    """Analyze only verified manifest bytes; invalid requests/inputs fail closed.

    The manifest is the sole filesystem/authorization validator. There is no
    permissive fallback if it rejects input or is unavailable.
    """
    report = AnalysisReport("error", limitations=["Static analysis only: no execution, network, shell, model, download or runtime validation."],
                            next_steps=["Review evidence and separately labelled inferences before reconstructing anything."])
    ctx = _Context(report, cancel_event)
    if not isinstance(request, AnalysisRequest):
        report.summary = "Rejected invalid AnalysisRequest."
        return report
    try:
        ctx.checkpoint()
        manifest: InputManifest = build_manifest(
            request.root, request.paths, max_files=MAX_FILES, max_total_bytes=MAX_TOTAL_BYTES,
            max_text_bytes=MAX_TEXT_BYTES, max_binary_bytes=MAX_BINARY_BYTES,
            allow_sensitive=False, allow_json=request.allow_json)
        ctx.checkpoint()
        successful, errors, unsupported = 0, 0, 0
        for entry in manifest.entries:
            ctx.checkpoint()
            ctx.file, ctx.digest = entry.relative_path, entry.sha256
            ctx.current_text_truncated = False
            ctx.data = manifest.read_file(entry)
            ctx.checkpoint()
            # Defense against API regressions; no alternate path or direct input read.
            if len(ctx.data) != entry.size or hashlib.sha256(ctx.data).hexdigest() != entry.sha256:
                raise ManifestError("Manifest content changed.")
            ctx.evidence("file", {"size": entry.size}, offset=0)
            suffix = Path(entry.relative_path).suffix.lower()
            before = len(report.evidence)
            try:
                if request.kind == "code":
                    if suffix in (".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".h", ".cpp", ".cs", ".go", ".rs", ".rb", ".php", ".sql", ".sh", ".ps1"):
                        _code(ctx, suffix)
                    else:
                        raise _Unsupported("Unsupported source-code extension.")
                elif request.kind == "document":
                    _document(ctx, suffix)
                elif request.kind == "interface":
                    _interface(ctx, suffix)
                elif request.kind == "binary":
                    _binary(ctx)
                else:
                    _protocol(ctx, suffix, request.allow_json)
                successful += 1
            except _Unsupported as exc:
                unsupported += 1
                report.limitations.append(str(exc))
            except _Malformed as exc:
                # Malformed files contribute no partially parsed claims.
                del report.evidence[before:]
                errors += 1
                report.limitations.append(str(exc))
                ctx.evidence("parse_error", {"message": str(exc)}, offset=0)
            if len(report.limitations) > 100:
                report.limitations = report.limitations[:100]
        if errors:
            report.status = "partial" if successful or unsupported else "error"
        elif unsupported:
            report.status = "partial" if successful else "unsupported"
        else:
            report.status = "partial" if ctx.truncated else "success"
        report.summary = f"Static analysis: {successful} analyzed, {unsupported} unsupported, {errors} malformed files."
        if not manifest.entries:
            report.status, report.summary = "error", "Manifest has no authorized files."
    except _Cancelled:
        report.status, report.summary = "cancelled", "Static analysis cancelled at a cooperative checkpoint."
        report.limitations.append("No further file reads or parser steps are started after cancellation is observed.")
    except ManifestError:
        report.status, report.summary = "error", "Input manifest rejected or changed; no analysis is authorized."
        report.evidence.clear()
        report.inference.clear()
        report.limitations.append("Filesystem authorization is provided exclusively by InputManifest; no fallback validator is used.")
    except Exception:
        # Never echo parser/library exceptions (they may embed input or secrets).
        report.status, report.summary = "error", "Static analysis failed closed."
        report.evidence.clear()
        report.inference.clear()
        report.limitations.append("Unexpected input/parser failure; no speculative result was retained.")
    return report


def main(argv: list[str] | None = None) -> int:
    """CLI for the supervisor: cwd/root is its authorized input snapshot.

    Request metadata may live outside the snapshot. The result must be inside
    root (normally snapshot/out/report.json); this CLI does not create parents.
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, help="Bounded JSON request metadata file")
    parser.add_argument("--output", required=True, help="Result path inside the input snapshot root")
    args = parser.parse_args(argv)
    try:
        with Path(args.request).open("rb") as source:
            raw = source.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise ValueError("Request is too large.")
        request = AnalysisRequest.from_dict(_json_loads(raw.decode("utf-8-sig")))
        root = Path(request.root).resolve(strict=True)
        output = Path(os.path.abspath(args.output))
        # Output confinement is separate from InputManifest's INPUT validation.
        # Reject all symlink/reparse ancestors and existing targets, not resolve-
        # then-write through an attacker-controlled output path.
        output.relative_to(root)
        if any(":" in part for part in output.parts[1:]):
            raise ValueError("Result ADS paths are not allowed.")
        cursor = output
        while True:
            if cursor.exists() or cursor.is_symlink():
                info = cursor.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                    raise ValueError("Unsafe result path.")
            if cursor.parent == cursor:
                break
            cursor = cursor.parent
        if output.exists() or not output.parent.is_dir():
            raise ValueError("Result requires a new file in an existing snapshot directory.")
        result = run_analysis(request)
        encoded = result.to_json().encode("utf-8")
        if len(encoded) > MAX_RESULT_BYTES:
            raise ValueError("Result exceeds output limit.")
        with output.open("xb") as destination:
            destination.write(encoded)
        return 1 if result.status in ("error", "unsupported", "cancelled") else 0
    except Exception:
        print("Static analysis request/output rejected or analysis failed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
