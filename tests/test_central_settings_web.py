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
# e depois, se precisar, só estes extras: min, max, step (número) e choicesFrom, empty (texto).
ROW = re.compile(r"^\s*\{\s*key:\s*'(?P<key>[a-z_]+)',\s*kind:\s*'(?P<kind>[a-z]+)',\s*"
                 r"label:\s*'(?P<label>(?:[^'\\]|\\.)*)',\s*keywords:\s*\[(?P<keywords>[^\]]*)\]"
                 r"(?:,\s*hint:\s*'(?P<hint>(?:[^'\\]|\\.)*)')?"
                 r"(?P<extra>(?:,\s*[A-Za-z]+:\s*(?:'(?:[^'\\]|\\.)*'|-?\d+(?:\.\d+)?))*)\s*\},\s*$", re.M)
ROW_EXTRA = re.compile(r"([A-Za-z]+):\s*('(?:[^'\\]|\\.)*'|-?\d+(?:\.\d+)?)")
ROW_EXTRAS = {"min", "max", "step", "choicesFrom", "empty"}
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


def _code(text, start=0):
    """Índices de text fora de strings e de comentários // (para casar colchetes)."""
    index, quote = start, None
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = None
        elif char in "'\"`":
            quote = char
        elif text.startswith("//", index):
            index = text.find("\n", index)
            if index < 0:
                return
            continue
        else:
            yield index
        index += 1


def _closing(text, start):
    """Índice do ] ou } que fecha o [ ou { de text[start]."""
    depth = 0
    for index in _code(text, start):
        if text[index] in "[{":
            depth += 1
        elif text[index] in "]}":
            depth -= 1
            if depth == 0:
                return index
    raise AssertionError("colchete sem par no arquivo de seção")


def _arrays(text, name):
    """Cada array `name: [...]` do texto, como texto."""
    found = []
    for match in re.finditer(rf"\b{name}:\s*\[", text):
        start = match.end() - 1
        found.append(text[start:_closing(text, start) + 1])
    return found


def _objects(array):
    """Os objetos {...} diretamente dentro de um array JS."""
    found, index = [], 1
    while True:
        start = next((i for i in _code(array, index) if array[i] in "{]"), None)
        if start is None or array[start] == "]":
            return found
        end = _closing(array, start)
        found.append(array[start:end + 1])
        index = end + 1


def _name(text, prop):
    match = re.search(rf"\b{prop}:\s*'([a-z_]+)'", text)
    return match.group(1) if match else None


def without_extras(source):
    """O arquivo sem linhas de comentário e sem os arrays extras: a parte personalizada ({ mount })
    é código livre, fora do formato."""
    source = re.sub(r"^\s*//.*$", "", source, flags=re.M)
    for array in _arrays(source, "extras"):
        source = source.replace(array, "[]", 1)
    return source


