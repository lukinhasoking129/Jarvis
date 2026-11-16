"""Bounded evolution tests: temporary SQLite only; no model/network/personal data."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from evolution_store import EvolutionError, EvolutionStore, tool_declarations
from session_policy import validate_arguments
from sqlite_storage import ClosingConnection


def example(name="evo_greet", text="Olá {name}", expected="Olá Ana"):
    return {"name": name, "description": "Saudação declarativa de texto.",
            "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
            "steps": [{"op": "template", "text": text}],
            "tests": [{"input": {"name": "Ana"}, "expected": expected}]}


class EvolutionStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "new" / "evolution.sqlite"
        self.store = EvolutionStore(self.path)

    def propose(self, spec=None, goal="Criar saudação de texto"):
        return self.store.propose(goal, spec if spec is not None else example())

    def activate(self, spec=None):
        receipt = self.propose(spec)
        return self.store.review(receipt["id"], activate=True, expected_hash=receipt["sha256"])

    def sql(self, command, args=()):
        with sqlite3.connect(self.path, factory=ClosingConnection) as db:
            db.execute(command, args)

    def test_constructor_empty_reads_and_static_declarations_do_not_create_database(self):
        self.assertFalse(self.path.exists())
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self.store.declarations(), [])
        declarations = tool_declarations()
        self.assertEqual([item["name"] for item in declarations],
                         ["evolucao_propor_habilidade", "evolucao_consultar"])
        self.assertFalse(self.path.exists())
        validate_arguments({"goal": "Criar texto", "spec": json.dumps(example())}, declarations[0]["parameters"])
        validate_arguments({}, declarations[1]["parameters"])
        self.assertNotIn("review", str(declarations))
        self.assertNotIn("rollback", str(declarations))

    def test_passing_proposal_pending_durable_full_record_and_canonical_dedup(self):
        spec = example()
        first = self.propose(spec)
        self.assertEqual(first["status"], "pending")
        self.assertEqual((first["tests_passed"], first["test_count"]), (1, 1))
        self.assertFalse(first["duplicate"])
        reordered = dict(reversed(list(spec.items())))
        second = self.store.propose("Criar saudação de texto", json.dumps(reordered, ensure_ascii=True, indent=2))
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(self.store.declarations(), [])
        with self.assertRaises(EvolutionError):
            self.store.run("evo_greet", {"name": "Ana"})
        self.store.close()
        restored = EvolutionStore(self.path)
        record = restored.get(first["id"])
        self.assertEqual(record["spec"], spec)
        self.assertEqual(record["goal"], "Criar saudação de texto")
        self.assertIn("created_at", record)
        self.assertIsNone(record["previous_id"])
        self.assertEqual(record["test_results"], [{"passed": True, "actual": "Olá Ana"}])
        self.assertEqual(len(restored.list()), 1)
        spec["steps"][0]["text"] = "MUTATED"
        record["spec"]["steps"][0]["text"] = "MUTATED"
        self.assertEqual(restored.get(first["id"])["spec"]["steps"][0]["text"], "Olá {name}")

    def test_failing_tests_persist_and_cannot_activate(self):
        spec = example(expected="modelo afirmou sucesso mas não confere")
        proposal = self.propose(spec)
        self.assertEqual(proposal["status"], "rejected_tests")
        self.assertEqual(proposal["tests_passed"], 0)
        self.assertEqual(len(self.store.list()), 1)
        with self.assertRaises(EvolutionError):
            self.store.review(proposal["id"], activate=True, expected_hash=proposal["sha256"])
        self.assertEqual(self.store.declarations(), [])

    def test_test_schema_errors_and_overflows_are_rejected_tests_not_claimed_passes(self):
        for test in ({"input": {}, "expected": ""},
                     {"input": {"name": 3}, "expected": "Olá 3"},
                     {"input": {"name": "Ana", "extra": True}, "expected": "Olá Ana"}):
            with self.subTest(test=test):
                spec = example()
                spec["tests"] = [test]
                receipt = self.propose(spec)
                self.assertEqual(receipt["status"], "rejected_tests")
                self.assertIn("error", self.store.get(receipt["id"])["test_results"][0])

    def test_human_review_exact_hash_status_boolean_and_rejection(self):
        proposal = self.propose()
        for kwargs in ({"activate": True, "expected_hash": "0" * 64},
                       {"activate": 1, "expected_hash": proposal["sha256"]},
                       {"activate": True, "expected_hash": True},
                       {"activate": True, "expected_hash": ""}):
            with self.subTest(kwargs=kwargs), self.assertRaises(EvolutionError):
                self.store.review(proposal["id"], **kwargs)
        self.assertEqual(self.store.get(proposal["id"])["status"], "pending")
        rejected = self.store.review(proposal["id"], activate=False, expected_hash=proposal["sha256"])
        self.assertEqual(rejected["status"], "rejected")
        duplicate = self.propose()
        self.assertEqual(duplicate["status"], "rejected")
        with self.assertRaises(EvolutionError):
            self.store.review(proposal["id"], activate=True, expected_hash=proposal["sha256"])

    def test_activate_run_schema_and_mutable_declarations_are_detached(self):
        activated = self.activate()
        self.assertEqual(activated["status"], "active")
        result = self.store.run("evo_greet", {"name": "Mundo"})
        self.assertEqual(result, {"status": "ok", "name": "evo_greet", "id": activated["id"],
                                  "sha256": activated["sha256"], "result": "Olá Mundo"})
        declarations = self.store.declarations()
        self.assertIs(declarations[0]["parameters"]["additionalProperties"], False)
        declarations[0]["parameters"]["properties"]["name"]["type"] = "integer"
        self.assertEqual(self.store.declarations()[0]["parameters"]["properties"]["name"]["type"], "string")
        for arguments in ({}, {"name": False}, {"name": "Ana", "extra": "x"},
                          {"name": "a" * 4001}, {"name": float("nan")}, [], '{"name":"Ana"}'): 
            with self.subTest(arguments=repr(arguments)[:80]), self.assertRaises(EvolutionError):
                self.store.run("evo_greet", arguments)

    def test_replacement_archives_predecessor_and_rollback_restores_chain(self):
        first = self.activate()
        second = self.activate(example(text="Oi {name}", expected="Oi Ana"))
        third = self.activate(example(text="Hey {name}", expected="Hey Ana"))
        self.assertEqual(second["previous_id"], first["id"])
        self.assertEqual(third["previous_id"], second["id"])
        self.assertEqual(self.store.get(first["id"])["status"], "archived")
        self.assertEqual(len(self.store.declarations()), 1)
        with self.assertRaises(EvolutionError):
            self.store.rollback(second["id"], second["sha256"])
        undone = self.store.rollback(third["id"], third["sha256"])
        self.assertEqual((undone["status"], undone["restored_id"]), ("retired", second["id"]))
        self.assertEqual(self.store.run("evo_greet", {"name": "Ana"})["result"], "Oi Ana")
        self.assertEqual(self.store.rollback(second["id"], second["sha256"])["restored_id"], first["id"])
        self.assertIsNone(self.store.rollback(first["id"], first["sha256"])["restored_id"])
        self.assertEqual(self.store.declarations(), [])
        self.assertEqual(len(self.store.list()), 3)

    def test_expected_hash_pins_runtime_version_inside_same_transaction(self):
        first = self.activate()
        self.assertEqual(self.store.run("evo_greet", {"name": "Ana"}, expected_hash=first["sha256"])["result"], "Olá Ana")
        second = self.activate(example(text="Oi {name}", expected="Oi Ana"))
        with self.assertRaises(EvolutionError):
            self.store.run("evo_greet", {"name": "Ana"}, expected_hash=first["sha256"])
        for invalid in (True, "", "wrong", "g" * 64):
            with self.subTest(invalid=invalid), self.assertRaises(EvolutionError):
                self.store.run("evo_greet", {"name": "Ana"}, expected_hash=invalid)
        self.assertEqual(self.store.run("evo_greet", {"name": "Ana"}, expected_hash=second["sha256"])["result"], "Oi Ana")

    def test_retire_does_not_implicitly_restore_or_allow_reactivation(self):
        first = self.activate()
        second = self.activate(example(text="Oi {name}", expected="Oi Ana"))
        disabled = self.store.review(second["id"], activate=False, expected_hash=second["sha256"])
        self.assertEqual(disabled["status"], "retired")
        self.assertEqual(self.store.get(first["id"])["status"], "archived")
        self.assertEqual(self.store.declarations(), [])
        with self.assertRaises(EvolutionError):
            self.store.review(second["id"], activate=True, expected_hash=second["sha256"])
        with self.assertRaises(EvolutionError):
            self.store.rollback(second["id"], second["sha256"])

    def test_operations_are_only_sequential_text_transforms(self):
        spec = example(text="  oi {name}  ", expected="[OLÁ ANA!]")
        spec["steps"] += [{"op": "strip"}, {"op": "replace", "old": "oi", "new": "olá"},
                          {"op": "uppercase"}, {"op": "prefix", "text": "["},
                          {"op": "suffix", "text": "!]"}]
        self.activate(spec)
        self.assertEqual(self.store.run("evo_greet", {"name": "Ana"})["result"], "[OLÁ ANA!]")
        lower = example(name="evo_lower", text="OLÁ {name}", expected="olá ana")
        lower["steps"].append({"op": "lowercase"})
        self.activate(lower)
        self.assertEqual(self.store.run("evo_lower", {"name": "ANA"})["result"], "olá ana")

    def test_primitive_parameters_render_without_python_coercion(self):
        spec = {"name": "evo_primitives", "description": "Tipos primitivos.",
                "parameters": {"type": "object", "properties": {
                    "a": {"type": "integer", "minimum": 1, "maximum": 4},
                    "b": {"type": "boolean"}, "c": {"type": "number", "enum": [1.5, 2.5]}},
                    "required": ["a", "b", "c"], "additionalProperties": False},
                "steps": [{"op": "template", "text": "{a}/{b}/{c}"}],
                "tests": [{"input": {"a": 2, "b": True, "c": 1.5}, "expected": "2/true/1.5"}]}
        self.activate(spec)
        self.assertEqual(self.store.run("evo_primitives", {"a": 4, "b": False, "c": 2.5})["result"], "4/false/2.5")
        for args in ({"a": True, "b": True, "c": 1.5}, {"a": 5, "b": False, "c": 1.5},
                     {"a": 2, "b": 1, "c": 1.5}, {"a": 2, "b": True, "c": 3.5}):
            with self.subTest(args=args), self.assertRaises(EvolutionError):
                self.store.run("evo_primitives", args)

    def test_untrusted_text_is_literal_not_executed_or_recursively_formatted(self):
        malicious = "__import__('os').system('do not run') {name.__class__}"
        spec = example(text="{name}", expected="Ana")
        self.activate(spec)
        with patch("builtins.eval", side_effect=AssertionError("eval called")), \
             patch("builtins.exec", side_effect=AssertionError("exec called")):
            self.assertEqual(self.store.run("evo_greet", {"name": malicious})["result"], malicious)

    def test_strict_placeholder_grammar(self):
        for text in ("{name.__class__}", "{name[0]}", "{name!r}", "{name:>8}", "{other}",
                     "{}", "{", "}", "{{name}}", "{name{evil}}", "{0}"):
            with self.subTest(text=text), self.assertRaises(EvolutionError):
                self.propose(example(text=text))
        self.assertFalse(self.path.exists())

    def test_unknown_fields_code_operations_and_step_order_are_refused(self):
        invalid = []
        for key in ("code", "claimed_result", "approved", "plugins"):
            spec = example()
            spec[key] = True
            invalid.append(spec)
        for op in ("exec", "eval", "python", "import", "regex", "file", "network", "subprocess", "add"):
            spec = example()
            spec["steps"].append({"op": op})
            invalid.append(spec)
        for step in ({"op": "template", "text": "x", "extra": True},
                     {"op": "replace", "old": "a", "new": "b", "count": 1},
                     {"op": "uppercase", "text": "x"}, {"op": True}):
            spec = example()
            spec["steps"].append(step)
            invalid.append(spec)
        spec = example()
        spec["steps"] = [{"op": "strip"}]
        invalid.append(spec)
        spec = example()
        spec["tests"][0]["passed"] = True
        invalid.append(spec)
        for spec in invalid:
            with self.subTest(spec=spec), self.assertRaises(EvolutionError):
                self.propose(spec)
        self.assertFalse(self.path.exists())

    def test_parameters_are_strict_bounded_subset_and_unknown_input_refused(self):
        mutations = [
            {"type": "array", "properties": {}},
            {"type": "object", "properties": {"name": {"type": "array"}}},
            {"type": "object", "properties": {"name": {"type": "object"}}},
            {"type": "object", "properties": {"name": {"type": "string", "pattern": ".*"}}},
            {"type": "object", "properties": {"name": {"type": "string", "minimum": 1}}},
            {"type": "object", "properties": {"name": {"type": "number", "maxLength": 1}}},
            {"type": "object", "properties": {"name": {"type": "string", "nullable": True}}},
            {"type": "object", "properties": {"name": {"type": "boolean", "enum": [1]}}},
            {"type": "object", "properties": {"name": {"type": "integer", "minimum": True}}},
            {"type": "object", "properties": {"name": {"type": "string", "maxLength": True}}},
            {"type": "object", "properties": {"name": {"type": "string"}}, "additionalProperties": True},
            {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["absent"]},
            {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name", "name"]},
            {"type": "object", "properties": {"not.valid": {"type": "string"}}},
        ]
        for schema in mutations:
            spec = example()
            spec["parameters"] = schema
            with self.subTest(schema=schema), self.assertRaises(EvolutionError):
                self.propose(spec)

    def test_secret_filter_applies_to_goal_and_nested_spec_fields(self):
        for secret in ("password=do-not-store", "Bearer secret-example", "api_key=do-not-store",
                       "senha: do-not-store", "-----BEGIN PRIVATE KEY-----"):
            with self.subTest(secret=secret), self.assertRaises(EvolutionError):
                self.propose(goal=secret)
            spec = example()
            spec["description"] = secret
            with self.assertRaises(EvolutionError):
                self.propose(spec)
        spec = example()
        spec["parameters"]["properties"]["password"] = {"type": "string"}
        with self.assertRaises(EvolutionError):
            self.propose(spec)
        self.assertFalse(self.path.exists())

    def test_json_duplicates_nonfinite_deep_unicode_oversize_invalid_types_refused(self):
        raw = json.dumps(example(), ensure_ascii=False)
        for spec in ('{"name":"evo_x","name":"evo_y"}', raw.replace('"Olá Ana"', 'NaN'),
                     "[" * 30 + "0" + "]" * 30, " " * (32768 + 1),
                     {**example(), "description": float("inf")},
                     {**example(), "description": "\ud800"},
                     {**example(), "description": "á" * 4001},
                     {**example(), "name": "evo_Greet"},
                     {**example(), "name": "evo_X"},
                     {**example(), "name": "evo_á"}, {**example(), "name": "evo_" + "a" * 45},
                     {**example(), "name": "other"}, None, True, []):
            with self.subTest(spec=repr(spec)[:100]), self.assertRaises(EvolutionError):
                self.store.propose("Objetivo de teste", spec)
        self.assertFalse(self.path.exists())

    def test_size_step_test_and_output_caps(self):
        for count in (0, 13):
            spec = example()
            spec["tests"] *= count
            with self.assertRaises(EvolutionError):
                self.propose(spec)
        for steps in ([], [{"op": "template", "text": "{name}"}] + [{"op": "strip"}] * 16):
            spec = example()
            spec["steps"] = steps
            with self.assertRaises(EvolutionError):
                self.propose(spec)
        spec = example(text="{name}" * 3, expected="Ana" * 3)
        self.activate(spec)
        with self.assertRaises(EvolutionError):
            self.store.run("evo_greet", {"name": "x" * 3000})
        replace = example(name="evo_expand", text="{name}", expected="Ana")
        replace["steps"].append({"op": "replace", "old": "x", "new": "z" * 4000})
        self.activate(replace)
        with self.assertRaises(EvolutionError):
            self.store.run("evo_expand", {"name": "x" * 4000})
        empty = example(name="evo_empty", text="{name}", expected="-A-n-a-")
        empty["steps"].append({"op": "replace", "old": "", "new": "-"})
        self.activate(empty)
        with self.assertRaises(EvolutionError):
            self.store.run("evo_empty", {"name": "x" * 4000})

    def test_unicode_case_expansion_and_byte_limit(self):
        spec = example(text="{name}{name}", expected="ANAANA")
        spec["steps"].append({"op": "uppercase"})
        self.activate(spec)
        with self.assertRaises(EvolutionError):
            self.store.run("evo_greet", {"name": "ß" * 4000})
        oversized = example()
        oversized["steps"] += [{"op": "suffix", "text": "á" * 4000}] * 5
        with self.assertRaises(EvolutionError):
            self.propose(oversized)

    def test_eight_active_cap_replacement_allowed_and_retirement_frees_slot(self):
        receipts = [self.activate(example(name=f"evo_slot{i}")) for i in range(8)]
        pending = self.propose(example(name="evo_slot8"))
        with self.assertRaises(EvolutionError):
            self.store.review(pending["id"], activate=True, expected_hash=pending["sha256"])
        replacement = self.activate(example(name="evo_slot0", text="Oi {name}", expected="Oi Ana"))
        self.assertEqual(replacement["previous_id"], receipts[0]["id"])
        self.assertEqual(len(self.store.declarations()), 8)
        self.store.review(receipts[1]["id"], activate=False, expected_hash=receipts[1]["sha256"])
        self.store.review(pending["id"], activate=True, expected_hash=pending["sha256"])
        self.assertEqual(len(self.store.declarations()), 8)

    def test_hundred_total_versions_cap_has_no_delete_and_dedup_works_at_cap(self):
        first = None
        for i in range(100):
            receipt = self.propose(goal=f"Versão de teste {i}")
            first = first or receipt
        self.assertEqual(len(self.store.list(limit=100)), 100)
        with self.assertRaises(EvolutionError):
            self.propose(goal="Versão 101 recusada")
        self.assertEqual(self.propose(goal="Versão de teste 0")["id"], first["id"])
        self.assertFalse(hasattr(self.store, "delete"))
        self.assertFalse(hasattr(self.store, "remove"))
        for limit in (True, 0, -1, 101, "2"):
            with self.subTest(limit=limit), self.assertRaises(EvolutionError):
                self.store.list(limit)

    def test_tampered_spec_outcomes_counts_goal_hash_name_refused_at_review(self):
        changes = [("goal", "outro objetivo"), ("name", "evo_wrong"), ("sha256", "0" * 64),
                   ("spec", json.dumps(example(text="Oi {name}", expected="Oi Ana"))),
                   ("test_results", '[{"passed": true,"actual":"inventado"}]'),
                   ("tests_passed", 0), ("test_count", 2)]
        for column, value in changes:
            proposal = self.propose(goal=f"Teste de integridade {column}")
            self.sql(f"UPDATE evolution_skills SET {column} = ? WHERE id = ?", (value, proposal["id"]))
            with self.subTest(column=column), self.assertRaises(EvolutionError):
                self.store.review(proposal["id"], activate=True, expected_hash=proposal["sha256"])
            self.assertEqual(self.store.get(proposal["id"])["status"], "pending")

    def test_runtime_and_declarations_recheck_tests_and_hash_each_use(self):
        active = self.activate()
        changed = example(text="Oi {name}", expected="Oi Ana")
        self.sql("UPDATE evolution_skills SET spec = ? WHERE id = ?", (json.dumps(changed), active["id"]))
        with self.assertRaises(EvolutionError):
            self.store.run("evo_greet", {"name": "Ana"})
        with self.assertRaises(EvolutionError):
            self.store.declarations()
        # Damaged body does not prevent explicit human disabling.
        self.assertEqual(self.store.review(active["id"], activate=False, expected_hash=active["sha256"])["status"], "retired")

    def test_corrupted_predecessor_prevents_rollback_without_partial_status_change(self):
        first = self.activate()
        second = self.activate(example(text="Oi {name}", expected="Oi Ana"))
        self.sql("UPDATE evolution_skills SET goal = ? WHERE id = ?", ("changed", first["id"]))
        with self.assertRaises(EvolutionError):
            self.store.rollback(second["id"], second["sha256"])
        self.assertEqual(self.store.get(second["id"])["status"], "active")
        self.assertEqual(self.store.get(first["id"])["status"], "archived")

    def test_replacement_transaction_rolls_back_if_activation_update_fails(self):
        first = self.activate()
        second = self.propose(example(text="Oi {name}", expected="Oi Ana"))
        self.sql("""CREATE TRIGGER reject_activation BEFORE UPDATE ON evolution_skills
                    WHEN NEW.status = 'active' AND OLD.status = 'pending'
                    BEGIN SELECT RAISE(ABORT, 'test atomic transition'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.review(second["id"], activate=True, expected_hash=second["sha256"])
        self.assertEqual(self.store.get(first["id"])["status"], "active")
        self.assertEqual(self.store.get(second["id"])["status"], "pending")

    def test_concurrent_instances_dedup_and_activation_status_compare_are_serialized(self):
        def propose(_):
            return EvolutionStore(self.path).propose("Objetivo concorrente", example())
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(propose, range(20)))
        self.assertEqual(len({row["id"] for row in results}), 1)
        self.assertEqual(sum(not row["duplicate"] for row in results), 1)
        proposal = results[0]
        def activate(_):
            try:
                EvolutionStore(self.path).review(proposal["id"], activate=True, expected_hash=proposal["sha256"])
                return True
            except EvolutionError:
                return False
        with ThreadPoolExecutor(max_workers=8) as executor:
            successes = list(executor.map(activate, range(12)))
        self.assertEqual(sum(successes), 1)
        self.assertEqual(len(self.store.declarations()), 1)

    def test_identifiers_hashes_and_connections_are_bounded_and_closed(self):
        active = self.activate()
        for identifier in (True, "", "1 OR 1=1", "a" * 31, "g" * 32):
            with self.subTest(identifier=identifier), self.assertRaises(EvolutionError):
                self.store.get(identifier)
        with self.assertRaises(EvolutionError):
            self.store.get("0" * 32)
        # Windows rename/delete would fail with a leaked SQLite handle.
        self.store.close()
        moved = self.path.with_name("closed.sqlite")
        self.path.rename(moved)
        self.assertTrue(moved.exists())
        self.assertEqual(EvolutionStore(moved).get(active["id"])["status"], "active")
        moved.unlink()


if __name__ == "__main__":
    unittest.main()
