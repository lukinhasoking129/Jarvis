"""Model benchmark quality checks only: no model, network, App or user data."""
from types import SimpleNamespace
import unittest

from tools.benchmark_latency import assess_decision


TOOLS = [{"name": "listar_tarefas", "parameters": {
    "type": "OBJECT", "properties": {
        "status": {"type": "STRING", "enum": ["todas", "pendentes", "concluidas"]},
        "prioridade": {"type": "STRING", "enum": ["todas", "baixa", "media", "alta", "critica"]},
        "tag": {"type": "STRING"},
    }}}]


def message(args=None, *, name="listar_tarefas", calls=None, text=""):
    return SimpleNamespace(text=text, tool_calls=calls if calls is not None else [
        {"name": name, "args": {} if args is None else args}])


class SpeedBenchmarkTests(unittest.TestCase):
    def test_defaults_and_explicit_pending_filters_pass(self):
        for args in ({}, {"status": "pendentes"},
                     {"status": "pendentes", "prioridade": "todas", "tag": ""}):
            self.assertEqual(assess_decision(message(args), TOOLS, "listar_tarefas"), (True, "ok"))

    def test_undeclared_argument_fails_even_if_legacy_schema_allows_it(self):
        from session_policy import validate_arguments
        args = {"apenas_ativos": False}
        validate_arguments(args, TOOLS[0]["parameters"])
        self.assertEqual(assess_decision(message(args), TOOLS, "listar_tarefas"),
                         (False, "undeclared_argument"))

    def test_schema_valid_but_wrong_task_filters_fail(self):
        for args in ({"status": "concluidas"}, {"status": "todas"},
                     {"prioridade": "alta"}, {"tag": "trabalho"}):
            self.assertEqual(assess_decision(message(args), TOOLS, "listar_tarefas"),
                             (False, "wrong_pending_tasks_filter"))

    def test_bad_argument_types_and_enum_fail(self):
        for args in ({"status": True}, {"status": "inventado"}, {"tag": 12}):
            self.assertEqual(assess_decision(message(args), TOOLS, "listar_tarefas"),
                             (False, "invalid_schema_arguments"))
        self.assertEqual(assess_decision(message("not object"), TOOLS, "listar_tarefas"),
                         (False, "arguments_not_object"))

    def test_missing_wrong_or_multiple_calls_fail(self):
        for msg in (message(calls=[]), message(name="listar_lembretes"),
                    message(calls=[{"name": "listar_tarefas"}] * 2)):
            self.assertFalse(assess_decision(msg, TOOLS, "listar_tarefas")[0])
        self.assertEqual(assess_decision(message(), [], "listar_tarefas"),
                         (False, "tool_not_declared"))

    def test_text_only_requires_OK_without_calls(self):
        self.assertTrue(assess_decision(message(calls=[], text="OK"), TOOLS)[0])
        self.assertFalse(assess_decision(message(text="OK"), TOOLS)[0])
        self.assertFalse(assess_decision(message(calls=[], text="Não sei"), TOOLS)[0])


if __name__ == "__main__":
    unittest.main()
