"""Nome do assistente e do usuário nos prompts e na identidade de runtime.

Com os padrões ("Jarvis", sem nome de usuário) a saída precisa ser idêntica à de antes
da mudança. Os SHA-256 abaixo foram calculados sobre o código anterior.
"""
import hashlib
import unittest

from personality import DEFAULT_PROFILE
from runtime_identity import build_runtime_identity
from system_prompts import (
    LOCAL_LANGUAGE_POLICY,
    SYSTEM_PROMPT_BASE,
    evolution_instructions,
    get_compact_system_prompt,
    get_system_prompt,
    system_prompt_base,
)


BASELINE_SHA256 = {
    "SYSTEM_PROMPT_BASE": "cb036d64747fbd97ddd23a3df592ffa9552acabbdb15f1665dfa142499c187b4",
    "get_system_prompt()": "3c72dc3152f4ecdf00a26599916898d6e3f165536d90b4307de0ee7b6c509c5e",
    "get_compact_system_prompt()": "83fce1dc7f732d55208f88b7b7beb108351fb12b9abee2fbe8e6b646bc57abbe",
    "get_system_prompt(mode=economic)": "6e9c72c8cdea0f4e121208109354d1d8e7e730d4c186867849646697a27c5c9d",
    "get_compact_system_prompt(mode=autonomous)": "a9ae53832b295e50519b804eae39cb4df9329f76ecc55bda7403d1b5e1ec206d",
    "evolution_instructions(route=local)": "8e06aae6e3b831a0afbbf1dfd19ee1548826dde632457fecef5eb230a6300c59",
    "build_runtime_identity": "192d391484a4e0e76788cbe3f50af016aef417b91ae4ffda10f96f71a6e6aaa7",
}


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sexta_profile():
    return dict(DEFAULT_PROFILE, nome="Sexta")


class DefaultOutputUnchangedTests(unittest.TestCase):
    """Padrões ("Jarvis", sem usuário): saída byte a byte igual à de antes."""

    def test_default_outputs_match_pre_change_hashes(self):
        actual = {
            "SYSTEM_PROMPT_BASE": SYSTEM_PROMPT_BASE,
            "get_system_prompt()": get_system_prompt(),
            "get_compact_system_prompt()": get_compact_system_prompt(),
            "get_system_prompt(mode=economic)": get_system_prompt(mode="economic"),
            "get_compact_system_prompt(mode=autonomous)": get_compact_system_prompt(mode="autonomous"),
            "evolution_instructions(route=local)": evolution_instructions(route="local"),
            "build_runtime_identity": build_runtime_identity(provider="llm:ollama", model="m", tools=[]),
        }
        for label, text in actual.items():
            with self.subTest(output=label):
                self.assertEqual(sha(text), BASELINE_SHA256[label])

    def test_system_prompt_base_defaults_equal_constant(self):
        self.assertEqual(system_prompt_base(), SYSTEM_PROMPT_BASE)
        self.assertTrue(SYSTEM_PROMPT_BASE.startswith(
            "Você é Jarvis. Responda de forma direta.\n" + LOCAL_LANGUAGE_POLICY))


class SystemPromptNameTests(unittest.TestCase):
    def test_full_prompt_starts_with_assistant_name_and_policy(self):
        text = get_system_prompt()
        self.assertTrue(text.startswith("Você é Jarvis. Responda de forma direta.\n" + LOCAL_LANGUAGE_POLICY))

    def test_custom_assistant_name_replaces_jarvis_outside_profile(self):
        text = get_system_prompt(profile=sexta_profile(), assistant_name="Sexta")
        self.assertTrue(text.startswith("Você é Sexta. Responda de forma direta.\n"))
        before_profile = text.split("PERFIL DE APRESENTAÇÃO")[0]
        self.assertNotIn("Jarvis", before_profile)

    def test_user_line_follows_first_line_when_user_name_given(self):
        text = system_prompt_base(assistant_name="Jarvis", user_name="Ana")
        first, second, rest = text.split("\n", 2)
        self.assertEqual(first, "Você é Jarvis. Responda de forma direta.")
        self.assertEqual(second, "O usuário se chama Ana.")
        self.assertTrue(rest.startswith(LOCAL_LANGUAGE_POLICY))

    def test_short_user_name_adds_no_line(self):
        self.assertEqual(system_prompt_base(user_name="A"), SYSTEM_PROMPT_BASE)
        self.assertNotIn("O usuário se chama", get_system_prompt(user_name="A"))

    def test_get_system_prompt_passes_user_name_through(self):
        text = get_system_prompt(assistant_name="Sexta", user_name="Ana")
        self.assertIn("Você é Sexta. Responda de forma direta.\nO usuário se chama Ana.\n", text)

    def test_compact_prompt_uses_name_and_user_line(self):
        text = get_compact_system_prompt(profile=sexta_profile(), assistant_name="Sexta", user_name="Ana")
        self.assertTrue(text.startswith("Sexta: seja direto.\nO usuário se chama Ana.\n"))

    def test_compact_prompt_without_user_has_no_user_line(self):
        text = get_compact_system_prompt(assistant_name="Sexta")
        self.assertTrue(text.startswith("Sexta: seja direto.\n" + LOCAL_LANGUAGE_POLICY))

    def test_evolution_instructions_use_assistant_name(self):
        text = evolution_instructions(route="local", assistant_name="Sexta")
        self.assertIn("o aplicativo Sexta possui", text)
        self.assertNotIn("Jarvis", text)

    def test_apostrophe_name_stays_intact_in_prompt(self):
        text = system_prompt_base(assistant_name="D'Artagnan")
        self.assertTrue(text.startswith("Você é D'Artagnan. Responda de forma direta.\n"))


class RuntimeIdentityNameTests(unittest.TestCase):
    def test_assistant_name_line(self):
        text = build_runtime_identity(provider="llm:ollama", model="m", tools=[], assistant_name="Sexta")
        self.assertIn("Assistente: Sexta.", text)
        self.assertNotIn("Assistente: Jarvis.", text)

    def test_apostrophe_name_stays_intact_in_identity(self):
        text = build_runtime_identity(provider="llm:ollama", model="m", tools=[], assistant_name="D'Artagnan")
        self.assertIn("Assistente: D'Artagnan.", text)

    def test_invalid_assistant_name_falls_back_to_jarvis(self):
        text = build_runtime_identity(provider="llm:ollama", model="m", tools=[], assistant_name="A")
        self.assertIn("Assistente: Jarvis.", text)


if __name__ == "__main__":
    unittest.main()
