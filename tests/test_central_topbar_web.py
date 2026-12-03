"""Botões da janela (−, □, ×) no canto direito da barra da Central, todos com 30×30.

Confere por leitura dos arquivos servidos. O comportamento no navegador fica em
reports/settings_harness/validar_topo.py (botoes_canto e fechar_vermelho).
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


def decls(body):
    pares = (item.split(":", 1) for item in body.split(";") if ":" in item)
    return {nome.strip(): valor.strip() for nome, valor in pares}


class TopbarWindowControlsTest(unittest.TestCase):
    def test_window_controls_after_status(self):
        html = read("central_web.html")
        status = html.index('class="top-status"')
        minimize = html.index('id="windowMinimize"')
        maximize = html.index('id="windowMaximize"')
        close = html.index('id="windowClose"')
        header_end = html.index("</header>")
        self.assertLess(status, minimize)
        self.assertLess(minimize, maximize)
        self.assertLess(maximize, close)
        self.assertLess(close, header_end)

    def test_window_controls_same_size(self):
        bodies = [decls(body) for sel, body in css_rules()
                  if ".window-maximize" in sel and ".window-close" in sel]
        self.assertTrue(
            any(d.get("width") == "30px" and d.get("height") == "30px" for d in bodies),
            "falta regra com .window-maximize e .window-close em 30px x 30px",
        )

    def test_close_hover_red(self):
        bodies = [decls(body) for sel, body in css_rules() if sel == ".window-close:hover"]
        self.assertTrue(bodies, "falta a regra .window-close:hover")
        self.assertEqual(bodies[0].get("background"), "#c42b1c")
        self.assertEqual(bodies[0].get("color"), "#fff")

    def test_window_controls_keep_hidden(self):
        for sel, body in css_rules():
            if ".window-maximize" in sel or ".window-close" in sel:
                self.assertNotIn("display", decls(body), f"display em regra de {sel}")


class TopbarModeTagTest(unittest.TestCase):
    def test_mode_tag_starts_hidden(self):
        html = read("central_web.html")
        start = html.index('<button id="localTop"')
        tag = html[start:html.index("</button>", start)]
        self.assertIn(" hidden", tag, "o selo do modo deve começar escondido")
        self.assertNotIn("LOCAL", tag, "o selo não pode trazer o texto fixo LOCAL")

    def test_mode_tag_follows_session_mode(self):
        js = read("central_web.js")
        start = js.index("function renderSessionMode()")
        end = min(js.index("function ", start + 1), js.index("$('sessionMode').addEventListener", start))
        self.assertIn("localTop", js[start:end])


class TopbarNavCleanupTest(unittest.TestCase):
    def test_no_hidden_nav_index(self):
        html = read("central_web.html")
        start = html.index('<button id="centralTop"')
        tag = html[start:html.index("</button>", start)]
        self.assertNotIn("<span", tag, "a aba Central não deve ter o <span>01</span> escondido")

    def test_no_dead_nav_rules(self):
        proibidos = [".top-nav svg", "#settingsTop svg", ".top-nav>button>span",
                     ".nav-active>span", ".top-nav>span"]
        seletores = [sel for sel, _ in css_rules()]
        for trecho in proibidos:
            for sel in seletores:
                self.assertNotIn(trecho, sel, f"regra morta com {trecho!r}: {sel}")

    def test_pane_toggle_focus_like_rest(self):
        seletores = [sel for sel, _ in css_rules()]
        self.assertFalse(
            any(".pane-toggle:focus-visible" in sel for sel in seletores),
            "o foco dos botões de áreas deve vir da regra geral de button:focus-visible",
        )



class TopbarModeTagWidthTest(unittest.TestCase):
    def test_mode_tag_hides_before_status_wraps(self):
        """Com ECONÔMICO no selo, "Jarvis conectado" quebrava em 2 linhas entre 1101 e ~1130 px."""
        css = read("central_web.css")
        self.assertIn("@media(max-width:1160px){:root[data-layout=central] .top-status .local-tag{display:none}}", css)


if __name__ == "__main__":
    unittest.main()
