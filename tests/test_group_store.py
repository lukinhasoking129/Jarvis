"""GroupStore: edições de grupo e subgrupo, sem banco de memórias (grupos.json em pasta temporária)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from group_store import DESC_MAX, NAME_MAX, GroupStore
from memory import MemoryStore

PARENT = "grupo:kind:preferencia"
OTHER = "grupo:kind:projeto"
KNOWN = [PARENT, OTHER]
GROUPS = [(PARENT, "Preferências"), (OTHER, "Projetos")]


class GroupStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "grupos.json"
        self.groups = GroupStore(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def _labels(self):
        out_groups, _ = self.groups.overlay(GROUPS, [], [])
        return {row["key"]: row["label"] for row in out_groups}

    def test_update_group_renames_main_group_and_empty_restores_original(self):
        self.groups.update_group(PARENT, "Meu jeito", "Do meu jeito", KNOWN)
        self.assertEqual(self._labels()[PARENT], "Meu jeito")
        self.assertEqual(GroupStore(self.path).groups[PARENT]["name"], "Meu jeito")
        self.groups.update_group(PARENT, "", "", KNOWN)
        self.assertEqual(self._labels()[PARENT], "Preferências")
        self.assertNotIn(PARENT, GroupStore(self.path).groups)

    def test_update_group_refuses_unknown_group(self):
        with self.assertRaisesRegex(ValueError, "Grupo não encontrado"):
            self.groups.update_group("grupo:kind:inexistente", "Nome", "", KNOWN)

    def test_create_subgroup_persists_and_shows_under_parent(self):
        key, _ = self.groups.create_subgroup(PARENT, "Trabalho", "", KNOWN)
        self.assertTrue(key.startswith("sub:"))
        out_groups, _ = self.groups.overlay(GROUPS, [], [])
        sub = next(row for row in out_groups if row["key"] == key)
        self.assertEqual(sub["parent_key"], PARENT)
        self.assertEqual(sub["label"], "Trabalho")
        self.assertIn(key, GroupStore(self.path).subgroups)

    def test_assign_node_puts_it_in_subgroup(self):
        key, _ = self.groups.create_subgroup(PARENT, "Trabalho", "", KNOWN)
        self.groups.assign("memoria:7", key, KNOWN)
        edges = [{"node_key": "memoria:7", "group_key": PARENT, "basis": "kind", "value": "preferencia"}]
        _, out_edges = self.groups.overlay(GROUPS, edges, ["memoria:7"])
        self.assertIn(key, [edge["group_key"] for edge in out_edges if edge["node_key"] == "memoria:7"])

    def test_delete_subgroup_moves_nodes_up_one_level(self):
        parent_sub, _ = self.groups.create_subgroup(PARENT, "Pai", "", KNOWN)
        child_sub, _ = self.groups.create_subgroup(parent_sub, "Filho", "", KNOWN)
        self.groups.assign("memoria:1", child_sub, KNOWN)
        self.groups.assign("memoria:2", parent_sub, KNOWN)
        self.groups.delete_subgroup(child_sub)
        self.assertEqual(self.groups.assignments, {"memoria:1": parent_sub, "memoria:2": parent_sub})
        self.assertNotIn(child_sub, self.groups.subgroups)

    def test_delete_subgroup_does_not_touch_memories(self):
        store = MemoryStore(Path(self.temp.name) / "memory.db")
        store.upsert("preferencia", "Alfa", "Conteúdo A", source="teste")
        store.upsert("projeto", "Beta", "Conteúdo B", source="teste")
        before = sorted((row["id"], row["title"]) for row in store.records())
        key, _ = self.groups.create_subgroup(PARENT, "Trabalho", "", KNOWN)
        self.groups.assign("memoria:1", key, KNOWN)
        self.groups.delete_subgroup(key)
        self.assertEqual(sorted((row["id"], row["title"]) for row in store.records()), before)
        self.assertEqual(len(before), 2)

    def test_name_limit_is_inclusive(self):
        self.groups.update_group(PARENT, "x" * NAME_MAX, "", KNOWN)
        key, _ = self.groups.create_subgroup(PARENT, "y" * NAME_MAX, "", KNOWN)
        self.assertEqual(len(self.groups.subgroups[key]["name"]), NAME_MAX)

    def test_name_over_limit_is_refused(self):
        with self.assertRaisesRegex(ValueError, "muito longo"):
            self.groups.update_group(PARENT, "x" * (NAME_MAX + 1), "", KNOWN)
        with self.assertRaisesRegex(ValueError, "muito longo"):
            self.groups.create_subgroup(PARENT, "y" * (NAME_MAX + 1), "", KNOWN)

    def test_description_over_limit_is_refused(self):
        with self.assertRaisesRegex(ValueError, "muito longo"):
            self.groups.update_group(PARENT, "", "d" * (DESC_MAX + 1), KNOWN)

    def test_empty_name_is_refused_for_subgroup_creation_and_rename(self):
        key, _ = self.groups.create_subgroup(PARENT, "Trabalho", "", KNOWN)
        with self.assertRaisesRegex(ValueError, "não pode ficar vazio"):
            self.groups.create_subgroup(PARENT, "   ", "", KNOWN)
        with self.assertRaisesRegex(ValueError, "não pode ficar vazio"):
            self.groups.update_group(key, "   ", "", KNOWN)
        self.assertEqual(self.groups.subgroups[key]["name"], "Trabalho")


if __name__ == "__main__":
    unittest.main()
