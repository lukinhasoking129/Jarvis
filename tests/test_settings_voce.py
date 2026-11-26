"""Seção Você (settings_voce): personalidade e cidade do clima.

Sem Tk, sem rede de verdade (urlopen falso) e sem ~/.jarvis real (config em $TEMP).
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import personality
import settings_schema
import settings_voce

SEM_ENV = {"JARVIS_LAT": "", "JARVIS_LON": ""}


def _response(payload):
    """Resposta falsa de urlopen: usada com 'with', como o código real."""
    cm = mock.MagicMock()
    cm.__enter__.return_value.read.return_value = payload
    return cm


def _json(payload):
    return _response(json.dumps(payload).encode("utf-8"))


DOIS = {"results": [
    {"name": "Campinas", "admin1": "São Paulo", "country": "Brasil", "latitude": -22.9, "longitude": -47.06},
    {"name": "Campinas", "admin1": "Rio Grande do Norte", "country": "Brasil",
     "latitude": -5.9, "longitude": -35.8},
]}


class PersonalidadeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "personalidade.json"
        self.app = SimpleNamespace(profile=dict(personality.DEFAULT_PROFILE),
                                   profile_store=personality.ProfileStore(self.path))
        patch = mock.patch("assistant_names.follow_profile_name")
        self.follow = patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def test_leitura_traz_so_os_cinco_campos(self):
        read = settings_voce.GROUPS["personality"][0](self.app)
        self.assertEqual(set(read), {"idioma", "tom", "detalhe", "diretrizes", "finalidade"})
        self.assertNotIn("nome", read)

    def test_apply_grava_e_mantem_o_nome(self):
        values = {"idioma": "Português do Brasil", "tom": "Amigável", "detalhe": "Curto",
                  "diretrizes": "Seja claro.", "finalidade": "Ajudar."}
        message = settings_voce.GROUPS["personality"][1](self.app, values, False)
        self.assertEqual(message, "Perfil salvo. Permissões de execução permanecem inalteradas.")
        salvo = personality.ProfileStore(self.path).load()
        self.assertEqual(salvo["tom"], "Amigável")
        self.assertEqual(salvo["nome"], personality.DEFAULT_PROFILE["nome"])

    def test_reset_pede_confirmacao(self):
        run = settings_voce.ACTIONS["personality_reset"][0]
        with mock.patch("settings_host.conversation_active", return_value=False):
            with self.assertRaises(settings_schema.NeedsConfirmation) as caught:
                run(self.app, None, False)
        self.assertEqual(str(caught.exception),
                         "Restaurar a personalidade padrão? O texto atual será substituído.")
        self.assertFalse(self.path.exists())

    def test_reset_recusa_com_conversa_ativa(self):
        run = settings_voce.ACTIONS["personality_reset"][0]
        with mock.patch("settings_host.conversation_active", return_value=True):
            with self.assertRaises(ValueError):
                run(self.app, None, True)

    def test_reset_confirmado_restaura_o_padrao(self):
        self.app.profile_store.save({**personality.DEFAULT_PROFILE, "tom": "Animado"})
        run = settings_voce.ACTIONS["personality_reset"][0]
        with mock.patch("settings_host.conversation_active", return_value=False):
            message = run(self.app, None, True)
        self.assertEqual(message, "Personalidade restaurada para o padrão.")
        self.assertEqual(personality.ProfileStore(self.path).load()["tom"], personality.DEFAULT_PROFILE["tom"])


class ClimaTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "config.json"
        for patch in (mock.patch.object(settings_voce, "CONFIG_PATH", self.path),
                      mock.patch.dict(os.environ, SEM_ENV)):
            patch.start()
            self.addCleanup(patch.stop)
        settings_voce._city.update(loaded=False, value=None)
        settings_voce._results = []
        self.app = SimpleNamespace()
        self.busca = settings_voce.ACTIONS["weather_city_search"][0]
        self.escolhe = settings_voce.ACTIONS["weather_city_choose"][0]

    def tearDown(self):
        self._tmp.cleanup()

    def test_busca_com_dois_resultados(self):
        with mock.patch("urllib.request.urlopen", return_value=_json(DOIS)) as urlopen:
            message = self.busca(self.app, "Campinas", False)
        self.assertEqual(message, "2 cidades encontradas. Escolha uma.")
        url = urlopen.call_args.args[0].full_url
        self.assertTrue(url.startswith("https://geocoding-api.open-meteo.com/v1/search?"))
        self.assertIn("count=5", url)
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 8)
        resultado = settings_voce.snapshot(self.app)["city_results"]
        self.assertEqual(resultado, [{"id": 1, "label": "Campinas, São Paulo, Brasil"},
                                     {"id": 2, "label": "Campinas, Rio Grande do Norte, Brasil"}])

    def test_busca_sem_resultados(self):
        with mock.patch("urllib.request.urlopen", return_value=_json({"results": []})):
            message = self.busca(self.app, "Xyzzyx", False)
        self.assertEqual(message, "Nenhuma cidade com esse nome.")
        self.assertEqual(settings_voce.snapshot(self.app)["city_results"], [])

    def test_erro_de_rede_nao_vaza_a_excecao(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("falha interna 123")):
            message = self.busca(self.app, "Campinas", False)
        self.assertEqual(message, "Não consegui buscar agora. Confira a internet.")
        self.assertNotIn("123", message)

    def test_texto_curto_recusa_sem_rede(self):
        for texto in ("a", "   ", "x" * 101):
            with self.subTest(texto=texto[:5]):
                with mock.patch("urllib.request.urlopen") as urlopen:
                    with self.assertRaises(ValueError):
                        self.busca(self.app, texto, False)
                urlopen.assert_not_called()

    def test_resposta_e_limitada_a_65536_bytes(self):
        with mock.patch("urllib.request.urlopen", return_value=_response(b"x" * 70000)) as urlopen:
            message = self.busca(self.app, "Campinas", False)
        self.assertEqual(message, "Não consegui buscar agora. Confira a internet.")
        urlopen.return_value.__enter__.return_value.read.assert_called_once_with(65537)

    def test_escolher_grava_mantendo_outra_chave(self):
        self.path.write_text(json.dumps({"outra": 7, "local_name": "Antiga",
                                         "latitude": 1.0, "longitude": 2.0}), encoding="utf-8")
        with mock.patch("urllib.request.urlopen", return_value=_json(DOIS)) as urlopen:
            self.busca(self.app, "Campinas", False)
            message = self.escolhe(self.app, 2, False)
        self.assertEqual(urlopen.call_count, 1)  # escolher não faz requisição
        self.assertEqual(message, "Vale depois de reiniciar.")
        salvo = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(salvo, {"outra": 7, "local_name": "Campinas, Rio Grande do Norte, Brasil",
                                 "latitude": -5.9, "longitude": -35.8})
        self.assertEqual(settings_voce.snapshot(self.app)["city"]["latitude"], -5.9)

    def test_escolher_fora_do_cache_recusa(self):
        with self.assertRaises(ValueError) as caught:
            self.escolhe(self.app, 1, False)
        self.assertEqual(str(caught.exception), "Busque a cidade de novo.")

    def test_json_invalido_nao_e_sobrescrito(self):
        self.path.write_text("{ isto não é json", encoding="utf-8")
        apply = settings_voce.GROUPS["weather_city"][1]
        with self.assertRaises(ValueError):
            apply(self.app, {"local_name": "Campinas", "latitude": -22.9, "longitude": -47.06}, False)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{ isto não é json")

    def test_aviso_das_variaveis_de_ambiente(self):
        apply = settings_voce.GROUPS["weather_city"][1]
        values = {"local_name": "Campinas", "latitude": -22.9, "longitude": -47.06}
        with mock.patch.dict(os.environ, {"JARVIS_LAT": "-23.5", "JARVIS_LON": "-46.6"}):
            message = apply(self.app, values, False)
        self.assertEqual(message, "Vale depois de reiniciar. As variáveis JARVIS_LAT e JARVIS_LON "
                                  "continuam valendo no lugar desta cidade.")

    def test_leitura_sem_arquivo_e_snapshot_sem_reler_disco(self):
        with mock.patch("system_metrics.load_location", return_value=None) as load:
            settings_voce.snapshot(self.app)
            settings_voce.snapshot(self.app)
            read = settings_voce.GROUPS["weather_city"][0](self.app)
        self.assertEqual(load.call_count, 1)
        self.assertEqual(read, {"local_name": "", "latitude": None, "longitude": None})


if __name__ == "__main__":
    unittest.main()
