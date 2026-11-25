"""Índice local de arquivos escolhidos pelo usuário, com busca limitada e revisável."""
from __future__ import annotations

import datetime as dt
import heapq
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import unicodedata
import zipfile
from xml.etree import ElementTree

from sqlite_storage import ClosingConnection


ALLOWED_SUFFIXES = {".txt", ".md", ".sql", ".pls", ".pks", ".pkb", ".py",
                    ".json", ".pdf", ".docx"}
MAX_FILES = 3000
MAX_FILE_BYTES = 8_000_000
MAX_TEXT_PER_FILE = 200_000
MAX_TOTAL_TEXT = 100_000_000
BLOCKED_NAME_PARTS = (".env", "credential", "credentials", "secret", "private_key",
                      "id_rsa", "wallet", "token")

KNOWLEDGE_DECLARATIONS = [{
    "name": "buscar_conhecimento_local",
    "description": ("Pesquisa somente o conteúdo dos arquivos e pastas que o usuário autorizou no "
                    "painel Conhecimento. Use para localizar documentação, arquivos SQL, definições "
                    "de projeto ou trechos relevantes. O resultado é somente leitura."),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "consulta": {"type": "STRING"},
            "limite": {"type": "INTEGER", "minimum": 1, "maximum": 8},
        },
        "required": ["consulta"],
    },
}]


class KnowledgeError(Exception):
    pass


def _normalize(value):
    value = unicodedata.normalize("NFKD", value)
    value = "".join(character for character in value
                    if not unicodedata.combining(character)).lower()
    return " ".join(re.findall(r"[a-z0-9_$#_]+", value))


QUERY_STOPWORDS = {
    "a", "ao", "aos", "as", "com", "como", "da", "das", "de", "do", "dos",
    "e", "em", "essa", "esse", "esta", "este", "eu", "foi", "no", "nos", "na",
    "nas", "o", "os", "ou", "para", "pela", "pelo", "por", "que", "se", "sem",
    "tem", "uma", "um", "uso", "utilizo",
}


def _safe_query(value, maximum=300):
    if not isinstance(value, str):
        raise KnowledgeError("Consulta inválida.")
    value = " ".join(value.strip().split())
    if not value or len(value) > maximum:
        raise KnowledgeError(f"A consulta precisa ter entre 1 e {maximum} caracteres.")
    return value


def _query_terms(value, maximum=24):
    technical = [_normalize(item) for item in re.findall(
        r"(?i)\b[a-z][a-z0-9$#]*(?:[._][a-z0-9_$#]+)+\b", value)]
    general = [word for word in _normalize(value).split()
               if len(word) >= 2 and word not in QUERY_STOPWORDS]
    return list(dict.fromkeys(technical + general))[:maximum]


def _looks_sensitive(name, text):
    lowered_name = name.lower()
    lowered = text.lower()
    return (any(part in lowered_name for part in BLOCKED_NAME_PARTS) or
            "-----begin private key-----" in lowered or
            re.search(r"(?i)\b(?:password|senha|api[_ -]?key|access[_ -]?token|"
                      r"refresh[_ -]?token|client[_ -]?secret)\s*[:=]\s*['\"]?\S+", text)
            is not None)


def _extract_docx(path):
    with zipfile.ZipFile(path) as archive:
        raw = archive.read("word/document.xml")
    root = ElementTree.fromstring(raw)
    return " ".join(node.text for node in root.iter() if node.text)


def _extract_pdf(path):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise KnowledgeError("Instale novamente o Jarvis para habilitar a leitura de PDF.") from None
    reader = PdfReader(str(path))
    pieces = []
    for page in reader.pages[:200]:
        pieces.append(page.extract_text() or "")
        if sum(len(piece) for piece in pieces) >= MAX_TEXT_PER_FILE:
            break
    return "\n".join(pieces)


def extract_text(path):
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        text = _extract_pdf(path)
    elif suffix == ".docx":
        text = _extract_docx(path)
    else:
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
    text = text.replace("\x00", " ")
    return text[:MAX_TEXT_PER_FILE]


