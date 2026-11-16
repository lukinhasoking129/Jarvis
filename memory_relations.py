"""Explicit directed links between real active MemoryStore IDs, never inferred groups.

Uses only the injected store's SQLite connections. Construction performs no I/O;
DDL is lazy. Forgotten/deleted or otherwise inactive endpoints hide their links
immediately through joins, without modifying MemoryStore or retaining fact text.
Approval, SessionPolicy and model/context integration belong to the caller.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
import datetime as dt
import sqlite3

from memory import MemoryError, _clean, _contains_secret, _normalize


MAX_OUTGOING = 20
MAX_ACTIVE_RELATIONS = 2000
MAX_LIST_LIMIT = 300
MAX_NODE_IDS = 2000
_MAX_SQLITE_ID = 9223372036854775807

MEMORY_RELATIONS_DECLARATIONS = [
    {
        "name": "relacionar_memorias",
        "description": (
            "Cria uma relação direcionada explícita somente quando o usuário pedir. "
            "Use IDs reais de memórias ativas (memoria:id), nunca títulos ou grupos. "
            "Não infira relações nem inclua senhas ou credenciais no rótulo."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "source_id": {"type": "INTEGER", "minimum": 1},
                "target_id": {"type": "INTEGER", "minimum": 1},
                "label": {"type": "STRING", "minLength": 1, "maxLength": 80},
            },
            "required": ["source_id", "target_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desvincular_memorias",
        "description": "Remove pelo ID uma relação explícita, somente a pedido do usuário.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"relation_id": {"type": "INTEGER", "minimum": 1}},
            "required": ["relation_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "consultar_relacoes_memoria",
        "description": (
            "Lê relações explícitas de entrada e saída de uma memória ativa pelo ID real. "
            "Não executa modelos, não pesquisa por título e não infere ligações."),
        "parameters": {
            "type": "OBJECT",
            "properties": {"memory_id": {"type": "INTEGER", "minimum": 1}},
            "required": ["memory_id"],
            "additionalProperties": False,
        },
    },
]
MEMORY_RELATIONS_TOOL_NAMES = frozenset(item["name"] for item in MEMORY_RELATIONS_DECLARATIONS)

_ACTIVE_FROM = """FROM memory_relations r
    JOIN memories source ON source.id=r.source_id AND source.status='active'
    JOIN memories target ON target.id=r.target_id AND target.status='active'"""
_FIELDS = "r.id,r.source_id,r.target_id,r.label,r.created_at,r.updated_at,r.origin"


def _identifier(value):
    if type(value) is not int or not 1 <= value <= _MAX_SQLITE_ID:
        raise MemoryError("Identificador precisa ser um inteiro positivo de memória ou relação.")
    return value


def _limit(value):
    if type(value) is not int or not 1 <= value <= MAX_LIST_LIMIT:
        raise MemoryError(f"Limite precisa ser um inteiro entre 1 e {MAX_LIST_LIMIT}.")
    return value


class MemoryRelations:
    def __init__(self, memory_store):
        self.memory_store = memory_store

    @staticmethod
    def declarations():
        """Fresh schemas; callers cannot mutate subsequent declarations."""
        return deepcopy(MEMORY_RELATIONS_DECLARATIONS)

    @staticmethod
    def is_tool(name):
        return isinstance(name, str) and name in MEMORY_RELATIONS_TOOL_NAMES

    @staticmethod
    def _ensure_schema(db):
        db.execute("""CREATE TABLE IF NOT EXISTS memory_relations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER NOT NULL CHECK(source_id > 0),
            target_id INTEGER NOT NULL CHECK(target_id > 0),
            label TEXT NOT NULL,
            normalized_label TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            origin TEXT NOT NULL,
            CHECK(source_id <> target_id),
            UNIQUE(source_id,target_id,normalized_label)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS memory_relations_target "
                   "ON memory_relations(target_id,id)")

    @staticmethod
    def _validate_endpoints(db, source_id, target_id):
        count = db.execute("SELECT COUNT(*) FROM memories WHERE id IN (?,?) "
                           "AND status='active'", (source_id, target_id)).fetchone()[0]
        if count != 2:
            raise MemoryError("As duas memórias precisam existir e estar ativas.")

    @staticmethod
    def _receipt(status, relation=None, relation_id=None):
        changed = status in ("created", "deleted")
        summary = {
            "created": "Relação explícita criada.",
            "unchanged": "A relação explícita já existe; nada foi alterado.",
            "deleted": "Relação explícita removida.",
            "not_found": "Relação não encontrada; nada foi alterado.",
        }[status]
        return {"ok": True, "changed": changed, "status": status,
                "id": relation["id"] if relation is not None else relation_id,
                "relation": dict(relation) if relation is not None else None,
                "summary": summary}

    def link(self, source_id, target_id, label="relacionado", *, origin="user"):
        source_id, target_id = _identifier(source_id), _identifier(target_id)
        if source_id == target_id:
            raise MemoryError("Uma memória não pode ser relacionada a si mesma.")
        label = _clean(label, "Rótulo da relação", 80)
        origin = _clean(origin, "Origem da relação", 80)
        if _contains_secret(label) or _contains_secret(origin):
            raise MemoryError("A relação parece conter senha, token ou credencial e não foi salva.")
        # Same accent/case/word normalization as memories, with punctuation-only
        # labels kept distinct instead of all collapsing to the empty key.
        normalized = _normalize(label) or label.casefold()
        with self.memory_store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._ensure_schema(db)
            self._validate_endpoints(db, source_id, target_id)
            row = db.execute(f"SELECT {_FIELDS} FROM memory_relations r "
                             "WHERE r.source_id=? AND r.target_id=? AND r.normalized_label=?",
                             (source_id, target_id, normalized)).fetchone()
            if row is not None:
                return self._receipt("unchanged", dict(row))
            outgoing = db.execute(f"SELECT COUNT(*) {_ACTIVE_FROM} WHERE r.source_id=?",
                                  (source_id,)).fetchone()[0]
            if outgoing >= MAX_OUTGOING:
                raise MemoryError(f"Cada memória admite no máximo {MAX_OUTGOING} relações de saída ativas.")
            total = db.execute(f"SELECT COUNT(*) {_ACTIVE_FROM}").fetchone()[0]
            if total >= MAX_ACTIVE_RELATIONS:
                raise MemoryError(f"Limite de {MAX_ACTIVE_RELATIONS} relações ativas atingido.")
            now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")
            cursor = db.execute("""INSERT INTO memory_relations
                (source_id,target_id,label,normalized_label,created_at,updated_at,origin)
                VALUES (?,?,?,?,?,?,?)""",
                (source_id, target_id, label, normalized, now, now, origin))
            row = db.execute(f"SELECT {_FIELDS} FROM memory_relations r WHERE r.id=?",
                             (cursor.lastrowid,)).fetchone()
            return self._receipt("created", dict(row))

    def unlink(self, relation_id):
        relation_id = _identifier(relation_id)
        with self.memory_store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._ensure_schema(db)
            row = db.execute(f"SELECT {_FIELDS} FROM memory_relations r WHERE r.id=?",
                             (relation_id,)).fetchone()
            if row is None:
                return self._receipt("not_found", relation_id=relation_id)
            self._validate_endpoints(db, row["source_id"], row["target_id"])
            db.execute("DELETE FROM memory_relations WHERE id=?", (relation_id,))
            return self._receipt("deleted", dict(row))

    def list_for_nodes(self, ids, limit=300):
        """Induced subgraph: BOTH endpoints must belong to the supplied node IDs.

        A maximum of 2000 input IDs and 300 returned links bounds graph/context
        work. Results are fresh seven-field dictionaries, oldest ID first.
        """
        limit = _limit(limit)
        if isinstance(ids, (str, bytes, Mapping)) or not isinstance(ids, Iterable):
            raise MemoryError("Informe uma coleção de IDs reais de memória.")
        identifiers = set()
        for index, identifier in enumerate(ids):
            if index >= MAX_NODE_IDS:
                raise MemoryError(f"Informe no máximo {MAX_NODE_IDS} IDs de memória.")
            identifiers.add(_identifier(identifier))
        if not identifiers:
            return []
        values = sorted(identifiers)
        placeholders = ",".join("?" for _ in values)
        with self.memory_store.connect() as db:
            db.execute("BEGIN")
            self._ensure_schema(db)
            rows = db.execute(
                f"SELECT {_FIELDS} {_ACTIVE_FROM} WHERE r.source_id IN ({placeholders}) "
                f"AND r.target_id IN ({placeholders}) ORDER BY r.id LIMIT ?",
                (*values, *values, limit)).fetchall()
        return [dict(row) for row in rows]

    def list_for_memory(self, id, limit=30):
        """Return incident links (incoming and outgoing), active endpoints only."""
        identifier, limit = _identifier(id), _limit(limit)
        with self.memory_store.connect() as db:
            db.execute("BEGIN")
            self._ensure_schema(db)
            rows = db.execute(f"SELECT {_FIELDS} {_ACTIVE_FROM} "
                              "WHERE r.source_id=? OR r.target_id=? ORDER BY r.id LIMIT ?",
                              (identifier, identifier, limit)).fetchall()
        return [dict(row) for row in rows]

    def execute_tool(self, name, arguments, *, origin="user"):
        """Dispatch only these static tools; authorization remains the host's job."""
        try:
            if not self.is_tool(name):
                raise MemoryError("Ferramenta de relações desconhecida.")
            if not isinstance(arguments, dict):
                raise MemoryError("Argumentos da relação precisam ser um objeto.")
            allowed = {
                "relacionar_memorias": {"source_id", "target_id", "label"},
                "desvincular_memorias": {"relation_id"},
                "consultar_relacoes_memoria": {"memory_id"},
            }[name]
            if set(arguments) - allowed:
                raise MemoryError("Argumentos desconhecidos na ferramenta de relações.")
            if name == "relacionar_memorias":
                return self.link(arguments.get("source_id"), arguments.get("target_id"),
                                 arguments.get("label", "relacionado"), origin=origin)
            if name == "desvincular_memorias":
                return self.unlink(arguments.get("relation_id"))
            items = self.list_for_memory(arguments.get("memory_id"))
            return {"ok": True, "changed": False, "items": items,
                    "summary": f"{len(items)} relação(ões) explícita(s) encontrada(s)."}
        except (MemoryError, sqlite3.Error, OSError) as exc:
            message = (str(exc) if isinstance(exc, MemoryError)
                       else "As relações locais não puderam ser consultadas ou atualizadas.")
            return {"ok": False, "changed": False, "erro": message}
