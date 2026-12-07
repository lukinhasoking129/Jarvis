"""Testes da seção Voz das Configurações (Lote D, D4b).

App falso (SimpleNamespace) e variável falsa no lugar do tk.BooleanVar: nada de Tk.
device_audio, voice_policy e voicestudio_host entram por unittest.mock. Esperas em thread com limite.
"""
from pathlib import Path
import threading
import types
import unittest
from unittest import mock

import device_audio
import settings_schema
import settings_voz
import voicestudio_host
import voice_policy

PIPER_ID = "pt_BR-faber-medium"
INPUT = (
    {"index": 0, "name": "Mic A", "hostapi": "MME", "identity": {"name": "Mic A", "hostapi": "MME"}},
    {"index": 3, "name": "Mic B", "hostapi": "MME", "identity": {"name": "Mic B", "hostapi": "MME"}},
)
OUTPUT = (
    {"index": 5, "name": "Caixa", "hostapi": "WASAPI", "identity": {"name": "Caixa", "hostapi": "WASAPI"}},
)
VOICE = voice_policy.InstalledVoice(PIPER_ID, "pt-BR", None, None, 22050)


class FakeVar:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def make_app(**extra):
    app = types.SimpleNamespace(
        audio_preference=None, output_preference=None, language_preference="pt-BR",
        tts_backend="piper", voicestudio_config={}, speak_enabled=FakeVar(True),
        voice_volume=1.0, piper_voice="", live_voice="Gacrux", busy=False,
        _pipeline_running=False, _pipeline_working=False, live_active=False,
        recording=False, request_inflight=False, pipeline_thread=None,
    )
    for key, value in extra.items():
        setattr(app, key, value)
    return app


def set_cache(**values):
    with settings_voz._LOCK:
        settings_voz._CACHE.update({"state": "pronto", "input": INPUT, "output": OUTPUT,
                                    "voices": (VOICE,), "mic_level": None})
        settings_voz._CACHE.update(values)


def reset_cache():
    with settings_voz._LOCK:
        settings_voz._CACHE.update({"state": "vazio", "input": (), "output": (), "voices": (),
                                    "mic_level": None})
    settings_voz._BEFORE.clear()


