"""Letra mínima da Central: nenhuma font-size abaixo de 11 px em central_web.css.

As três regras de enfeite (C1.2) ficam de fora porque viram display:none.
Lê o arquivo de CSS; não abre janela.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MINIMO = 11.0
ENFEITES = {".stage-coordinate", ".stage-coordinate>span", ".identifier-caption", ".brand small"}


def css_rules():
    css = (ROOT / "central_web.css").read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [
        (re.sub(r"\s+", " ", sel).strip(), body)
        for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
    ]


def declaracoes(body):
    return [(nome.strip(), valor.strip()) for nome, valor in (item.split(":", 1) for item in body.split(";") if ":" in item)]


def tamanhos_pequenos(sel, body):
    achados = []
    for nome, valor in declaracoes(body):
        if nome not in ("font-size", "font"):
            continue
        tamanho = re.search(r"(\d+(?:\.\d+)?)px", valor)
        if tamanho and float(tamanho.group(1)) < MINIMO:
            achados.append(f"{sel} {{{nome}:{valor}}}")
    return achados


class LetraMinimaTest(unittest.TestCase):
    def test_parser_enxerga_os_tamanhos(self):
        # Guarda: se o parser não achasse nada, o teste de baixo passaria vazio.
        total = sum(1 for _, body in css_rules() for nome, _ in declaracoes(body) if nome == "font-size")
        self.assertGreater(total, 100)

    def test_nenhuma_fonte_abaixo_de_11px(self):
        achados = []
        for sel, body in css_rules():
            if sel in ENFEITES:
                continue
            achados += tamanhos_pequenos(sel, body)
        self.assertEqual(achados, [])

    def test_enfeites_viram_display_none(self):
        regras = css_rules()
        for enfeite in sorted(ENFEITES):
            with self.subTest(enfeite=enfeite):
                self.assertTrue(
                    any(sel == enfeite and dict(declaracoes(body)).get("display") == "none" for sel, body in regras)
                )


if __name__ == "__main__":
    unittest.main()
