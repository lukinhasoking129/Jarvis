"""Aviso de abertura da barra de status e nomes de botões da Central.

Confere por leitura dos arquivos e pela função opening_status (sem abrir janela).
"""
import re
import unittest
from pathlib import Path

import assistente
from providers import Connection

ROOT = Path(__file__).resolve().parents[1]
SETUP = "Pronto. Para escolher seu acesso à IA, abra Configurações › Conexões."


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def css_rules():
    css = re.sub(r"/\*.*?\*/", "", read("central_web.css"), flags=re.S)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def decls(body):
    pares = (item.split(":", 1) for item in body.split(";") if ":" in item)
    return {nome.strip(): valor.strip() for nome, valor in pares}


class OpeningStatusTest(unittest.TestCase):
    def test_ready_when_connection_valid(self):
        self.assertEqual(assistente.opening_status(Connection(project="jarvis-test-123")), "Pronto.")

    def test_setup_when_project_missing(self):
        self.assertEqual(assistente.opening_status(Connection(project="")), SETUP)

    def test_setup_when_key_missing(self):
        self.assertEqual(assistente.opening_status(Connection(mode="gemini", api_key="")), SETUP)

    def test_opening_status_keeps_api_key(self):
        c = Connection(mode="gemini", api_key='"AIzaTeste123"')
        self.assertEqual(assistente.opening_status(c), "Pronto.")
        self.assertEqual(c.api_key, '"AIzaTeste123"')

    def test_old_button_name_gone(self):
        self.assertNotIn("Configurar conexão", read("providers.py"))
        self.assertNotIn("Configurar conexão", read("live_audio.py"))
        self.assertNotIn("Use Configurar conexão", read("assistente.py"))


class StatusbarTest(unittest.TestCase):
    def footer(self):
        found = re.search(r'<footer class="statusbar">.*?</footer>', read("central_web.html"), flags=re.S)
        self.assertIsNotNone(found)
        return found.group(0)

    def test_statusbar_has_no_fixed_labels(self):
        footer = self.footer()
        for texto in ("AMBIENTE LOCAL", "layoutLabel", "<i>", "<b>"):
            self.assertNotIn(texto, footer)
        self.assertNotIn("layoutLabel", read("central_web.js"))
        for sel, _ in css_rules():
            for proibido in (".statusbar>span:first-child", ".statusbar i", ".statusbar b"):
                self.assertNotIn(proibido, sel)

    def test_status_text_is_live(self):
        self.assertIn('<span id="statusText" aria-live="polite">', read("central_web.html"))

    def test_status_written_in_one_place(self):
        js = read("central_web.js")
        self.assertEqual(len(re.findall(r"statusText\.textContent\s*=(?!=)", js)), 1)
        self.assertEqual(len(re.findall(r"statusText\.title\s*=(?!=)", js)), 1)

    def test_scene_stats_initial_text(self):
        self.assertIn('<span id="sceneStats">0 REGISTROS · 0 LIGAÇÕES DIRETAS</span>', read("central_web.html"))

    def test_scene_stats_never_shrinks(self):
        regras = [decls(body) for sel, body in css_rules() if "#sceneStats" in sel]
        self.assertTrue(any(regra.get("flex-shrink") == "0" for regra in regras))


class ModeCodeTest(unittest.TestCase):
    def test_mode_code_gone(self):
        for nome in ("central_web.html", "central_web.js", "central_web.css"):
            texto = read(nome)
            self.assertNotIn("mode-code", texto, nome)
            self.assertNotIn("modeCode", texto, nome)
        js = read("central_web.js")
        self.assertIsNone(re.search(r"code:'(IDLE|INPUT|VOICE IN|VOICE OUT|THINKING)'", js))

    def test_panel_still_hides_meters_and_statusbar(self):
        seletor = ":root[data-layout=panel] :is(.level-wrap,.statusbar)"
        regras = [decls(body) for sel, body in css_rules() if sel == seletor]
        self.assertTrue(any(regra.get("display") == "none" for regra in regras))


class NarrowWindowTest(unittest.TestCase):
    def test_meters_stay_in_narrow_windows(self):
        for sel, body in css_rules():
            if sel == ".level-wrap":
                self.assertNotEqual(decls(body).get("display"), "none", "medidores escondidos em janela estreita")
            if sel == ".activity-copy>span":
                self.assertNotEqual(decls(body).get("max-width"), "130px", "descrição cortada em 130 px")

    def test_description_wraps_in_narrow_windows(self):
        regras = [decls(body) for sel, body in css_rules() if sel == ".activity-copy>span"]
        self.assertTrue(any(regra.get("white-space") == "normal" for regra in regras))


class OpeningMessageTest(unittest.TestCase):
    def test_mensagem_de_abertura_aponta_o_seletor_modo(self):
        codigo = read("assistente.py")
        self.assertNotIn("Em Configurações → Sistema, escolha", codigo)
        self.assertIn("use o seletor Modo, abaixo da caixa de mensagem", codigo)


if __name__ == "__main__":
    unittest.main()