class KnowledgeBase:
    def __init__(self, path: Path, settings_path: Path):
        self.path = Path(path)
        self.settings_path = Path(settings_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL UNIQUE,
                display_path TEXT NOT NULL,
                name TEXT NOT NULL,
                suffix TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                modified_ns INTEGER NOT NULL,
                text TEXT NOT NULL,
                indexed_at TEXT NOT NULL
            )""")

    def connect(self):
        connection = sqlite3.connect(str(self.path), timeout=15, factory=ClosingConnection)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def declarations():
        return KNOWLEDGE_DECLARATIONS

    @staticmethod
    def is_tool(name):
        return name == "buscar_conhecimento_local"

    def roots(self):
        try:
            value = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        roots = value.get("roots", []) if isinstance(value, dict) else []
        return [item for item in roots if isinstance(item, str)]

    def set_roots(self, roots):
        cleaned = []
        for root in roots:
            path = Path(root).expanduser().resolve()
            if not path.is_dir():
                raise KnowledgeError(f"A pasta não existe: {path}")
            if path.parent == path:
                raise KnowledgeError("Não é permitido indexar uma unidade inteira.")
            value = str(path)
            if value not in cleaned:
                cleaned.append(value)
        if len(cleaned) > 12:
            raise KnowledgeError("Escolha no máximo 12 pastas.")
        temporary = self.settings_path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"roots": cleaned}, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        temporary.replace(self.settings_path)
        # Revogar uma pasta tem efeito imediato, mesmo quando a lista fica vazia.
        normalized_roots = [os.path.normcase(os.path.abspath(item)) for item in cleaned]
        with self.connect() as db:
            stored_paths = [row[0] for row in db.execute("SELECT path FROM documents")]
            for stored in stored_paths:
                normalized = os.path.normcase(os.path.abspath(stored))
                belongs = any(
                    normalized == root or normalized.startswith(root + os.sep)
                    for root in normalized_roots)
                if not belongs:
                    db.execute("DELETE FROM documents WHERE path=?", (stored,))
        return cleaned

    @staticmethod
    def _files(roots):
        count = 0
        for root_text in roots:
            root = Path(root_text)
            for current, directories, files in os.walk(root, followlinks=False):
                directories[:] = [name for name in directories
                                  if not name.startswith(".") and name.lower() not in {
                                      "node_modules", "__pycache__", ".git", ".venv", "venv"}]
                for name in files:
                    if count >= MAX_FILES:
                        return
                    path = Path(current) / name
                    if (name.startswith(".") or path.is_symlink() or
                            path.suffix.lower() not in ALLOWED_SUFFIXES):
                        continue
                    count += 1
                    yield root, path

    def index(self, progress=None, stop_event=None):
        roots = self.roots()
        if not roots:
            raise KnowledgeError("Escolha pelo menos uma pasta antes de indexar.")
        indexed = skipped = unchanged = 0
        found = set()
        now = dt.datetime.now().isoformat(timespec="seconds")
        with self.connect() as db:
            existing = {row["path"]: (row["modified_ns"], row["size_bytes"], row["text_size"])
                        for row in db.execute(
                            "SELECT path,modified_ns,size_bytes,length(text) AS text_size FROM documents")}
            total_text = sum(item[2] for item in existing.values())
            for root, path in self._files(roots):
                if stop_event is not None and stop_event.is_set():
                    break
                try:
                    stat = path.stat()
                    key = str(path.resolve())
                    found.add(key)
                    if stat.st_size <= 0 or stat.st_size > MAX_FILE_BYTES:
                        if key in existing:
                            total_text -= existing[key][2]
                            db.execute("DELETE FROM documents WHERE path=?", (key,))
                        skipped += 1
                        continue
                    signature = (stat.st_mtime_ns, stat.st_size)
                    if existing.get(key, ())[:2] == signature:
                        unchanged += 1
                        continue
                    text = extract_text(path)
                    if not text.strip() or _looks_sensitive(path.name, text):
                        if key in existing:
                            total_text -= existing[key][2]
                            db.execute("DELETE FROM documents WHERE path=?", (key,))
                        skipped += 1
                        continue
                    previous_size = existing.get(key, (0, 0, 0))[2]
                    remaining = MAX_TOTAL_TEXT - (total_text - previous_size)
                    if remaining <= 0:
                        break
                    text = text[:remaining]
                    display = str(path.relative_to(root))
                    db.execute("""INSERT INTO documents
                        (path,display_path,name,suffix,size_bytes,modified_ns,text,indexed_at)
                        VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
                        display_path=excluded.display_path,name=excluded.name,
                        suffix=excluded.suffix,size_bytes=excluded.size_bytes,
                        modified_ns=excluded.modified_ns,text=excluded.text,
                        indexed_at=excluded.indexed_at""",
                        (key, display, path.name, path.suffix.lower(), stat.st_size,
                         stat.st_mtime_ns, text, now))
                    total_text = total_text - previous_size + len(text)
                    indexed += 1
                    if progress and indexed % 10 == 0:
                        progress(indexed, path.name)
                except (OSError, ValueError, zipfile.BadZipFile, KnowledgeError):
                    skipped += 1
            for stored in existing:
                # Remover uma pasta autorizada também remove seus textos do índice.
                if stored not in found:
                    db.execute("DELETE FROM documents WHERE path=?", (stored,))
        return {"indexed": indexed, "unchanged": unchanged, "skipped": skipped,
                "files": self.count()}

    def count(self):
        with self.connect() as db:
            return db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]

    @staticmethod
    def _snippet(text, terms, maximum=700):
        lowered = _normalize(text)
        positions = [lowered.find(term) for term in terms if lowered.find(term) >= 0]
        # A posição normalizada é aproximada, mas suficiente para selecionar a região.
        center = min(positions) if positions else 0
        start = max(0, center - 180)
        snippet = " ".join(text[start:start + maximum].split())
        return snippet

    def search(self, query, limit=5, query_maximum=300):
        return self._search(query, limit, query_maximum=query_maximum, maximum=8)

    def _search(self, query, limit, *, query_maximum=300, maximum=50, extensions=()):
        """Rank the complete authorized index, retaining only the best bounded set.

        Scan one row at a time: an early SQL LIMIT can discard the best match.
        Matching and ranking share the same accent/identifier normalization.
        """
        query = _safe_query(query, query_maximum)
        if type(limit) is not int:
            raise KnowledgeError("O limite da busca precisa ser um inteiro.")
        limit = max(1, min(maximum, limit))
        terms = _query_terms(query)
        if not terms:
            return []
        where = ""
        if extensions:
            placeholders = ",".join("?" for _ in extensions)
            where = f" WHERE suffix IN ({placeholders})"
        ranked = []
        with self.connect() as db:
            rows = db.execute("""SELECT id,display_path,name,suffix,text,indexed_at
                FROM documents""" + where + " ORDER BY id", tuple(extensions))
            for row in rows:
                title = _normalize(row["name"] + " " + row["display_path"])
                body = _normalize(row["text"][:MAX_TEXT_PER_FILE])
                score = sum(8 for term in terms if term in title)
                score += sum(2 for term in terms if term in body)
                combined = title + " " + body
                score += 5 if all(term in combined for term in terms) else 0
                rank = (score, row["indexed_at"], -row["id"])
                if not score or (len(ranked) == limit and rank <= ranked[0][:3]):
                    continue
                item = {"id": row["id"], "arquivo": row["display_path"],
                        "tipo": row["suffix"], "trecho": self._snippet(row["text"], terms)}
                candidate = (*rank, item)
                if len(ranked) < limit:
                    heapq.heappush(ranked, candidate)
                else:
                    heapq.heapreplace(ranked, candidate)
        return [item[3] for item in sorted(ranked, reverse=True)]

    def context_for_prompt(self, query, max_chars=3500):
        if not query or not self.roots():
            return ""
        pieces = []
        for item in self.search(query, 4, query_maximum=6000):
            piece = f"[Arquivo autorizado: {item['arquivo']}] {item['trecho']}"
            if sum(len(value) + 1 for value in pieces) + len(piece) > max_chars:
                break
            pieces.append(piece)
        return "\n".join(pieces)

    def resolve_code_file(self, query):
        """Resolve, sem varrer o disco, um código já indexado em pasta autorizada."""
        query = _safe_query(query, 240)
        windows_query = PureWindowsPath(query)
        if (Path(query).is_absolute() or windows_query.is_absolute() or windows_query.drive or
                "\x00" in query or any(part == ".." for part in Path(query).parts) or
                any(part == ".." for part in windows_query.parts)):
            raise KnowledgeError(
                "Informe apenas o nome ou caminho relativo de um arquivo autorizado.")
        wanted = query.replace("\\", "/").casefold()
        allowed_code = {".sql", ".pls", ".pks", ".pkb", ".py", ".json", ".txt", ".md"}
        with self.connect() as db:
            rows = db.execute(
                "SELECT path,display_path,name,suffix FROM documents "
                "WHERE suffix IN ('.sql','.pls','.pks','.pkb','.py','.json','.txt','.md')"
            ).fetchall()
        exact = []
        partial = []
        for row in rows:
            name = row["name"].casefold()
            display = row["display_path"].replace("\\", "/").casefold()
            if wanted in (name, display):
                exact.append(row)
            elif wanted in name or wanted in display:
                partial.append(row)
        matches = exact or partial
        if not matches:
            raise KnowledgeError(
                f"Não encontrei '{query}' no índice das pastas autorizadas. Reindexe a pasta se o arquivo for novo.")
        if len(matches) > 1:
            choices = ", ".join(row["display_path"] for row in matches[:5])
            raise KnowledgeError(
                "Encontrei mais de um arquivo. Diga o caminho relativo exato: " + choices)
        row = matches[0]
        path = Path(row["path"])
        if row["suffix"] not in allowed_code or not path.is_file():
            raise KnowledgeError("O arquivo indexado não está mais disponível. Reindexe a pasta.")
        try:
            resolved = path.resolve()
            roots = [Path(root).resolve() for root in self.roots()]
        except OSError:
            raise KnowledgeError("Não consegui validar o arquivo autorizado.") from None
        if not any(resolved == root or root in resolved.parents for root in roots):
            raise KnowledgeError("Esse arquivo não pertence mais a uma pasta autorizada.")
        return resolved

    def execute_tool(self, name, arguments):
        if not self.is_tool(name):
            return {"ok": False, "erro": "Ferramenta de conhecimento desconhecida."}
        try:
            arguments = arguments if isinstance(arguments, dict) else {}
            results = self.search(arguments.get("consulta"), arguments.get("limite", 5))
            return {"ok": True, "changed": False,
                    "summary": f"{len(results)} arquivo(s) autorizado(s) encontrado(s).",
                    "items": results}
        except (KnowledgeError, sqlite3.Error, OSError) as exc:
            message = str(exc) if isinstance(exc, KnowledgeError) else "A busca local falhou."
            return {"ok": False, "erro": message}

    def buscar_arquivos(self, consulta, extensoes, limite):
        """Busca arquivos autorizados com filtro opcional de extensões."""
        _safe_query(consulta, 300)
        if not isinstance(extensoes, (list, tuple)) or any(
                not isinstance(ext, str) or not ext.strip() for ext in extensoes):
            raise KnowledgeError("Extensões precisam ser uma lista de textos não vazios.")
        allowed_exts = set()
        for ext in extensoes:
            ext = ext.strip().lower()
            if not ext.startswith("."):
                ext = "." + ext
            if ext in ALLOWED_SUFFIXES:
                allowed_exts.add(ext)
        # An unsupported requested filter must never broaden to every extension.
        if extensoes and not allowed_exts:
            return []
        return self._search(consulta, limite, extensions=sorted(allowed_exts))
