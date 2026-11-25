"""Rota ao vivo: nome do assistente e do usuário no prompt, sem 'Lucas'.

Só monta o texto do prompt; sem áudio, Tk, SDK ou rede.
"""
import unittest

from live_audio import live_system


class LiveSystemNamesTests(unittest.TestCase):
    def test_default_prompt_has_no_lucas(self):
        text = live_system(screen_enabled=True, actions_enabled=True, memory_context='m',
                           wake_word_enabled=True)
        self.assertNotIn('Lucas', text)

    def test_default_prompt_uses_jarvis_identity(self):
        text = live_system(wake_word_enabled=True)
        self.assertTrue(text.startswith('Você é Jarvis, assistente de voz pessoal no Windows 10.'))

    def test_custom_assistant_name_in_identity_and_wake_rule(self):
        text = live_system(wake_word_enabled=True, assistant_name='Sexta')
        self.assertIn('Você é Sexta,', text)
        self.assertIn('nome Sexta', text)
        self.assertNotIn('Jarvis', text)

    def test_user_name_gets_its_own_line_right_after_identity(self):
        text = live_system(assistant_name='Sexta', user_name='Ana')
        lines = text.split('\n')
        self.assertEqual('Você é Sexta, assistente de voz pessoal no Windows 10.', lines[0])
        self.assertEqual('O usuário se chama Ana.', lines[1])

    def test_user_line_absent_without_user_name(self):
        text = live_system(assistant_name='Sexta')
        self.assertNotIn('se chama', text)


if __name__ == '__main__':
    unittest.main()
