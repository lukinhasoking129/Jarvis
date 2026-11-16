"""Real temp SQLite migrations, WAL snapshots, review metadata and logical erasure."""
import datetime as dt
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from learning import LEARNING_DECLARATION, LearningInbox
from memory import KINDS, MemoryError, MemoryStore
from sqlite_storage import ClosingConnection


class LearningMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "memory.sqlite3"

    def legacy(self, *, wal=False):
        db = sqlite3.connect(self.path)
        if wal:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("""CREATE TABLE memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT NOT NULL,title TEXT NOT NULL,
            normalized_title TEXT NOT NULL,content TEXT NOT NULL,trigger_text TEXT NOT NULL DEFAULT '',
            due_at TEXT,status TEXT NOT NULL DEFAULT 'active',source TEXT NOT NULL,
            created_at TEXT NOT NULL,updated_at TEXT NOT NULL,delivered_at TEXT,
            UNIQUE(kind,normalized_title))""")
        db.execute("""CREATE TABLE learning_proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,fingerprint TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,title TEXT NOT NULL,content TEXT NOT NULL,evidence TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'user_local',status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,reviewed_at TEXT)""")
        db.execute("""CREATE TABLE learning_revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,proposal_id INTEGER NOT NULL,
            memory_id INTEGER NOT NULL,previous_content TEXT,previous_source TEXT,
            new_content TEXT NOT NULL,reviewed_at TEXT NOT NULL)""")
        db.execute("INSERT INTO memories(kind,title,normalized_title,content,source,created_at,updated_at) "
                   "VALUES ('preferencia','Legada','legada','Conteúdo só no WAL.','manual','old','old')")
        db.execute("INSERT INTO learning_proposals(fingerprint,kind,title,content,evidence,created_at) "
                   "VALUES ('legacy','projeto','Projeto Ágil','Usamos SQLite local.',"
                   "'Usamos SQLite local.','old')")
        db.commit()
        return db

    @staticmethod
    def candidate(kind="preferencia", title="Resposta", content="Prefiro respostas curtas.", **extras):
        return {"tipo": kind, "titulo": title, "conteudo": content, "evidencia": content, **extras}

    def fresh(self):
        memory = MemoryStore(self.path)
        return memory, LearningInbox(memory)

    def test_wal_backup_precedes_legacy_memory_alter_and_learning_migration(self):
        writer = self.legacy(wal=True)
        self.addCleanup(writer.close)
        self.assertTrue(Path(str(self.path) + "-wal").stat().st_size)
        memory = MemoryStore(self.path)
        backup = memory.backup_path
        self.assertTrue(backup.is_file())
        before = backup.read_bytes()
        with sqlite3.connect(backup, factory=ClosingConnection) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT content FROM memories").fetchone()[0], "Conteúdo só no WAL.")
            self.assertNotIn("schedule_time", [row[1] for row in db.execute("PRAGMA table_info(memories)")])
            self.assertNotIn("learning_schema", [row[0] for row in db.execute("SELECT name FROM sqlite_master")])
        inbox = LearningInbox(memory)
        self.assertEqual(inbox.backup_path, backup)
        pending = inbox.pending()[0]
        self.assertEqual(pending["source"], "user_local")
        self.assertEqual(pending["normalized_title"], "projeto agil")
        self.assertEqual(pending["session_id"], "")
        inbox.review(pending["id"], True)
        restarted = LearningInbox(MemoryStore(self.path))
        self.assertEqual(restarted.pending(), [])
        self.assertEqual(len(restarted.memory.records()), 2)
        self.assertEqual(backup.read_bytes(), before)
        self.assertEqual(len(list(self.path.parent.glob("*.pre-learning-v1-*.sqlite3"))), 1)
        self.assertEqual(restarted.memory.records()[0]["content"], "Conteúdo só no WAL.")

    def test_backup_is_unique_and_failure_prevents_schema_changes(self):
        db = self.legacy()
        db.close()
        with patch.object(MemoryStore, "_backup_before_migration", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                MemoryStore(self.path)
        with sqlite3.connect(self.path, factory=ClosingConnection) as db:
            self.assertNotIn("schedule_time", [row[1] for row in db.execute("PRAGMA table_info(memories)")])
        memory = MemoryStore(self.path)
        original = memory.backup_path
        original_bytes = original.read_bytes()
        # A separate startup of an unmigrated learning database reserves a NEW file.
        second = MemoryStore(self.path)
        self.assertNotEqual(original, second.backup_path)
        self.assertEqual(original.read_bytes(), original_bytes)
        LearningInbox(second)

    def test_newer_version_is_rejected_without_overwriting(self):
        memory, _ = self.fresh()
        with memory.connect() as db:
            db.execute("UPDATE learning_schema SET version=99 WHERE id=1")
        with self.assertRaisesRegex(MemoryError, "versão mais nova"):
            LearningInbox(memory)
        with memory.connect() as db:
            self.assertEqual(db.execute("SELECT version FROM learning_schema WHERE id=1").fetchone()[0], 99)

    def test_learning_migration_ddl_and_version_roll_back_together(self):
        db = self.legacy()
        # Trigger aborts the title backfill AFTER ALTER TABLE; those ALTERs must roll back.
        db.execute("CREATE TRIGGER deny_backfill BEFORE UPDATE ON learning_proposals "
                   "BEGIN SELECT RAISE(ABORT, 'migration abort'); END")
        db.commit()
        db.close()
        memory = MemoryStore(self.path)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "migration abort"):
            LearningInbox(memory)
        with memory.connect() as db:
            self.assertNotIn("session_id", [row[1] for row in db.execute("PRAGMA table_info(learning_proposals)")])
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='learning_schema'").fetchone())
            self.assertEqual(db.execute("SELECT fingerprint FROM learning_proposals").fetchone()[0], "legacy")
            db.execute("DROP TRIGGER deny_backfill")
        self.assertEqual(len(LearningInbox(memory).pending()), 1)

    def test_every_kind_roundtrips_review_with_payload_and_provenance(self):
        memory, inbox = self.fresh()
        due = (dt.datetime.now() + dt.timedelta(days=1)).isoformat(timespec="minutes")
        for kind in KINDS:
            with self.subTest(kind=kind):
                extras = ({"gatilho": "começar trabalho", "horario": "09:30", "aplicativo": "SQL Developer"}
                          if kind == "rotina" else {"quando": due} if kind == "lembrete" else {})
                args = self.candidate(kind, kind, "O usuário forneceu este fato durável.", **extras)
                result = inbox.propose(args, args["conteudo"], source="economic", session_id="sess-1", turn_id="turn-2")
                row = next(item for item in inbox.pending() if item["id"] == result["id"])
                self.assertEqual((row["source"], row["session_id"], row["turn_id"]), ("economic", "sess-1", "turn-2"))
                self.assertFalse(any(item["kind"] == kind for item in memory.records()))
                inbox.review(result["id"], True)
                saved = next(item for item in memory.records() if item["kind"] == kind)
                self.assertEqual(saved["source"], f"reviewed_economic:{result['id']}")
                if kind == "rotina":
                    self.assertEqual((saved["trigger_text"], saved["schedule_time"], saved["watch_app"]),
                                     ("começar trabalho", "09:30", "SQL Developer"))
                if kind == "lembrete":
                    self.assertEqual(saved["due_at"], due)
                history = inbox.history_for(saved["id"])
                self.assertEqual(len(history), 1)
                self.assertEqual(history[0]["evidence"], args["evidencia"])
                self.assertEqual(history[0]["turn_id"], "turn-2")

    def test_legacy_tools_all_normalize_to_pending_and_read_declaration_is_separate(self):
        memory, inbox = self.fresh()
        evidence = "Guarde estas informações somente após revisão."
        tools = [
            ("registrar_memoria", {"tipo": "projeto", "titulo": "Projeto", "conteudo": "Usa SQLite."}),
            ("criar_lembrete", {"titulo": "Pausa", "mensagem": "Fazer uma pausa."}),
            ("criar_rotina", {"nome": "Trabalho", "instrucoes": "Abrir editor.", "gatilho": "trabalhar agora"}),
            ("registrar_conhecimento_sql", {"tipo": "sql_regra", "nome": "Regra", "descricao": "A chave é ID."}),
            ("propor_aprendizado", self.candidate("aprendizado")),
        ]
        for name, args in tools:
            result = inbox.propose_tool(name, {**args, "evidencia": evidence}, evidence,
                                        session_id="live-1", turn_id="turn-1")
            self.assertTrue(result["pending"])
        self.assertEqual(memory.records(), [])
        self.assertEqual({row["source"] for row in inbox.pending()}, {"live"})
        declarations = inbox.tool_declarations()
        self.assertEqual(len(declarations), 6)
        self.assertNotIn("esquecer_memoria", {row["name"] for row in declarations})
        for row in declarations:
            if row["name"] != "consultar_memoria":
                self.assertIn("PENDENTE", row["description"])
                self.assertIn("evidencia", row["parameters"]["required"])
        declarations[0]["parameters"]["required"].append("mutated")
        self.assertNotIn("mutated", inbox.tool_declarations()[0]["parameters"]["required"])
        self.assertEqual(set(LEARNING_DECLARATION["parameters"]["properties"]["tipo"]["enum"]), set(KINDS))
        with self.assertRaises(MemoryError):
            inbox.propose_tool("esquecer_memoria", {}, evidence)

    def test_evidence_is_exact_current_literal_and_secrets_in_all_fields_are_blocked(self):
        _, inbox = self.fresh()
        args = self.candidate()
        for evidence in ("prefiro respostas curtas.", "Prefiro  respostas curtas.", "curtas.", "x" * 501):
            with self.subTest(evidence=evidence), self.assertRaises(MemoryError):
                inbox.propose({**args, "evidencia": evidence}, args["conteudo"])
        for field in ("titulo", "conteudo", "evidencia"):
            for secret in ("senha = abc123", "api_key: abc123", "Bearer confidential", "sk-abcdefghijklmnopqrstuvwxyz"):
                changed = {**args, field: secret}
                with self.subTest(field=field, secret=secret), self.assertRaises(MemoryError):
                    inbox.propose(changed, changed["evidencia"])
        for field in ("source", "session_id", "turn_id"):
            with self.subTest(field=field), self.assertRaises(MemoryError):
                inbox.propose(args, args["conteudo"], **{field: "token=abc123"})
        self.assertEqual(inbox.pending(), [])

    def test_forget_normalized_pending_approved_done_ids_without_unrelated_deletions(self):
        memory, inbox = self.fresh()
        first = self.candidate(title="Projeto Ágil")
        approved = inbox.propose(first, first["conteudo"])
        inbox.review(approved["id"], True)
        record = memory.records()[0]
        replacement = self.candidate(title="Projeto Agil", content="Agora prefiro respostas longas.")
        inbox.propose(replacement, replacement["conteudo"])
        unrelated = self.candidate("projeto", "Projeto Agil", "Este é outro tipo de memória.")
        inbox.propose(unrelated, unrelated["conteudo"])
        # Manual rename must not orphan evidence attached via the stable memory ID.
        memory.update(record["id"], "preferencia", "Novo título", "Outro estilo revisado.")
        with memory.connect() as db:
            db.execute("UPDATE memories SET status='done' WHERE id=?", (record["id"],))
        self.assertTrue(memory.forget_by_id(record["id"]))
        self.assertEqual(inbox.history_for(record["id"]), [])
        # Linked old title also removes its pending spelling variants in the same transaction.
        self.assertEqual(memory.forget("preferencia", "PROJETO ÁGIL"), 0)
        self.assertEqual(len(inbox.pending()), 1)
        self.assertEqual(inbox.pending()[0]["kind"], "projeto")
        with memory.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning_revisions").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning_proposals").fetchone()[0], 1)

    def test_forget_all_related_title_versions_and_rolls_back_on_failure(self):
        memory, inbox = self.fresh()
        for content in ("Prefiro respostas curtas.", "Prefiro respostas completas."):
            args = self.candidate(content=content)
            result = inbox.propose(args, content)
            inbox.review(result["id"], True)
        args = self.candidate(content="Prefiro respostas em português.")
        inbox.propose(args, args["conteudo"])
        memory_id = memory.records()[0]["id"]
        with memory.connect() as db:
            db.execute("CREATE TRIGGER deny_forget BEFORE DELETE ON memories "
                       "BEGIN SELECT RAISE(ABORT, 'forget abort'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "forget abort"):
            memory.forget_by_id(memory_id)
        self.assertEqual(len(inbox.pending()), 1)
        self.assertEqual(len(inbox.history_for(memory_id)), 2)
        with memory.connect() as db:
            db.execute("DROP TRIGGER deny_forget")
        self.assertEqual(memory.forget("preferencia", "resposta"), 1)
        self.assertEqual(inbox.pending(), [])
        self.assertEqual(inbox.history_for(memory_id), [])
        with memory.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning_proposals").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning_revisions").fetchone()[0], 0)

    def test_forget_renamed_memory_does_not_erase_reused_name_owner(self):
        memory, inbox = self.fresh()
        old = self.candidate(title="Estilo antigo")
        result = inbox.propose(old, old["conteudo"])
        inbox.review(result["id"], True)
        original_id = memory.records()[0]["id"]
        memory.update(original_id, "preferencia", "Estilo novo", "Outro conteúdo.")
        reused = self.candidate(title="Estilo antigo", content="Prefiro agora explicações detalhadas.")
        result = inbox.propose(reused, reused["conteudo"])
        inbox.review(result["id"], True)
        reused_id = next(row["id"] for row in memory.records() if row["title"] == "Estilo antigo")
        pending = self.candidate(title="Estilo antigo", content="Mantenha exemplos nesta preferência.")
        inbox.propose(pending, pending["conteudo"])
        self.assertTrue(memory.forget_by_id(original_id))
        self.assertIsNotNone(memory.get(reused_id))
        self.assertEqual(len(inbox.history_for(reused_id)), 1)
        self.assertEqual(len(inbox.pending()), 1)

    def test_forget_without_learning_tables_includes_done(self):
        memory = MemoryStore(self.path)
        saved = memory.upsert("lembrete", "Pausa", "Levantar e caminhar.")
        with memory.connect() as db:
            db.execute("UPDATE memories SET status='done' WHERE id=?", (saved["id"],))
        self.assertTrue(memory.forget_by_id(saved["id"]))
        self.assertFalse(memory.forget_by_id(saved["id"]))


if __name__ == "__main__":
    unittest.main()
