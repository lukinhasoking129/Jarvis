"""Memória local estruturada, revisável e reutilizável entre sessões."""
from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import heapq
import re
import sqlite3
import unicodedata
import uuid
from pathlib import Path

from sqlite_storage import ClosingConnection


SQL_KINDS = ("sql_tabela", "sql_relacao", "sql_consulta", "sql_regra")
KINDS = ("preferencia", "projeto", "lembrete", "rotina", "aprendizado", "tarefa", "ideia", *SQL_KINDS)
MEMORY_PAGE_LIMIT = 200
_RECORD_ORDER = ("CASE kind WHEN 'preferencia' THEN 1 WHEN 'projeto' THEN 2 "
                 "WHEN 'rotina' THEN 3 WHEN 'lembrete' THEN 4 "
                 "WHEN 'sql_tabela' THEN 5 WHEN 'sql_relacao' THEN 6 "
                 "WHEN 'sql_consulta' THEN 7 WHEN 'sql_regra' THEN 8 ELSE 9 END, "
                 "updated_at DESC, id DESC")
KIND_LABELS = {
    "preferencia": "Preferência",
    "projeto": "Projeto",
    "lembrete": "Lembrete",
    "rotina": "Rotina / comando",
    "aprendizado": "Aprendizado",
    "tarefa": "Tarefa",
    "ideia": "Ideia",
    "sql_tabela": "Tabela / view SQL",
    "sql_relacao": "Relação SQL",
    "sql_consulta": "Consulta SQL",
    "sql_regra": "Regra SQL / PL/SQL",
}

MEMORY_DECLARATIONS = [
    {
        "name": "registrar_memoria",
        "description": ("Guarda localmente um fato durável e útil sobre o usuário. Use uma vez quando "
                        "ele revelar claramente uma preferência estável, uma decisão ou estado de "
                        "projeto, ou quando corrigir algo que o Jarvis deve aprender. Não guarde "
                        "conversa casual, hipóteses, dados de terceiros, senhas ou credenciais."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "tipo": {"type": "STRING",
                         "enum": ["preferencia", "projeto", "aprendizado"]},
                "titulo": {"type": "STRING"},
                "conteudo": {"type": "STRING"},
            },
            "required": ["tipo", "titulo", "conteudo"],
        },
    },
    {
        "name": "criar_lembrete",
        "description": ("Cria ou atualiza um lembrete local somente quando o usuário pedir. 'quando' "
                        "é opcional e, quando usado, deve ser data/hora local ISO no formato "
                        "AAAA-MM-DDTHH:MM. O aviso aparece quando o Jarvis estiver aberto."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "titulo": {"type": "STRING"},
                "mensagem": {"type": "STRING"},
                "quando": {"type": "STRING"},
            },
            "required": ["titulo", "mensagem"],
        },
    },
    {
        "name": "criar_rotina",
        "description": ("Cria ou atualiza um comando personalizado somente quando o usuário definir "
                        "uma frase gatilho e as ações desejadas. Opcionalmente agenda por horário "
                        "local HH:MM ou pela abertura de um aplicativo. Gatilhos automáticos sempre "
                        "pedem autorização antes de iniciar. As ações continuam limitadas às "
                        "ferramentas seguras e à configuração de confirmação."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "nome": {"type": "STRING"},
                "gatilho": {"type": "STRING"},
                "instrucoes": {"type": "STRING"},
                "horario": {"type": "STRING"},
                "aplicativo": {"type": "STRING"},
            },
            "required": ["nome", "gatilho", "instrucoes"],
        },
    },
    {
        "name": "esquecer_memoria",
        "description": ("Desativa uma memória pelo tipo e título. Use somente quando o usuário pedir "
                        "explicitamente para esquecer, remover ou apagar essa memória."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "tipo": {"type": "STRING", "enum": list(KINDS)},
                "titulo": {"type": "STRING"},
            },
            "required": ["tipo", "titulo"],
        },
    },
    {
        "name": "registrar_conhecimento_sql",
        "description": ("Guarda conhecimento técnico durável fornecido pelo usuário sobre seu trabalho "
                        "no SQL Developer: tabelas/views e colunas, relações/chaves, consultas úteis "
                        "ou regras SQL/PLSQL. Atualize pelo mesmo nome quando ele corrigir a estrutura. "
                        "Não guarde valores de linhas, credenciais ou strings de conexão."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "tipo": {"type": "STRING", "enum": list(SQL_KINDS)},
                "nome": {"type": "STRING"},
                "descricao": {"type": "STRING"},
            },
            "required": ["tipo", "nome", "descricao"],
        },
    },
    {
        "name": "consultar_memoria",
        "description": ("Pesquisa a memória local por assunto, nome de tabela, coluna, relação, "
                        "projeto, preferência ou rotina. Use quando o contexto atual não trouxer "
                        "detalhes suficientes. Esta ferramenta somente lê; não altera registros."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "consulta": {"type": "STRING"},
                "tipo": {"type": "STRING", "enum": list(KINDS)},
            },
            "required": ["consulta"],
        },
    },
]

MEMORY_TOOL_NAMES = {item["name"] for item in MEMORY_DECLARATIONS}


class MemoryError(Exception):
    pass


QUERY_STOPWORDS = {
    "a", "ao", "aos", "as", "com", "como", "da", "das", "de", "do", "dos",
    "e", "em", "essa", "esse", "esta", "este", "eu", "foi", "no", "nos", "na",
    "nas", "o", "os", "ou", "para", "pela", "pelo", "por", "que", "se", "sem",
    "tem", "uma", "um", "uso", "utilizo",
}


