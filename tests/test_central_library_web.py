"""Painel esquerdo da Central web (lista, Sistema e árvore), sem navegador.

Confere por leitura dos arquivos servidos: o contador e o aviso #recordsLimit (começa escondido),
o bloco Sistema (começa recolhido), o contraste e o tamanho da seta da árvore, e a coluna estreita
(sem grid nas faixas de 800 px e 580 px). O comportamento é conferido no navegador por
reports/settings_harness/validar_painel_esquerdo.py.
"""
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


class _Elements(HTMLParser):
    """Guarda os atributos de cada elemento com id e os ids dos ancestrais."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self):
        super().__init__()
        self.by_id, self.ancestors, self.text, self._stack = {}, {}, {}, []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "id" in values:
            self.by_id[values["id"]] = {"tag": tag, **values}
            self.ancestors[values["id"]] = [entry[1] for entry in self._stack if entry[1]]
            self.text[values["id"]] = ""
        if tag not in self.VOID:
            self._stack.append((tag, values.get("id")))

    def handle_endtag(self, tag):
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                del self._stack[index:]
                break

    def handle_data(self, data):
        for _, element_id in self._stack:
            if element_id in self.text:
                self.text[element_id] += data


def function_body(js, name):
    """Texto da função `name` do JavaScript, da assinatura até a chave que fecha o corpo."""
    start = js.index(f"function {name}(")
    brace = js.index("{", start)
    depth = 0
    for index in range(brace, len(js)):
        if js[index] == "{":
            depth += 1
        elif js[index] == "}":
            depth -= 1
            if depth == 0:
                return js[start:index + 1]
    raise AssertionError(f"corpo de {name} não fecha")


class LibraryCountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _Elements()
        cls.html.feed(read("central_web.html"))

    def test_records_limit_notice_starts_hidden(self):
        element = self.html.by_id.get("recordsLimit")
        self.assertIsNotNone(element, "#recordsLimit não está no HTML")
        self.assertEqual("p", element["tag"])
        self.assertIn("hidden", element, "o aviso de limite precisa começar escondido")
        self.assertEqual("status", element.get("role"))

    def test_count_reads_snapshot_total(self):
        body = function_body(read("central_web.js"), "renderTree")
        self.assertIn("state.total", body, "renderTree precisa usar o total do snapshot no contador")


class SystemPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _Elements()
        cls.html.feed(read("central_web.html"))

    def test_system_panel_starts_collapsed(self):
        self.assertIn("let systemPanelCollapsed = true;", read("central_web.js"),
                      "sem preferência salva, o bloco Sistema começa recolhido")

    def test_summary_lives_in_header(self):
        self.assertIn("systemPanelSummary", self.html.by_id, "#systemPanelSummary não está no HTML")
        self.assertIn("systemPanelHeader", self.html.ancestors["systemPanelSummary"],
                      "o resumo precisa estar dentro de #systemPanelHeader")

    def test_no_seconds_clock(self):
        self.assertIsNone(self.html.by_id.get("systemClock"), "o relógio com segundos saiu do painel Sistema")


class TreePanelTests(unittest.TestCase):
    def test_tree_has_tree_role(self):
        html = _Elements()
        html.feed(read("central_web.html"))
        element = html.by_id.get("nodeTree")
        self.assertIsNotNone(element, "#nodeTree não está no HTML")
        self.assertEqual("tree", element.get("role"), "#nodeTree precisa de role=\"tree\" para o teclado da árvore")

    def test_no_decorative_footer(self):
        self.assertNotIn("library-bottom", read("central_web.html"),
                         "o rodapé decorativo do painel esquerdo saiu para dar espaço à árvore")

    def test_tree_has_no_folder_emoji(self):
        js = read("central_web.js")
        self.assertNotIn("📁", js, "grupos e subgrupos ficam sem ícone de pasta; a seta ▸ já marca o grupo")
        self.assertNotIn("📂", js, "grupos e subgrupos ficam sem ícone de pasta; a seta ▸ já marca o grupo")

    def test_tree_font_sizes(self):
        css = read("central_web.css")
        match = re.search(r"(?m)^\.tree-item\{([^}]*)\}", css)
        self.assertIsNotNone(match, "a regra base .tree-item{ não existe no CSS")
        self.assertIn("font-size:12px", match.group(1), "a letra dos registros na árvore precisa ser 12px")


def rule_body(css, selector):
    """Texto entre `selector{` e a primeira `}` seguinte (regra sem chaves aninhadas)."""
    start = css.index(selector + "{")
    end = css.index("}", start)
    return css[start + len(selector) + 1:end]


def media_body(css, query):
    """Texto de cada bloco @media(query){...}, com as chaves internas pareadas."""
    bodies = []
    marker = f"@media{query}{{"
    position = css.find(marker)
    while position != -1:
        depth, index = 0, position + len(marker) - 1
        while index < len(css):
            if css[index] == "{":
                depth += 1
            elif css[index] == "}":
                depth -= 1
                if depth == 0:
                    break
            index += 1
        bodies.append(css[position + len(marker):index])
        position = css.find(marker, index)
    return bodies


class FinalPanelTests(unittest.TestCase):
    def test_system_panel_starts_collapsed_in_html(self):
        html = _Elements()
        html.feed(read("central_web.html"))
        element = html.by_id.get("systemPanel")
        self.assertIsNotNone(element, "#systemPanel não está no HTML")
        self.assertIn("collapsed", element.get("class", "").split(),
                      "o bloco Sistema precisa começar recolhido no HTML para não pular ao abrir")

    def test_tree_secondary_text_contrast(self):
        body = rule_body(read("central_web.css"), ".tree-label small")
        self.assertIn("color:#8499b3", body, "o texto secundário da árvore precisa de contraste maior")

    def test_tree_toggle_target_size(self):
        body = rule_body(read("central_web.css"), ".tree-toggle")
        self.assertRegex(body, r"(?:^|;)width:20px(?:;|$)", "a seta do grupo precisa de 20 px de largura")
        self.assertRegex(body, r"(?:^|;)height:20px(?:;|$)", "a seta do grupo precisa de 20 px de altura")

    def test_narrow_library_has_no_grid(self):
        css = read("central_web.css")
        for query in ("(max-width:800px)", "(max-width:580px)"):
            bodies = media_body(css, query)
            self.assertTrue(bodies, f"o bloco @media{query} precisa existir no CSS")
            for body in bodies:
                for rule in re.findall(r"\.library\{([^}]*)\}", body):
                    self.assertNotIn("display:grid", rule,
                                     f"@media{query} não pode pôr .library em grid; a coluna estreita fica em uma coluna só")


class GroupFilterTests(unittest.TestCase):
    def test_no_group_filter_select(self):
        html = read("central_web.html")
        self.assertNotIn('id="groupFilter"', html, "o seletor Agrupamento saiu; clicar num grupo na árvore já faz o trabalho")
        self.assertNotIn('for="groupFilter"', html, "o rótulo Agrupamento saiu junto com o seletor")

    def test_no_group_filter_state(self):
        self.assertNotIn("groupFilter", read("central_web.js"),
                         "o filtro de grupo saiu do JavaScript; a busca continua sendo o único filtro da árvore")


if __name__ == "__main__":
    unittest.main()
