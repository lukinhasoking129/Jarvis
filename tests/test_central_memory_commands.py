"""Comandos de memória da Central (abrir, criar, editar, apagar) com banco temporário, sem Tk nem dados do usuário."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import central_web_host as host
from memory import MemoryStore


class _FakeServer:
    def __init__(self):
        self.snapshots = 0

    def publish(self, snapshot):
        self.snapshots += 1


def _create(kind="preferencia", title="Café", content="Sem açúcar", **extra):
    command = {"type": "memory_create", "kind": kind, "title": title, "content": content,
               "trigger_text": "", "due_at": "", "schedule_time": "", "watch_app": ""}
    command.update(extra)
    return command


def _update(identifier, **extra):
    command = _create(**extra)
    command["type"] = "memory_update"
    command["id"] = identifier
    return command


def _node(identifier):
    return SimpleNamespace(key=f"memoria:{identifier}", node_type="memoria",
                           record={"id": identifier, "status": "active"})


class MemoryCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.temp.name) / "memoria.sqlite3")
        self.nodes = []
        self.server = _FakeServer()
        self.app = SimpleNamespace(
            memory=self.store,
            workspace=SimpleNamespace(_drain_events=lambda: None,
                                      current_page=SimpleNamespace(nodes=self.nodes)),
            _central_memory_result={"sequence": 0, "ok": False, "message": ""},
            _central_server=self.server)

    def tearDown(self):
        self.temp.cleanup()

    def show(self, *identifiers):
        """Página visível: a mesma forma de nó que _visible_memory_keys lê."""
        self.nodes[:] = [_node(identifier) for identifier in identifiers]

    def seed(self, kind="preferencia", title="Café", content="Antigo"):
        return self.store.upsert(kind, title, content, source="manual")["id"]

    def run_command(self, command):
        before = self.app._central_memory_result["sequence"]
        publishes = self.server.snapshots
        with mock.patch.object(host, "snapshot", return_value={}):
            host._command(self.app, command)
        receipt = self.app._central_memory_result
        self.assertEqual(before + 1, receipt["sequence"])
        self.assertEqual(publishes + 1, self.server.snapshots)
        return receipt

    def test_open_returns_whole_content(self):
        content = "x" * 1000
        identifier = self.seed(title="Longa", content=content)
        self.show(identifier)
        receipt = self.run_command({"type": "memory_open", "id": identifier})
        self.assertTrue(receipt["ok"])
        self.assertEqual("open", receipt["action"])
        self.assertEqual(content, receipt["record"]["content"])
        self.assertEqual("Longa", receipt["record"]["title"])

    def test_open_outside_page_is_refused(self):
        identifier = self.seed()
        self.show()
        receipt = self.run_command({"type": "memory_open", "id": identifier})
        self.assertFalse(receipt["ok"])
        self.assertNotIn("record", receipt)

    def test_create_ok(self):
        receipt = self.run_command(_create())
        self.assertTrue(receipt["ok"])
        self.assertEqual("create", receipt["action"])
        self.assertEqual("Café", self.store.get(receipt["id"])["title"])

    def test_create_duplicate_is_refused_and_keeps_original(self):
        first = self.run_command(_create(content="Original"))
        second = self.run_command(_create(title="  café ", content="Trocada"))
        self.assertFalse(second["ok"])
        self.assertEqual("Já existe uma memória com esse tipo e título. Edite a existente.",
                         second["message"])
        self.assertEqual("Original", self.store.get(first["id"])["content"])

    def test_update_visible_ok(self):
        identifier = self.seed()
        self.show(identifier)
        receipt = self.run_command(_update(identifier, content="Novo"))
        self.assertTrue(receipt["ok"])
        self.assertEqual("Novo", self.store.get(identifier)["content"])

    def test_update_outside_page_is_refused(self):
        identifier = self.seed()
        self.show()
        receipt = self.run_command(_update(identifier, content="Novo"))
        self.assertFalse(receipt["ok"])
        self.assertEqual("Selecione uma memória visível nesta página.", receipt["message"])
        self.assertEqual("Antigo", self.store.get(identifier)["content"])

    def test_reminder_moved_to_past_gets_warning(self):
        future = (dt.datetime.now() + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        past = (dt.datetime.now() - dt.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
        identifier = self.store.upsert("lembrete", "Pagar conta", "Boleto",
                                       due_at=future, source="manual")["id"]
        self.show(identifier)
        receipt = self.run_command(_update(identifier, kind="lembrete", title="Pagar conta",
                                           content="Boleto", due_at=past))
        self.assertTrue(receipt["ok"])
        self.assertIn("A data já passou: o lembrete vai aparecer de novo.", receipt["message"])

    def test_forget_visible_ok(self):
        identifier = self.seed()
        self.show(identifier)
        receipt = self.run_command({"type": "memory_forget", "id": identifier, "confirmed": True})
        self.assertTrue(receipt["ok"])
        self.assertEqual("Memória apagada.", receipt["message"])
        self.assertIsNone(self.store.get(identifier))

    def test_forget_unknown_id_says_nothing_was_erased(self):
        self.show()
        receipt = self.run_command({"type": "memory_forget", "id": 999, "confirmed": True})
        self.assertFalse(receipt["ok"])
        self.assertEqual("Memória não encontrada; nada foi apagado.", receipt["message"])

    def test_domain_validation_message_is_shown(self):
        receipt = self.run_command(_create(kind="rotina", title="Rotina", content="Fazer algo"))
        self.assertFalse(receipt["ok"])
        self.assertEqual("Uma rotina precisa de uma frase gatilho.", receipt["message"])

    def test_unexpected_error_is_sanitized(self):
        with mock.patch.object(self.store, "upsert", side_effect=RuntimeError("C:\\segredo\\memoria.db")):
            receipt = self.run_command(_create())
        self.assertFalse(receipt["ok"])
        self.assertEqual("Não foi possível salvar a memória.", receipt["message"])
        self.assertNotIn("segredo", receipt["message"])


if __name__ == "__main__":
    unittest.main()
