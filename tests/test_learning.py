"""Reviewed learning lifecycle with real SQLite, without models or networking."""
import sqlite3
from pathlib import Path
import tempfile
import unittest

from learning import LearningInbox
from memory import MemoryError, MemoryStore
from operation_guard import OperationCancelled, run_guarded


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "memory.sqlite3"
        self.memory = MemoryStore(self.path)
        self.inbox = LearningInbox(self.memory)

    def proposal(self, content="Prefiro respostas curtas."):
        return {"tipo": "preferencia", "titulo": "Estilo de resposta",
                "conteudo": content, "evidencia": content}

    def test_proposal_is_pending_not_active_deduped_and_survives_restart(self):
        args = self.proposal()
        first = self.inbox.propose(args, args["conteudo"])
        second = self.inbox.propose(args, args["conteudo"])
        self.assertEqual(first["id"], second["id"])
        self.assertFalse(first["changed"])
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertTrue(first["pending"])
        self.assertEqual(self.memory.records(), [])
        self.assertEqual(len(LearningInbox(MemoryStore(self.path)).pending()), 1)

    def test_approve_restart_recall_correct_and_reject(self):
        args = self.proposal()
        first = self.inbox.propose(args, args["conteudo"])
        self.inbox.review(first["id"], True)
        restarted = MemoryStore(self.path)
        self.assertIn("respostas curtas", restarted.context_for_prompt("Estilo"))
        replacement = self.proposal("Prefiro respostas detalhadas.")
        second = self.inbox.propose(replacement, replacement["conteudo"])
        self.inbox.review(second["id"], True)
        self.assertEqual(len(restarted.records()), 1)
        self.assertEqual(restarted.records()[0]["content"], replacement["conteudo"])
        with restarted.connect() as db:
            previous = db.execute("SELECT previous_content FROM learning_revisions ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertEqual(previous, args["conteudo"])
        third_args = self.proposal("Prefiro respostas em inglês.")
        third = self.inbox.propose(third_args, third_args["conteudo"])
        self.inbox.review(third["id"], False)
        self.assertEqual(restarted.records()[0]["content"], replacement["conteudo"])
        self.assertEqual(self.inbox.pending(), [])
        with self.assertRaises(MemoryError):
            self.inbox.review(second["id"], True)

    def test_review_failure_rolls_back_active_memory_and_pending_status(self):
        args = self.proposal()
        result = self.inbox.propose(args, args["conteudo"])
        with self.memory.connect() as db:
            db.execute("CREATE TRIGGER deny_review BEFORE UPDATE ON learning_proposals BEGIN SELECT RAISE(ABORT, 'test abort'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.inbox.review(result["id"], True)
        self.assertEqual(self.memory.records(), [])
        self.assertEqual(len(self.inbox.pending()), 1)
        with self.memory.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning_revisions").fetchone()[0], 0)

    def test_cancelled_request_rolls_back_insert_before_commit(self):
        args = self.proposal()
        for boundary in (1, 3, 5):
            with self.subTest(checkpoint=boundary):
                seen = 0

                def expired():
                    nonlocal seen
                    seen += 1
                    return seen >= boundary

                with self.assertRaises(OperationCancelled):
                    run_guarded(expired, self.inbox.propose, args, args["conteudo"])
                self.assertEqual(self.inbox.pending(), [])
                self.assertEqual(self.memory.records(), [])

    def test_reject_never_changes_memory(self):
        args = self.proposal()
        result = self.inbox.propose(args, args["conteudo"])
        self.inbox.review(result["id"], False)
        self.assertEqual(self.memory.records(), [])
        self.assertFalse(self.inbox.propose(args, args["conteudo"])["pending"])

    def test_hallucinated_evidence_secrets_and_invalid_payload_are_blocked(self):
        for changes in ({"evidencia": "O usuário nunca disse isso."},
                        {"tipo": "rotina"}, {"tipo": "unknown"},
                        {"conteudo": "senha=MySecretPassword123"},
                        {"evidencia": "curto"}):
            with self.subTest(changes=changes), self.assertRaises(MemoryError):
                self.inbox.propose({**self.proposal(), **changes}, "Prefiro respostas curtas.")
        self.assertEqual(self.inbox.pending(), [])

    def test_pending_and_revision_storage_are_bounded(self):
        self.inbox.MAX_PENDING = 2
        for index in range(2):
            args = self.proposal(f"Prefiro o estilo de número {index}.")
            self.inbox.propose(args, args["conteudo"])
        with self.assertRaises(MemoryError):
            args = self.proposal("Prefiro o terceiro estilo.")
            self.inbox.propose(args, args["conteudo"])
        self.inbox.MAX_TERMINAL = 1
        for item in self.inbox.pending():
            self.inbox.review(item["id"], True)
        with self.memory.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning_proposals").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning_revisions").fetchone()[0], 1)

    def test_wait_keeps_proposal_pending_and_reviewable_but_out_of_unseen_list(self):
        args = self.proposal()
        receipt = self.inbox.propose(args, args["conteudo"])
        proposal_id = receipt["proposal_id"]
        self.assertEqual([item["id"] for item in self.inbox.pending(unseen_only=True)], [proposal_id])
        self.inbox.acknowledge(proposal_id)
        still_pending = self.inbox.pending()
        self.assertEqual(len(still_pending), 1)
        self.assertEqual(still_pending[0]["id"], proposal_id)
        self.assertEqual(still_pending[0]["acknowledged"], 1)
        self.assertEqual(self.inbox.pending(unseen_only=True), [])
        self.inbox.review(proposal_id, True)
        self.assertEqual(self.inbox.pending(), [])
        self.assertIn("respostas curtas", self.memory.context_for_prompt("Estilo"))


if __name__ == "__main__":
    unittest.main()
