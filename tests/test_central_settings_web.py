"""Tela de Configurações da Central (web), sem navegador.

Lê os arquivos servidos (settings_<secao>.js, central_settings.js, central_web.html) e confere
contra settings_schema e a lista _ASSETS do servidor: chave, seção e rótulo de cada linha, os
arquivos novos servidos com o tipo certo, nada inline no HTML (CSP) e toda data-setting conhecida.
"""
from html.parser import HTMLParser
from pathlib import Path
import re
import unicodedata
import unittest

import central_web_server
import settings_schema

ROOT = Path(__file__).resolve().parents[1]
SECTION_FILES = sorted(ROOT.glob("settings_*.js"))
NEW_ASSETS = {
    "/central_settings.js": "text/javascript; charset=utf-8",
    "/central_settings.css": "text/css; charset=utf-8",
    "/settings_permissoes.js": "text/javascript; charset=utf-8",
    "/settings_sistema.js": "text/javascript; charset=utf-8",
    "/settings_ativacao.js": "text/javascript; charset=utf-8",
    "/settings_memoria.js": "text/javascript; charset=utf-8",
}
# Linha no formato fixo: { key: '...', kind: '...', label: '...', keywords: [...], hint: '...' },
ROW = re.compile(r"^\s*\{\s*key:\s*'(?P<key>[a-z_]+)',\s*kind:\s*'(?P<kind>[a-z]+)',\s*"
                 r"label:\s*'(?P<label>(?:[^'\\]|\\.)*)',\s*keywords:\s*\[(?P<keywords>[^\]]*)\]"
                 r"(?:,\s*hint:\s*'(?P<hint>(?:[^'\\]|\\.)*)')?\s*\},\s*$", re.M)
STRING = re.compile(r"'((?:[^'\\]|\\.)*)'")
SECTION_ID = re.compile(r"^\s*id:\s*'([a-z]+)',\s*$", re.M)
SECTION_TITLE = re.compile(r"^\s*title:\s*'((?:[^'\\]|\\.)*)',\s*$", re.M)
DATA_SETTING = re.compile(r"data-setting\s*=\s*[\"']([^\"']*)[\"']")


def read(path):
    return path.read_text(encoding="utf-8")


def fold(text):
    """Igual à busca da tela: sem acento e sem diferenciar maiúscula."""
    return "".join(char for char in unicodedata.normalize("NFD", text)
                   if unicodedata.category(char) != "Mn").lower()


def section_file(path):
    source = read(path)
    ids = SECTION_ID.findall(source)
    titles = SECTION_TITLE.findall(source)
    rows = [match.groupdict() for match in ROW.finditer(source)]
    for row in rows:
        row["keywords"] = STRING.findall(row["keywords"])
    return {"source": source, "ids": ids, "title": titles[0] if titles else "", "rows": rows}


class SectionFilesTests(unittest.TestCase):
    def test_the_four_phase_three_sections_exist(self):
        names = {path.name for path in SECTION_FILES}
        for name in ("settings_permissoes.js", "settings_sistema.js", "settings_ativacao.js",
                     "settings_memoria.js"):
            self.assertIn(name, names)

    def test_every_row_matches_the_schema_key_section_label_and_kind(self):
        for path in SECTION_FILES:
            with self.subTest(file=path.name):
                parsed = section_file(path)
                self.assertEqual(1, len(parsed["ids"]), "um id por arquivo")
                section = parsed["ids"][0]
                self.assertEqual(path.stem, "settings_" + section)
                self.assertIn(section, settings_schema.SECTIONS)
                self.assertTrue(parsed["rows"], "o arquivo precisa ter pelo menos uma linha")
                # Toda linha com "key:" precisa estar no formato fixo (nenhuma escapa da regex).
                self.assertEqual(len(re.findall(r"\{\s*key:", parsed["source"])), len(parsed["rows"]))
                for row in parsed["rows"]:
                    with self.subTest(key=row["key"]):
                        option = settings_schema.option(row["key"])
                        self.assertIsNotNone(option, "chave fora do esquema")
                        self.assertEqual(option.section, section)
                        self.assertEqual(option.label, row["label"])
                        self.assertEqual(option.kind, row["kind"])

    def test_rows_are_unique_across_sections(self):
        keys = [row["key"] for path in SECTION_FILES for row in section_file(path)["rows"]]
        self.assertEqual(len(keys), len(set(keys)))

    def test_phase_three_rows_cover_the_requested_options(self):
        expected = {
            "permissoes": {"screen_enabled", "vision_scope", "private_windows", "actions_enabled",
                           "confirmations_enabled", "semantic_enabled", "web_research_enabled"},
            "sistema": {"startup_enabled", "resident_enabled", "notifications_enabled",
                        "panel_on_top", "compact_on_top", "always_on_top"},
            "ativacao": {"local_wake_enabled", "wake_word_enabled"},
            "memoria": {"memory_enabled", "autonomous_mode"},
        }
        for section, keys in expected.items():
            with self.subTest(section=section):
                rows = section_file(ROOT / f"settings_{section}.js")["rows"]
                self.assertEqual(keys, {row["key"] for row in rows})

    def test_vision_scope_labels_cover_every_schema_choice(self):
        source = read(ROOT / "settings_permissoes.js")
        pairs = dict(re.findall(r"\['([a-z]+)', '((?:[^'\\]|\\.)*)'\]", source))
        self.assertEqual(set(settings_schema.option("vision_scope").choices), set(pairs))
        self.assertEqual("Monitor principal inteiro (recomendado)", pairs["main"])
        self.assertEqual("Somente a janela ativa", pairs["active"])
        self.assertEqual("Todos os monitores", pairs["all"])

    def test_search_for_tela_finds_exactly_the_three_screen_options(self):
        query = fold("tela")
        hits = set()
        for path in SECTION_FILES:
            parsed = section_file(path)
            for row in parsed["rows"]:
                haystack = fold(" ".join([row["label"], parsed["title"], *row["keywords"]]))
                if query in haystack:
                    hits.add(row["key"])
        self.assertEqual({"screen_enabled", "vision_scope", "private_windows"}, hits)

    def test_texts_never_carry_the_default_assistant_name(self):
        # renderStaticNames troca esse nome em todo o body; a tela desenha o nome por conta própria.
        for path in SECTION_FILES:
            with self.subTest(file=path.name):
                self.assertNotRegex(read(path), re.compile("jarvis", re.I))
        settings_js = read(ROOT / "central_settings.js")
        for match in re.finditer("jarvis", settings_js, re.I):
            self.assertEqual("jarvis.central.", settings_js[match.start():match.start() + 15])


