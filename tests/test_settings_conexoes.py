"""Testes da seção Conexões e contas (settings_conexoes), com app falso e sem Tk.

Gravações só vão para uma pasta temporária (assistente.DATA_DIR), nunca para data/.
A chave e o caminho do JSON são valores falsos: o teste confere que nunca aparecem em saída.
"""
import json
import os
import pathlib
import tempfile
import time
import types
import unittest
from unittest import mock

import assistente
import connection_key
import settings_conexoes
import settings_host
from personal_connectors import ConnectorError
from providers import Connection

FAKE_KEY = "chave-falsa-123"
OTHER_KEY = "chave-falsa-456"
FAKE_PATH = r"C:\contas\FAKE-caminho-credencial-teste.json"
AVISO_PERGUNTA = ("Apagar a chave salva neste computador? "
                  "Depois disso, a conexão só funciona se você digitar a chave de novo.")


class FakeDPAPI:
    """Protetor falso reversível. O DPAPI real nunca roda nos testes."""

    def protect(self, data):
        return b"FAKE:" + data[::-1]

    def unprotect(self, data):
        if not data.startswith(b"FAKE:"):
            raise ValueError("bloco sem o prefixo falso")
        return data[5:][::-1]


_dpapi = mock.patch("personal_connectors.WindowsDPAPI", FakeDPAPI)


def setUpModule():
    _dpapi.start()


def tearDownModule():
    _dpapi.stop()


class FakeService:
    def __init__(self, busy=False, connected=True, write=(), client_saved=False, save_error=None):
        self.busy = busy
        self.connected = connected
        self.write = list(write)
        self.client_saved = client_saved
        self.save_error = save_error
        self.save_calls = []
        self.connect_calls = []
        self.disconnected = 0

    def status(self):
        return {"connected": self.connected, "busy": self.busy, "write_scopes": self.write,
                "configured": self.connected, "token_storage": "windows-dpapi",
                "client_saved": self.client_saved}

    def has_client(self):
        return self.client_saved

    def save_client(self, path):
        if self.save_error is not None:
            raise self.save_error
        self.save_calls.append(path)
        self.client_saved = True

    def connect(self, path, scopes=None, *, write_scopes=None):
        self.connect_calls.append((path, write_scopes))
        return {"connected": True}

    def disconnect(self):
        self.disconnected += 1
        return {"connected": False, "remote_revoked": False}


class FakeApp:
    def __init__(self, connection=None, service=None):
        self.connection = connection or Connection(mode="gemini", api_key=FAKE_KEY)
        self.busy = False
        self.personal_connectors = service
        self.labels = 0

    def update_connection_label(self):
        self.labels += 1


class Texto:
    """Imitação mínima do tk.StringVar (só get/set), para a barra de status sem Tk."""

    def __init__(self, valor):
        self.valor = valor

    def get(self):
        return self.valor

    def set(self, valor):
        self.valor = valor


def wait_idle(app, limit=5.0):
    """Espera a thread do consentimento terminar (o teste é que sabe quando)."""
    deadline = time.time() + limit
    while app._connector_operation["busy"] and time.time() < deadline:
        time.sleep(0.01)
    return not app._connector_operation["busy"]