class RoundTripTests(unittest.TestCase):
    def setUp(self):
        reset_cache()
        set_cache()
        self.app = make_app()

    def test_device_round_trip_uses_identity_not_index(self):
        get, set_ = settings_voz.OPTIONS["device"]
        self.assertEqual(get(self.app), -1)
        set_(self.app, 3)
        self.assertEqual(self.app.audio_preference, {"name": "Mic B", "hostapi": "MME"})
        self.assertEqual(get(self.app), 3)
        set_(self.app, -1)
        self.assertIsNone(self.app.audio_preference)
        self.assertEqual(get(self.app), -1)

    def test_device_unknown_index_is_refused(self):
        with self.assertRaises(ValueError):
            settings_voz.OPTIONS["device"][1](self.app, 42)

    def test_device_unavailable_saved_identity_reads_sentinel(self):
        self.app.audio_preference = {"name": "Sumiu", "hostapi": "MME"}
        self.assertEqual(settings_voz.OPTIONS["device"][0](self.app), settings_voz.UNAVAILABLE)

    def test_output_device_round_trip(self):
        get, set_ = settings_voz.OPTIONS["output_device"]
        set_(self.app, 5)
        self.assertEqual(self.app.output_preference, {"name": "Caixa", "hostapi": "WASAPI"})
        self.assertEqual(get(self.app), 5)

    def test_language_round_trip_and_invalid(self):
        get, set_ = settings_voz.OPTIONS["language"]
        set_(self.app, "en-US")
        self.assertEqual(get(self.app), "en-US")
        set_(self.app, "auto")
        self.assertEqual(get(self.app), "auto")
        with self.assertRaises(ValueError) as caught:
            set_(self.app, "isso não é idioma")
        self.assertIn("Idioma inválido", str(caught.exception))

    def test_tts_backend_round_trip_calls_voicestudio_host(self):
        get, set_ = settings_voz.OPTIONS["tts_backend"]
        with mock.patch.object(voicestudio_host, "apply", return_value=True) as apply:
            set_(self.app, "voicestudio")
        apply.assert_called_once_with(self.app, "voicestudio", {})
        self.app.tts_backend = "voicestudio"
        self.assertEqual(get(self.app), "voicestudio")

    def test_speak_enabled_round_trip(self):
        get, set_ = settings_voz.OPTIONS["speak_enabled"]
        set_(self.app, False)
        self.assertIs(get(self.app), False)
        self.assertIs(self.app.speak_enabled.get(), False)

    def test_voice_volume_round_trip(self):
        get, set_ = settings_voz.OPTIONS["voice_volume"]
        set_(self.app, 0.375)
        self.assertEqual(get(self.app), 0.38)
        self.assertIsInstance(get(self.app), float)

    def test_live_voice_round_trip(self):
        get, set_ = settings_voz.OPTIONS["live_voice"]
        set_(self.app, "Charon")
        self.assertEqual(get(self.app), "Charon")

    def test_piper_voice_round_trip_and_empty_is_automatic(self):
        get, set_ = settings_voz.OPTIONS["piper_voice"]
        set_(self.app, PIPER_ID)
        self.assertEqual(get(self.app), PIPER_ID)
        set_(self.app, "")
        self.assertEqual(get(self.app), "")

    def test_piper_voice_refused_when_unknown(self):
        with self.assertRaises(ValueError):
            settings_voz.OPTIONS["piper_voice"][1](self.app, "voz_que_nao_existe")
        self.assertEqual(self.app.piper_voice, "")

    def test_piper_voice_refused_while_conversation_active(self):
        self.app.busy = True
        with self.assertRaises(ValueError):
            settings_voz.OPTIONS["piper_voice"][1](self.app, PIPER_ID)
        self.assertEqual(self.app.piper_voice, "")


class RollbackTests(unittest.TestCase):
    def setUp(self):
        reset_cache()
        set_cache()

    def test_device_rollback_with_none_restores_unavailable_identity(self):
        saved = {"name": "Sumiu", "hostapi": "MME"}
        app = make_app(audio_preference=saved)
        set_ = settings_voz.OPTIONS["device"][1]
        set_(app, 0)
        self.assertEqual(app.audio_preference, {"name": "Mic A", "hostapi": "MME"})
        set_(app, settings_voz.UNAVAILABLE)  # o host desfaz com set(old) quando não consegue salvar
        self.assertEqual(app.audio_preference, saved)


