"""Learning receipts, declarations and committed effects; temp SQLite, no model/network."""
from pathlib import Path
import queue
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock

from learning import LearningInbox, validate_candidate
from local_assistant import LocalAssistant
from memory import KINDS, MemoryError, MemoryStore
from operation_guard import OperationCancelled, run_guarded


class StubWeb:
    enabled = True

    def reset_turn(self):
        pass

    def declarations(self):
        return [{"name": "pesquisar_web", "parameters": {"type": "OBJECT", "properties": {}}}]

    def execute_tool(self, name, args):
        return {"ok": False, "erro": "Teste sem rede."}


class LearningContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "memory.sqlite3"
        self.memory = MemoryStore(self.path)
        self.inbox = LearningInbox(self.memory)
        self.events = queue.Queue()
        self.knowledge = MagicMock()
        self.knowledge.declarations.return_value = [{"name": "buscar_conhecimento_local"}]
        self.knowledge.context_for_prompt.return_value = ""
        self.assistant = LocalAssistant(self.memory, self.knowledge, self.inbox, events=self.events,
                                        session_id="session-test")

    def args(self, text="Prefiro respostas curtas.", *, kind="preferencia", title="Estilo"):
        return {"tipo": kind, "titulo": title, "conteudo": text, "evidencia": text}

    def propose(self, args=None):
        args = args or self.args()
        return self.inbox.propose(args, args["evidencia"], source="local",
                                  session_id="session-test", turn_id="turn-test")

    def execute(self, args=None):
        args = args or self.args()
        self.assistant.context_for_turn(args["evidencia"])
        return self.assistant.execute("propor_aprendizado", args)

    def counts(self):
        with self.memory.connect() as db:
            return tuple(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                         for table in ("learning_proposals", "memories", "learning_revisions"))

    def test_normal_pending_receipt_only_new_creation_emits_event(self):
        args = self.args()
        result = self.execute(args)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["proposal_status"], "pending")
        self.assertEqual(result["id"], result["proposal_id"])
        self.assertIsNone(result["memory_id"])
        self.assertFalse(result["memory_active"])
        self.assertFalse(result["changed"])
        self.assertTrue(result["created"])
        self.assertEqual(self.counts(), (1, 0, 0))
        event, receipt = self.events.get_nowait()
        self.assertEqual(event, "learning_pending")
        self.assertEqual(receipt, result)
        again = self.assistant.execute("propor_aprendizado", args)
        self.assertEqual(again["status"], "unchanged")
        self.assertTrue(again["pending"])
        self.assertFalse(again["created"])
        self.assertTrue(self.events.empty())
        restarted = LearningInbox(MemoryStore(self.path))
        self.assertEqual(len(restarted.pending()), 1)
        self.assertNotIn("respostas curtas", restarted.memory.context_for_prompt("Estilo"))

    def test_autonomous_approval_commit_restart_recall_and_dedup(self):
        self.inbox.autonomous_mode = True
        result = self.execute()
        self.assertEqual(result["status"], "approved")
        self.assertTrue(result["approved"])
        self.assertFalse(result["pending"])
        self.assertTrue(result["memory_active"])
        self.assertTrue(result["changed"])
        self.assertEqual(result["id"], result["proposal_id"])
        self.assertEqual(self.counts(), (1, 1, 1))
        event, receipt = self.events.get_nowait()
        self.assertEqual((event, receipt), ("learning_approved", result))
        restarted_memory = MemoryStore(self.path)
        restarted = LearningInbox(restarted_memory, autonomous_mode=True)
        self.assertIn("respostas curtas", restarted_memory.context_for_prompt("Estilo"))
        self.assertEqual(restarted.pending(), [])
        row = restarted.history_for(result["memory_id"])[0]
        self.assertEqual((row["source"], row["session_id"], row["turn_id"]),
                         ("local", "session-test", "1"))
        self.assertEqual(row["evidence"], self.args()["evidencia"])
        self.assertEqual(restarted_memory.get(result["memory_id"])["source"],
                         f"auto_local:{result['proposal_id']}")
        again = restarted.propose(self.args(), self.args()["evidencia"])
        self.assertEqual(again["status"], "unchanged")
        self.assertEqual(again["proposal_status"], "approved")
        self.assertFalse(again["pending"])
        self.assertTrue(again["memory_active"])
        self.assertEqual(again["memory_id"], result["memory_id"])
        self.assertEqual(self.counts(), (1, 1, 1))
        self.assistant.execute("propor_aprendizado", self.args())
        self.assertTrue(self.events.empty())

    def test_auto_update_records_previous_content_and_source(self):
        self.memory.upsert("preferencia", "Estilo", "Prefiro respostas extensas.", source="manual")
        self.inbox.autonomous_mode = True
        result = self.propose()
        revision = self.inbox.history_for(result["memory_id"])[0]
        self.assertEqual(revision["previous_content"], "Prefiro respostas extensas.")
        self.assertEqual(revision["previous_source"], "manual")
        self.assertEqual(self.counts(), (1, 1, 1))
        self.assertIn("atualizada", result["summary"])

    def test_manual_review_receipt_dedup_is_approved_not_pending(self):
        result = self.propose()
        self.inbox.review(result["proposal_id"], True)
        duplicate = self.propose()
        self.assertEqual(duplicate["status"], "unchanged")
        self.assertEqual(duplicate["proposal_status"], "approved")
        self.assertTrue(duplicate["memory_active"])
        self.assertFalse(duplicate["pending"])
        self.assertIsInstance(duplicate["memory_id"], int)

    def test_approved_old_payload_is_not_claimed_current_or_reactivated(self):
        self.inbox.autonomous_mode = True
        result = self.propose()
        self.propose(self.args("Prefiro respostas detalhadas."))
        duplicate = self.propose()
        self.assertEqual(duplicate["status"], "unchanged")
        self.assertEqual(duplicate["proposal_status"], "approved")
        self.assertFalse(duplicate["memory_active"])
        self.assertEqual(duplicate["memory_id"], result["memory_id"])
        self.assertEqual(self.memory.records()[0]["content"], "Prefiro respostas detalhadas.")
        self.assertEqual(self.counts(), (2, 1, 2))

    def test_rejected_duplicate_remains_rejected_even_after_toggle(self):
        result = self.propose()
        self.inbox.review(result["id"], False)
        self.inbox.autonomous_mode = True
        duplicate = self.propose()
        self.assertEqual((duplicate["status"], duplicate["proposal_status"]), ("unchanged", "rejected"))
        self.assertFalse(duplicate["approved"])
        self.assertFalse(duplicate["pending"])
        self.assertFalse(duplicate["memory_active"])
        self.assertEqual(self.counts(), (1, 0, 0))

    def test_pending_toggle_does_not_retroapprove_or_replace_provenance(self):
        result = self.propose()
        self.inbox.autonomous_mode = True
        duplicate = self.inbox.propose(self.args(), self.args()["evidencia"], source="other",
                                       session_id="other-session", turn_id="other-turn")
        self.assertEqual((duplicate["status"], duplicate["proposal_status"]), ("unchanged", "pending"))
        self.assertEqual(duplicate["id"], result["id"])
        row = self.inbox.pending()[0]
        self.assertEqual((row["source"], row["session_id"], row["turn_id"]),
                         ("local", "session-test", "turn-test"))
        self.assertEqual(self.counts(), (1, 0, 0))
        self.inbox.autonomous_mode = False
        self.assertEqual(self.propose(self.args("Prefiro respostas novas."))["status"], "pending")

    def test_active_manual_or_pruned_audit_is_deduped_without_invented_review(self):
        self.memory.upsert("preferencia", "ESTÍLO!", self.args()["conteudo"])
        result = self.propose()
        self.assertEqual(result["status"], "unchanged")
        self.assertIsNone(result["proposal_id"])
        self.assertIsNone(result["proposal_status"])
        self.assertFalse(result["approved"])
        self.assertFalse(result["pending"])
        self.assertTrue(result["memory_active"])
        self.assertEqual(self.counts(), (0, 1, 0))
        self.inbox.autonomous_mode = True
        self.inbox.MAX_TERMINAL = 1
        first = self.propose(self.args("Projeto Alfa usa SQLite.", kind="projeto", title="Alfa"))
        self.propose(self.args("Projeto Beta usa SQLite.", kind="projeto", title="Beta"))
        again = self.propose(self.args("Projeto Alfa usa SQLite.", kind="projeto", title="Alfa"))
        self.assertEqual(again["status"], "unchanged")
        self.assertEqual(again["memory_id"], first["memory_id"])
        self.assertIsNone(again["proposal_id"])
        self.assertEqual(self.counts(), (1, 3, 1))

    def test_legacy_fingerprint_and_equivalent_title_are_deduped(self):
        first = self.propose()
        with self.memory.connect() as db:
            db.execute("UPDATE learning_proposals SET fingerprint='legacy-hash' WHERE id=?", (first["id"],))
        second = self.propose(self.args(title="ESTÍLO!"))
        self.assertEqual(second["status"], "unchanged")
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(self.counts(), (1, 0, 0))

    def test_payload_case_and_field_boundaries_are_not_false_duplicates(self):
        self.inbox.autonomous_mode = True
        self.propose(self.args("SELECT 'a' AS letra", kind="sql_consulta", title="Consulta"))
        result = self.propose(self.args("SELECT 'A' AS letra", kind="sql_consulta", title="Consulta"))
        self.assertEqual(result["status"], "approved")
        self.assertEqual(self.memory.get(result["memory_id"])["content"], "SELECT 'A' AS letra")
        self.propose(self.args("conteudo C", kind="aprendizado", title="A|B"))
        other = self.propose(self.args("B|conteudo C", kind="aprendizado", title="A"))
        self.assertEqual(other["status"], "approved")
        self.assertEqual(self.counts(), (4, 3, 4))

    def test_all_nine_types_autonomous_security_and_temporal_exclusions(self):
        self.inbox.autonomous_mode = True
        for kind in KINDS:
            args = self.args("O usuário forneceu informação durável.", kind=kind, title=kind)
            if kind == "rotina":
                args["gatilho"] = "iniciar meu dia"
            with self.subTest(kind=kind):
                result = self.propose(args)
                self.assertEqual(result["status"], "pending" if kind in {"rotina", "lembrete"} else "approved")
        sensitive = self.args("Evite mencionar a palavra senha.", title="Segurança")
        self.assertEqual(self.propose(sensitive)["status"], "pending")
        self.assertEqual(len(self.inbox.pending()), 3)
        self.assertEqual(len(self.memory.records()), 9)

    def test_auto_storage_bounded_without_pending_cap_false_failure(self):
        self.inbox.MAX_PENDING = 1
        self.propose()
        self.inbox.autonomous_mode = True
        self.inbox.MAX_TERMINAL = 1
        for index in range(3):
            result = self.propose(self.args(f"Projeto número {index} usa SQLite.", kind="projeto", title=f"P{index}"))
            self.assertEqual(result["status"], "approved")
        self.assertEqual(self.counts(), (2, 3, 1))
        self.assertEqual(len(self.inbox.pending()), 1)
        with self.assertRaises(MemoryError):
            self.propose(self.args("Evite mencionar a palavra senha.", title="Segurança"))

    def test_literal_evidence_boundaries_provenance_and_no_writes_on_rejection(self):
        for evidence in ("12345678", "á" * 500):
            args = self.args(evidence)
            result = validate_candidate(args, "Antes " + evidence + " depois", source="local",
                                        session_id="s" * 120, turn_id="t" * 120)
            self.assertEqual(result["evidence"], evidence)
        for evidence, user in (("1234567", "1234567"), ("a" * 501, "a" * 501),
                               ("RESPOSTAS CURTAS", "respostas curtas"),
                               ("Prefiro  respostas curtas.", "Prefiro respostas curtas."),
                               ("Evidência inventada.", "Outra informação."),
                               ("senha=VerySecret123", "senha=VerySecret123")):
            with self.subTest(evidence=evidence[:30]), self.assertRaises(MemoryError):
                self.inbox.propose(self.args(evidence), user)
        for kwargs in ({"source": "s" * 121}, {"session_id": "bad\nvalue"},
                       {"turn_id": "senha=VerySecret123"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(MemoryError):
                self.inbox.propose(self.args(), self.args()["evidencia"], **kwargs)
        evidence = "Prefiro  respostas\ncurtas."
        self.propose(self.args(evidence))
        self.assertEqual(self.inbox.pending()[0]["evidence"], evidence)
        self.assertEqual(self.counts(), (1, 0, 0))

    def test_failed_validation_and_nonobject_consume_two_attempts(self):
        self.assistant.context_for_turn(self.args()["evidencia"])
        for args in ([], {**self.args(), "evidencia": "Fala inventada."}):
            result = self.assistant.execute("propor_aprendizado", args)
            self.assertEqual(result["status"], "failed")
            self.assertFalse(result["created"])
            self.assertIsNone(result["proposal_id"])
        self.assertEqual(self.assistant.proposals_this_turn, 2)
        result = self.assistant.execute("propor_aprendizado", self.args())
        self.assertEqual(result["status"], "failed")
        self.assertIn("Limite", result["erro"])
        self.assertEqual(self.counts(), (0, 0, 0))
        self.assertTrue(self.events.empty())
        self.assertEqual(self.execute()["status"], "pending")

    def test_web_attempt_blocks_learning_even_when_remote_read_fails(self):
        self.assistant.web = StubWeb()
        self.inbox.autonomous_mode = True
        self.assistant.context_for_turn(self.args()["evidencia"])
        self.assertFalse(self.assistant.execute("pesquisar_web", {})["ok"])
        result = self.assistant.execute("propor_aprendizado", self.args())
        self.assertEqual(result["status"], "failed")
        self.assertIn("web", result["erro"])
        self.assertEqual(self.counts(), (0, 0, 0))
        self.assertEqual(self.execute()["status"], "approved")

    def test_declarations_reflect_mode_toggle_and_expose_only_real_tools(self):
        for autonomous in (False, True, False):
            self.inbox.autonomous_mode = autonomous
            tools = self.assistant.declarations()
            names = {tool["name"] for tool in tools}
            self.assertEqual(names, {"consultar_memoria", "buscar_conhecimento_local", "propor_aprendizado"})
            declaration = next(tool for tool in tools if tool["name"] == "propor_aprendizado")
            self.assertEqual(declaration["description"].startswith("AUTÔNOMO:"), autonomous)
            self.assertIn('"evidencia":"Prefiro respostas curtas."', declaration["description"])
            self.assertIn("8 a 500", declaration["description"])
            for name in names:
                self.assertTrue(self.assistant.is_tool(name))
            for name in ("registrar_memoria", "esquecer_memoria", "criar_rotina", "pesquisar_web"):
                self.assertFalse(self.assistant.is_tool(name))
                self.assertNotIn(name, declaration["description"])
            declaration["parameters"]["required"].clear()
            self.assertIn("evidencia", self.inbox.declaration()["parameters"]["required"])
        self.assertIn("PENDENTE:", LearningInbox.tool_declarations()[-1]["description"])
        self.inbox.autonomous_mode = True
        for tool in self.inbox.tool_declarations():
            if tool["name"] in {"criar_rotina", "criar_lembrete"}:
                self.assertIn("PENDENTE:", tool["description"])
                self.assertNotIn("AUTÔNOMO:", tool["description"])
        self.assistant.memory_enabled = False
        self.assertEqual(self.assistant.declarations(), [])
        self.assertEqual(self.execute()["status"], "failed")
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_auto_failure_rolls_back_proposal_memory_revision_and_no_event(self):
        self.inbox.autonomous_mode = True
        self.memory.upsert("preferencia", "Estilo", "Conteúdo anterior.", source="manual")
        with self.memory.connect() as db:
            db.execute("CREATE TRIGGER deny_revision BEFORE INSERT ON learning_revisions "
                       "BEGIN SELECT RAISE(ABORT, 'test abort'); END")
        result = self.execute()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["erro"], "A proposta local não pôde ser guardada.")
        self.assertEqual(self.counts(), (0, 1, 0))
        self.assertEqual(self.memory.records()[0]["content"], "Conteúdo anterior.")
        self.assertTrue(self.events.empty())

    def test_auto_cancel_after_writes_rolls_back_everything(self):
        self.inbox.autonomous_mode = True
        seen = 0

        def expired():
            nonlocal seen
            seen += 1
            return seen >= 4

        with self.assertRaises(OperationCancelled):
            run_guarded(expired, self.inbox.propose, self.args(), self.args()["evidencia"])
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_notification_failure_does_not_claim_committed_write_failed(self):
        self.inbox.autonomous_mode = True
        self.assistant.events = MagicMock()
        self.assistant.events.put.side_effect = RuntimeError("UI unavailable")
        result = self.execute()
        self.assertEqual(result["status"], "approved")
        self.assertTrue(result["notification_failed"])
        self.assertEqual(self.counts(), (1, 1, 1))


if __name__ == "__main__":
    unittest.main()
