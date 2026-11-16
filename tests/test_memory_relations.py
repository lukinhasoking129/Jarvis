"""Focused tests for MemoryRelations: temp SQLite, actual MemoryStore lifecycle, caps, forgotten endpoints."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from memory import MemoryStore
from memory_relations import MemoryRelations


class MemoryRelationsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.temp_dir.name) / "test.sqlite3")
        self.relations = MemoryRelations(self.store)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _create_memory(self, kind="preferencia", title="Teste", content="Conteúdo"):
        return self.store.upsert(kind, title, content, source="teste")

    def test_link_creates_relation(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo origem")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo destino")
        receipt = self.relations.link(src["id"], tgt["id"], "relacionado")
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["status"], "created")
        self.assertEqual(receipt["relation"]["source_id"], src["id"])
        self.assertEqual(receipt["relation"]["target_id"], tgt["id"])
        self.assertEqual(receipt["relation"]["label"], "relacionado")

    def test_link_duplicate_returns_unchanged(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo origem")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo destino")
        self.relations.link(src["id"], tgt["id"], "relacionado")
        receipt = self.relations.link(src["id"], tgt["id"], "relacionado")
        self.assertEqual(receipt["status"], "unchanged")

    def test_link_self_denied(self):
        mem = self._create_memory("preferencia", "Solo", "Conteúdo")
        with self.assertRaises(Exception):
            self.relations.link(mem["id"], mem["id"], "loop")

    def test_link_nonexistent_endpoint_denied(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo")
        with self.assertRaises(Exception):
            self.relations.link(src["id"], 99999, "relacionado")

    def test_link_forgotten_endpoint_denied(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo")
        self.store.forget_by_id(tgt["id"])
        with self.assertRaises(Exception):
            self.relations.link(src["id"], tgt["id"], "relacionado")

    def test_link_outgoing_cap(self):
        src = self._create_memory("preferencia", "Hub", "Conteúdo")
        for i in range(20):
            tgt = self._create_memory("aprendizado", f"Destino{i}", f"Conteúdo {i}")
            self.relations.link(src["id"], tgt["id"], f"link{i}")
        tgt_extra = self._create_memory("aprendizado", "Extra", "Extra")
        with self.assertRaises(Exception):
            self.relations.link(src["id"], tgt_extra["id"], "extra")

    def test_link_total_active_cap(self):
        from memory_relations import MAX_ACTIVE_RELATIONS, MAX_OUTGOING
        # Create multiple source nodes each with a few outgoing to hit total cap
        for i in range(MAX_ACTIVE_RELATIONS):
            src = self._create_memory("aprendizado", f"Origem{i}", f"Origem {i}")
            tgt = self._create_memory("projeto", f"Destino{i}", f"Destino {i}")
            self.relations.link(src["id"], tgt["id"], f"link{i}")
        # One more should hit the total cap
        final_src = self._create_memory("preferencia", "Final", "Final")
        final_tgt = self._create_memory("projeto", "FinalDest", "FinalDest")
        with self.assertRaises(Exception):
            self.relations.link(final_src["id"], final_tgt["id"], "final")

    def test_unlink_removes_relation(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo")
        link = self.relations.link(src["id"], tgt["id"], "relacionado")
        relation_id = link["relation"]["id"]
        receipt = self.relations.unlink(relation_id)
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["status"], "deleted")
        self.assertEqual(receipt["relation"]["id"], relation_id)

    def test_unlink_nonexistent_not_found(self):
        receipt = self.relations.unlink(99999)
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["status"], "not_found")

    def test_list_for_memory_returns_incoming_outgoing(self):
        a = self._create_memory("preferencia", "A", "A")
        b = self._create_memory("projeto", "B", "B")
        c = self._create_memory("aprendizado", "C", "C")
        self.relations.link(a["id"], b["id"], "a_para_b")
        self.relations.link(c["id"], b["id"], "c_para_b")
        items = self.relations.list_for_memory(b["id"])
        self.assertEqual(len(items), 2)
        directions = {item["source_id"] for item in items}
        self.assertIn(a["id"], directions)
        self.assertIn(c["id"], directions)

    def test_list_for_nodes_induced_subgraph(self):
        a = self._create_memory("preferencia", "A", "A")
        b = self._create_memory("projeto", "B", "B")
        c = self._create_memory("aprendizado", "C", "C")
        self.relations.link(a["id"], b["id"], "a_para_b")
        self.relations.link(b["id"], c["id"], "b_para_c")
        self.relations.link(c["id"], a["id"], "c_para_a")
        subgraph = self.relations.list_for_nodes([a["id"], b["id"]])
        self.assertEqual(len(subgraph), 1)
        self.assertEqual(subgraph[0]["source_id"], a["id"])
        self.assertEqual(subgraph[0]["target_id"], b["id"])

    def test_list_for_nodes_respects_limit(self):
        a = self._create_memory("preferencia", "A", "A")
        targets = []
        for i in range(5):
            tgt = self._create_memory("aprendizado", f"T{i}", f"T{i}")
            targets.append(tgt["id"])
            self.relations.link(a["id"], tgt["id"], f"link{i}")
        # Induced subgraph: need both endpoints in the ID list
        subgraph = self.relations.list_for_nodes([a["id"]] + targets, limit=3)
        self.assertEqual(len(subgraph), 3)

    def test_list_for_nodes_max_ids(self):
        from memory_relations import MAX_NODE_IDS
        ids = []
        for i in range(MAX_NODE_IDS + 1):
            mem = self._create_memory("aprendizado", f"M{i}", f"M{i}")
            ids.append(mem["id"])
        with self.assertRaises(Exception):
            self.relations.list_for_nodes(ids)

    def test_invalid_label_secret_blocked(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo")
        with self.assertRaises(Exception):
            self.relations.link(src["id"], tgt["id"], "senha: 123456")

    def test_invalid_origin_secret_blocked(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo")
        with self.assertRaises(Exception):
            self.relations.link(src["id"], tgt["id"], "relacionado", origin="senha: 123456")

    def test_relation_label_normalization_dedup(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo")
        self.relations.link(src["id"], tgt["id"], "Relacionado")
        receipt = self.relations.link(src["id"], tgt["id"], "relacionado")
        self.assertEqual(receipt["status"], "unchanged")

    def test_transaction_rollback_on_error(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo")
        self.relations.link(src["id"], tgt["id"], "relacionado")
        try:
            self.relations.link(src["id"], 99999, "invalido")
        except Exception:
            pass
        items = self.relations.list_for_memory(src["id"])
        self.assertEqual(len(items), 1)

    def test_execute_tool_relacionar_memorias(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo")
        result = self.relations.execute_tool("relacionar_memorias", {"source_id": src["id"], "target_id": tgt["id"], "label": "teste"})
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertEqual(result["relation"]["label"], "teste")

    def test_execute_tool_desvincular_memorias(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo")
        link = self.relations.link(src["id"], tgt["id"], "teste")
        relation_id = link["relation"]["id"]
        result = self.relations.execute_tool("desvincular_memorias", {"relation_id": relation_id})
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertEqual(result["status"], "deleted")

    def test_execute_tool_consultar_relacoes_memoria(self):
        src = self._create_memory("preferencia", "Origem", "Conteúdo")
        tgt = self._create_memory("projeto", "Destino", "Conteúdo")
        self.relations.link(src["id"], tgt["id"], "teste")
        result = self.relations.execute_tool("consultar_relacoes_memoria", {"memory_id": src["id"]})
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["target_id"], tgt["id"])

    def test_execute_tool_unknown_tool(self):
        result = self.relations.execute_tool("ferramenta_inexistente", {})
        self.assertFalse(result["ok"])

    def test_declarations_fresh_copy(self):
        decl1 = MemoryRelations.declarations()
        decl2 = MemoryRelations.declarations()
        self.assertIsNot(decl1, decl2)
        self.assertEqual(decl1, decl2)

    def test_is_tool(self):
        self.assertTrue(MemoryRelations.is_tool("relacionar_memorias"))
        self.assertTrue(MemoryRelations.is_tool("desvincular_memorias"))
        self.assertTrue(MemoryRelations.is_tool("consultar_relacoes_memoria"))
        self.assertFalse(MemoryRelations.is_tool("ferramenta_inexistente"))


if __name__ == "__main__":
    unittest.main()