def section_references(source):
    """Grupos e campos de blocks; ações de actions (com ou sem input) e de lists[].itemActions."""
    source = without_extras(source)
    refs = {"groups": [], "fields": [], "max_lengths": {}, "actions": [], "item_actions": []}
    for array in _arrays(source, "blocks"):
        for block in _objects(array):
            group = _name(block, "group")
            refs["groups"].append(group)
            for fields in _arrays(block, "fields"):
                for field in _objects(fields):
                    refs["fields"].append((group, _name(field, "name")))
                    length = re.search(r"\bmaxLength:\s*(\d+)", field)
                    refs["max_lengths"][refs["fields"][-1]] = int(length.group(1)) if length else None
    for array in _arrays(source, "actions"):
        refs["actions"] += [(_name(item, "action"), bool(re.search(r"\binput:\s*\{", item)))
                            for item in _objects(array)]
    for array in _arrays(source, "itemActions"):
        refs["item_actions"] += [_name(item, "action") for item in _objects(array)]
    return refs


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
                # Sem nenhum desses arrays é o esboço de uma fase que ainda não chegou (a tela mostra
                # um cartão); com algum, precisa desenhar pelo menos um item.
                if re.search(r"\b(?:rows|blocks|actions|lists|info|extras):", parsed["source"]):
                    self.assertRegex(parsed["source"], r"\b(?:rows|blocks|actions|lists|info|extras):\s*\[\s*[{']",
                                     "o arquivo precisa desenhar pelo menos um item")
                # Toda linha com "key:" precisa estar no formato fixo (nenhuma escapa da regex).
                self.assertEqual(len(re.findall(r"\{\s*key:", without_extras(parsed["source"]))),
                                 len(parsed["rows"]))
                for row in parsed["rows"]:
                    with self.subTest(key=row["key"]):
                        option = settings_schema.option(row["key"])
                        self.assertIsNotNone(option, "chave fora do esquema")
                        self.assertEqual(option.section, section)
                        self.assertEqual(option.label, row["label"])
                        self.assertEqual(option.kind, row["kind"])
                        extras = dict(ROW_EXTRA.findall(row["extra"] or ""))
                        self.assertLessEqual(set(extras), ROW_EXTRAS, "extra desconhecido na linha")
                        # A tela não pode aceitar um número que o servidor recusa.
                        for prop, limit in (("min", option.minimum), ("max", option.maximum)):
                            if prop in extras:
                                self.assertEqual(limit, float(extras[prop]))

    def assert_references_match_schema(self, source, section):
        refs = section_references(source)
        bare = without_extras(source)
        # Nenhuma referência fica fora da estrutura que o teste lê.
        self.assertEqual(len(re.findall(r"\bgroup:", bare)), len(refs["groups"]))
        self.assertEqual(len(re.findall(r"\bname:", bare)), len(refs["fields"]))
        self.assertEqual(len(re.findall(r"\baction:", bare)), len(refs["actions"]) + len(refs["item_actions"]))
        # Sem subTest aqui: o teste do leitor espera o AssertionError dos exemplos errados.
        for name in refs["groups"]:
            grupo = settings_schema.group(name)
            self.assertIsNotNone(grupo, f"grupo fora do esquema: {name}")
            self.assertEqual(grupo.section, section, f"grupo de outra seção: {name}")
        for group, field in refs["fields"]:
            grupo = settings_schema.group(group)
            self.assertIsNotNone(grupo, f"grupo fora do esquema: {group}")
            campo = next((campo for campo in grupo.fields if campo.name == field), None)
            self.assertIsNotNone(campo, f"campo fora do grupo {group}: {field}")
            # Sem o maxLength certo o navegador deixa passar texto que o servidor recusa com 400,
            # e a tela só consegue dizer que o pedido não chegou.
            if campo.kind == "text" and campo.max_length:
                self.assertEqual(campo.max_length, refs["max_lengths"][(group, field)],
                                 f"maxLength de {group}.{field} igual ao max_length do esquema")
        # Ação de item e ação com input vão com id; ação solta vai sem id (o servidor confere).
        expected = [*refs["actions"], *[(name, True) for name in refs["item_actions"]]]
        for name, takes_id in expected:
            self.assertIn(name, settings_schema.ACTIONS, f"ação fora do esquema: {name}")
            self.assertEqual((section, takes_id), settings_schema.ACTIONS[name], f"ação {name}: (seção, leva id)")
        return refs

    def test_blocks_actions_and_item_actions_match_the_schema_and_section(self):
        for path in SECTION_FILES:
            with self.subTest(file=path.name):
                parsed = section_file(path)
                self.assert_references_match_schema(parsed["source"], parsed["ids"][0])

    def test_reference_parser_reads_every_new_type(self):
        # Nenhuma seção usa os tipos novos ainda: o leitor é conferido num exemplo com todos eles.
        # remove_knowledge_root e continuity_restore levam id: servem de exemplo de input texto e escolha.
        sample = """export default {
  id: 'memoria',
  rows: [
    { key: 'memory_enabled', kind: 'bool', label: 'Memória [entre] sessões', keywords: ['lembrar'], empty: 'Nada, ainda' },
  ],
  // Comentário com ' aspas e [colchetes] e action: 'nada'
  blocks: [{ group: 'night_study', title: 'Estudo { noturno }', collapsed: true,
    fields: [{ name: 'start', kind: 'text', label: 'Começa às', maxLength: 5 }, { name: 'web_topics', kind: 'text', multiline: true, maxLength: 2000, label: 'Temas' }] }],
  actions: [
    { action: 'reindex', label: 'Indexar agora' },
    { action: 'pick_knowledge_root', label: 'Adicionar pasta', confirm: 'Abrir o seletor?' },
    { action: 'remove_knowledge_root', label: 'Buscar', input: { kind: 'text', label: 'Texto', placeholder: 'ex.: contrato', maxLength: 200 } },
    { action: 'continuity_restore', label: 'Escolher', input: { kind: 'choice', label: 'Escopo', choices: [{ value: 'leitura', label: 'Só leitura' }, { value: 'agenda', label: 'Agenda' }] } },
  ],
  lists: [{ from: 'knowledge.roots', title: 'Pastas', itemActions: [{ action: 'continuity_delete', label: 'Remover', confirm: 'Remover?' }] }],
  info: [{ from: 'index.count', label: 'Documentos' }],
  extras: ['wake', { mount(el, api) { el.textContent = 'oi'; api.send({ type: 'appearance', name: 'x', action: 'livre' }); }, update(settings) {} }],
};"""
        refs = self.assert_references_match_schema(sample, "memoria")
        self.assertEqual(["night_study"], refs["groups"])
        self.assertEqual([("night_study", "start"), ("night_study", "web_topics")], refs["fields"])
        self.assertEqual([("reindex", False), ("pick_knowledge_root", False),
                          ("remove_knowledge_root", True), ("continuity_restore", True)], refs["actions"])
        self.assertEqual(["continuity_delete"], refs["item_actions"])
        row = ROW.search(sample).groupdict()
        self.assertEqual({"empty": "'Nada, ainda'"}, dict(ROW_EXTRA.findall(row["extra"])))
        # Erros que o teste precisa pegar: ação de outra seção, ação solta que leva id, campo fora do grupo.
        for wrong in ("{ action: 'open_data_folder', label: 'x' }", "{ action: 'continuity_delete', label: 'x' }"):
            with self.assertRaises(AssertionError):
                self.assert_references_match_schema(f"actions: [{wrong}],", "memoria")
        for fields in ("{ name: 'model', kind: 'text' }", "{ name: 'start', kind: 'text' }"):
            with self.assertRaises(AssertionError):
                self.assert_references_match_schema(f"blocks: [{{ group: 'night_study', fields: [{fields}] }}],", "memoria")

    def test_rows_are_unique_across_sections(self):
        keys = [row["key"] for path in SECTION_FILES for row in section_file(path)["rows"]]
        self.assertEqual(len(keys), len(set(keys)))

    def test_phase_three_rows_cover_the_requested_options(self):
        expected = {
            "permissoes": {"screen_enabled", "vision_scope", "private_windows", "actions_enabled",
                           "confirmations_enabled", "semantic_enabled", "web_research_enabled"},
            "sistema": {"startup_enabled", "desktop_shortcut", "start_menu_shortcut", "resident_enabled",
                        "notifications_enabled", "panel_on_top", "compact_on_top", "always_on_top"},
            "ativacao": {"local_wake_enabled", "wake_word_enabled"},
            "memoria": {"memory_enabled", "autonomous_mode", "continuity_enabled"},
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
