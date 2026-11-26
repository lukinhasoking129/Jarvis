"""Testes da seção Memória (settings_memoria). Sem Tk.

A pasta de conhecimento é de verdade (KnowledgeBase numa pasta temporária em TEMP). O seletor de
pasta é falso (unittest.mock). A busca do knowledge é léxica e local: não usa Ollama nem embeddings.
"""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import settings_host
import settings_memoria
import settings_schema
from knowledge import KnowledgeBase


class FakeStore:
    def __init__(self):
        self.chamadas = 0

    def list_sessions(self):
        self.chamadas += 1
        return [{"session_id": "sessao-1",
                 "metadata": {"provider": "llm:ollama"},
                 "updated_at": "2026-11-25T12:00:00+00:00",
                 "message_count": 4}]


class FakeApp:
    def __init__(self, knowledge=None):
        self.knowledge = knowledge
        self.busy = False
        self._continuity_enabled = False
        self.continuity_store = FakeStore()
        self.chamadas = []
        self.night_study = SimpleNamespace(config=SimpleNamespace(
            enabled=False, start="02:00", end="05:00", max_minutes=45, max_documents=8,
            max_pending=12, max_db_mb=32, web_enabled=False, web_topics="",
            max_tokens=512))

    def set_continuity_enabled(self, valor):
        self.chamadas.append(("set_continuity", valor))
        self._continuity_enabled = valor

    def restore_conversation_checkpoint(self, sessao):
        self.chamadas.append(("restore", sessao))
        return {"prepared_messages": 4, "network_started": False}

    def delete_conversation_checkpoint(self, sessao):
        self.chamadas.append(("delete", sessao))
        return {"session_id": sessao, "deleted": True, "remote_deleted": False,
                "secure_erasure_guaranteed": False}


def espera_resultado(app, acao, limite=30):
    """Lê a fila das ações em segundo plano até a ação terminar (com limite de tempo)."""
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        settings_host.poll(app)
        resultado = settings_host._state(app)["result"]
        if resultado["key"] == acao:
            return resultado
        time.sleep(0.05)
    raise AssertionError(f"A ação {acao} não terminou em {limite} s.")


class MemoriaTestCase(unittest.TestCase):
    def setUp(self):
        settings_memoria._invalidate()
        settings_memoria._busca["resultados"] = []
        settings_memoria._reindex.update(running=False, progress="")
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.pasta = base / "estudos"
        self.pasta.mkdir()
        (self.pasta / "notas.txt").write_text(
            "O cofre de sementes fica na estufa azul, perto da janela.", encoding="utf-8")
        self.kb = KnowledgeBase(base / "conhecimento.sqlite3", base / "conhecimento.json")
        self.app = FakeApp(knowledge=self.kb)

    def tearDown(self):
        self.tmp.cleanup()


