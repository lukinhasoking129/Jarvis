"""Testes da ferramenta tools/unificar_dados.py com bancos sinteticos em pastas temporarias.

Os bancos sao criados pelos proprios stores do projeto (MemoryStore, MemoryRelations, Ledger).
Nada aqui toca %LOCALAPPDATA%\\JarvisLucas nem <projeto>\\data.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import Ledger  # noqa: E402
from memory import MemoryStore  # noqa: E402
from memory_relations import MemoryRelations  # noqa: E402
from tools.unificar_dados import aplicar, planejar  # noqa: E402

HOJE = "2026-11-25"
TMP_ROOT = ROOT / "reports" / "tmp-tests"


def _hash_arvore(raiz: Path) -> dict[str, str]:
    """sha256 de todo arquivo sob raiz, indexado por caminho relativo POSIX."""
    saida = {}
    for p in sorted(raiz.rglob("*")):
        if p.is_file():
            saida[p.relative_to(raiz).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return saida


def _consulta(caminho: Path, sql: str, params=()):
    con = sqlite3.connect(str(caminho))
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def _id_memoria(caminho: Path, titulo: str) -> int:
    return _consulta(caminho, "SELECT id FROM memories WHERE title=?", (titulo,))[0][0]


class _Base(unittest.TestCase):
    def setUp(self):
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=TMP_ROOT)
        base = Path(self._tmp.name)
        self.origem = base / "origem"
        self.destino = base / "destino"
        self.origem.mkdir()
        self.destino.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def _memoria_origem(self, *titulos_kind):
        store = MemoryStore(self.origem / "memoria.sqlite3")
        for kind, titulo in titulos_kind:
            store.upsert(kind, titulo, f"Conteudo {titulo}", source="origem")
        return store

    def _memoria_destino(self, *titulos_kind, conteudo="Conteudo do destino"):
        store = MemoryStore(self.destino / "memoria.sqlite3")
        for kind, titulo in titulos_kind:
            store.upsert(kind, titulo, conteudo, source="destino")
        return store


class MemoriasTests(_Base):
    def test_juncao_sem_conflito_memorias_da_origem_aparecem_no_destino(self):
        self._memoria_origem(("preferencia", "Cafe sem acucar"))
        self._memoria_destino(("projeto", "Projeto Alfa"))

        aplicar(self.origem, self.destino, HOJE)

        titulos = {r[0] for r in _consulta(self.destino / "memoria.sqlite3",
                                           "SELECT title FROM memories")}
        self.assertEqual(titulos, {"Cafe sem acucar", "Projeto Alfa"})

    def test_conflito_mesma_kind_e_titulo_destino_mantem_proprio_conteudo(self):
        self._memoria_origem(("preferencia", "Idioma"))
        self._memoria_destino(("preferencia", "Idioma"), conteudo="Conteudo do destino")

        resumo = aplicar(self.origem, self.destino, HOJE)

        linhas = _consulta(self.destino / "memoria.sqlite3",
                           "SELECT content FROM memories WHERE title='Idioma'")
        self.assertEqual(linhas, [("Conteudo do destino",)])
        self.assertEqual(resumo["tabelas"]["memories"]["ignoradas_por_conflito"], 1)
        self.assertEqual(resumo["tabelas"]["memories"]["inseridas"], 0)

    def test_relacao_da_origem_remapeada_para_ids_novos(self):
        origem_store = self._memoria_origem(("preferencia", "Origem A"), ("projeto", "Destino B"))
        rel_origem = MemoryRelations(origem_store)
        a_origem = _id_memoria(self.origem / "memoria.sqlite3", "Origem A")
        b_origem = _id_memoria(self.origem / "memoria.sqlite3", "Destino B")
        rel_origem.link(a_origem, b_origem, "relacionado")
        # Destino com memorias proprias faz os ids divergirem da origem.
        self._memoria_destino(("projeto", "Outra 1"), ("projeto", "Outra 2"))

        aplicar(self.origem, self.destino, HOJE)

        banco = self.destino / "memoria.sqlite3"
        a_dest = _id_memoria(banco, "Origem A")
        b_dest = _id_memoria(banco, "Destino B")
        self.assertNotEqual(a_dest, a_origem)
        rels = _consulta(banco,
                         "SELECT source_id, target_id, label FROM memory_relations")
        self.assertEqual(rels, [(a_dest, b_dest, "relacionado")])


class ConsumoTests(_Base):
    @staticmethod
    def _linha_usage(caminho: Path, identificador: str, valor: float):
        con = sqlite3.connect(str(caminho))
        con.execute(
            "INSERT INTO usage (id, month, created, model, state, amount, input_tokens, "
            "output_tokens, seconds, provider) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (identificador, "2026-11", "2026-11-20T10:00:00", "modelo", "confirmed",
             valor, 10, 20, 1.5, "Gemini API"))
        con.commit()
        con.close()

    def test_usage_juntado_por_id_sem_duplicar(self):
        Ledger(self.origem / "consumo.sqlite3")
        self._linha_usage(self.origem / "consumo.sqlite3", "u1", 0.5)
        self._linha_usage(self.origem / "consumo.sqlite3", "u2", 0.7)
        Ledger(self.destino / "consumo.sqlite3")
        self._linha_usage(self.destino / "consumo.sqlite3", "u1", 9.9)

        resumo = aplicar(self.origem, self.destino, HOJE)

        banco = self.destino / "consumo.sqlite3"
        ids = sorted(r[0] for r in _consulta(banco, "SELECT id FROM usage"))
        self.assertEqual(ids, ["u1", "u2"])
        valor_u1 = _consulta(banco, "SELECT amount FROM usage WHERE id='u1'")[0][0]
        self.assertEqual(valor_u1, 9.9)
        self.assertEqual(resumo["tabelas"]["usage"]["inseridas"], 1)
        self.assertEqual(resumo["tabelas"]["usage"]["ignoradas_por_conflito"], 1)


class ArquivosTests(_Base):
    def test_arquivo_so_na_origem_e_copiado(self):
        (self.origem / "config").mkdir()
        (self.origem / "config" / "tema.json").write_text("{}", encoding="utf-8")

        aplicar(self.origem, self.destino, HOJE)

        self.assertEqual((self.destino / "config" / "tema.json").read_text(encoding="utf-8"), "{}")

    def test_arquivo_nos_dois_vai_para_migracao_e_destino_fica(self):
        (self.origem / "perfil.json").write_text("origem", encoding="utf-8")
        (self.destino / "perfil.json").write_text("destino", encoding="utf-8")

        aplicar(self.origem, self.destino, HOJE)

        self.assertEqual((self.destino / "perfil.json").read_text(encoding="utf-8"), "destino")
        migrado = self.destino / f"migracao-{HOJE}" / "perfil.json"
        self.assertEqual(migrado.read_text(encoding="utf-8"), "origem")

    def test_pre_learning_e_test_txt_vao_sempre_para_migracao(self):
        (self.origem / "memoria.sqlite3.pre-learning-v1-abc.sqlite3").write_bytes(b"antigo")
        (self.origem / "test.txt").write_text("teste", encoding="utf-8")

        aplicar(self.origem, self.destino, HOJE)

        mig = self.destino / f"migracao-{HOJE}"
        self.assertTrue((mig / "memoria.sqlite3.pre-learning-v1-abc.sqlite3").is_file())
        self.assertTrue((mig / "test.txt").is_file())
        self.assertFalse((self.destino / "test.txt").exists())
        self.assertFalse((self.destino / "memoria.sqlite3.pre-learning-v1-abc.sqlite3").exists())

    def test_pasta_vazia_da_origem_e_recriada(self):
        (self.origem / "vazia").mkdir()

        aplicar(self.origem, self.destino, HOJE)

        self.assertTrue((self.destino / "vazia").is_dir())


class BackupETrilhaTests(_Base):
    def test_backup_antes_existe_e_e_sqlite_valido(self):
        self._memoria_origem(("preferencia", "Origem"))
        self._memoria_destino(("projeto", "Destino"))
        antes = self.destino / f"migracao-{HOJE}" / "antes" / "memoria.sqlite3"

        aplicar(self.origem, self.destino, HOJE)

        self.assertTrue(antes.is_file())
        self.assertEqual(_consulta(antes, "PRAGMA integrity_check"), [("ok",)])
        titulos = {r[0] for r in _consulta(antes, "SELECT title FROM memories")}
        self.assertEqual(titulos, {"Destino"})

    def test_migrado_json_gravado_com_integridade_e_contagens(self):
        self._memoria_origem(("preferencia", "Origem"))
        self._memoria_destino(("projeto", "Destino"))

        aplicar(self.origem, self.destino, HOJE)

        dados = json.loads((self.destino / "migrado.json").read_text(encoding="utf-8"))
        self.assertEqual(dados["data"], HOJE)
        self.assertEqual(dados["integrity_check"]["memoria.sqlite3"], "ok")
        mem = dados["tabelas"]["memories"]
        self.assertEqual(mem["depois"], mem["antes"] + mem["inseridas"])

    def test_copia_banco_inteiro_quando_destino_nao_tem(self):
        self._memoria_origem(("preferencia", "Somente origem"))

        aplicar(self.origem, self.destino, HOJE)

        titulos = {r[0] for r in _consulta(self.destino / "memoria.sqlite3",
                                           "SELECT title FROM memories")}
        self.assertEqual(titulos, {"Somente origem"})


class IdempotenciaESegurancaTests(_Base):
    def test_segunda_chamada_nao_muda_nada_e_diz_que_ja_foi_feito(self):
        self._memoria_origem(("preferencia", "Origem"))
        self._memoria_destino(("projeto", "Destino"))
        (self.origem / "a.txt").write_text("x", encoding="utf-8")
        aplicar(self.origem, self.destino, HOJE)
        antes = _hash_arvore(self.destino)

        resultado = aplicar(self.origem, self.destino, HOJE)

        self.assertEqual(_hash_arvore(self.destino), antes)
        self.assertTrue(resultado["ja_feito"])

    def test_origem_fica_intacta(self):
        self._memoria_origem(("preferencia", "Origem"))
        Ledger(self.origem / "consumo.sqlite3")
        self._memoria_destino(("projeto", "Destino"))
        (self.origem / "perfil.json").write_text("origem", encoding="utf-8")
        (self.origem / "test.txt").write_text("t", encoding="utf-8")
        antes = _hash_arvore(self.origem)

        aplicar(self.origem, self.destino, HOJE)

        self.assertEqual(_hash_arvore(self.origem), antes)

    def test_planejar_nao_escreve_nada_no_destino(self):
        self._memoria_origem(("preferencia", "Origem"))
        self._memoria_destino(("projeto", "Destino"))
        (self.origem / "perfil.json").write_text("origem", encoding="utf-8")
        (self.destino / "perfil.json").write_text("destino", encoding="utf-8")
        antes = _hash_arvore(self.destino)

        plano = planejar(self.origem, self.destino)

        self.assertEqual(_hash_arvore(self.destino), antes)
        self.assertFalse((self.destino / "migrado.json").exists())
        self.assertIn("perfil.json", plano["conflitos"])
        self.assertEqual(plano["bancos"]["memoria.sqlite3"]["tabelas"]["memories"]["inseridas"], 1)

    def test_hoje_em_formato_invalido_levanta_erro(self):
        with self.assertRaises(ValueError):
            aplicar(self.origem, self.destino, "25/11/2026")
        self.assertFalse((self.destino / "migrado.json").exists())

    def test_cli_help_funciona(self):
        resultado = subprocess.run(
            [sys.executable, "-B", str(ROOT / "tools" / "unificar_dados.py"), "--help"],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn("--aplicar", resultado.stdout)


if __name__ == "__main__":
    unittest.main()
