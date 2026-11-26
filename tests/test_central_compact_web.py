"""Alfinete do Painel, orbe e balão do Compacto na Central web (C3b), sem navegador.

Confere por leitura dos arquivos servidos: os ids novos no HTML, os rótulos que vêm do esquema,
o que só vai à janela nativa quando a ponte tem o recurso (onTop e bubble), os números do gesto
da orbe e do balão, e o CSS dos estados expandidos do Compacto contra o recorte de
native_hud/geometry.cjs. O comportamento é conferido no navegador por
reports/settings_harness/validar_compacto.py.
"""
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest

import settings_schema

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


def css_rules(css, *needles):
    """Regras do CSS cujo seletor tem todos os trechos pedidos."""
    found = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if all(needle in selector for needle in needles):
            found.append((selector.strip(), body))
    return found


class HtmlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _Elements()
        cls.html.feed(read("central_web.html"))

    def element(self, element_id):
        element = self.html.by_id.get(element_id)
        self.assertIsNotNone(element, f"#{element_id} não está no HTML")
        return element

    def test_pin_button_uses_the_schema_label_and_starts_hidden(self):
        pin = self.element("panelPinTop")
        label = settings_schema.option("panel_on_top").label
        self.assertEqual("Manter o Painel acima das outras janelas", label)
        self.assertEqual("button", pin["tag"])
        self.assertEqual("button", pin["type"])
        self.assertEqual(label, pin["title"])
        self.assertEqual(label, pin["aria-label"])
        self.assertIn(pin["aria-pressed"], {"true", "false"})
        self.assertIn("hidden", pin)   # só o JS mostra, no Painel e com a ponte nova

    def test_bubble_is_a_polite_live_region_outside_the_3d_viewport(self):
        bubble = self.element("compactBubble")
        self.assertEqual("polite", bubble["aria-live"])
        self.assertEqual("status", bubble["role"])
        self.assertEqual("false", bubble["data-visible"])
        self.assertIn("compactBubble", self.html.ancestors["compactBubbleText"])
        self.assertNotIn("viewport", self.html.ancestors["compactBubble"])
        self.assertNotIn("tabindex", bubble)   # não rouba o foco

    def test_orb_describes_how_to_open_the_menu(self):
        orb = self.element("compactOrbButton")
        self.assertEqual("compactOrbHint", orb["aria-describedby"])
        hint = self.element("compactOrbHint")
        self.assertIn("sr-only", hint["class"].split())
        text = self.html.text["compactOrbHint"]
        for word in ("Clique direito", "segure", "Menu", "Shift+F10"):
            self.assertIn(word, text)

    def test_new_static_texts_do_not_carry_the_old_name(self):
        for element_id in ("panelPinTop", "compactBubble", "compactOrbHint"):
            element = self.element(element_id)
            texts = [self.html.text[element_id], element.get("title", ""), element.get("aria-label", "")]
            self.assertFalse(any(re.search("jarvis", text, re.I) for text in texts), element_id)
        self.assertNotRegex(self.element("compactOrbButton")["aria-label"], re.compile("jarvis", re.I))


class ScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = read("central_web.js")

    def test_new_presentation_keys_only_go_with_the_bridge_feature(self):
        on_top = [line for line in self.js.splitlines() if "payload.onTop=" in line]
        bubble = [line for line in self.js.splitlines() if "payload.bubble=" in line]
        self.assertEqual(1, len(on_top))
        self.assertEqual(1, len(bubble))
        self.assertIn("nativeFeature('onTopOption')", on_top[0])
        self.assertIn("layout!=='central'", on_top[0])   # a Central nunca fica no topo
        self.assertIn("nativeFeature('bubble')", bubble[0])

    def test_pin_and_top_options_exist_in_the_schema(self):
        self.assertIn("command('settings_set',{key:'panel_on_top',value})", self.js)
        for key in ("panel_on_top", "compact_on_top"):
            option = settings_schema.option(key)
            self.assertIsNotNone(option, key)
            self.assertEqual("sistema", option.section)
            self.assertIn(f"hud.{key}", self.js)

    def test_orb_gesture_numbers_and_busy_modes(self):
        self.assertRegex(self.js, r"ORB_HOLD_MS=500\b")
        self.assertRegex(self.js, r"ORB_MOVE_PX=5\b")
        self.assertIn("new Set(['listening','speaking','thinking'])", self.js)
        self.assertIn("$('compactOrbButton').addEventListener('contextmenu'", self.js)
        self.assertIn("event.key==='ContextMenu'", self.js)
        self.assertIn("event.key==='F10' && event.shiftKey", self.js)
        self.assertIn("void command(busy?'stop':'listen')", self.js)

    def test_bubble_rules(self):
        self.assertRegex(self.js, r"BUBBLE_MS=8000\b")
        self.assertIn("last.spoken!==false", self.js)
        self.assertIn("state.message_count", self.js)
        self.assertIn("previous===null", self.js)   # o primeiro snapshot só marca o histórico
        self.assertIn("#compactBubble'", self.js)   # o texto da resposta fica fora da troca de nome

    def test_diagnostics_expose_pin_bubble_and_orb(self):
        diagnostics = self.js[self.js.index("window.__centralDiagnostics=()=>"):]
        for name in ("compactHud:", "onTopRequested:", "pin:", "bubble:", "lastGesture:"):
            self.assertIn(name, diagnostics)


class CssTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.css = read("central_web.css")
        geometry = read("native_hud/geometry.cjs")
        cls.menu_window = tuple(map(int, re.search(r"menuOpen \? \[(\d+), (\d+)\]", geometry).groups()))
        cls.bubble_window = tuple(map(int, re.search(r"bubble \? \[(\d+), (\d+)\]", geometry).groups()))
        cls.orb = int(re.search(r"Math\.min\((\d+), width, height\)", geometry).group(1))
        cls.gap = int(re.search(r"height - diameter - (\d+)", geometry).group(1))
        cls.radius = int(re.search(r"function shapeFor\(width, height, circle, radius = (\d+)\)", geometry).group(1))

    def test_geometry_is_what_the_css_was_drawn_for(self):
        self.assertEqual((240, 360), self.menu_window)
        self.assertEqual((240, 220), self.bubble_window)
        self.assertEqual((112, 16, 16), (self.orb, self.gap, self.radius))

    def test_orb_sits_in_the_bottom_right_corner_in_both_expanded_states(self):
        rules = css_rules(self.css, "[data-compact-menu-open=true]", "[data-compact-bubble=true]", ".observatory")
        self.assertEqual(1, len(rules))
        body = rules[0][1]
        for part in ("right:0", "bottom:0", "top:auto", "left:auto", "transform:none",
                     f"width:min({self.orb}px", f"height:min({self.orb}px"):
            self.assertIn(part, body)

    def test_menu_and_bubble_fill_the_top_rectangle_of_the_native_shape(self):
        menu_height = self.menu_window[1] - self.orb - self.gap
        bubble_height = self.bubble_window[1] - self.orb - self.gap
        menu = css_rules(self.css, ".compact-menu")
        menu = [body for selector, body in menu if selector == ".compact-menu"]
        self.assertEqual(1, len(menu))
        self.assertIn(f"width:{self.menu_window[0]}px", menu[0])
        self.assertIn(f"height:{menu_height}px", menu[0])
        self.assertIn(f"border-radius:{self.radius}px", menu[0])
        bubble = [body for selector, body in css_rules(self.css, ".compact-bubble")
                  if selector == ":root[data-layout=compact] .compact-bubble"]
        self.assertEqual(1, len(bubble))
        for part in ("top:0", "right:0", f"width:min({self.bubble_window[0]}px", f"height:{bubble_height}px",
                     f"border-radius:{self.radius}px", "opacity:0", "pointer-events:none"):
            self.assertIn(part, bubble[0])
        clamp = [body for selector, body in css_rules(self.css, ".compact-bubble p")]
        self.assertTrue(any("-webkit-line-clamp:3" in body for body in clamp))

    def test_pin_hidden_attribute_wins_over_its_display(self):
        self.assertTrue(css_rules(self.css, ".pin-button[hidden]"))
        self.assertIn("display:none", css_rules(self.css, ".pin-button[hidden]")[0][1])

    def test_reduced_motion_turns_off_transitions(self):
        rules = css_rules(self.css, ':root[data-motion="reduced"] *')
        self.assertTrue(any("transition:none!important" in body for _, body in rules))


class LineEndingTests(unittest.TestCase):
    def test_web_files_use_lf(self):
        for name in ("central_web.js", "central_web.css", "central_web.html"):
            with self.subTest(file=name):
                self.assertNotIn(b"\r", (ROOT / name).read_bytes())


if __name__ == "__main__":
    unittest.main()