class PastasEBuscaTests(MemoriaTestCase):
    def test_pasta_adicionada_aparece_na_busca_de_teste(self):
        with mock.patch("settings_pickers.ask_directory", return_value=str(self.pasta)) as escolhe:
            adicionou = settings_host.run_action(self.app, "pick_knowledge_root")
        self.assertTrue(adicionou["ok"], adicionou)
        self.assertEqual(adicionou["message"], "Pasta adicionada. Atualize o índice para pesquisar nela.")
        escolhe.assert_called_once()

        settings_host.run_action(self.app, "reindex")
        indexou = espera_resultado(self.app, "reindex")
        self.assertTrue(indexou["ok"], indexou)
        self.assertEqual(indexou["message"], "Índice atualizado: 1 trechos.")

        settings_host.run_action(self.app, "test_search", "cofre de sementes")
        buscou = espera_resultado(self.app, "test_search")
        self.assertTrue(buscou["ok"], buscou)
        resultados = settings_memoria.snapshot(self.app)["search_results"]
        self.assertEqual(len(resultados), 1)
        self.assertIn("notas.txt", resultados[0]["label"])
        self.assertIn("cofre de sementes", resultados[0]["label"])

    def test_cancelar_escolha_de_pasta_nao_muda_nada(self):
        with mock.patch("settings_pickers.ask_directory", return_value=""):
            resultado = settings_host.run_action(self.app, "pick_knowledge_root")
        self.assertTrue(resultado["ok"])
        self.assertEqual(resultado["message"], "")
        self.assertEqual(self.kb.roots(), [])

    def test_pasta_repetida_e_recusada(self):
        with mock.patch("settings_pickers.ask_directory", return_value=str(self.pasta)):
            settings_host.run_action(self.app, "pick_knowledge_root")
            repetida = settings_host.run_action(self.app, "pick_knowledge_root")
        self.assertFalse(repetida["ok"])
        self.assertEqual(repetida["message"], "Esta pasta já está na lista.")
        self.assertEqual(len(self.kb.roots()), 1)

    def test_escolher_pasta_com_conversa_ativa_e_recusado(self):
        self.app.busy = True
        with mock.patch("settings_pickers.ask_directory", return_value=str(self.pasta)) as escolhe:
            resultado = settings_host.run_action(self.app, "pick_knowledge_root")
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["message"], "Encerre a conversa antes de mudar as pastas.")
        escolhe.assert_not_called()

    def test_reindexar_com_conversa_ativa_e_recusado(self):
        self.kb.set_roots([str(self.pasta)])
        self.app.busy = True
        settings_host.run_action(self.app, "reindex")
        resultado = espera_resultado(self.app, "reindex")
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["message"], "Encerre a conversa antes de atualizar o índice.")

    def test_busca_curta_demais_e_recusada(self):
        settings_host.run_action(self.app, "test_search", " a ")
        resultado = espera_resultado(self.app, "test_search")
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["message"], "Digite de 2 a 200 caracteres para testar a busca.")


class RemoverPastaTests(MemoriaTestCase):
    def setUp(self):
        super().setUp()
        self.kb.set_roots([str(self.pasta)])
        self.id_pasta = settings_memoria._root_id(str(self.pasta))

    def test_remover_pede_confirmacao_e_depois_remove(self):
        pergunta = settings_host.run_action(self.app, "remove_knowledge_root", self.id_pasta)
        self.assertFalse(pergunta["ok"])
        self.assertIs(pergunta["needs_confirmation"], True)
        self.assertEqual(pergunta["message"], "Remover esta pasta? Os trechos dela saem do índice.")
        self.assertEqual(len(self.kb.roots()), 1)

        feito = settings_host.run_action(self.app, "remove_knowledge_root", self.id_pasta, confirmed=True)
        self.assertTrue(feito["ok"], feito)
        self.assertEqual(self.kb.roots(), [])

    def test_id_inexistente_e_recusado(self):
        resultado = settings_host.run_action(self.app, "remove_knowledge_root", "abcdef123456",
                                             confirmed=True)
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["message"], "Esta pasta já não está na lista.")
        self.assertEqual(len(self.kb.roots()), 1)

    def test_snapshot_mostra_id_estavel_da_pasta(self):
        dados = settings_memoria.snapshot(self.app)
        self.assertEqual(dados["knowledge"]["roots"][0]["id"], self.id_pasta)
        self.assertEqual(len(self.id_pasta), 12)


