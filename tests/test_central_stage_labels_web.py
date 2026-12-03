"""Textos fixos das laterais do espaço 3D da Central ("ORBITAL / CORE" e "CONTEXT SPACE"), sem navegador.

São só enfeite: quando um rótulo de nó passa por cima, eles somem (classe is-covered). O comportamento
é conferido no navegador por reports/settings_harness/validar_painel_esquerdo.py rotulos_sem_decoracao.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


class StageCoordinateTests(unittest.TestCase):
    def test_covered_decoration_is_hidden(self):
        rule = re.search(r"\.stage-coordinate\.is-covered\{([^}]*)\}", read("central_web.css"))
        self.assertIsNotNone(rule, "falta a regra .stage-coordinate.is-covered no CSS")
        self.assertIn("visibility:hidden", rule.group(1))

    def test_labels_toggle_covered_decoration(self):
        script = read("central_web.js")
        body = script[script.index("function updateLabels()"):script.index("const targetColor=")]
        self.assertIn("stageCoordinates", body, "updateLabels precisa conferir os textos fixos das laterais")
        self.assertIn("classList.toggle('is-covered'", body)


if __name__ == "__main__":
    unittest.main()
