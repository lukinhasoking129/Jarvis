"""Rota de texto (core.py) com os nomes do assistente e do usuário, sem "Lucas".

Padrões ("Jarvis", sem nome de usuário): a única diferença do prompt antigo é
"Lucas" -> "o usuário" com a concordância certa.
"""
import json
import tempfile
import unittest
from pathlib import Path

from core import Ledger, ask, build_payload


def system_text_of(payload):
    return payload["systemInstruction"]["parts"][0]["text"]


class NamesCoreTests(unittest.TestCase):
    def test_payload_has_no_lucas(self):
        payload = build_payload("Oi", [], memory_context="x")
        self.assertNotIn("Lucas", json.dumps(payload))

    def test_payload_with_learning_has_no_lucas(self):
        payload = build_payload("Oi", [], learning_enabled=True)
        self.assertNotIn("Lucas", json.dumps(payload))

    def test_names_reach_system_instruction(self):
        payload = build_payload("Oi", [], assistant_name="Sexta", user_name="Ana")
        text = system_text_of(payload)
        self.assertTrue(text.startswith("Você é Sexta,"))
        self.assertIn("O usuário se chama Ana.", text)

    def test_user_line_comes_right_after_identity(self):
        text = system_text_of(build_payload("Oi", [], assistant_name="Sexta", user_name="Ana"))
        first, second = text.split("\n", 2)[:2]
        self.assertTrue(first.startswith("Você é Sexta,"))
        self.assertEqual(second, "O usuário se chama Ana.")

    def test_without_user_name_no_user_line(self):
        payload = build_payload("Oi", [])
        self.assertNotIn("se chama", json.dumps(payload))
        self.assertTrue(system_text_of(payload).startswith("Você é Jarvis,"))

    def test_invalid_user_name_gives_no_line(self):
        payload = build_payload("Oi", [], user_name="A")
        self.assertNotIn("se chama", json.dumps(payload))


class AskPassesNamesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.temp.name) / "usage.db")

    def tearDown(self):
        self.temp.cleanup()

    def test_ask_forwards_names_to_payload(self):
        seen = []

        def post(method, payload, key):
            seen.append((method, payload))
            if method == "countTokens":
                return {"totalTokens": 200}
            return {"usageMetadata": {"promptTokenCount": 200, "totalTokenCount": 250},
                    "candidates": [{"content": {"parts": [{"text": "Oi"}]}}]}

        ask("secret", "Oi", [], self.ledger, post=post,
            assistant_name="Sexta", user_name="Ana")
        generated = [payload for method, payload in seen if method == "generateContent"][0]
        text = system_text_of(generated)
        self.assertTrue(text.startswith("Você é Sexta,"))
        self.assertIn("O usuário se chama Ana.", text)
        self.assertNotIn("Lucas", json.dumps(seen))


if __name__ == "__main__":
    unittest.main()