class AssetsTests(unittest.TestCase):
    def test_new_files_are_served_with_the_right_type_and_exist(self):
        for path, content_type in NEW_ASSETS.items():
            with self.subTest(path=path):
                self.assertIn(path, central_web_server._ASSETS)
                relative, served_type = central_web_server._ASSETS[path]
                self.assertEqual(path.lstrip("/"), relative)
                self.assertEqual(content_type, served_type)
                self.assertTrue((ROOT / relative).is_file())

    def test_every_section_file_is_served_and_imported(self):
        settings_js = read(ROOT / "central_settings.js")
        for path in SECTION_FILES:
            with self.subTest(file=path.name):
                self.assertIn("/" + path.name, central_web_server._ASSETS)
                self.assertIn(f"from '/{path.name}'", settings_js)

    def test_central_imports_the_module_and_links_the_stylesheet(self):
        self.assertIn("from '/central_settings.js'", read(ROOT / "central_web.js"))
        self.assertIn('href="/central_settings.css"', read(ROOT / "central_web.html"))

    def test_new_files_use_lf_line_endings(self):
        for path in [*NEW_ASSETS, "/central_web.js", "/central_web.html", "/central_web.css"]:
            with self.subTest(path=path):
                self.assertNotIn(b"\r", (ROOT / path.lstrip("/")).read_bytes())


class _InlineFinder(HTMLParser):
    """Acha script inline, style e atributo style; e onde fica #settingsScreen."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
            "source", "track", "wbr"}

    def __init__(self):
        super().__init__()
        self.inline_scripts = 0
        self.styles = 0
        self.style_attributes = []
        self.stack = []
        self.screen_ancestors = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "script" and not values.get("src"):
            self.inline_scripts += 1
        if tag == "style":
            self.styles += 1
        if "style" in values:
            self.style_attributes.append(tag)
        if values.get("id") == "settingsScreen":
            self.screen_ancestors = [item for item in self.stack if item]
        if tag not in self.VOID:
            self.stack.append(values.get("id", ""))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID and self.stack:
            self.stack.pop()

    def handle_endtag(self, tag):
        if tag not in self.VOID and self.stack:
            self.stack.pop()


class HtmlTests(unittest.TestCase):
    def setUp(self):
        self.finder = _InlineFinder()
        self.finder.feed(read(ROOT / "central_web.html"))

    def test_html_has_nothing_inline_for_the_csp(self):
        self.assertEqual(0, self.finder.inline_scripts, "<script> sem src")
        self.assertEqual(0, self.finder.styles, "<style>")
        self.assertEqual([], self.finder.style_attributes, "atributo style=")

    def test_settings_screen_lives_outside_the_3d_viewport(self):
        self.assertIsNotNone(self.finder.screen_ancestors, "#settingsScreen não está no HTML")
        self.assertNotIn("viewport", self.finder.screen_ancestors)

    def test_settings_button_no_longer_points_to_the_desktop_app(self):
        html = read(ROOT / "central_web.html")
        button = re.search(r'<button id="settingsTop"[^>]*>(.*?)</button>', html)
        self.assertIsNotNone(button)
        self.assertIn('title="Configurações"', button.group(0))
        self.assertNotIn("<svg", button.group(1))


class DataSettingTests(unittest.TestCase):
    def test_every_data_setting_exists_in_the_schema(self):
        files = [ROOT / "central_web.html", ROOT / "central_web.js", ROOT / "central_settings.js",
                 *SECTION_FILES]
        for path in files:
            for key in DATA_SETTING.findall(read(path)):
                with self.subTest(file=path.name, key=key):
                    self.assertIsNotNone(settings_schema.option(key))

    def test_dynamic_data_setting_comes_only_from_section_rows(self):
        # A tela grava data-setting a partir de def.key, e def vem só das linhas dos arquivos de seção.
        settings_js = read(ROOT / "central_settings.js")
        self.assertEqual(["def.key"], re.findall(r"dataset\.setting\s*=\s*([^;]+);", settings_js))
        self.assertNotIn("setAttribute('data-setting'", settings_js)


if __name__ == "__main__":
    unittest.main()
