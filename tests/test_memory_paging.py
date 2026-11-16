"""Complete persistent fact library with bounded pages/context; temporary SQLite only."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from memory import MEMORY_PAGE_LIMIT, MemoryError, MemoryStore


def seed_facts(store, count, kind="projeto"):
    """One temporary transaction; timestamps deliberately tie to test ID ordering."""
    with store.connect() as db:
        db.executemany("""INSERT INTO memories
            (kind,title,normalized_title,content,source,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?)""", [
                (kind, f"Fixture {index:05d}", f"fixture {index:05d}",
                 f"Conteúdo durável número {index:05d}", "manual",
                 "2020-01-02T03:04:05", "2020-01-02T03:04:05")
                for index in range(count)])


class MemoryPagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "facts.sqlite3"
        self.store = MemoryStore(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_over_one_thousand_persist_without_eviction_and_every_page_is_reachable(self):
        seed_facts(self.store, 1257)
        reopened = MemoryStore(self.path)
        self.assertEqual(reopened.count_records(), 1257)
        legacy = reopened.records()
        self.assertEqual(len(legacy), 1257)
        visited, offset = [], 0
        with patch.object(reopened, "records", side_effect=AssertionError("Page must not load legacy full list")):
            while True:
                page = reopened.records_page(offset=offset, limit=73)
                self.assertLessEqual(len(page["items"]), 73)
                self.assertEqual(page["active_total"], 1257)
                self.assertEqual(page["total"], 1257)
                self.assertEqual(page["has_previous"], bool(offset))
                visited.extend(row["id"] for row in page["items"])
                if not page["has_next"]:
                    break
                offset += 73
        self.assertEqual(visited, [row["id"] for row in legacy])
        self.assertEqual(len(set(visited)), 1257)
        self.assertEqual(reopened.count_records(), 1257)

    def test_counts_and_full_database_literal_search_kind_dates_accents(self):
        seed_facts(self.store, 203)
        target = self.store.upsert("preferencia", "Café 100%_Literal", "Prefere açúcar e canela.")["id"]
        for query in ("cafe", "açúcar", "%_", "100%_literal", "Preferência"):
            with self.subTest(query=query):
                page = self.store.records_page(query=query)
                self.assertEqual([row["id"] for row in page["items"]], [target])
                self.assertEqual(self.store.count_records(query=query), 1)
                self.assertEqual(page["active_total"], 204)
        self.assertEqual(self.store.count_records(kind="projeto", query="2020-01-02"), 203)
        self.assertEqual(self.store.records_page(query="' OR 1=1 --")["total"], 0)
        self.assertEqual(self.store.count_records(kind="projeto", query="cafe"), 0)
        self.assertEqual(self.store.records_page(query="fixture 00000")["items"][0]["title"], "Fixture 00000")

    def test_empty_invalid_pages_and_offset_clamps_after_last_page_delete(self):
        empty = self.store.records_page(offset=999)
        self.assertEqual((empty["items"], empty["offset"], empty["total"]), ([], 0, 0))
        self.assertFalse(empty["has_previous"] or empty["has_next"])
        seed_facts(self.store, 101)
        last = self.store.records_page(offset=100, limit=50)
        self.assertEqual(len(last["items"]), 1)
        self.store.forget_by_id(last["items"][0]["id"])
        clamped = self.store.records_page(offset=100, limit=50)
        self.assertEqual((clamped["offset"], len(clamped["items"]), clamped["total"]), (50, 50, 100))
        self.assertEqual(self.store.records_page(offset=1000000, limit=50)["offset"], 50)
        for kwargs in ({"offset": -1}, {"offset": True}, {"offset": 1.5},
                       {"limit": 0}, {"limit": MEMORY_PAGE_LIMIT + 1}, {"limit": True},
                       {"query": None}, {"query": "x" * 301}, {"kind": "invalid"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(MemoryError):
                self.store.records_page(**kwargs)

    def test_completed_records_are_not_active_but_legacy_include_contract_remains(self):
        seed_facts(self.store, 4)
        identifier = self.store.upsert("tarefa", "Concluída", "Feita")["id"]
        self.store.concluir_tarefa(identifier)
        self.assertEqual(self.store.count_records(), 4)
        self.assertEqual(self.store.count_records(include_forgotten=True), 5)
        page = self.store.records_page(include_forgotten=True)
        self.assertEqual((page["total"], page["active_total"]), (5, 4))
        self.assertEqual(len(self.store.records(include_forgotten=True)), 5)

    def test_old_facts_stay_recallable_without_loading_full_library_or_expanding_context(self):
        seed_facts(self.store, 1300)
        with self.store.connect() as db:
            db.execute("UPDATE memories SET content=? WHERE id=1", ("Código antigo ORION-UNICO",))
        with patch.object(self.store, "records", side_effect=AssertionError("Retrieval must stream")):
            found = self.store.search("ORION-UNICO", max_results=8)
            self.assertEqual(found[0]["id"], 1)
            context = self.store.context_for_prompt(query="ORION-UNICO", max_items=3, max_chars=200)
            self.assertIn("ORION-UNICO", context)
            self.assertLessEqual(len(context), 200)
            self.assertLessEqual(len(context.splitlines()), 3)
            bounded = self.store.context_for_prompt(max_items=100000, max_chars=1000000)
            self.assertLessEqual(len(bounded), 10000)
            self.assertLessEqual(len(bounded.splitlines()), 60)
            self.assertLessEqual(len(self.store.search("fixture", max_results=100000)), 20)
        self.assertEqual(MemoryStore(self.path).count_records(), 1300)

    def test_forget_removes_from_every_active_surface_without_affecting_other_facts(self):
        seed_facts(self.store, 225)
        self.assertTrue(self.store.forget_by_id(1))
        self.assertEqual(self.store.count_records(), 224)
        self.assertEqual(self.store.records_page(query="fixture 00000")["items"], [])
        self.assertEqual(self.store.search("00000"), [])
        self.assertNotIn("00000", self.store.context_for_prompt(query="00000"))
        self.assertIsNone(MemoryStore(self.path).get(1))
        self.assertFalse(self.store.forget_by_id(1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