class ContinuidadeTests(MemoriaTestCase):
    def setUp(self):
        super().setUp()
        self.app._continuity_enabled = True

    def test_restaurar_pede_confirmacao_e_depois_prepara(self):
        pergunta = settings_host.run_action(self.app, "continuity_restore", "sessao-1")
        self.assertIs(pergunta["needs_confirmation"], True)
        self.assertEqual(pergunta["message"], "Preparar este registro para a próxima conversa local?")
        self.assertEqual(self.app.chamadas, [])

        feito = settings_host.run_action(self.app, "continuity_restore", "sessao-1", confirmed=True)
        self.assertTrue(feito["ok"], feito)
        self.assertEqual(feito["message"], "Histórico preparado: 4 mensagens. Nenhuma rede foi usada.")
        self.assertEqual(self.app.chamadas, [("restore", "sessao-1")])

    def test_restaurar_com_conversa_ativa_e_recusado(self):
        self.app.busy = True
        resultado = settings_host.run_action(self.app, "continuity_restore", "sessao-1", confirmed=True)
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["message"], "Encerre a conversa antes de preparar um histórico.")
        self.assertEqual(self.app.chamadas, [])

    def test_excluir_pede_confirmacao_com_aviso_de_disco(self):
        pergunta = settings_host.run_action(self.app, "continuity_delete", "sessao-1")
        self.assertIs(pergunta["needs_confirmation"], True)
        self.assertEqual(pergunta["message"], "Excluir só este registro local? "
                                              "Não há garantia de apagamento seguro do disco.")
        self.assertEqual(self.app.chamadas, [])

        feito = settings_host.run_action(self.app, "continuity_delete", "sessao-1", confirmed=True)
        self.assertTrue(feito["ok"], feito)
        self.assertEqual(self.app.chamadas, [("delete", "sessao-1")])

    def test_excluir_com_continuidade_desligada_e_recusado(self):
        self.app._continuity_enabled = False
        resultado = settings_host.run_action(self.app, "continuity_delete", "sessao-1", confirmed=True)
        self.assertFalse(resultado["ok"])
        self.assertEqual(self.app.chamadas, [])

    def test_ligar_continuidade_pede_confirmacao(self):
        self.app._continuity_enabled = False
        pergunta = settings_host.set_value(self.app, "continuity_enabled", True)
        self.assertIs(pergunta["needs_confirmation"], True)
        self.assertEqual(self.app.chamadas, [])

        feito = settings_host.set_value(self.app, "continuity_enabled", True, confirmed=True)
        self.assertTrue(feito["ok"], feito)
        self.assertEqual(self.app.chamadas, [("set_continuity", True)])

    def test_snapshot_lista_sessoes_com_data_provedor_e_mensagens(self):
        dados = settings_memoria.snapshot(self.app)["continuity"]
        self.assertIs(dados["enabled"], True)
        self.assertEqual(dados["sessions"][0]["id"], "sessao-1")
        self.assertIn("llm:ollama", dados["sessions"][0]["label"])
        self.assertIn("4 mensagens", dados["sessions"][0]["label"])

    def test_snapshot_com_continuidade_desligada_nao_le_o_banco(self):
        self.app._continuity_enabled = False
        dados = settings_memoria.snapshot(self.app)["continuity"]
        self.assertEqual(dados, {"enabled": False, "sessions": []})
        self.assertEqual(self.app.continuity_store.chamadas, 0)


class EstudoNoturnoTests(MemoriaTestCase):
    def test_grupo_le_os_nove_campos_e_aplica_so_a_mensagem(self):
        campos = ["enabled", "start", "end", "max_minutes", "max_documents", "max_pending",
                  "max_db_mb", "web_enabled", "web_topics"]
        self.assertEqual(sorted(settings_memoria.NIGHT_FIELDS), sorted(campos))

        read, apply = settings_memoria.GROUPS["night_study"]
        self.assertEqual(sorted(read(self.app)), sorted(campos))

        falso = SimpleNamespace(apply_config=mock.Mock(return_value=(True, "Configuração salva.")))
        with mock.patch.dict(sys.modules, {"night_study_host": falso}):
            mensagem = apply(self.app, {"enabled": False}, False)
        self.assertEqual(mensagem, "Configuração salva.")
        self.assertIsInstance(mensagem, str)

    def test_grupo_recusa_campo_desconhecido(self):
        with self.assertRaises(ValueError):
            settings_schema.check_group("night_study", {"campo_inventado": 1})


class SnapshotTests(MemoriaTestCase):
    def test_forma_do_snapshot(self):
        dados = settings_memoria.snapshot(self.app)
        self.assertEqual(set(dados), {"knowledge", "reindex", "search_results", "continuity"})
        self.assertEqual(dados["knowledge"], {"roots": [], "count": 0})
        self.assertEqual(dados["reindex"], {"running": False, "progress": ""})
        self.assertEqual(dados["search_results"], [])
        self.assertEqual(dados["continuity"], {"enabled": False, "sessions": []})


if __name__ == "__main__":
    unittest.main()
