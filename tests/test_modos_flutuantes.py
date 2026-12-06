"""Contratos dos modos flutuantes (Painel e Compacto) da Central, por leitura dos arquivos.

Confere o CSS sem abrir janela nem navegador.
"""
import unittest

try:
    from .test_central_conversation import corpo_funcao, css_rules, read
except ImportError:
    from test_central_conversation import corpo_funcao, css_rules, read


def linha_com(arquivo, trecho):
    return next(l for l in read(arquivo).splitlines() if trecho in l)


class ModosFlutuantesTest(unittest.TestCase):
    def test_maximizar_so_na_central(self):
        regras = [body for sel, body in css_rules()
                  if ":root:not([data-layout=central])" in sel and ".window-maximize" in sel]
        self.assertTrue(any("display:none" in body for body in regras),
                        "fora da Central, o botão □ (window-maximize) deve sumir com display:none")

    def test_painel_sem_cabecalho_da_conversa(self):
        exatas = [body for sel, body in css_rules() if sel == ":root[data-layout=panel] .conversation-heading"]
        self.assertTrue(any("display:none" in body for body in exatas),
                        "no Painel, o cabeçalho 'Conversa' (.conversation-heading) deve ter display:none")
        for trecho in (":root[data-layout=panel] .conversation-heading h2",
                       ":root[data-layout=panel] .conversation-heading>div>span",
                       ":root[data-layout=panel] .chat-symbol"):
            for sel, _ in css_rules():
                self.assertNotEqual(sel, trecho, f"regra órfã não pode sobrar: {trecho}")

    def test_orbe_tem_dica_e_marca_ocupada(self):
        corpo = corpo_funcao("updateOrbLabel")
        self.assertIn(".title=", corpo, "a dica da orbe (title) deve ser atualizada junto do aria-label")
        self.assertIn("dataset.busy", corpo, "a orbe deve marcar data-busy quando estiver ocupada")
        linhas = [l for l in corpo.splitlines() if "dataset.busy" in l]
        self.assertTrue(any("!compactMenuOpen" in l and "ORB_BUSY.has(" in l for l in linhas),
                        "o data-busy deve usar !compactMenuOpen e ORB_BUSY.has(")

    def test_orbe_ocupada_mostra_quadrado(self):
        self.assertTrue(any(sel == ".compact-orb-button[data-busy=true]::after" for sel, _ in css_rules()),
                        "a orbe ocupada deve mostrar o ■ pela regra .compact-orb-button[data-busy=true]::after")

    def test_alca_dentro_do_circulo(self):
        corpos = [body for sel, body in css_rules() if sel == ".rh-grip"]
        self.assertTrue(corpos, "a regra .rh-grip deve existir")
        self.assertTrue(any("50vmin" in b for b in corpos), "a alça deve ser posicionada em 50vmin")
        self.assertFalse(any("35.4%" in b for b in corpos), "a posição antiga 35.4% não pode sobrar")

    def test_balao_abre_o_painel(self):
        clique = linha_com("central_web.js", "$('compactBubble').addEventListener('click'")
        self.assertIn("retainedChatScroll.atBottom=true", clique, "o balão deve pôr a conversa no fim")
        self.assertIn("requestLayout('panel')", clique, "o balão deve abrir o Painel")
        balao = linha_com("central_web.html", 'id="compactBubble"')
        self.assertIn('title="Clique para abrir o Painel"', balao)


if __name__ == "__main__":
    unittest.main()
