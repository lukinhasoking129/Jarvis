"""Movimento da Central gravado no programa (não no localStorage), por leitura dos arquivos.

Confere o texto de central_web.js, central_web.html e central_appearance.js sem abrir janela.
"""
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
FRASE_FALHA = "Não consegui guardar a escolha; ela vale até fechar o Jarvis."


def ler(arquivo):
    return (RAIZ / arquivo).read_text(encoding="utf-8")


class MovimentoGravadoTest(unittest.TestCase):
    def test_nao_usa_localstorage_do_movimento(self):
        js = ler("central_web.js")
        self.assertNotIn("jarvis.central.motion", js, "a chave do localStorage do movimento deve sair")
        self.assertNotIn("MOTION_KEY", js, "a constante MOTION_KEY deve sair")

    def test_grava_pelo_comando_settings_set(self):
        js = ler("central_web.js")
        self.assertIn("command('settings_set',{key:'motion'", js,
                      "a escolha de movimento deve ser gravada pelo comando settings_set")

    def test_frase_de_falha_so_no_aviso_de_falha(self):
        js = ler("central_web.js")
        linhas = [l for l in js.splitlines() if "vale até fechar o Jarvis" in l]
        self.assertIn(len(linhas), (1, 2), "a frase 'vale até fechar o Jarvis' deve aparecer 1 ou 2 vezes")
        self.assertTrue(linhas, "o aviso de falha deve existir")
        for linha in linhas:
            self.assertIn(FRASE_FALHA, linha, f"a frase só pode aparecer no aviso de falha: {linha.strip()}")

    def test_frase_de_falha_sai_do_html(self):
        html = ler("central_web.html")
        self.assertNotIn("vale até fechar o Jarvis", html, "o título do botão não pode mais dizer isso")

    def test_appearance_sem_neste_navegador(self):
        app = ler("central_appearance.js")
        self.assertNotIn("neste navegador", app, "a dica do movimento não pode mais falar de navegador")

    def test_comeca_parado_ate_saber_a_escolha(self):
        js = ler("central_web.js")
        self.assertIn("motionPreference=null", js,
                      "motionPreference deve começar null, para a página ficar parada até o primeiro snapshot")

    def test_aparencia_tem_as_tres_escolhas(self):
        app = ler("central_appearance.js")
        for texto in ("Seguir o Windows", "Sempre reduzido", "Sempre animado", "look.setMotion("):
            self.assertIn(texto, app, f"a aparência deve ter '{texto}'")
        for antigo in ("look.toggleMotion(", "look.reducedMotion("):
            self.assertNotIn(antigo, app, f"'{antigo}' saiu com o interruptor antigo")

    def test_setmotion_grava_qualquer_escolha(self):
        js = ler("central_web.js")
        self.assertIn("async function setMotion(value)", js, "setMotion deve existir")
        self.assertIn("command('settings_set',{key:'motion',value})", js,
                      "setMotion deve gravar a escolha pelo settings_set")
        self.assertIn("Seguindo o Windows (", js, "o aviso de 'Seguir o Windows' deve existir")


if __name__ == "__main__":
    unittest.main()