class ConversationAndActionTests(unittest.TestCase):
    def setUp(self):
        reset_cache()
        set_cache()

    def test_actions_refuse_with_conversation_active(self):
        app = make_app(recording=True)
        for name in ("devices_refresh", "voice_test", "mic_test"):
            run = settings_voz.ACTIONS[name][0]
            with self.subTest(action=name), self.assertRaises(ValueError):
                run(app, None, False)

    def test_mic_test_loud_input(self):
        app = make_app()
        with mock.patch.object(device_audio, "measure_input_level", return_value=0.42) as measure:
            message = settings_voz.ACTIONS["mic_test"][0](app, None, False)
        self.assertEqual(message, "Nível máximo: 42%.")
        measure.assert_called_once_with(None, seconds=3.0)
        self.assertEqual(settings_voz._cache()["mic_level"], 42)

    def test_mic_test_silence(self):
        app = make_app(audio_preference={"name": "Mic B", "hostapi": "MME"})
        with mock.patch.object(device_audio, "input_devices", return_value=list(INPUT)), \
                mock.patch.object(device_audio, "measure_input_level", return_value=0.01) as measure:
            message = settings_voz.ACTIONS["mic_test"][0](app, None, False)
        self.assertEqual(message, "Não ouvi nada. Confira o microfone escolhido.")
        measure.assert_called_once_with(3, seconds=3.0)

    def test_voice_test_uses_output_preference(self):
        app = make_app(output_preference={"name": "Caixa", "hostapi": "WASAPI"})
        with mock.patch.object(device_audio, "preview_output") as preview:
            settings_voz.ACTIONS["voice_test"][0](app, None, False)
        args, kwargs = preview.call_args
        self.assertEqual(args[0], app.output_preference)
        self.assertIs(kwargs["confirmed"], True)
        self.assertIsInstance(kwargs["stop_event"], threading.Event)

    def test_devices_refresh_fills_cache(self):
        reset_cache()
        with mock.patch.object(device_audio, "input_devices", return_value=list(INPUT)), \
                mock.patch.object(device_audio, "output_devices", return_value=list(OUTPUT)), \
                mock.patch.object(voice_policy, "discover_piper_voices", return_value=(VOICE,)):
            message = settings_voz.ACTIONS["devices_refresh"][0](make_app(), None, False)
        self.assertEqual(message, "Lista de dispositivos atualizada.")
        self.assertEqual(settings_voz._cache()["state"], "pronto")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        reset_cache()

    def test_empty_cache_starts_one_thread_and_never_enumerates_on_caller(self):
        release = threading.Event()
        callers = []

        def slow_inputs(*args, **kwargs):
            callers.append(threading.current_thread().name)
            release.wait(5)
            return list(INPUT)

        with mock.patch.object(device_audio, "input_devices", side_effect=slow_inputs) as inputs, \
                mock.patch.object(device_audio, "output_devices", return_value=list(OUTPUT)), \
                mock.patch.object(voice_policy, "discover_piper_voices", return_value=(VOICE,)):
            app = make_app()
            first = settings_voz.snapshot(app)
            second = settings_voz.snapshot(app)
            release.set()
            worker = [t for t in threading.enumerate() if t.name == "jarvis-settings-voz-cache"]
            for thread in worker:
                thread.join(5)
        self.assertEqual(first["devices"]["state"], "carregando")
        self.assertEqual(second["devices"]["state"], "carregando")
        self.assertEqual(inputs.call_count, 1)
        self.assertEqual(callers, ["jarvis-settings-voz-cache"])
        self.assertNotEqual(threading.current_thread().name, "jarvis-settings-voz-cache")

    def test_snapshot_after_load_shows_lists_and_unavailable_device(self):
        set_cache()
        app = make_app(audio_preference={"name": "Sumiu", "hostapi": "MME"}, piper_voice="voz_antiga")
        with mock.patch.object(settings_voz, "_start_fill_once"):
            snap = settings_voz.snapshot(app)
        self.assertEqual(snap["devices"]["state"], "pronto")
        self.assertEqual(snap["devices"]["input"][0], {"value": -1, "label": settings_voz.DEFAULT_LABEL})
        self.assertIn({"value": 0, "label": "Mic A — MME"}, snap["devices"]["input"])
        self.assertIn({"value": -2, "label": "Sumiu (indisponível)", "disabled": True}, snap["devices"]["input"])
        self.assertEqual(snap["devices"]["output"][0], {"value": -1, "label": settings_voz.DEFAULT_LABEL})
        self.assertTrue(all(item["value"] is not None for item in snap["devices"]["input"]))
        self.assertEqual(snap["piper_voices"][0], {"value": "", "label": settings_voz.AUTO_VOICE_LABEL})
        self.assertIn({"value": PIPER_ID, "label": f"{PIPER_ID} (pt-BR)"}, snap["piper_voices"])
        self.assertIn({"value": "voz_antiga", "label": "voz_antiga (indisponível)", "disabled": True}, snap["piper_voices"])
        self.assertNotIn("economic_voice", snap)
        self.assertIn({"value": "pt-BR", "label": "Português (Brasil)"}, snap["languages"])
        for item in snap["languages"]:
            self.assertNotIn("pt-BR)", item["label"])  # sem código ISO na etiqueta

    def test_snapshot_never_leaks_secret_values(self):
        set_cache()
        secret = "SEGREDO-NAO-PODE-APARECER-123"
        app = make_app(voicestudio_config={"base_url": "http://127.0.0.1:3900", "profile_id": "",
                                           "language": "Portuguese", "timeout_seconds": 180.0,
                                           "num_step": 16, "api_key_env": "MEU_ENV",
                                           "api_key": secret})
        with mock.patch.object(settings_voz, "_start_fill_once"):
            snap = settings_voz.snapshot(app)
        group = settings_voz.GROUPS["voicestudio"][0](app)
        self.assertNotIn(secret, repr(snap))
        self.assertNotIn(secret, repr(group))
        self.assertEqual(group["api_key_env"], "MEU_ENV")
        self.assertNotIn("api_key", group)