def _normalize(value):
    normalized = unicodedata.normalize("NFKD", value)
    plain = "".join(character for character in normalized
                    if not unicodedata.combining(character))
    return " ".join("".join(character if character.isalnum() else " "
                            for character in plain.lower()).split())


def _query_terms(value, maximum=80):
    """Prioriza nomes SQL mesmo quando aparecem depois de um bloco explicativo longo."""
    technical = re.findall(
        r"(?i)\b[a-z][a-z0-9$#]*(?:[._][a-z0-9_$#]+)+\b", value)
    candidates = []
    for identifier in technical:
        candidates.extend(_normalize(identifier).split())
    candidates.extend(word for word in _normalize(value).split()
                      if len(word) >= 2 and word not in QUERY_STOPWORDS)
    return list(dict.fromkeys(candidates))[:maximum]


def _clean(value, label, maximum):
    if not isinstance(value, str):
        raise MemoryError(f"{label} inválido.")
    value = " ".join(value.strip().split())
    if not value or len(value) > maximum or any(ord(character) < 32 for character in value):
        raise MemoryError(f"{label} precisa ter entre 1 e {maximum} caracteres.")
    return value


def _contains_secret(value):
    lowered = value.lower()
    return ("-----begin " in lowered and "private key-----" in lowered) or \
        "api_key=" in lowered or "apikey=" in lowered or \
        "access_token=" in lowered or "refresh_token=" in lowered or \
        "client_secret" in lowered or "bearer " in lowered or \
        "jdbc:oracle:" in lowered or "connection string" in lowered or \
        re.search(r"(?i)\b(?:password|pwd)\s*[:=]\s*\S+", value) is not None or \
        re.search(r"AIza[0-9A-Za-z_-]{20,}", value) is not None or \
        re.search(r"(?i)\bsenha\s*[:=]\s*\S+", value) is not None or \
        re.search(r"(?i)\b(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|"
                  r"client[_ -]?secret|token|password|senha|pwd)\s*[:=]\s*\S+", value) is not None or \
        re.search(r"(?i)\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,})", value) is not None or \
        re.search(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/:]+:[^\s/@]+@", value) is not None


def _due_at(value):
    if value in (None, ""):
        return None
    value = _clean(value, "Data do lembrete", 40).replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        raise MemoryError("Use a data local no formato AAAA-MM-DDTHH:MM.") from None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    lower = dt.datetime.now() - dt.timedelta(days=1)
    upper = dt.datetime.now() + dt.timedelta(days=3650)
    if not lower <= parsed <= upper:
        raise MemoryError("A data do lembrete está fora do intervalo permitido.")
    return parsed.isoformat(timespec="minutes")


def validate_reminder(description, when, recurring=False, recurrence="diario"):
    """Shared domain validation for action preflight and persistence."""
    description = _clean(description, "Descrição do lembrete", 500)
    if _contains_secret(description):
        raise MemoryError("O lembrete parece conter senha, token ou credencial.")
    due = _due_at(when)
    if due is None:
        raise MemoryError("Informe a data e hora do lembrete.")
    if type(recurring) is not bool:
        raise MemoryError("Recorrente precisa ser verdadeiro ou falso.")
    if recurrence not in ("diario", "semanal", "mensal"):
        raise MemoryError("Recorrência deve ser diario, semanal ou mensal.")
    return {"descricao": description, "quando": due, "recorrente": recurring,
            "recorrencia_tipo": recurrence}