class ConnectionGroupTests(unittest.TestCase):
    def test_read_nunca_traz_chave_nem_caminho(self):
        app = FakeApp(Connection(mode="gemini", api_key=FAKE_KEY, credentials_path=FAKE_PATH))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            read = settings_conexoes.GROUPS["connection"][0](app)
        self.assertEqual(read["api_key_set"], True)
        self.assertEqual(read["api_key_origin"], "sessao")
        self.assertNotIn("api_key", read)
        self.assertNotIn(FAKE_KEY, repr(read))
        self.assertNotIn(FAKE_PATH, repr(read))

    def test_origem_ambiente_quando_bate_com_a_variavel(self):
        app = FakeApp(Connection(mode="gemini", api_key=FAKE_KEY))
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": FAKE_KEY}):
            read = settings_conexoes.GROUPS["connection"][0](app)
        self.assertEqual(read["api_key_origin"], "ambiente")

    def test_sem_chave_diz_ausente(self):
        app = FakeApp(Connection(mode="vertex", project="meu-projeto-123"))
        read = settings_conexoes.GROUPS["connection"][0](app)
        self.assertFalse(read["api_key_set"])
        self.assertEqual(read["api_key_origin"], "nenhuma")

    def test_origem_protegida_quando_bate_com_a_salva(self):
        app = FakeApp(Connection(mode="gemini", api_key=FAKE_KEY))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)), \
                mock.patch.dict(os.environ, {}):
            os.environ.pop("GEMINI_API_KEY", None)
            connection_key.save(tmp, "gemini", FAKE_KEY)
            snap = settings_conexoes.snapshot(app)
        self.assertEqual(snap["api_key_origin"], "protegida")
        self.assertEqual(snap["api_key_label"], "Salva protegida neste computador")

    def test_apply_com_chave_grava_protegida_e_nunca_vaza(self):
        app = FakeApp(Connection(mode="vertex", project="meu-projeto-123"), FakeService())
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)), \
                mock.patch.dict(os.environ, {}):
            os.environ.pop("GEMINI_API_KEY", None)
            settings_host.view(app, True, "conexoes")
            result = settings_host.apply_group(app, "connection", {
                "mode": "gemini", "api_key": FAKE_KEY}, False)
            self.assertTrue(result["ok"], result)
            bruto = (pathlib.Path(tmp) / connection_key.FILE_NAME).read_bytes()
            self.assertNotIn(FAKE_KEY.encode("utf-8"), bruto)
            self.assertEqual(connection_key.load(tmp, "gemini"), FAKE_KEY)
            snap = settings_host.snapshot(app)
            origem = settings_conexoes.snapshot(app)["api_key_origin"]
        self.assertEqual(app.connection.api_key, FAKE_KEY)
        self.assertNotIn(FAKE_KEY, json.dumps(snap, ensure_ascii=False))
        self.assertNotIn(FAKE_KEY, json.dumps(result, ensure_ascii=False))
        self.assertEqual(origem, "protegida")

    def test_apply_campo_vazio_mantem_chave_da_sessao_sem_gravar(self):
        app = FakeApp(Connection(mode="gemini", api_key=OTHER_KEY))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)):
            result = settings_host.apply_group(app, "connection", {"mode": "gemini", "api_key": ""}, False)
            self.assertTrue(result["ok"], result)
            self.assertFalse((pathlib.Path(tmp) / connection_key.FILE_NAME).exists())
        self.assertEqual(app.connection.api_key, OTHER_KEY)

    def test_troca_para_gemini_sem_campo_carrega_a_salva(self):
        app = FakeApp(Connection(mode="vertex", project="meu-projeto-123"), FakeService())
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)), \
                mock.patch.dict(os.environ, {}):
            os.environ.pop("GEMINI_API_KEY", None)
            connection_key.save(tmp, "gemini", FAKE_KEY)
            result = settings_host.apply_group(app, "connection", {"mode": "gemini"}, False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(app.connection.mode, "gemini")
        self.assertEqual(app.connection.api_key, FAKE_KEY)

    def test_troca_sem_campo_prefere_a_variavel_de_ambiente(self):
        app = FakeApp(Connection(mode="vertex", project="meu-projeto-123"), FakeService())
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)), \
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": OTHER_KEY}):
            connection_key.save(tmp, "gemini", FAKE_KEY)
            result = settings_host.apply_group(app, "connection", {"mode": "gemini"}, False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(app.connection.api_key, OTHER_KEY)

    def test_snapshot_nunca_traz_chave_nem_caminho(self):
        app = FakeApp(Connection(mode="gemini", api_key=FAKE_KEY, credentials_path=FAKE_PATH),
                      FakeService(write=("calendar",)))
        app.personal_connectors.status = lambda: {"connected": True, "busy": False,
                                                    "write_scopes": ["calendar"]}
        snap = settings_conexoes.snapshot(app)
        self.assertEqual(snap["google"]["write"], "Agenda")
        self.assertNotIn(FAKE_KEY, repr(snap))
        self.assertNotIn(FAKE_PATH, repr(snap))
        self.assertNotIn("FAKE-caminho", repr(snap))

    def test_aviso_quando_o_google_recusou_a_autorizacao(self):
        service = FakeService(client_saved=True)
        service.status = lambda: {"connected": False, "busy": False, "write_scopes": [],
                                  "client_saved": True, "needs_reconnect": True}
        snap = settings_conexoes.snapshot(FakeApp(service=service))
        self.assertEqual(snap["google"]["aviso"],
                         "O Google recusou a autorização salva. Use Conectar para entrar de novo.")

    def test_aviso_nenhum_sem_marca_de_reconexao(self):
        snap = settings_conexoes.snapshot(FakeApp(service=FakeService(client_saved=True)))
        self.assertEqual(snap["google"]["aviso"], "Nenhum")

    def test_snapshot_da_tela_inteira_sem_chave_nem_caminho(self):
        app = FakeApp(Connection(mode="gemini", api_key=FAKE_KEY, credentials_path=FAKE_PATH),
                      FakeService())
        settings_host.view(app, True, "conexoes")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            snap = settings_host.snapshot(app)
        self.assertNotIn(FAKE_KEY, repr(snap))
        self.assertNotIn(FAKE_PATH, repr(snap))
        self.assertIn("connection", snap["groups"])

    def test_apply_grava_como_o_tk_e_sem_chave_no_disco(self):
        app = FakeApp(Connection(mode="vertex", project="antigo-projeto-1"), FakeService())
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)):
            result = settings_host.apply_group(app, "connection", {
                "mode": "gemini", "api_key": FAKE_KEY}, False)
            self.assertTrue(result["ok"], result)
            gravado = (pathlib.Path(tmp) / "conexao.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(gravado), {"mode": "gemini", "project": "", "auth_mode": "adc",
                                               "credentials_path": ""})
        self.assertNotIn(FAKE_KEY, gravado)
        self.assertEqual(app.connection.mode, "gemini")
        self.assertEqual(app.connection.api_key, FAKE_KEY)
        self.assertEqual(app.labels, 1)

    def test_apply_troca_aviso_de_configurar_por_pronto(self):
        app = FakeApp(Connection(mode="vertex", project="meu-projeto-123"), FakeService())
        app.status = Texto(assistente.OPENING_SETUP)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)):
            self.assertEqual(app.status.get(), assistente.OPENING_SETUP)
            result = settings_host.apply_group(app, "connection", {
                "mode": "gemini", "api_key": FAKE_KEY}, False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(app.status.get(), "Pronto.")

    def test_apply_mantem_outro_aviso(self):
        app = FakeApp(Connection(mode="vertex", project="meu-projeto-123"), FakeService())
        app.status = Texto("Lembrete: revisar cálculo.")
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)):
            result = settings_host.apply_group(app, "connection", {
                "mode": "gemini", "api_key": FAKE_KEY}, False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(app.status.get(), "Lembrete: revisar cálculo.")

    def test_apply_vertex_sem_projeto_recusa_com_mensagem(self):
        app = FakeApp(Connection(mode="gemini", api_key=FAKE_KEY))
        result = settings_host.apply_group(app, "connection", {"mode": "vertex", "project": ""}, False)
        self.assertFalse(result["ok"])
        self.assertIn("ID do projeto", result["message"])

    def test_apply_recusa_com_conversa_ativa(self):
        app = FakeApp()
        app.busy = True
        result = settings_host.apply_group(app, "connection", {"mode": "gemini"}, False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Encerre a conversa antes de mudar esta opção.")


class PreferenceFailTests(unittest.TestCase):
    def test_chave_salva_e_preferencia_falha(self):
        app = FakeApp(Connection(mode="gemini", api_key=OTHER_KEY))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)), \
                mock.patch.object(assistente, "save_connection_preferences",
                                  side_effect=OSError("disco cheio")):
            result = settings_host.apply_group(app, "connection", {
                "mode": "gemini", "api_key": FAKE_KEY}, False)
            chave_gravada = connection_key.load(tmp, "gemini")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["message"],
                         "A chave foi salva, mas não consegui salvar a escolha do provedor. "
                         "Tente salvar de novo.")
        self.assertEqual(chave_gravada, FAKE_KEY)
        self.assertEqual(app.connection.api_key, OTHER_KEY)
        self.assertNotIn(FAKE_KEY, result["message"])

    def test_vertex_preferencia_falha_mensagem_antiga(self):
        app = FakeApp(Connection(mode="gemini", api_key=OTHER_KEY), FakeService())
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)), \
                mock.patch.object(assistente, "save_connection_preferences",
                                  side_effect=OSError("disco cheio")):
            result = settings_host.apply_group(app, "connection", {
                "mode": "vertex", "project": "meu-projeto-123"}, False)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["message"], "Não foi possível salvar a preferência local.")


