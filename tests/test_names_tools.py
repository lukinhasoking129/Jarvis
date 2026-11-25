from pathlib import Path
import inspect
import json
import unittest

import actions
import knowledge
import memory


ROOT = Path(__file__).resolve().parents[1]
NAME = "Lucas"


class ToolDeclarationNamesTests(unittest.TestCase):
    def assert_no_name(self, value):
        text = json.dumps(value, ensure_ascii=False)
        self.assertNotIn(NAME, text)

    def test_action_declarations_do_not_contain_user_name(self):
        self.assert_no_name(actions.ACTION_DECLARATIONS)

    def test_memory_declarations_do_not_contain_user_name(self):
        self.assert_no_name(memory.MEMORY_DECLARATIONS)

    def test_knowledge_declarations_do_not_contain_user_name(self):
        self.assert_no_name(knowledge.KNOWLEDGE_DECLARATIONS)

    def test_routine_context_line_says_o_usuario(self):
        # memory.py:662 - texto produzido para o prompt de rotinas
        record = {
            "kind": "rotina",
            "title": "Abrir estudo",
            "trigger_text": "modo estudo",
            "content": "abrir o editor",
            "schedule_time": "",
            "watch_app": "",
        }
        line = memory.MemoryStore._context_line(record)
        self.assertNotIn(NAME, line)
        self.assertIn("quando o usuário disser 'modo estudo'", line)

    def test_forget_result_summary_says_pedido_do_usuario(self):
        # memory.py:803 - resumo devolvido por execute_tool ao esquecer memória
        source = inspect.getsource(memory.MemoryStore.execute_tool)
        self.assertNotIn(NAME, source)
        self.assertIn("Memória esquecida conforme pedido do usuário.", source)


class NoUserNameInSourceFilesTests(unittest.TestCase):
    def test_source_files_do_not_contain_user_name(self):
        offenders = []
        for filename in ("actions.py", "memory.py", "knowledge.py"):
            text = (ROOT / filename).read_text(encoding="utf-8")
            for number, line in enumerate(text.splitlines(), start=1):
                if NAME in line:
                    offenders.append(f"{filename}:{number}")
        self.assertEqual([], offenders)


if __name__ == "__main__":
    unittest.main()
