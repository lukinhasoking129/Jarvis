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


if __name__ == "__main__":
    unittest.main()
