"""Textos honestos do painel de conversa da Central.

Confere por leitura dos arquivos (sem abrir janela).
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def css_rules():
    css = re.sub(r"/\*.*?\*/", "", read("central_web.css"), flags=re.S)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


class HonestTextsTest(unittest.TestCase):
    def test_html_without_fixed_claims(self):
        html = read("central_web.html")
        for texto in ("chat-live", "conversation-rule", "SEM OUTRO MODELO", "mantém o controle"):
            self.assertNotIn(texto, html)

    def test_css_without_removed_selectors(self):
        selectors = [sel for sel, _ in css_rules()]
        for trecho in (".chat-live", ".conversation-rule", ".chat-empty>div", ".conversation-footer>span"):
            for sel in selectors:
                self.assertNotIn(trecho, sel)

    def test_js_honest_notices(self):
        js = read("central_web.js")
        self.assertNotIn("continua salvo", js)
        self.assertIn("Mostrando as mensagens mais recentes. As anteriores não aparecem aqui.", js)
        self.assertIn("Mensagem cortada: só o começo aparece aqui.", js)
        self.assertNotIn("4.096 letras", js)


def corpo_funcao(nome):
    js = read("central_web.js")
    inicio = js.index(f"function {nome}(")
    fim = js.find("\nfunction ", inicio + 1)
    return js[inicio:] if fim == -1 else js[inicio:fim]


class MessageRenderTest(unittest.TestCase):
    def test_aparencia_renomeia_mensagens_sem_zerar_assinatura(self):
        corpo = corpo_funcao("applyAppearance")
        self.assertTrue("renameMessageRoles()" in corpo, "applyAppearance deve renomear as mensagens")
        self.assertFalse("messageSignature=''" in corpo, "applyAppearance não deve zerar messageSignature")

    def test_chat_vazio_recebe_nome(self):
        corpo = corpo_funcao("renderMessages")
        self.assertTrue("renderStaticNames()" in corpo, "renderMessages deve chamar renderStaticNames no ramo vazio")

    def test_decisao_de_acrescentar_nao_depende_de_contagem(self):
        linhas = [l for l in corpo_funcao("renderMessages").splitlines() if "const acrescenta=" in l]
        self.assertEqual(len(linhas), 1, "a linha 'const acrescenta=' deve existir uma vez")
        self.assertFalse("count>lastN" in linhas[0], "acrescenta não pode depender de count>lastN")


class VoiceButtonsTest(unittest.TestCase):
    def test_stop_button_square_is_filled(self):
        html = read("central_web.html")
        botao = re.search(r'<button id="stopButton".*?</button>', html, re.S)
        self.assertIsNotNone(botao)
        self.assertIn('fill="currentColor"', botao.group(0))

    def test_listen_button_has_aria_pressed(self):
        html = read("central_web.html")
        botao = re.search(r'<button id="listenButton"[^>]*>', html)
        self.assertIsNotNone(botao)
        self.assertIn('aria-pressed="false"', botao.group(0))

    def test_js_updates_aria_pressed(self):
        self.assertIn("ui.listenButton.setAttribute('aria-pressed'", read("central_web.js"))


if __name__ == "__main__":
    unittest.main()
