"""Testes de connection_key com protetor falso reversível. O DPAPI real nunca é chamado aqui.

Tudo roda numa pasta temporária; nada vai para data/.
"""
import json
import pathlib
import tempfile
import unittest

import connection_key

CHAVE = "chave-falsa-123"
OUTRA = "chave-falsa-456"


class FakeDPAPI:
    """Não é criptografia: só embaralha os bytes com um prefixo, para o teste ver o que foi gravado."""

    def __init__(self):
        self.protected = 0

    def protect(self, data):
        self.protected += 1
        return b"FAKE:" + data[::-1]

    def unprotect(self, data):
        if not data.startswith(b"FAKE:"):
            raise ValueError("bloco sem o prefixo falso")
        return data[5:][::-1]


class FailingDPAPI:
    def protect(self, data):
        raise RuntimeError("falha simulada")

    def unprotect(self, data):
        raise RuntimeError("falha simulada")


class ConnectionKeyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.arquivo = self.dir / connection_key.FILE_NAME
        self.dpapi = FakeDPAPI()

    def test_ida_e_volta(self):
        connection_key.save(self.dir, "gemini", CHAVE, protector=self.dpapi)
        self.assertEqual(connection_key.load(self.dir, "gemini", protector=self.dpapi), CHAVE)

    def test_modo_nao_apaga_o_outro(self):
        connection_key.save(self.dir, "gemini", CHAVE, protector=self.dpapi)
        connection_key.save(self.dir, "vertex_express", OUTRA, protector=self.dpapi)
        self.assertEqual(connection_key.load(self.dir, "gemini", protector=self.dpapi), CHAVE)
        self.assertEqual(connection_key.load(self.dir, "vertex_express", protector=self.dpapi), OUTRA)
        self.assertEqual(connection_key.load(self.dir, "vertex", protector=self.dpapi), "")

    def test_arquivo_corrompido_devolve_vazio(self):
        self.arquivo.write_bytes(b"lixo qualquer")
        self.assertEqual(connection_key.load(self.dir, "gemini", protector=self.dpapi), "")
        # Bloco que abre, mas o JSON dentro está quebrado.
        self.arquivo.write_bytes(self.dpapi.protect(b'{"version": 1, "keys": '))
        self.assertEqual(connection_key.load(self.dir, "gemini", protector=self.dpapi), "")
        # Versão que o programa não conhece.
        self.arquivo.write_bytes(self.dpapi.protect(
            json.dumps({"version": 9, "keys": {"gemini": CHAVE}}).encode("utf-8")))
        self.assertEqual(connection_key.load(self.dir, "gemini", protector=self.dpapi), "")

    def test_protetor_com_erro_load_vazio_e_save_erro_em_portugues(self):
        connection_key.save(self.dir, "gemini", CHAVE, protector=self.dpapi)
        self.assertEqual(connection_key.load(self.dir, "gemini", protector=FailingDPAPI()), "")
        with self.assertRaises(OSError) as ctx:
            connection_key.save(self.dir, "gemini", OUTRA, protector=FailingDPAPI())
        mensagem = str(ctx.exception)
        self.assertIn("proteção do Windows", mensagem)
        self.assertNotIn(CHAVE, mensagem)
        self.assertNotIn(OUTRA, mensagem)
        # A gravação que falhou não mexeu no arquivo antigo.
        self.assertEqual(connection_key.load(self.dir, "gemini", protector=self.dpapi), CHAVE)

    def test_save_sem_protetor_nao_cria_arquivo(self):
        with self.assertRaises(OSError):
            connection_key.save(self.dir, "gemini", CHAVE, protector=FailingDPAPI())
        self.assertFalse(self.arquivo.exists())
        self.assertFalse((self.dir / (connection_key.FILE_NAME + ".tmp")).exists())

    def test_delete_so_tira_o_modo_e_apaga_arquivo_do_ultimo(self):
        connection_key.save(self.dir, "gemini", CHAVE, protector=self.dpapi)
        connection_key.save(self.dir, "vertex_express", OUTRA, protector=self.dpapi)
        self.assertTrue(connection_key.delete(self.dir, "gemini", protector=self.dpapi))
        self.assertTrue(self.arquivo.exists())
        self.assertEqual(connection_key.load(self.dir, "vertex_express", protector=self.dpapi), OUTRA)
        self.assertFalse(connection_key.delete(self.dir, "gemini", protector=self.dpapi))
        self.assertTrue(connection_key.delete(self.dir, "vertex_express", protector=self.dpapi))
        self.assertFalse(self.arquivo.exists())

    def test_arquivo_em_disco_nao_tem_chave_em_claro(self):
        connection_key.save(self.dir, "gemini", CHAVE, protector=self.dpapi)
        self.assertGreater(self.dpapi.protected, 0)
        bruto = self.arquivo.read_bytes()
        self.assertTrue(bruto.startswith(b"FAKE:"))
        self.assertNotIn(CHAVE.encode("utf-8"), bruto)

    def test_ilegivel_guarda_copia_e_avisa(self):
        self.arquivo.write_bytes(b"lixo qualquer")
        aviso = connection_key.save(self.dir, "gemini", CHAVE, protector=self.dpapi)
        self.assertIn("chave_api.dpapi.ilegivel", aviso)
        guardado = self.dir / (connection_key.FILE_NAME + ".ilegivel")
        self.assertEqual(guardado.read_bytes(), b"lixo qualquer")
        novo = json.loads(self.dpapi.unprotect(self.arquivo.read_bytes()).decode("utf-8"))
        self.assertEqual(novo["keys"], {"gemini": CHAVE})
        self.assertEqual(connection_key.load(self.dir, "gemini", protector=self.dpapi), CHAVE)

    def test_ilegivel_com_falha_ao_proteger_nao_mexe(self):
        self.arquivo.write_bytes(b"lixo qualquer")
        with self.assertRaises(OSError):
            connection_key.save(self.dir, "gemini", CHAVE, protector=FailingDPAPI())
        self.assertEqual(self.arquivo.read_bytes(), b"lixo qualquer")
        self.assertFalse((self.dir / (connection_key.FILE_NAME + ".ilegivel")).exists())

    def test_delete_com_arquivo_ilegivel_nao_apaga(self):
        self.arquivo.write_bytes(b"lixo qualquer")
        with self.assertRaises(OSError) as ctx:
            connection_key.delete(self.dir, "gemini", protector=self.dpapi)
        self.assertEqual(str(ctx.exception),
                         "Não consegui abrir as chaves salvas agora; nada foi apagado. Tente de novo.")
        self.assertEqual(self.arquivo.read_bytes(), b"lixo qualquer")

    def test_leitura_que_falha_uma_vez_nao_perde_chaves(self):
        connection_key.save(self.dir, "gemini", CHAVE, protector=self.dpapi)
        connection_key.save(self.dir, "vertex_express", OUTRA, protector=self.dpapi)
        flaky = FlakyDPAPI()
        aviso = connection_key.save(self.dir, "vertex", "chave-falsa-789", protector=flaky)
        self.assertEqual(aviso, "")
        self.assertEqual(flaky.falhas, 0)
        self.assertEqual(connection_key.load(self.dir, "gemini", protector=self.dpapi), CHAVE)
        self.assertEqual(connection_key.load(self.dir, "vertex_express", protector=self.dpapi), OUTRA)
        self.assertEqual(connection_key.load(self.dir, "vertex", protector=self.dpapi), "chave-falsa-789")
        self.assertFalse((self.dir / (connection_key.FILE_NAME + ".ilegivel")).exists())


class FlakyDPAPI(FakeDPAPI):
    """Falha só na primeira leitura, como um arquivo que outro processo está usando por um instante."""

    def __init__(self):
        super().__init__()
        self.falhas = 1

    def unprotect(self, data):
        if self.falhas:
            self.falhas -= 1
            raise OSError("arquivo em uso")
        return super().unprotect(data)


if __name__ == "__main__":
    unittest.main()
