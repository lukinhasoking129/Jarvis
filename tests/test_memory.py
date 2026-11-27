import datetime as dt
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from memory import MemoryError, MemoryStore
from memory_relations import MemoryRelations


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "memory.db"
        self.store = MemoryStore(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_memory_persists_and_same_normalized_title_is_updated(self):
        self.store.upsert("preferencia", "Resposta rápida", "Prefere respostas curtas.")
        self.store.upsert("preferencia", "Resposta rapida", "Prefere respostas detalhadas.")
        records = MemoryStore(self.path).records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["content"], "Prefere respostas detalhadas.")
        self.assertIn("Prefere respostas detalhadas", self.store.context_for_prompt())

    def test_large_listing_does_not_depend_on_a_writable_os_temp_directory(self):
        # ~2.4 MB of maximum SQL rows overflows SQLite's sorter cache, which would
        # spill to a file in the OS temp dir. A Low-integrity process (or any
        # unwritable/missing TEMP) must still list every active memory.
        for index in range(151):
            self.store.upsert("sql_consulta", f"Synthetic SQL {index:03d}", "\U0001fa90" * 4000,
                              source="synthetic-unicode-source")
        missing = str(Path(self.temp.name) / "missing-temp-dir")
        with patch.dict("os.environ", {"TMP": missing, "TEMP": missing,
                                       "TMPDIR": missing, "SQLITE_TMPDIR": missing}):
            records = self.store.records()
        self.assertEqual(len(records), 151)
        self.assertTrue(all(row["content"] == "\U0001fa90" * 4000 for row in records))
        self.assertFalse(Path(missing).exists())

    def test_routine_has_trigger_and_is_available_to_next_session(self):
        self.store.upsert("rotina", "Modo trabalho", "Abra o Opera GX e role a página.",
                          trigger_text="iniciar modo trabalho")
        context = MemoryStore(self.path).context_for_prompt()
        self.assertIn("iniciar modo trabalho", context)
        self.assertIn("Abra o Opera GX", context)
        with self.assertRaisesRegex(MemoryError, "frase gatilho"):
            self.store.upsert("rotina", "Sem gatilho", "Faça algo")

    def test_due_reminder_is_delivered_only_once(self):
        past = (dt.datetime.now() - dt.timedelta(minutes=2)).isoformat(timespec="minutes")
        self.store.upsert("lembrete", "Alongar", "Levante e alongue.", due_at=past)
        self.assertEqual(len(self.store.pop_due_reminders()), 1)
        self.assertEqual(self.store.pop_due_reminders(), [])

    def test_listing_all_reminders_includes_completed_without_other_memory_kinds(self):
        past = dt.datetime.now() - dt.timedelta(minutes=2)
        self.store.criar_lembrete("Já vencido", past.isoformat())
        self.store.pop_due_reminders()
        self.store.criar_lembrete("Próximo aviso", (past + dt.timedelta(days=1)).isoformat())
        self.store.upsert("preferencia", "Não é lembrete", "Texto de preferência.")
        active = self.store.listar_lembretes(True)
        all_reminders = self.store.listar_lembretes(False)
        self.assertNotIn("Já vencido", active)
        self.assertIn("Próximo aviso", active)
        self.assertIn("Já vencido", all_reminders)
        self.assertIn("Próximo aviso", all_reminders)
        self.assertNotIn("Não é lembrete", all_reminders)

    def test_pending_delivery_survives_restart_until_acknowledged(self):
        due = (dt.datetime.now() - dt.timedelta(minutes=2)).isoformat(timespec="minutes")
        saved = self.store.criar_lembrete("Avisar novamente", due)
        first = self.store.due_reminders()
        restarted = MemoryStore(self.path)
        self.assertEqual(restarted.due_reminders(), first)
        self.assertEqual(restarted.get(saved["id"])["status"], "active")
        self.assertTrue(restarted.acknowledge_reminder(saved["id"], due))
        self.assertFalse(restarted.acknowledge_reminder(saved["id"], due))
        self.assertEqual(restarted.due_reminders(), [])
        self.assertEqual(restarted.get(saved["id"])["status"], "done")

    def test_stale_acknowledgement_does_not_consume_rescheduled_reminder(self):
        due = dt.datetime.now().replace(second=0, microsecond=0) - dt.timedelta(minutes=2)
        saved = self.store.criar_lembrete("Mesmo aviso", due.isoformat())
        new_due = due + dt.timedelta(days=1)
        updated = self.store.criar_lembrete("Mesmo aviso", new_due.isoformat())
        self.assertEqual(updated["id"], saved["id"])
        self.assertFalse(self.store.acknowledge_reminder(saved["id"], due.isoformat(timespec="minutes")))
        self.assertEqual(self.store.get(saved["id"])["due_at"], new_due.isoformat(timespec="minutes"))

    def test_recurring_daily_and_weekly_skip_missed_occurrences_and_persist(self):
        due = dt.datetime.now().replace(second=0, microsecond=0) + dt.timedelta(days=1)
        for period, elapsed, next_days in (("diario", 3, 4), ("semanal", 20, 21)):
            with self.subTest(period=period):
                saved = self.store.criar_lembrete(period, due.isoformat(), True, period)
                restarted = MemoryStore(self.path)
                now = due + dt.timedelta(days=elapsed)
                self.assertTrue(restarted.acknowledge_reminder(saved["id"], saved["due_at"], now))
                record = restarted.get(saved["id"])
                self.assertEqual(record["status"], "active")
                self.assertEqual(record["due_at"], (due + dt.timedelta(days=next_days)).isoformat(timespec="minutes"))
                self.assertIn(f"recorrência: {period}", restarted.listar_lembretes())
                self.assertIn(f"recorrência {period}", restarted.context_for_prompt(period))

    def test_timezone_dates_and_delivery_use_the_same_local_time(self):
        due = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0) + dt.timedelta(days=1)
        saved = self.store.criar_lembrete("Horário convertido", due.isoformat())
        expected = due.astimezone().replace(tzinfo=None).isoformat(timespec="minutes")
        self.assertEqual(saved["due_at"], expected)
        self.assertEqual(self.store.due_reminders(due)[0]["id"], saved["id"])
        self.assertTrue(self.store.acknowledge_reminder(saved["id"], expected, due))

    def test_monthly_end_of_month_keeps_original_day_after_february(self):
        due = dt.datetime(dt.datetime.now().year + 1, 1, 31, 9)
        saved = self.store.criar_lembrete("Fechamento mensal", due.isoformat(), True, "mensal")
        self.store.acknowledge_reminder(saved["id"], saved["due_at"], due)
        february = self.store.get(saved["id"])
        self.assertEqual(dt.datetime.fromisoformat(february["due_at"]).month, 2)
        self.assertIn(dt.datetime.fromisoformat(february["due_at"]).day, (28, 29))
        # Editing the text must preserve the schedule's original 31st-day anchor.
        self.store.update(saved["id"], "lembrete", february["title"], "Texto revisado.", due_at=february["due_at"])
        restarted = MemoryStore(self.path)
        restarted.acknowledge_reminder(saved["id"], february["due_at"], dt.datetime.fromisoformat(february["due_at"]))
        self.assertEqual(restarted.get(saved["id"])["due_at"], due.replace(month=3).isoformat(timespec="minutes"))

    def test_replacing_recurring_reminder_with_one_off_clears_recurrence(self):
        due = dt.datetime.now() + dt.timedelta(days=1)
        saved = self.store.criar_lembrete("Reunião", due.isoformat(), True, "diario")
        self.store.criar_lembrete("Reunião", due.isoformat())
        self.store.pop_due_reminders(due)
        self.assertEqual(self.store.get(saved["id"])["status"], "done")

    def test_long_descriptions_do_not_collide_and_preserve_full_text(self):
        prefix = "Verificar o relatório " * 8
        due = (dt.datetime.now() + dt.timedelta(days=1)).isoformat()
        one = self.store.criar_lembrete(prefix + "do cliente A", due)
        two = self.store.criar_lembrete(prefix + "do cliente B", due)
        self.assertNotEqual(one["id"], two["id"])
        self.assertEqual(self.store.get(two["id"])["content"], prefix + "do cliente B")

    def test_recurrence_migration_backs_up_old_schema_and_preserves_data(self):
        # Simulate the deployed schema immediately before recurrence support.
        self.store.upsert("preferencia", "Legada", "Preservar este registro.")
        with self.store.connect() as db:
            db.execute("ALTER TABLE memories DROP COLUMN recurrence")
            db.execute("ALTER TABLE memories DROP COLUMN recurrence_day")
        with patch.object(MemoryStore, "_backup_before_migration", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                MemoryStore(self.path)
        with self.store.connect() as db:
            self.assertNotIn("recurrence", [r[1] for r in db.execute("PRAGMA table_info(memories)")])
        migrated = MemoryStore(self.path)
        self.assertEqual(migrated.records()[0]["content"], "Preservar este registro.")
        self.assertEqual(migrated.records()[0]["recurrence"], "")
        with closing(sqlite3.connect(migrated.backup_path)) as backup:
            self.assertNotIn("recurrence", [r[1] for r in backup.execute("PRAGMA table_info(memories)")])

    def test_secret_is_rejected_and_forgotten_item_leaves_context(self):
        with self.assertRaisesRegex(MemoryError, "senha, token ou credencial"):
            self.store.upsert("aprendizado", "Acesso", "senha=nao-guarde")
        saved = self.store.upsert("projeto", "Jarvis", "Versão 0.9 em desenvolvimento.")
        self.assertTrue(self.store.forget_by_id(saved["id"]))
        self.assertNotIn("Versão 0.9", self.store.context_for_prompt())

    def test_structured_candidates_are_validated_individually(self):
        results = self.store.apply_candidates([
            {"tipo": "preferencia", "titulo": "Voz", "conteudo": "Prefere voz masculina."},
            {"tipo": "invalido", "titulo": "Ignorar", "conteudo": "Nada"},
            {"tipo": "rotina", "titulo": "Pesquisa", "conteudo": "Abra o navegador.",
             "gatilho": "hora de pesquisar"},
        ])
        self.assertEqual(len(results), 2)
        self.assertEqual(len(self.store.records()), 2)

    def test_sql_schema_relationship_and_correction_are_searchable(self):
        first = self.store.execute_tool("registrar_conhecimento_sql", {
            "tipo": "sql_tabela", "nome": "PC_MOVIMENTO_ITEM",
            "descricao": "Colunas ID e SEQ_ITEM; ID é a chave primária."})
        self.assertTrue(first["ok"])
        self.store.execute_tool("registrar_conhecimento_sql", {
            "tipo": "sql_tabela", "nome": "pc_movimento_item",
            "descricao": "Colunas ID, SEQ_ITEM e ID_MATERIAL; ID é a chave primária."})
        self.store.execute_tool("registrar_conhecimento_sql", {
            "tipo": "sql_relacao", "nome": "ITEM para ITEM_DET",
            "descricao": "PC_MOVIMENTO_ITEM.ID relaciona PC_MOVIMENTO_ITEM_DET.ID_ITEM."})
        self.assertEqual(len(self.store.records()), 2)
        found = self.store.search("PC_MOVIMENTO_ITEM ID_MATERIAL")
        self.assertEqual(found[0]["kind"], "sql_tabela")
        self.assertIn("ID_MATERIAL", found[0]["content"])

    def test_long_plsql_prompt_can_search_memory_by_late_table_names(self):
        self.store.upsert(
            "sql_relacao", "AF para itens do processo",
            "PC_MOVIMENTO_ITEM_DET usa ID_AUTORIZACAO na AF e ID_PROCESSO_COMPRA no PI.")
        prompt = ("Pedido atual: os itens são copiados sem a marca. " * 20
                  + "pkg_autorizacao_v4.prc_insere_item_af usa PC_MOVIMENTO_ITEM_DET")
        self.assertGreater(len(prompt), 300)
        context = self.store.context_for_prompt(query=prompt)
        self.assertIn("PC_MOVIMENTO_ITEM_DET", context)

    def test_scheduled_routine_triggers_once_per_minute(self):
        now = dt.datetime.now().replace(second=0, microsecond=0)
        self.store.upsert("rotina", "Abrir trabalho", "Abrir o SQL Developer.",
                          trigger_text="iniciar trabalho",
                          schedule_time=now.strftime("%H:%M"))
        self.assertEqual(len(self.store.triggered_routines(now)), 1)
        self.assertEqual(self.store.triggered_routines(now), [])


class ForgetRemovesRelationsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "memory.db"
        self.store = MemoryStore(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def _relation_count(self):
        with closing(sqlite3.connect(str(self.path))) as db:
            return db.execute("SELECT COUNT(*) FROM memory_relations").fetchone()[0]

    def test_forget_by_id_removes_its_relations_and_keeps_the_others(self):
        relations = MemoryRelations(self.store)
        a = self.store.upsert("preferencia", "Alfa", "Conteúdo A", source="teste")["id"]
        b = self.store.upsert("projeto", "Beta", "Conteúdo B", source="teste")["id"]
        c = self.store.upsert("ideia", "Gama", "Conteúdo C", source="teste")["id"]
        relations.link(a, b, "ligado")
        relations.link(b, c, "ligado")
        self.assertEqual(self._relation_count(), 2)
        self.assertTrue(self.store.forget_by_id(b))
        self.assertEqual(self._relation_count(), 0)
        self.assertIsNotNone(self.store.get(a))
        self.assertIsNotNone(self.store.get(c))

    def test_forget_by_id_works_when_relations_table_is_missing(self):
        a = self.store.upsert("preferencia", "Alfa", "Conteúdo A", source="teste")["id"]
        with closing(sqlite3.connect(str(self.path))) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE name='memory_relations'").fetchone()[0], 0)
        self.assertTrue(self.store.forget_by_id(a))
        self.assertIsNone(self.store.get(a))


if __name__ == "__main__":
    unittest.main()