class VoiceStudioGroupTests(unittest.TestCase):
    def test_apply_delegates_to_host_and_converts_save_error(self):
        app = make_app(tts_backend="voicestudio")
        apply = settings_voz.GROUPS["voicestudio"][1]
        with mock.patch.object(voicestudio_host, "apply", return_value=True) as host_apply:
            message = apply(app, {"base_url": "http://127.0.0.1:3900"}, False)
        host_apply.assert_called_once_with(app, "voicestudio", {"base_url": "http://127.0.0.1:3900"})
        self.assertEqual(message, "Configuração do VoiceStudio salva.")
        with mock.patch.object(voicestudio_host, "apply",
                               side_effect=voicestudio_host.VoicePreferencesSaveError("x")):
            with self.assertRaises(ValueError) as caught:
                apply(app, {}, False)
        self.assertEqual(str(caught.exception), settings_voz.SAVE_MSG)


class RegistryTests(unittest.TestCase):
    def test_registry_keys_match_schema(self):
        self.assertEqual(set(settings_voz.OPTIONS), {"device", "output_device", "language",
                                                     "tts_backend", "speak_enabled", "voice_volume",
                                                     "piper_voice", "live_voice"})
        for key in settings_voz.OPTIONS:
            self.assertIsNotNone(settings_schema.option(key), key)
        self.assertEqual(set(settings_voz.ACTIONS), {"devices_refresh", "voice_test", "mic_test"})


class OutputSwitchAndTextTests(unittest.TestCase):
    def setUp(self):
        reset_cache()
        set_cache()

    def test_trocar_alto_falante_fecha_tocador(self):
        worker = mock.Mock()
        app = make_app(_selected_speech=worker)
        settings_voz.OPTIONS["output_device"][1](app, 5)
        worker.close.assert_called_once_with()
        self.assertIsNone(app._selected_speech)

    def test_textos_da_tela_novos(self):
        source = (Path(__file__).resolve().parent.parent / "settings_voz.js").read_text(encoding="utf-8")
        self.assertIn("Vale em todos os modos. Se o salvo sumir, aparece como indisponível.", source)
        self.assertIn("De 0 (mudo) a 1 (máximo). Vale em todos os modos.", source)
        self.assertIn("Piper fala no computador, sem internet. Antônio manda o texto das respostas à "
                      "Microsoft e vale nas conversas por texto; no modo local, fala o Piper. "
                      "VoiceStudio usa o serviço configurado abaixo.", source)
        self.assertIn("[['piper', 'Piper (no computador)'], ['antonio', 'Antônio (internet, Microsoft)'], "
                      "['voicestudio', 'VoiceStudio']]", source)
        self.assertNotIn("Voz do modo Econômico", source)
        self.assertNotIn("economic_voice", source)


if __name__ == "__main__":
    unittest.main()