class SaveFunctionTests(unittest.TestCase):
    def test_funcao_extraida_grava_o_mesmo_json_do_tk(self):
        conexao = Connection(mode="gemini", project="", auth_mode="adc", api_key=FAKE_KEY)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)):
            assistente.save_connection_preferences(conexao)
            gravado = (pathlib.Path(tmp) / "conexao.json").read_text(encoding="utf-8")
        # Mesmo formato do Tk antes da extração: quatro chaves, indent=2, ensure_ascii=False.
        esperado = json.dumps({"mode": "gemini", "project": "", "auth_mode": "adc",
                               "credentials_path": ""}, ensure_ascii=False, indent=2)
        self.assertEqual(gravado, esperado)
        self.assertNotIn(FAKE_KEY, gravado)


class PickCredentialsTests(unittest.TestCase):
    def test_guarda_caminho_no_app_e_nao_devolve_caminho(self):
        app = FakeApp(Connection(mode="vertex", project="meu-projeto-123"))
        with mock.patch("settings_pickers.ask_open_file", return_value=FAKE_PATH):
            result = settings_host.run_action(app, "pick_credentials", None, False)
        self.assertTrue(result["ok"], result)
        self.assertNotIn(FAKE_PATH, result["message"])
        self.assertEqual(app._settings_credentials_path, FAKE_PATH)

    def test_cancelar_nao_guarda_nada(self):
        app = FakeApp()
        with mock.patch("settings_pickers.ask_open_file", return_value=""):
            result = settings_host.run_action(app, "pick_credentials", None, False)
        self.assertEqual(result["message"], "Nenhum arquivo escolhido.")
        self.assertFalse(hasattr(app, "_settings_credentials_path"))

    def test_recusa_com_conversa_ativa(self):
        app = FakeApp()
        app.busy = True
        with mock.patch("settings_pickers.ask_open_file") as picker:
            result = settings_host.run_action(app, "pick_credentials", None, False)
        self.assertFalse(result["ok"])
        picker.assert_not_called()

    def test_caminho_escolhido_vai_para_o_arquivo_na_hora_de_salvar(self):
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as handle:
            handle.write(b"{}")
            caminho = handle.name
        try:
            app = FakeApp(Connection(mode="gemini", api_key=FAKE_KEY))
            with tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)):
                app._settings_credentials_path = caminho
                result = settings_host.apply_group(app, "connection", {
                    "mode": "vertex", "project": "meu-projeto-123", "auth_mode": "service_account"}, False)
                self.assertTrue(result["ok"], result)
                gravado = json.loads((pathlib.Path(tmp) / "conexao.json").read_text(encoding="utf-8"))
            self.assertEqual(gravado["credentials_path"], caminho)
            self.assertEqual(app.connection.credentials_path, caminho)
            self.assertEqual(app._settings_credentials_path, "")
            self.assertNotIn(caminho, repr(result))
        finally:
            os.unlink(caminho)


