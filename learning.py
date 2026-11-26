"""Aprendizagem explícita, versionada e revisada; nunca treino ou autoedição.

A migração faz backup SQLite consistente antes da primeira mudança em banco
legado, incluindo WAL confirmado. Backups são locais, únicos e não são apagados
por esquecer: a exclusão lógica não promete apagar páginas livres, WAL, backups
ou cópias do sistema operacional. Gerencie esses arquivos privados separadamente.
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json

from memory import KINDS, MEMORY_DECLARATIONS, MemoryError, MemoryStore, _contains_secret, _normalize
from operation_guard import checkpoint

def _learning_effect(autonomous_mode):
    if autonomous_mode:
        return ("AUTÔNOMO: preferencia, projeto, aprendizado e sql_* podem virar memória ativa "
                "por autoaprovação se passarem a validação de segurança. Lembretes, rotinas e "
                "itens que exigem revisão ficam PENDENTES; nada é agendado ou executado. ")
    return ("PENDENTE: só cria proposta para revisão humana no painel, sem memória, "
            "lembrete ou rotina ativos. ")


_LEARNING_USAGE = (
    "Use para conhecimento durável explicitamente fornecido ou corrigido pelo usuário; "
    "não treina o modelo. evidencia deve copiar literalmente 8 a 500 caracteres da entrada "
    "atual confiável do usuário; nunca resumo de áudio, fonte web, hipótese ou segredo. "
    "No máximo duas tentativas por turno; bloqueado após pesquisa web. "
    "Exemplo se o usuário disse 'Prefiro respostas curtas.': "
    '{"tipo":"preferencia","titulo":"Estilo","conteudo":"Prefiro respostas curtas.",'
    '"evidencia":"Prefiro respostas curtas."}. '
    "Só anuncie o efeito confirmado pelo recibo: approved, pending, unchanged ou failed.")


LEARNING_DECLARATION = {
    "name": "propor_aprendizado",
    "description": _learning_effect(False) + _LEARNING_USAGE,
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "tipo": {"type": "STRING", "enum": list(KINDS)},
            "titulo": {"type": "STRING"},
            "conteudo": {"type": "STRING"},
            "evidencia": {"type": "STRING"},
            "gatilho": {"type": "STRING", "description": "Frase gatilho obrigatória para rotina."},
            "quando": {"type": "STRING", "description": "Lembrete: data/hora local AAAA-MM-DDTHH:MM."},
            "horario": {"type": "STRING", "description": "Rotina: horário local HH:MM opcional."},
            "aplicativo": {"type": "STRING", "description": "Rotina: aplicativo observado opcional."},
        },
        "required": ["tipo", "titulo", "conteudo", "evidencia"],
    },
}


def _provenance(value, label, *, empty=False):
    if (not isinstance(value, str) or len(value) > 120 or
            (not empty and not value) or any(ord(char) < 32 for char in value) or
            _contains_secret(value)):
        raise MemoryError(f"{label} inválido ou contém credencial.")
    return value


def candidate_from_tool(name, args):
    """Pure normalization of a legacy/new write call; never reads or writes a DB."""
    if not isinstance(args, dict):
        raise MemoryError("Sugestão inválida.")
    if name in ("registrar_memoria", "propor_aprendizado"):
        candidate = dict(args)
    elif name == "criar_lembrete":
        candidate = {"tipo": "lembrete", "titulo": args.get("titulo"),
                     "conteudo": args.get("mensagem"), "quando": args.get("quando")}
    elif name == "criar_rotina":
        candidate = {"tipo": "rotina", "titulo": args.get("nome"),
                     "conteudo": args.get("instrucoes"), "gatilho": args.get("gatilho"),
                     "horario": args.get("horario"), "aplicativo": args.get("aplicativo")}
    elif name == "registrar_conhecimento_sql":
        candidate = {"tipo": args.get("tipo"), "titulo": args.get("nome"),
                     "conteudo": args.get("descricao")}
    else:
        raise MemoryError("Ferramenta não é uma proposta de aprendizado.")
    candidate["evidencia"] = args.get("evidencia")
    return candidate


def validate_candidate(arguments, user_text, *, source="local", session_id="", turn_id=""):
    """Pure domain/evidence validation for ALL candidates before any batch effects.

    The same normalizer is used again by propose immediately before its transaction.
    Date validation uses the local clock; no network, files or database are accessed.
    """
    if not isinstance(arguments, dict) or not isinstance(user_text, str):
        raise MemoryError("Sugestão inválida.")
    source = _provenance(source, "Origem")
    session_id = _provenance(session_id, "Sessão", empty=True)
    turn_id = _provenance(turn_id, "Turno", empty=True)
    kind = arguments.get("tipo")
    title, content, trigger, due, schedule, app = MemoryStore._validated(
        kind, arguments.get("titulo"), arguments.get("conteudo"),
        arguments.get("gatilho") or "", arguments.get("quando"),
        arguments.get("horario") or "", arguments.get("aplicativo") or "")
    evidence = arguments.get("evidencia")
    # Exact substring, not case-folding/whitespace-normalized near quotation.
    if (not isinstance(evidence, str) or not 8 <= len(evidence.strip()) <= 500 or
            evidence.strip() not in user_text):
        raise MemoryError("A evidência precisa citar 8 a 500 caracteres da mensagem atual do usuário.")
    if _contains_secret(evidence):
        raise MemoryError("A evidência parece conter credencial; nada foi guardado.")
    return {"kind": kind, "title": title, "content": content, "evidence": evidence.strip(),
            "trigger_text": trigger, "due_at": due, "schedule_time": schedule, "watch_app": app,
            "source": source, "session_id": session_id, "turn_id": turn_id}


def validate_learning_tool(name, args, user_text, *, source="live", session_id="", turn_id=""):
    """Pure legacy/new tool adapter for whole-batch policy preflight."""
    return validate_candidate(candidate_from_tool(name, args), user_text, source=source,
                              session_id=session_id, turn_id=turn_id)


# ──────────────────────────────────────────────────────────────
# Auto-aprovação segura para modo autônomo
# ──────────────────────────────────────────────────────────────

AUTO_APPROVE_KINDS = frozenset({
    "preferencia", "projeto", "aprendizado",
    "sql_tabela", "sql_relacao", "sql_consulta", "sql_regra",
    "tarefa", "ideia"
})

BLOCKED_AUTO_KINDS = frozenset({"lembrete", "rotina"})


def should_auto_approve(kind: str, content: str, evidence: str) -> tuple[bool, str]:
    """Determina se um aprendizado pode ser auto-aprovado no modo autônomo."""
    if kind in BLOCKED_AUTO_KINDS:
        return False, f"kind '{kind}' requer confirmação humana (ação temporal)"
    if kind not in AUTO_APPROVE_KINDS:
        return False, f"kind '{kind}' não está na lista de auto-aprovação"
    # Verificações de segurança
    sensitive_words = ("senha", "password", "token", "secret", "chave", "api_key", "credencial")
    content_lower = content.lower()
    evidence_lower = evidence.lower()
    if any(w in content_lower for w in sensitive_words):
        return False, "conteúdo parece conter credencial"
    if any(w in evidence_lower for w in sensitive_words):
        return False, "evidência parece conter credencial"
    return True, "auto-aprovado: kind seguro, sem credenciais, evidência válida"


class LearningInbox:
    SCHEMA_VERSION = 1
    MAX_PENDING = 500          # Aumentado para modo autônomo (era 100)
    MAX_TERMINAL = 200

    def __init__(self, memory, autonomous_mode: bool = False):
        self.memory = memory
        self.backup_path = memory.backup_path
        self.autonomous_mode = autonomous_mode
        self._migrate()

    def _migrate(self):
        with self.memory.connect() as db:
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            row = (db.execute("SELECT version FROM learning_schema WHERE id=1").fetchone()
                   if "learning_schema" in tables else None)
            version = row[0] if row else 0
            if version > self.SCHEMA_VERSION:
                raise MemoryError("Banco de aprendizado de versão mais nova; atualização necessária.")
            # Check if migration is needed even when version matches (e.g., missing columns)
            columns = {row[1] for row in db.execute("PRAGMA table_info(learning_proposals)")} if "learning_proposals" in tables else set()
            required_columns = {"acknowledged", "normalized_title", "trigger_text", "due_at", "schedule_time", "watch_app", "session_id", "turn_id"}
            if version == self.SCHEMA_VERSION and required_columns <= columns:
                return
            # Snapshot precedes every schema/data mutation of this migration.
            self.backup_path = self.memory._backup_before_migration(db)
            db.execute("BEGIN IMMEDIATE")
            # Re-check under the writer lock: another inbox may have migrated meanwhile.
            db.execute("CREATE TABLE IF NOT EXISTS learning_schema "
                       "(id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL)")
            current = db.execute("SELECT version FROM learning_schema WHERE id=1").fetchone()
            # Re-check columns under lock in case another inbox migrated
            columns = {row[1] for row in db.execute("PRAGMA table_info(learning_proposals)")} if "learning_proposals" in tables else set()
            if current and current[0] != 0:
                if current[0] != self.SCHEMA_VERSION:
                    raise MemoryError("Versão de aprendizado incompatível.")
                # Version matches, but check if columns are still missing
                if required_columns <= columns:
                    return
            db.execute("""CREATE TABLE IF NOT EXISTS learning_proposals (
                id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
                evidence TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'local',
                status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
                reviewed_at TEXT, acknowledged INTEGER NOT NULL DEFAULT 0)""")
            additions = {
                "normalized_title": "TEXT NOT NULL DEFAULT ''",
                "trigger_text": "TEXT NOT NULL DEFAULT ''", "due_at": "TEXT",
                "schedule_time": "TEXT NOT NULL DEFAULT ''", "watch_app": "TEXT NOT NULL DEFAULT ''",
                "session_id": "TEXT NOT NULL DEFAULT ''", "turn_id": "TEXT NOT NULL DEFAULT ''",
                "acknowledged": "INTEGER NOT NULL DEFAULT 0",
            }
            columns = {row[1] for row in db.execute("PRAGMA table_info(learning_proposals)")}
            for name, definition in additions.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE learning_proposals ADD COLUMN {name} {definition}")
            for proposal in db.execute("SELECT id,title FROM learning_proposals").fetchall():
                db.execute("UPDATE learning_proposals SET normalized_title=? WHERE id=?",
                           (_normalize(proposal["title"]), proposal["id"]))
            db.execute("""CREATE TABLE IF NOT EXISTS learning_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, proposal_id INTEGER NOT NULL,
                memory_id INTEGER NOT NULL, previous_content TEXT,
                previous_source TEXT, new_content TEXT NOT NULL, reviewed_at TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS learning_revision_memory "
                       "ON learning_revisions(memory_id)")
            db.execute("CREATE INDEX IF NOT EXISTS learning_proposal_title "
                       "ON learning_proposals(kind,normalized_title)")
            db.execute("INSERT INTO learning_schema(id,version) VALUES (1,?) "
                       "ON CONFLICT(id) DO UPDATE SET version=excluded.version", (self.SCHEMA_VERSION,))

    def declaration(self):
        """Fresh schema describing this inbox's actual write policy, without other tools."""
        item = copy.deepcopy(LEARNING_DECLARATION)
        item["description"] = _learning_effect(self.autonomous_mode) + _LEARNING_USAGE
        return item

    def tool_declarations(self=None):
        """Read + reviewed-write adapters; class calls retain the normal-mode defaults."""
        autonomous = self.autonomous_mode if self is not None else False
        tools = []
        descriptions = {
            "registrar_memoria": "Propõe preferência, projeto ou aprendizado durável. ",
            "criar_lembrete": "Propõe lembrete local pedido pelo usuário; quando é data/hora local ISO opcional. ",
            "criar_rotina": "Propõe rotina com frase gatilho e instruções do usuário; horário/aplicativo opcionais. ",
            "registrar_conhecimento_sql": "Propõe estrutura, relação, consulta ou regra SQL; não executa SQL. ",
        }
        for original in MEMORY_DECLARATIONS:
            if original["name"] == "esquecer_memoria":
                continue
            item = copy.deepcopy(original)
            if item["name"] != "consultar_memoria":
                temporal = item["name"] in {"criar_lembrete", "criar_rotina"}
                item["description"] = (
                    descriptions[item["name"]] + _learning_effect(autonomous and not temporal) +
                    "evidencia obrigatória: citação literal de 8 a 500 caracteres da entrada atual "
                    "confiável do usuário, nunca resumo de áudio ou fonte web. Duas tentativas por turno. "
                    "Consulte o recibo antes de afirmar que guardou; proposta pendente não é memória ativa.")
                item["parameters"]["properties"]["evidencia"] = {"type": "STRING"}
                item["parameters"]["required"].append("evidencia")
            tools.append(item)
        item = copy.deepcopy(LEARNING_DECLARATION) if self is None else self.declaration()
        tools.append(item)
        return tools

    def propose_tool(self, name, args, user_text, *, source="live", session_id="", turn_id=""):
        return self.propose(candidate_from_tool(name, args), user_text, source=source,
                            session_id=session_id, turn_id=turn_id)

    @staticmethod
    def _identity(row):
        # Field boundaries are explicit; title identity follows the active-memory key.
        # Evidence/provenance never overwrite the first candidate's audit on dedup.
        # Payload is case/whitespace-sensitive (SQL literals and trigger text matter).
        return (row["kind"], _normalize(row["title"]), row["content"],
                row["trigger_text"], row["due_at"], row["schedule_time"], row["watch_app"])

    @staticmethod
    def _receipt(status, summary, *, proposal_id=None, proposal_status=None,
                 memory_id=None, memory_active=False, changed=False, created=False):
        """id aliases proposal_id; status describes this call, not historical review."""
        return {"ok": True, "status": status, "proposal_status": proposal_status,
                "changed": changed, "created": created,
                "pending": proposal_status == "pending", "approved": proposal_status == "approved",
                "id": proposal_id, "proposal_id": proposal_id, "memory_id": memory_id,
                "memory_active": memory_active, "summary": summary}

    def propose(self, arguments, user_text, *, source="local", session_id="", turn_id=""):
        """Validate one candidate; callers enforce two attempts per trusted turn.

        Returns approved/pending/unchanged after commit; domain/storage failures raise.
        Toggling autonomous mode never autoapproves existing pending proposals.
        """
        checkpoint()
        validated = validate_candidate(arguments, user_text, source=source,
                                       session_id=session_id, turn_id=turn_id)
        kind, title, content, evidence = (validated[field] for field in
                                          ("kind", "title", "content", "evidence"))
        trigger, due, schedule, app = (validated[field] for field in
                                       ("trigger_text", "due_at", "schedule_time", "watch_app"))
        source, session_id, turn_id = (validated[field] for field in ("source", "session_id", "turn_id"))
        identity = self._identity(validated)
        fingerprint = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
        with self.memory.connect() as db:
            checkpoint()
            db.execute("BEGIN IMMEDIATE")
            checkpoint()
            previous = db.execute("SELECT * FROM memories WHERE kind=? AND normalized_title=?",
                                  (kind, _normalize(title))).fetchone()
            memory_active = bool(previous and previous["status"] == "active" and
                                 self._identity(previous) == identity)
            # Also recognizes legacy hashes and equivalent unique-title spellings.
            old = next((row for row in db.execute(
                "SELECT * FROM learning_proposals WHERE kind=? AND normalized_title=? ORDER BY id DESC",
                (kind, _normalize(title))) if self._identity(row) == identity), None)
            if old:
                revision = db.execute("SELECT memory_id FROM learning_revisions WHERE proposal_id=? "
                                      "ORDER BY id DESC LIMIT 1", (old["id"],)).fetchone()
                memory_id = revision["memory_id"] if revision else (previous["id"] if memory_active else None)
                if old["status"] == "pending":
                    summary = "Sugestão já pendente de revisão; nenhuma nova proposta ou memória alterada."
                elif old["status"] == "approved":
                    summary = ("Sugestão já aprovada; memória equivalente continua ativa. Nada alterado."
                               if memory_active else "Sugestão aprovada anteriormente, mas esse conteúdo não é "
                               "a memória ativa atual. Nada reativado ou alterado.")
                else:
                    summary = "Sugestão já rejeitada; nada reativado ou alterado."
                return self._receipt("unchanged", summary, proposal_id=old["id"],
                                     proposal_status=old["status"], memory_id=memory_id,
                                     memory_active=memory_active)
            if memory_active:
                return self._receipt("unchanged", "Conteúdo equivalente já é memória ativa; "
                                     "nenhuma proposta pendente criada e nada alterado.",
                                     memory_id=previous["id"], memory_active=True)
            auto_ok, _ = (should_auto_approve(kind, content, evidence)
                          if self.autonomous_mode else (False, ""))
            if not auto_ok:
                count = db.execute("SELECT COUNT(*) FROM learning_proposals WHERE status='pending'").fetchone()[0]
                if count >= self.MAX_PENDING:
                    raise MemoryError(f"Revise as sugestões pendentes antes de criar novas (limite {self.MAX_PENDING}).")

            # Proposal, active memory and revision share the same transaction.
            if auto_ok:
                now = dt.datetime.now().isoformat(timespec="seconds")
                # Registrar proposal como approved para auditoria.
                cursor = db.execute("""INSERT INTO learning_proposals
                    (fingerprint,kind,title,normalized_title,content,evidence,source,session_id,turn_id,
                     trigger_text,due_at,schedule_time,watch_app,created_at,status,reviewed_at)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (fingerprint, kind, title, _normalize(title), content, evidence, source, session_id,
                     turn_id, trigger, due, schedule, app, now, "approved", now))
                proposal_id = cursor.lastrowid
                result = self.memory._upsert_validated(
                    db, kind, title, content, trigger, due,
                    f"auto_{source}:{proposal_id}", schedule, app)
                db.execute("""INSERT INTO learning_revisions
                    (proposal_id,memory_id,previous_content,previous_source,new_content,reviewed_at)
                     VALUES (?,?,?,?,?,?)""",
                    (proposal_id, result["id"], previous["content"] if previous else None,
                     previous["source"] if previous else None, content, now))
                self._prune_terminal(db)
                checkpoint()
                return self._receipt("approved", "Autoaprovado: memória ativa " +
                                     ("atualizada." if previous else "criada."),
                                     proposal_id=proposal_id, proposal_status="approved",
                                     memory_id=result["id"], memory_active=True, changed=True, created=True)
            
            # Fluxo normal: inserir como pending
            checkpoint()
            cursor = db.execute("""INSERT INTO learning_proposals
                (fingerprint,kind,title,normalized_title,content,evidence,source,session_id,turn_id,
                 trigger_text,due_at,schedule_time,watch_app,created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (fingerprint, kind, title, _normalize(title), content, evidence, source, session_id,
                 turn_id, trigger, due, schedule, app, dt.datetime.now().isoformat(timespec="seconds")))
            identifier = cursor.lastrowid
            checkpoint()
        return self._receipt("pending", "Sugestão enviada à revisão em MEMÓRIA → Aprendizados pendentes. "
                             "Ainda não é memória ativa.", proposal_id=identifier,
                             proposal_status="pending", created=True)

    def _prune_terminal(self, db):
        # Linked audits and proposals are pruned in the same approval transaction.
        db.execute("""DELETE FROM learning_revisions WHERE proposal_id IN
            (SELECT id FROM learning_proposals WHERE status<>'pending' AND id NOT IN
            (SELECT id FROM learning_proposals WHERE status<>'pending' ORDER BY id DESC LIMIT ?))""",
            (self.MAX_TERMINAL,))
        db.execute("""DELETE FROM learning_proposals WHERE status<>'pending' AND id NOT IN
            (SELECT id FROM learning_proposals WHERE status<>'pending' ORDER BY id DESC LIMIT ?)""",
            (self.MAX_TERMINAL,))
        db.execute("DELETE FROM learning_revisions WHERE id NOT IN "
                   "(SELECT id FROM learning_revisions ORDER BY id DESC LIMIT ?)", (self.MAX_TERMINAL,))

    def pending(self, *, unseen_only=False):
        """Por padrão traz todas as pendentes, inclusive as que o usuário mandou aguardar;
        unseen_only=True traz só as que o modal ainda não mostrou."""
        sql = "SELECT * FROM learning_proposals WHERE status='pending'"
        if unseen_only:
            sql += " AND acknowledged=0"
        with self.memory.connect() as db:
            rows = db.execute(sql + " ORDER BY id LIMIT ?", (self.MAX_PENDING,)).fetchall()
        return [dict(row) for row in rows]

    def history_for(self, memory_id, limit=20):
        """Bounded reviewed evidence for a still-existing active/done memory, never deleted audit."""
        if type(memory_id) is not int or type(limit) is not int:
            raise MemoryError("Identificador/limite de histórico inválido.")
        with self.memory.connect() as db:
            rows = db.execute("""SELECT r.*,p.kind,p.title,p.evidence,p.source,p.session_id,
                p.turn_id,p.created_at FROM learning_revisions r
                JOIN learning_proposals p ON p.id=r.proposal_id AND p.status='approved'
                JOIN memories m ON m.id=r.memory_id AND m.status IN ('active','done')
                WHERE r.memory_id=? ORDER BY r.id DESC LIMIT ?""",
                (memory_id, max(1, min(self.MAX_TERMINAL, limit)))).fetchall()
        return [dict(row) for row in rows]

    def review(self, identifier, approve):
        if type(identifier) is not int or type(approve) is not bool:
            raise MemoryError("Revisão inválida.")
        with self.memory.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM learning_proposals WHERE id=? AND status='pending'",
                             (identifier,)).fetchone()
            if row is None:
                raise MemoryError("A sugestão não está mais pendente.")
            now = dt.datetime.now().isoformat(timespec="seconds")
            if approve:
                title, content, trigger, due, schedule, app = self.memory._validated(
                    row["kind"], row["title"], row["content"], row["trigger_text"],
                    row["due_at"], row["schedule_time"], row["watch_app"])
                previous = db.execute("SELECT id,content,source FROM memories WHERE kind=? AND normalized_title=?",
                                      (row["kind"], _normalize(title))).fetchone()
                source = _provenance(row["source"], "Origem")
                result = self.memory._upsert_validated(
                    db, row["kind"], title, content, trigger, due,
                    f"reviewed_{source}:{identifier}", schedule, app)
                db.execute("""INSERT INTO learning_revisions
                    (proposal_id,memory_id,previous_content,previous_source,new_content,reviewed_at)
                    VALUES (?,?,?,?,?,?)""", (identifier, result["id"],
                    previous["content"] if previous else None,
                    previous["source"] if previous else None, content, now))
            db.execute("UPDATE learning_proposals SET status=?,reviewed_at=? WHERE id=?",
                       ("approved" if approve else "rejected", now, identifier))
            self._prune_terminal(db)
        return {"ok": True, "approved": approve}

    def acknowledge(self, identifier):
        """Aguardar: o modal não reabre sozinho; a proposta continua em pending() para a teia e a janela de revisão."""
        if type(identifier) is not int:
            raise MemoryError("Identificador inválido.")
        with self.memory.connect() as db:
            db.execute("UPDATE learning_proposals SET acknowledged=1 WHERE id=? AND status='pending'",
                       (identifier,))
        return {"ok": True, "acknowledged": True}