def local_calendar_date(value):
    """ISO timestamp's local calendar day; naive stored timestamps are local.

    Use the OS conversion for each instant, not today's fixed UTC offset (DST).
    Invalid/missing timestamps carry no date and must not be guessed.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _local_reminder_time(now=None):
    now = now or dt.datetime.now()
    if now.tzinfo is not None:
        now = now.astimezone().replace(tzinfo=None)
    return now


def _next_reminder_due(due, recurrence, anchor_day, now):
    """Skip missed repetitions; monthly schedules retain their original day."""
    due = dt.datetime.fromisoformat(due)
    if recurrence in ("diario", "semanal"):
        interval = dt.timedelta(days=1 if recurrence == "diario" else 7)
        return due + max(1, (now - due) // interval + 1) * interval
    if recurrence != "mensal" or not 1 <= anchor_day <= 31:
        raise MemoryError("Recorrência do lembrete inválida; revise o agendamento.")
    months = max(1, (now.year - due.year) * 12 + now.month - due.month)
    while True:
        month_index = due.year * 12 + due.month - 1 + months
        year, month = divmod(month_index, 12)
        month += 1
        candidate = due.replace(year=year, month=month,
                                day=min(anchor_day, calendar.monthrange(year, month)[1]))
        if candidate > now:
            return candidate
        months += 1


class MemoryStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.backup_path = None
        with self.connect() as db:
            # A legacy WAL may contain committed pages absent from the main file.
            # Snapshot BEFORE journal-mode/schema changes, never copy the db file.
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            version = (db.execute("SELECT version FROM learning_schema WHERE id=1").fetchone()
                       if "learning_schema" in tables else None)
            mem_columns = ({row[1] for row in db.execute("PRAGMA table_info(memories)")}
                       if "memories" in tables else set())
            learn_columns = ({row[1] for row in db.execute("PRAGMA table_info(learning_proposals)")}
                       if "learning_proposals" in tables else set())
            if version is not None and version[0] > 1:
                raise MemoryError("Banco de aprendizado de versão mais nova; atualização necessária.")
            # Check both memories and learning_proposals for required migrations
            need_mem_migration = (version is None or version[0] < 1 or
                                  (mem_columns and not {"schedule_time", "watch_app", "last_triggered",
                                                        "recurrence", "recurrence_day"} <= mem_columns))
            need_learn_migration = (learn_columns and not {"acknowledged"} <= learn_columns)
            if tables and (need_mem_migration or need_learn_migration):
                self._backup_before_migration(db)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                normalized_title TEXT NOT NULL,
                content TEXT NOT NULL,
                trigger_text TEXT NOT NULL DEFAULT '',
                due_at TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                delivered_at TEXT,
                schedule_time TEXT NOT NULL DEFAULT '',
                watch_app TEXT NOT NULL DEFAULT '',
                last_triggered TEXT,
                recurrence TEXT NOT NULL DEFAULT '',
                recurrence_day INTEGER NOT NULL DEFAULT 0,
                UNIQUE(kind, normalized_title)
            )""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(memories)")}
            migrations = {
                "schedule_time": "TEXT NOT NULL DEFAULT ''",
                "watch_app": "TEXT NOT NULL DEFAULT ''",
                "last_triggered": "TEXT",
                "recurrence": "TEXT NOT NULL DEFAULT ''",
                "recurrence_day": "INTEGER NOT NULL DEFAULT 0",
            }
            for name, definition in migrations.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE memories ADD COLUMN {name} {definition}")
            db.execute("CREATE INDEX IF NOT EXISTS memories_status_kind_updated "
                       "ON memories(status,kind,updated_at DESC,id DESC)")

    def _backup_before_migration(self, db):
        """Create a unique local, consistent SQLite snapshot (including committed WAL).

        Backups contain the old data, including later-forgotten items: forgetting is
        logical, not secure physical erasure of WAL/free pages, backups or OS copies.
        Retention/removal of these private local snapshots is the user's responsibility.
        An existing backup is never overwritten; any backup error aborts migration.
        Call before BEGIN: SQLite backup from the same write transaction can block.
        """
        if self.backup_path is not None:
            return self.backup_path
        name = f"{self.path.name}.pre-learning-v1-{uuid.uuid4().hex}.sqlite3"
        target = self.path.with_name(name)
        # Exclusive creation reserves this exact target, without overwriting anything.
        with target.open("xb"):
            pass
        try:
            with sqlite3.connect(str(target), factory=ClosingConnection) as snapshot:
                db.backup(snapshot)
                if snapshot.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise MemoryError("O backup SQLite não passou na verificação; migração cancelada.")
        except BaseException:
            target.unlink(missing_ok=True)  # Only the newly reserved, incomplete snapshot.
            raise
        self.backup_path = target
        return target

    def connect(self):
        db = sqlite3.connect(str(self.path), timeout=10, factory=ClosingConnection)
        db.row_factory = sqlite3.Row
        # Large ORDER BY listings overflow the sorter cache and would spill to a file in
        # the OS temp dir, which a Low-integrity process (or a missing TEMP) cannot create:
        # "unable to open database file". Keep transient sort data in memory instead.
        db.execute("PRAGMA temp_store=MEMORY")
        return db

    @staticmethod
    def declarations():
        return MEMORY_DECLARATIONS

    @staticmethod
    def is_tool(name):
        return name in MEMORY_TOOL_NAMES

    @staticmethod
    def _validated(kind, title, content, trigger_text="", due_at=None,
                   schedule_time="", watch_app=""):
        if kind not in KINDS:
            raise MemoryError("Tipo de memória inválido.")
        title = _clean(title, "Título", 120)
        content = _clean(content, "Conteúdo", 4000 if kind in SQL_KINDS else 1000)
        trigger_text = (_clean(trigger_text, "Gatilho", 200)
                        if trigger_text else "")
        if kind == "rotina" and not trigger_text:
            raise MemoryError("Uma rotina precisa de uma frase gatilho.")
        if kind == "rotina" and schedule_time:
            schedule_time = _clean(schedule_time, "Horário", 5)
            try:
                dt.datetime.strptime(schedule_time, "%H:%M")
            except ValueError:
                raise MemoryError("Use o horário da rotina no formato HH:MM.") from None
        else:
            schedule_time = ""
        watch_app = (_clean(watch_app, "Aplicativo observado", 120)
                     if kind == "rotina" and watch_app else "")
        due_at = _due_at(due_at) if kind == "lembrete" else None
        combined = " ".join((title, content, trigger_text, watch_app))
        if _contains_secret(combined):
            raise MemoryError("A memória parece conter senha, token ou credencial e não foi salva.")
        return title, content, trigger_text, due_at, schedule_time, watch_app

    def upsert(self, kind, title, content, trigger_text="", due_at=None,
               source="manual", schedule_time="", watch_app=""):
        title, content, trigger_text, due_at, schedule_time, watch_app = self._validated(
            kind, title, content, trigger_text, due_at, schedule_time, watch_app)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._upsert_validated(db, kind, title, content, trigger_text,
                                          due_at, source, schedule_time, watch_app)

    @staticmethod
    def _upsert_validated(db, kind, title, content, trigger_text, due_at,
                          source, schedule_time, watch_app):
        """Internal primitive for an already validated write in the caller's transaction."""
        normalized = _normalize(title)
        now = dt.datetime.now().isoformat(timespec="seconds")
        db.execute("""INSERT INTO memories
                (kind,title,normalized_title,content,trigger_text,due_at,status,
                 source,created_at,updated_at,delivered_at,schedule_time,watch_app,
                 last_triggered)
                VALUES (?,?,?,?,?,?,'active',?,?,?,NULL,?,?,NULL)
                ON CONFLICT(kind,normalized_title) DO UPDATE SET
                    title=excluded.title, content=excluded.content,
                    trigger_text=excluded.trigger_text, due_at=excluded.due_at,
                    status='active', source=excluded.source,
                    updated_at=excluded.updated_at, delivered_at=NULL,
                    schedule_time=excluded.schedule_time,
                    watch_app=excluded.watch_app,last_triggered=NULL,
                    recurrence='',recurrence_day=0""",
                (kind, title, normalized, content, trigger_text, due_at,
                 source, now, now, schedule_time, watch_app))
        identifier = db.execute(
            "SELECT id FROM memories WHERE kind=? AND normalized_title=?",
            (kind, normalized)).fetchone()[0]
        return {"id": identifier, "kind": kind, "title": title,
                "summary": f"{KIND_LABELS[kind]} atualizada: {title}"}

    def update(self, identifier, kind, title, content, trigger_text="", due_at=None,
               schedule_time="", watch_app=""):
        if type(identifier) is not int:
            raise MemoryError("Identificador de memória inválido.")
        title, content, trigger_text, due_at, schedule_time, watch_app = self._validated(
            kind, title, content, trigger_text, due_at, schedule_time, watch_app)
        now = dt.datetime.now().isoformat(timespec="seconds")
        try:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT kind,due_at,recurrence,recurrence_day FROM memories WHERE id=?",
                                 (identifier,)).fetchone()
                recurrence, recurrence_day = "", 0
                if old and old["kind"] == kind == "lembrete" and due_at is not None:
                    recurrence = old["recurrence"]
                    if old["due_at"] == due_at:
                        recurrence_day = old["recurrence_day"]
                    elif recurrence == "mensal":
                        recurrence_day = dt.datetime.fromisoformat(due_at).day
                cursor = db.execute("""UPDATE memories SET kind=?,title=?,normalized_title=?,
                    content=?,trigger_text=?,due_at=?,schedule_time=?,watch_app=?,
                    status='active',source='manual',updated_at=?,delivered_at=NULL,
                    last_triggered=NULL,recurrence=?,recurrence_day=? WHERE id=?""",
                    (kind, title, _normalize(title), content, trigger_text,
                     due_at, schedule_time, watch_app, now, recurrence, recurrence_day, identifier))
        except sqlite3.IntegrityError:
            raise MemoryError("Já existe uma memória desse tipo com o mesmo título.") from None
        if cursor.rowcount != 1:
            raise MemoryError("Memória não encontrada.")
        return identifier

    def records(self, include_forgotten=False):
        """Legacy complete list. New list UIs should use records_page instead.

        No fact-count/age eviction is performed. include_forgotten historically
        includes non-active rows (e.g. completed reminders), not erased content.
        """
        where = "" if include_forgotten else "WHERE status='active'"
        with self.connect() as db:
            rows = db.execute(
                f"SELECT * FROM memories {where} ORDER BY {_RECORD_ORDER}").fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _list_filter(query, kind, include_forgotten):
        if not isinstance(query, str) or len(query) > 300:
            raise MemoryError("Busca precisa ter até 300 caracteres.")
        if kind is not None and kind not in KINDS:
            raise MemoryError("Tipo de memória inválido.")
        clauses, params = ([] if include_forgotten else ["status='active'"]), []
        if kind is not None:
            clauses.append("kind=?")
            params.append(kind)
        if query.strip():
            clauses.append("memory_list_match(?,kind,title,content,trigger_text,source,"
                           "created_at,updated_at,due_at,schedule_time,watch_app,status,id)")
            params.append(query.strip())
        return ("WHERE " + " AND ".join(clauses) if clauses else ""), params

    @staticmethod
    def _register_list_match(db):
        def matches(query, kind, *values):
            text = " ".join(str(value) for value in
                            (kind, KIND_LABELS.get(kind, kind), *values) if value is not None)
            # Literal search: %, _ and SQL punctuation are never wildcards/code.
            # Also accept accent-insensitive typing, as in relevance retrieval.
            normalized = _normalize(query)
            return (query.casefold() in text.casefold() or
                    bool(normalized) and normalized in _normalize(text))
        db.create_function("memory_list_match", -1, matches, deterministic=True)

    def count_records(self, query="", kind=None, include_forgotten=False):
        """Exact matching row count, without loading records into Python."""
        where, params = self._list_filter(query, kind, include_forgotten)
        with self.connect() as db:
            self._register_list_match(db)
            return db.execute(f"SELECT COUNT(*) FROM memories {where}", params).fetchone()[0]

    def records_page(self, offset=0, limit=50, query="", kind=None, include_forgotten=False):
        """Bounded page over ALL matching persisted rows, not prompt candidates.

        Result: items, total (matching count), active_total (all active facts),
        offset (clamped to the last valid page), limit, has_previous, has_next.
        Counts and items share one SQLite read transaction. OFFSET traversal is
        live: concurrent edits between requests can move rows; refresh to resync.
        Limits affect returned rows only, never retention or future retrieval.
        """
        if type(offset) is not int or offset < 0:
            raise MemoryError("Deslocamento da página precisa ser um inteiro não negativo.")
        if type(limit) is not int or not 1 <= limit <= MEMORY_PAGE_LIMIT:
            raise MemoryError(f"Tamanho da página precisa estar entre 1 e {MEMORY_PAGE_LIMIT}.")
        where, params = self._list_filter(query, kind, include_forgotten)
        with self.connect() as db:
            self._register_list_match(db)
            db.execute("BEGIN")
            total = db.execute(f"SELECT COUNT(*) FROM memories {where}", params).fetchone()[0]
            active_total = db.execute("SELECT COUNT(*) FROM memories WHERE status='active'").fetchone()[0]
            offset = min(offset, ((total - 1) // limit) * limit) if total else 0
            rows = db.execute(f"SELECT * FROM memories {where} ORDER BY {_RECORD_ORDER} LIMIT ? OFFSET ?",
                              (*params, limit, offset)).fetchall()
        return {"items": [dict(row) for row in rows], "total": total,
                "active_total": active_total, "offset": offset, "limit": limit,
                "has_previous": offset > 0, "has_next": offset + len(rows) < total}

    def get(self, identifier):
        with self.connect() as db:
            row = db.execute("SELECT * FROM memories WHERE id=?", (identifier,)).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _forget_associated(db, identifiers, kind, normalized_title):
        """Remove logical learning copies, not physical WAL/backups (see backup docstring)."""
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        proposals = set()
        titles = {(kind, normalized_title)}
        if "learning_revisions" in tables:
            # IDs also catch the proposal's old title after a manual rename/retype.
            for identifier in identifiers:
                proposals.update(row[0] for row in db.execute(
                    "SELECT proposal_id FROM learning_revisions WHERE memory_id=?", (identifier,)))
        if "learning_proposals" in tables:
            for proposal in tuple(proposals):
                row = db.execute("SELECT kind,title FROM learning_proposals WHERE id=?", (proposal,)).fetchone()
                if row is not None:
                    old_title = _normalize(row["title"])
                    owner = db.execute("SELECT id FROM memories WHERE kind=? AND normalized_title=?",
                                       (row["kind"], old_title)).fetchone()
                    # A name freed by rename may now belong to an unrelated memory.
                    if owner is None or owner["id"] in identifiers:
                        titles.add((row["kind"], old_title))
            for proposal_kind, proposal_title in titles:
                for row in db.execute("SELECT id,title FROM learning_proposals WHERE kind=?", (proposal_kind,)):
                    if _normalize(row["title"]) == proposal_title:
                        if "learning_revisions" in tables:
                            owners = [owner[0] for owner in db.execute(
                                "SELECT r.memory_id FROM learning_revisions r "
                                "JOIN memories m ON m.id=r.memory_id WHERE r.proposal_id=?", (row["id"],))]
                            if any(owner not in identifiers for owner in owners):
                                continue
                        proposals.add(row["id"])
        if "learning_revisions" in tables:
            for identifier in identifiers:
                db.execute("DELETE FROM learning_revisions WHERE memory_id=?", (identifier,))
            for proposal in proposals:
                db.execute("DELETE FROM learning_revisions WHERE proposal_id=?", (proposal,))
        if "learning_proposals" in tables:
            for proposal in proposals:
                db.execute("DELETE FROM learning_proposals WHERE id=?", (proposal,))
        # Relations have no foreign key/cascade; without this they stay as orphans. Table may not exist yet.
        if "memory_relations" in tables:
            for identifier in identifiers:
                db.execute("DELETE FROM memory_relations WHERE source_id=? OR target_id=?",
                           (identifier, identifier))
        return len(proposals)

    def forget_by_id(self, identifier, *, kind=None):
        if type(identifier) is not int:
            raise MemoryError("Identificador de memória inválido.")
        if kind is not None and kind not in KINDS:
            raise MemoryError("Tipo de memória inválido.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT kind,normalized_title FROM memories WHERE id=?",
                             (identifier,)).fetchone()
            if row is None or (kind is not None and row["kind"] != kind):
                return False
            self._forget_associated(db, [identifier], row["kind"], row["normalized_title"])
            db.execute("DELETE FROM memories WHERE id=?", (identifier,))
        return True

    def forget(self, kind, title):
        if kind not in KINDS:
            raise MemoryError("Tipo de memória inválido.")
        title = _clean(title, "Título", 120)
        normalized_title = _normalize(title)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            identifiers = [row[0] for row in db.execute(
                "SELECT id FROM memories WHERE kind=? AND normalized_title=?",
                (kind, normalized_title))]
            proposals = self._forget_associated(db, identifiers, kind, normalized_title)
            cursor = db.execute("DELETE FROM memories WHERE kind=? AND normalized_title=?",
                                (kind, normalized_title))
        return cursor.rowcount or proposals

    def search(self, query, kind=None, max_results=8, query_maximum=300):
        query = _clean(query, "Consulta", query_maximum)
        if kind is not None and kind not in KINDS:
            raise MemoryError("Tipo de memória inválido.")
        terms = set(_query_terms(query))
        normalized_query = _normalize(query)
        limit = max(1, min(20, max_results))
        ranked = []
        where = "WHERE status='active'" + (" AND kind=?" if kind is not None else "")
        with self.connect() as db:
            # Stream every active candidate, keeping only the top bounded set.
            # Old facts remain searchable regardless of page/age/count.
            cursor = db.execute(f"SELECT * FROM memories {where} ORDER BY {_RECORD_ORDER}",
                                (kind,) if kind is not None else ())
            for ordinal, row in enumerate(cursor):
                record = dict(row)
                title = _normalize(record["title"])
                title_terms = set(title.split())
                body_terms = set(_normalize(
                    record["content"] + " " + record["trigger_text"]).split())
                score = len(terms & title_terms) * 5 + len(terms & body_terms) * 2
                if normalized_query in title:
                    score += 8
                if score:
                    candidate = (score, record["updated_at"], -ordinal, record)
                    if len(ranked) < limit:
                        heapq.heappush(ranked, candidate)
                    elif candidate[:3] > ranked[0][:3]:
                        heapq.heapreplace(ranked, candidate)
        return [item[3] for item in sorted(ranked, reverse=True)]

    @staticmethod
    def _context_line(record):
        label = KIND_LABELS[record["kind"]]
        if record["kind"] == "rotina":
            automatic = ""
            if record.get("schedule_time"):
                automatic += f"; horário {record['schedule_time']}"
            if record.get("watch_app"):
                automatic += f"; ao abrir {record['watch_app']}"
            return (f"[{label}] {record['title']} — quando o usuário disser "
                    f"'{record['trigger_text']}'{automatic}: {record['content']}")
        if record["kind"] == "lembrete" and record["due_at"]:
            recurrence = f"; recorrência {record['recurrence']}" if record.get("recurrence") else ""
            return (f"[{label}] {record['title']} — {record['content']} "
                    f"(quando: {record['due_at']}, horário local{recurrence})")
        return f"[{label}] {record['title']} — {record['content']}"

    def context_for_prompt(self, query="", max_items=60, max_chars=10000):
        # Prompt budgets are not storage/retention limits. Never materialize the
        # complete library just to construct a bounded prompt.
        max_items = max(0, min(60, max_items))
        max_chars = max(0, min(10000, max_chars))
        matched = self.search(query, max_results=16, query_maximum=6000) if query else []
        matched_ids = {record["id"] for record in matched}
        placeholders = ",".join("?" for _ in SQL_KINDS)
        with self.connect() as db:
            general = [dict(row) for row in db.execute(
                f"SELECT * FROM memories WHERE status='active' AND kind NOT IN ({placeholders}) "
                f"ORDER BY {_RECORD_ORDER} LIMIT ?", (*SQL_KINDS, max_items + len(matched)))]
            records = matched + [record for record in general if record["id"] not in matched_ids]
            if not query and len(records) < max_items:
                records += [dict(row) for row in db.execute(
                    f"SELECT * FROM memories WHERE status='active' AND kind IN ({placeholders}) "
                    f"ORDER BY {_RECORD_ORDER} LIMIT ?", (*SQL_KINDS, max_items - len(records)))]
        records = records[:max_items]
        if not records:
            return "Nenhuma memória personalizada foi registrada ainda."
        lines = []
        for record in records:
            line = self._context_line(record)
            if sum(len(item) + 1 for item in lines) + len(line) > max_chars:
                break
            lines.append(line)
        return "\n".join(lines)

    def criar_lembrete(self, descricao, quando, recorrente=False, recorrencia_tipo="diario"):
        values = validate_reminder(descricao, quando, recorrente, recorrencia_tipo)
        description, due = values["descricao"], values["quando"]
        # Same description updates its reminder, as with named memory reminders.
        # Long descriptions must not collide merely because their first 120 chars match.
        title = description if len(description) <= 120 else (
            description[:108] + " · " + hashlib.sha256(description.encode("utf-8")).hexdigest()[:8])
        title, content, trigger, due, schedule, app = self._validated(
            "lembrete", title, description, due_at=due)
        recurrence = recorrencia_tipo if recorrente else ""
        anchor_day = dt.datetime.fromisoformat(due).day if recurrence == "mensal" else 0
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            result = self._upsert_validated(db, "lembrete", title, content, trigger, due,
                                            "local_action", schedule, app)
            db.execute("UPDATE memories SET recurrence=?,recurrence_day=? WHERE id=?",
                       (recurrence, anchor_day, result["id"]))
        return {**result, "due_at": due, "recurrence": recurrence}

    def due_reminders(self, now=None):
        """Read pending deliveries without consuming them before the UI succeeds."""
        stamp = _local_reminder_time(now).isoformat(timespec="minutes")
        with self.connect() as db:
            rows = db.execute("""SELECT * FROM memories
                WHERE kind='lembrete' AND status='active' AND due_at IS NOT NULL
                  AND due_at<=? ORDER BY due_at,id""", (stamp,)).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _acknowledge_reminder(db, identifier, due_at, now):
        row = db.execute("""SELECT * FROM memories WHERE id=? AND kind='lembrete'
            AND status='active' AND due_at=? AND due_at<=?""",
            (identifier, due_at, now.isoformat(timespec="minutes"))).fetchone()
        if row is None:
            return False
        next_due = row["due_at"]
        if row["recurrence"]:
            next_due = _next_reminder_due(next_due, row["recurrence"], row["recurrence_day"], now)
            next_due = next_due.isoformat(timespec="minutes")
        stamp = now.isoformat(timespec="seconds")
        db.execute("UPDATE memories SET status=?,due_at=?,delivered_at=?,updated_at=? WHERE id=?",
                   ("active" if row["recurrence"] else "done", next_due, stamp, stamp, identifier))
        return True

    def acknowledge_reminder(self, identifier, due_at, now=None):
        if type(identifier) is not int or not isinstance(due_at, str):
            raise MemoryError("Identificador ou data do lembrete inválidos.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._acknowledge_reminder(db, identifier, due_at, _local_reminder_time(now))

    def pop_due_reminders(self, now=None):
        """Legacy atomic consumer. Interactive delivery uses read + acknowledgement."""
        now = _local_reminder_time(now)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT * FROM memories
                WHERE kind='lembrete' AND status='active' AND due_at IS NOT NULL
                  AND due_at<=? ORDER BY due_at,id""", (now.isoformat(timespec="minutes"),)).fetchall()
            for row in rows:
                self._acknowledge_reminder(db, row["id"], row["due_at"], now)
        return [dict(row) for row in rows]

    def triggered_routines(self, now=None, active_window=""):
        now = (now or dt.datetime.now()).replace(tzinfo=None)
        minute_key = now.isoformat(timespec="minutes")
        today = now.date().isoformat()
        active = _normalize(active_window) if active_window else ""
        triggered = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT * FROM memories WHERE kind='rotina'
                AND status='active' AND (schedule_time<>'' OR watch_app<>'')""").fetchall()
            for row in rows:
                last = row["last_triggered"] or ""
                by_time = row["schedule_time"] == now.strftime("%H:%M") and last != minute_key
                by_app = (bool(active) and bool(row["watch_app"]) and
                          _normalize(row["watch_app"]) in active and
                          not last.startswith(today))
                if by_time or by_app:
                    triggered.append(dict(row))
                    db.execute("UPDATE memories SET last_triggered=? WHERE id=?",
                               (minute_key, row["id"]))
        return triggered

    def execute_tool(self, name, arguments, source="live"):
        try:
            arguments = arguments if isinstance(arguments, dict) else {}
            if name == "registrar_memoria":
                saved = self.upsert(arguments.get("tipo"), arguments.get("titulo"),
                                    arguments.get("conteudo"), source=source)
            elif name == "criar_lembrete":
                saved = self.upsert(
                    "lembrete", arguments.get("titulo"), arguments.get("mensagem"),
                    due_at=arguments.get("quando"), source=source)
            elif name == "criar_rotina":
                saved = self.upsert(
                    "rotina", arguments.get("nome"), arguments.get("instrucoes"),
                    trigger_text=arguments.get("gatilho"), source=source,
                    schedule_time=arguments.get("horario") or "",
                    watch_app=arguments.get("aplicativo") or "")
            elif name == "esquecer_memoria":
                count = self.forget(arguments.get("tipo"), arguments.get("titulo"))
                if not count:
                    return {"ok": False, "erro": "Não encontrei essa memória ativa."}
                return {"ok": True, "summary": "Memória esquecida conforme pedido do usuário."}
            elif name == "registrar_conhecimento_sql":
                saved = self.upsert(arguments.get("tipo"), arguments.get("nome"),
                                    arguments.get("descricao"), source=source)
            elif name == "consultar_memoria":
                records = self.search(arguments.get("consulta"), arguments.get("tipo"), 8)
                return {"ok": True, "changed": False,
                        "summary": f"{len(records)} memória(s) encontrada(s).",
                        "items": [self._context_line(record) for record in records]}
            else:
                return {"ok": False, "erro": "Ferramenta de memória desconhecida."}
            return {"ok": True, "changed": True, **saved}
        except (MemoryError, sqlite3.Error, OSError) as exc:
            message = str(exc) if isinstance(exc, MemoryError) else "A memória local não pôde ser atualizada."
            return {"ok": False, "erro": message}

    def apply_candidates(self, candidates, source="economic"):
        if not isinstance(candidates, list):
            return []
        saved = []
        for candidate in candidates[:5]:
            if not isinstance(candidate, dict):
                continue
            kind = candidate.get("tipo")
            if kind not in KINDS:
                continue
            if kind == "rotina":
                result = self.execute_tool("criar_rotina", {
                    "nome": candidate.get("titulo"),
                    "gatilho": candidate.get("gatilho"),
                    "instrucoes": candidate.get("conteudo"),
                    "horario": candidate.get("horario"),
                    "aplicativo": candidate.get("aplicativo")}, source=source)
            elif kind == "lembrete":
                result = self.execute_tool("criar_lembrete", {
                    "titulo": candidate.get("titulo"),
                    "mensagem": candidate.get("conteudo"),
                    "quando": candidate.get("quando")}, source=source)
            elif kind in SQL_KINDS:
                result = self.execute_tool("registrar_conhecimento_sql", {
                    "tipo": kind, "nome": candidate.get("titulo"),
                    "descricao": candidate.get("conteudo")}, source=source)
            else:
                result = self.execute_tool("registrar_memoria", {
                    "tipo": kind, "titulo": candidate.get("titulo"),
                    "conteudo": candidate.get("conteudo")}, source=source)
            if result.get("ok"):
                saved.append(result)
        return saved

    @staticmethod
    def _rows_on_local_day(rows, data, fields):
        """Filter before formatting, using only documented persisted timestamps."""
        if data is None:
            return rows
        if not isinstance(data, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data):
            raise MemoryError("Data inválida. Use YYYY-MM-DD.")
        try:
            dt.date.fromisoformat(data)
        except ValueError:
            raise MemoryError("Data inválida. Use YYYY-MM-DD.") from None
        return [row for row in rows
                if any(local_calendar_date(row[field]) == data for field in fields)]

    # ─── Novos métodos para ferramentas expandidas ───
    def listar_lembretes(self, apenas_ativos=True, *, data=None):
        if type(apenas_ativos) is not bool:
            raise MemoryError("Apenas ativos precisa ser verdadeiro ou falso.")
        where = "WHERE kind='lembrete'" + (" AND status='active'" if apenas_ativos else "")
        with self.connect() as db:
            rows = db.execute(f"""SELECT id, title, content, due_at, schedule_time, 
                           watch_app, recurrence, created_at, updated_at
                           FROM memories {where}
                           ORDER BY due_at IS NULL, due_at, id""").fetchall()
        # Current saved due date only; recurring delivery history is not stored.
        rows = self._rows_on_local_day(rows, data, ("due_at",))
        if not rows:
            return "Nenhum lembrete encontrado."
        lines = []
        for row in rows:
            rec = dict(row)
            status = "✓" if rec.get("schedule_time") or rec.get("watch_app") else ""
            due = f" (para {rec['due_at']})" if rec["due_at"] else ""
            recurrence = f" (recorrência: {rec['recurrence']})" if rec["recurrence"] else ""
            lines.append(f"[{rec['id']}] {rec['title']}: {rec['content']}{due}{recurrence} {status}")
        return "\n".join(lines)

    def adicionar_tarefa(self, titulo, descricao, prioridade, vencimento, tags):
        content_parts = []
        if descricao:
            content_parts.append(f"Descrição: {descricao}")
        if prioridade:
            content_parts.append(f"Prioridade: {prioridade}")
        if vencimento:
            content_parts.append(f"Vencimento: {vencimento}")
        if tags:
            content_parts.append(f"Tags: {', '.join(tags)}")
        content = " | ".join(content_parts)
        return self.upsert("tarefa", titulo, content, source="manual")

    def listar_tarefas(self, status="pendentes", prioridade="todas", tag="", *, data=None):
        where_clauses = ["kind='tarefa'"]
        params = []
        if status == "pendentes":
            where_clauses.append("status='active'")
        elif status == "concluidas":
            where_clauses.append("status='done'")
        if prioridade != "todas":
            where_clauses.append("content LIKE ?")
            params.append(f"%Prioridade: {prioridade}%")
        if tag:
            where_clauses.append("content LIKE ?")
            params.append(f"%Tags: %{tag}%")
        where = "WHERE " + " AND ".join(where_clauses)
        with self.connect() as db:
            rows = db.execute(f"SELECT id, title, content, status, created_at, updated_at FROM memories {where} ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, updated_at DESC", params).fetchall()
        # updated_at is the latest change, NOT a durable completion timestamp.
        rows = self._rows_on_local_day(rows, data, ("created_at", "updated_at"))
        if not rows:
            return "Nenhuma tarefa encontrada."
        lines = []
        for row in rows:
            rec = dict(row)
            pri_match = re.search(r"Prioridade: (\w+)", rec.get("content", ""))
            pri = f" [{pri_match.group(1)}]" if pri_match else ""
            venc_match = re.search(r"Vencimento: ([^|]+)", rec.get("content", ""))
            venc = f" (vence: {venc_match.group(1).strip()})" if venc_match else ""
            status_icon = "✓" if rec["status"] == "done" else "○"
            lines.append(f"[{rec['id']}] {status_icon} {rec['title']}{pri}{venc}")
        return "\n".join(lines)

    def concluir_tarefa(self, identifier):
        if type(identifier) is not int:
            raise MemoryError("Identificador de tarefa inválido.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("UPDATE memories SET status='done', updated_at=? WHERE id=? AND kind='tarefa'",
                                (dt.datetime.now().isoformat(timespec="seconds"), identifier))
        if cursor.rowcount != 1:
            raise MemoryError("Tarefa não encontrada.")
        return identifier

    def remover_tarefa(self, identifier):
        if type(identifier) is not int:
            raise MemoryError("Identificador de tarefa inválido.")
        return self.forget_by_id(identifier, kind="tarefa")

    def listar_rotinas(self):
        with self.connect() as db:
            rows = db.execute("""SELECT id, title, trigger_text, schedule_time, watch_app, 
                           content, status FROM memories WHERE kind='rotina'
                           ORDER BY status DESC, title""").fetchall()
        if not rows:
            return "Nenhuma rotina configurada."
        lines = []
        for row in rows:
            rec = dict(row)
            gatilho = rec["trigger_text"]
            if rec["schedule_time"]:
                gatilho += f" (horário: {rec['schedule_time']})"
            if rec["watch_app"]:
                gatilho += f" (app: {rec['watch_app']})"
            status_icon = "●" if rec["status"] == "active" else "○"
            lines.append(f"[{rec['id']}] {status_icon} {rec['title']} — gatilho: {gatilho} → {rec['content'][:80]}...")
        return "\n".join(lines)

    def adicionar_ideia(self, titulo, descricao, categoria, prioridade, tags):
        content_parts = [f"Descrição: {descricao}"]
        content_parts.append(f"Categoria: {categoria}")
        content_parts.append(f"Prioridade: {prioridade}")
        if tags:
            content_parts.append(f"Tags: {', '.join(tags)}")
        content = " | ".join(content_parts)
        return self.upsert("ideia", titulo, content, source="manual")

    def listar_ideias(self, categoria="todas", prioridade="todas", *, data=None):
        where_clauses = ["kind='ideia'"]
        params = []
        if categoria != "todas":
            where_clauses.append("content LIKE ?")
            params.append(f"%Categoria: {categoria}%")
        if prioridade != "todas":
            where_clauses.append("content LIKE ?")
            params.append(f"%Prioridade: {prioridade}%")
        where = "WHERE " + " AND ".join(where_clauses)
        with self.connect() as db:
            rows = db.execute(f"SELECT id, title, content, status, created_at FROM memories {where} ORDER BY status DESC, updated_at DESC", params).fetchall()
        rows = self._rows_on_local_day(rows, data, ("created_at",))
        if not rows:
            return "Nenhuma ideia registrada."
        lines = []
        for row in rows:
            rec = dict(row)
            cat_match = re.search(r"Categoria: (\w+)", rec.get("content", ""))
            pri_match = re.search(r"Prioridade: (\w+)", rec.get("content", ""))
            cat = f" [{cat_match.group(1)}]" if cat_match else ""
            pri = f" [{pri_match.group(1)}]" if pri_match else ""
            status_icon = "✓" if rec["status"] == "done" else "○"
            lines.append(f"[{rec['id']}] {status_icon}{cat}{pri} {rec['title']}")
        return "\n".join(lines)