class GoogleActionTests(unittest.TestCase):
    def test_id_invalido_recusa(self):
        app = FakeApp(service=FakeService())
        result = settings_host.run_action(app, "google_connect", "tudo", True)
        self.assertFalse(result["ok"])
        self.assertIn("Escolha as permissões", result["message"])
        with self.assertRaises(ValueError):
            settings_conexoes.ACTIONS["google_connect"][0](app, "outro", True)

    def test_sem_confirmacao_pede_com_o_texto_do_tk(self):
        app = FakeApp(service=FakeService())
        with mock.patch("settings_pickers.ask_open_file") as picker:
            result = settings_host.run_action(app, "google_connect", "leitura", False)
        self.assertTrue(result["needs_confirmation"])
        self.assertIn("Somente leitura", result["message"])
        picker.assert_not_called()

    def test_sem_cliente_abre_seletor_e_thread_com_mesmo_consentimento_do_tk(self):
        service = FakeService()
        app = FakeApp(service=service)
        with mock.patch("settings_pickers.ask_open_file", return_value=FAKE_PATH):
            result = settings_host.run_action(app, "google_connect", "agenda", True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["message"], "Aguardando o consentimento no navegador.")
        self.assertTrue(wait_idle(app))
        # O caminho foi guardado com save_client; o consentimento usa o cliente guardado (None).
        self.assertEqual(service.save_calls, [FAKE_PATH])
        self.assertEqual(service.connect_calls, [(None, ["calendar"])])
        self.assertEqual(app._connector_operation["last"], "Conta autorizada. Cada leitura e alteração continua exigindo confirmação.")
        self.assertNotIn(FAKE_PATH, repr(app._settings_google))

    def test_leitura_chama_connect_sem_escritas(self):
        service = FakeService()
        app = FakeApp(service=service)
        with mock.patch("settings_pickers.ask_open_file", return_value=FAKE_PATH):
            settings_host.run_action(app, "google_connect", "leitura", True)
        self.assertTrue(wait_idle(app))
        self.assertEqual(service.connect_calls, [(None, None)])

    def test_recusa_com_conversa_ativa(self):
        service = FakeService()
        app = FakeApp(service=service)
        app.busy = True
        with mock.patch("settings_pickers.ask_open_file") as picker:
            result = settings_host.run_action(app, "google_connect", "leitura", True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Encerre a conversa atual antes de conectar a conta Google.")
        picker.assert_not_called()

    def test_recusa_com_operacao_em_andamento(self):
        app = FakeApp(service=FakeService(busy=True))
        result = settings_host.run_action(app, "google_connect", "leitura", True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Já há uma operação Google em andamento.")

    def test_cancelar_seletor_nao_inicia_nada(self):
        service = FakeService()
        app = FakeApp(service=service)
        with mock.patch("settings_pickers.ask_open_file", return_value=""):
            result = settings_host.run_action(app, "google_connect", "leitura", True)
        self.assertEqual(result["message"], "Nenhum arquivo escolhido.")
        self.assertEqual(service.connect_calls, [])
        self.assertFalse(app._connector_operation["busy"])

    def test_desconectar_pede_confirmacao_e_depois_apaga(self):
        service = FakeService(connected=True)
        app = FakeApp(service=service)
        result = settings_host.run_action(app, "google_disconnect", None, False)
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual(result["message"],
                         "Apagar o token local? A permissão na conta Google continua até você revogar lá.")
        self.assertEqual(service.disconnected, 0)
        result = settings_host.run_action(app, "google_disconnect", None, True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(service.disconnected, 1)

    def test_desconectar_recusa_com_operacao_em_andamento(self):
        service = FakeService(busy=True)
        app = FakeApp(service=service)
        result = settings_host.run_action(app, "google_disconnect", None, True)
        self.assertFalse(result["ok"])
        self.assertEqual(service.disconnected, 0)

    def test_snapshot_sem_servico_do_google(self):
        app = FakeApp(service=None)
        snap = settings_conexoes.snapshot(app)
        self.assertFalse(snap["google"]["available"])

    def test_com_cliente_guardado_conecta_sem_seletor(self):
        service = FakeService(client_saved=True)
        app = FakeApp(service=service)
        with mock.patch("settings_pickers.ask_open_file") as picker:
            result = settings_host.run_action(app, "google_connect", "agenda", True)
        self.assertTrue(result["ok"], result)
        picker.assert_not_called()
        ok, _ = app._connector_operation["results"].get(timeout=5)
        self.assertTrue(ok)
        self.assertEqual(service.connect_calls, [(None, ["calendar"])])
        self.assertEqual(service.save_calls, [])

    def test_confirmacao_so_fala_primeira_vez_sem_cliente(self):
        app = FakeApp(service=FakeService(client_saved=False))
        sem = settings_host.run_action(app, "google_connect", "leitura", False)
        self.assertIn("Na primeira vez", sem["message"])
        app = FakeApp(service=FakeService(client_saved=True))
        com = settings_host.run_action(app, "google_connect", "leitura", False)
        self.assertNotIn("Na primeira vez", com["message"])

    def test_sem_cliente_confirmado_guarda_o_arquivo_escolhido(self):
        service = FakeService(client_saved=False)
        app = FakeApp(service=service)
        with mock.patch("settings_pickers.ask_open_file", return_value=FAKE_PATH) as picker:
            result = settings_host.run_action(app, "google_connect", "agenda", True)
        self.assertTrue(result["ok"], result)
        picker.assert_called_once()
        ok, _ = app._connector_operation["results"].get(timeout=5)
        self.assertTrue(ok)
        self.assertEqual(service.save_calls, [FAKE_PATH])
        self.assertEqual(service.connect_calls, [(None, ["calendar"])])

    def test_sem_cliente_e_seletor_vazio_nao_salva(self):
        service = FakeService(client_saved=False)
        app = FakeApp(service=service)
        with mock.patch("settings_pickers.ask_open_file", return_value=""):
            result = settings_host.run_action(app, "google_connect", "leitura", True)
        self.assertEqual(result["message"], "Nenhum arquivo escolhido.")
        self.assertEqual(service.save_calls, [])
        self.assertFalse(app._connector_operation["busy"])

    def test_save_client_com_erro_vira_valueerror_e_nao_inicia_thread(self):
        service = FakeService(client_saved=False, save_error=ConnectorError("x"))
        app = FakeApp(service=service)
        with mock.patch("settings_pickers.ask_open_file", return_value=FAKE_PATH):
            result = settings_host.run_action(app, "google_connect", "agenda", True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "x")
        self.assertEqual(service.connect_calls, [])
        self.assertFalse(app._connector_operation["busy"])

    def test_trocar_cliente_escolhe_e_guarda(self):
        service = FakeService(client_saved=True)
        app = FakeApp(service=service)
        with mock.patch("settings_pickers.ask_open_file", return_value=FAKE_PATH) as picker:
            result = settings_host.run_action(app, "google_client_replace", None, False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["message"], "Arquivo do cliente guardado. Clique em Conectar conta Google para entrar.")
        picker.assert_called_once()
        self.assertEqual(service.save_calls, [FAKE_PATH])
        self.assertEqual(app._settings_google["cliente"], "Guardado com a proteção do Windows")
        self.assertNotIn(FAKE_PATH, repr(result))

    def test_trocar_cliente_seletor_vazio_nao_guarda(self):
        service = FakeService(client_saved=True)
        app = FakeApp(service=service)
        with mock.patch("settings_pickers.ask_open_file", return_value=""):
            result = settings_host.run_action(app, "google_client_replace", None, False)
        self.assertEqual(result["message"], "Nenhum arquivo escolhido.")
        self.assertEqual(service.save_calls, [])

    def test_trocar_cliente_recusa_com_conversa_ativa(self):
        service = FakeService(client_saved=True)
        app = FakeApp(service=service)
        app.busy = True
        with mock.patch("settings_pickers.ask_open_file") as picker:
            result = settings_host.run_action(app, "google_client_replace", None, False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Encerre a conversa atual antes de escolher o arquivo.")
        picker.assert_not_called()
        self.assertEqual(service.save_calls, [])

    def test_trocar_cliente_recusa_com_operacao_em_andamento(self):
        service = FakeService(client_saved=True, busy=True)
        app = FakeApp(service=service)
        with mock.patch("settings_pickers.ask_open_file") as picker:
            result = settings_host.run_action(app, "google_client_replace", None, False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Já há uma operação Google em andamento.")
        picker.assert_not_called()

    def test_snapshot_reflete_cliente_guardado_e_traz_ajuda(self):
        guardado = settings_conexoes.snapshot(FakeApp(service=FakeService(client_saved=True)))
        self.assertEqual(guardado["google"]["cliente"], "Guardado com a proteção do Windows")
        vazio = settings_conexoes.snapshot(FakeApp(service=FakeService(client_saved=False)))
        self.assertEqual(vazio["google"]["cliente"], "Ainda não escolhido")
        self.assertTrue(vazio["google_ajuda"].startswith("Primeira vez:"))


class SavedKeyDeleteTests(unittest.TestCase):
    def test_sem_confirmacao_pede_e_nao_apaga(self):
        app = FakeApp(Connection(mode="gemini", api_key=FAKE_KEY))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)):
            connection_key.save(tmp, "gemini", FAKE_KEY)
            result = settings_host.run_action(app, "saved_key_delete", None, False)
            self.assertTrue(result["needs_confirmation"], result)
            self.assertEqual(result["message"], AVISO_PERGUNTA)
            self.assertTrue((pathlib.Path(tmp) / connection_key.FILE_NAME).exists())
        self.assertEqual(app.connection.api_key, FAKE_KEY)

    def test_com_confirmacao_apaga_e_limpa_sessao_quando_era_a_salva(self):
        app = FakeApp(Connection(mode="gemini", api_key=FAKE_KEY))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)), \
                mock.patch.dict(os.environ, {}):
            os.environ.pop("GEMINI_API_KEY", None)
            connection_key.save(tmp, "gemini", FAKE_KEY)
            result = settings_host.run_action(app, "saved_key_delete", None, True)
            self.assertTrue(result["ok"], result)
            self.assertFalse((pathlib.Path(tmp) / connection_key.FILE_NAME).exists())
        self.assertEqual(app.connection.api_key, "")
        self.assertNotIn(FAKE_KEY, json.dumps(result, ensure_ascii=False))

    def test_chave_digitada_diferente_da_salva_fica_na_sessao(self):
        app = FakeApp(Connection(mode="gemini", api_key=OTHER_KEY))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)):
            connection_key.save(tmp, "gemini", FAKE_KEY)
            result = settings_host.run_action(app, "saved_key_delete", None, True)
            self.assertTrue(result["ok"], result)
            self.assertFalse((pathlib.Path(tmp) / connection_key.FILE_NAME).exists())
        self.assertEqual(app.connection.api_key, OTHER_KEY)

    def test_sem_chave_salva_avisa(self):
        app = FakeApp(Connection(mode="gemini", api_key=FAKE_KEY))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(assistente, "DATA_DIR", pathlib.Path(tmp)):
            result = settings_host.run_action(app, "saved_key_delete", None, True)
        self.assertEqual(result["message"], "Não há chave salva para este provedor.")
        self.assertEqual(app.connection.api_key, FAKE_KEY)


if __name__ == "__main__":
    unittest.main()
