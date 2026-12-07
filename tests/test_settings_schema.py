"""Testes do esquema das Configuracoes (settings_schema.py).

O esquema e so dados e validacao. Os testes de ligacao com o codigo usam um app falso
(como em test_settings_fase1.py) e assistente.DATA_DIR trocado por uma pasta temporaria.
"""
import json
import math
import pathlib
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import assistente
import live_audio
import model_profiles
import night_study
import personality
import providers
import settings_schema as s

ROOT = pathlib.Path(__file__).resolve().parent.parent


class Var:
    """Imita tk.BooleanVar/StringVar/DoubleVar: get() e set()."""

    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


def make_app(**overrides):
    state = dict(
        audio_preference=None, output_preference=None, language_preference="pt-BR",
        tts_backend="piper", voicestudio_config={}, live_voice="Puck",
        silence_seconds=Var(1.2), live_screen_enabled=Var(False),
        local_actions_enabled=Var(True), action_confirmations_enabled=Var(True),
        wake_word_enabled=Var(False), memory_enabled=Var(True), semantic_ui_enabled=Var(False),
        resident_enabled=Var(False), local_wake_enabled=Var(False), always_on_top=Var(False),
        panel_on_top=Var(True), compact_on_top=Var(True), motion_preference=Var("sistema"),
        compact_mode=Var(False), vision_scope=Var("main"), private_windows=Var(""),
        autonomous_mode=Var(False), notifications_enabled=Var(True),
        busy=False,
    )
    state.update(overrides)
    app = types.SimpleNamespace(**state)
    if "save_audio_preferences" not in overrides:
        app.save_audio_preferences = lambda: assistente.App.save_audio_preferences(app)
    return app


HANDLERS_NAO_VAZIOS = {
    "actions_enabled", "always_on_top", "autonomous_mode", "compact_on_top",
    "confirmations_enabled", "local_wake_enabled", "memory_enabled", "motion", "notifications_enabled",
    "panel_on_top", "private_windows", "resident_enabled", "screen_enabled",
    "semantic_enabled", "silence_seconds", "startup_enabled", "vision_scope",
    "wake_word_enabled", "web_research_enabled",
}

TEXTO_SCREEN = ("Compartilhar a tela no Gemini Live? Imagens da tela serão enviadas ao Google "
                "durante a conversa ao vivo.")
TEXTO_ACTIONS = ("Permitir controle local de aplicativos? O assistente poderá abrir programas "
                 "e executar ações no computador quando você pedir.")
TEXTO_AUTONOMOUS = ("Ligar a autonomia local? No pipeline local, o assistente poderá pesquisar "
                    "na web sem pedir confirmação a cada vez.")
TEXTO_CONFIRMATIONS = ("Desligar as confirmações? O assistente poderá mudar coisas no computador "
                       "sem perguntar antes.")
TEXTO_LOCAL_WAKE = ("Ligar a ativação pela voz? O microfone fica ouvindo o tempo todo, só no "
                    "computador, para reconhecer o nome.")


class CoherenceTests(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(len(s.OPTIONS), 31)
        self.assertEqual(len(s.GROUPS), 6)
        self.assertEqual(len(s.ACTIONS), 20)

    def test_every_option_has_valid_enums_and_label(self):
        for o in s.OPTIONS:
            with self.subTest(key=o.key):
                self.assertIn(o.section, s.SECTIONS)
                self.assertIn(o.kind, s.KINDS)
                self.assertIn(o.applies, s.APPLIES)
                self.assertIn(o.store, s.STORES)
                self.assertTrue(1 <= len(o.label) <= 80)

    def test_handler_rules(self):
        for o in s.OPTIONS:
            with self.subTest(key=o.key):
                self.assertIn(o.handler, ("", "app", "startup"))
                if o.handler == "app":
                    self.assertTrue(o.attr)

    def test_handlers_filled_are_exactly_the_expected_eighteen(self):
        com_handler = {o.key for o in s.OPTIONS if o.handler}
        self.assertEqual(com_handler, HANDLERS_NAO_VAZIOS)
        self.assertEqual(len(com_handler), 19)

    def test_shortcut_options(self):
        for chave in ("desktop_shortcut", "start_menu_shortcut"):
            with self.subTest(key=chave):
                o = s.option(chave)
                self.assertEqual((o.section, o.kind, o.store, o.applies, o.handler),
                                 ("sistema", "bool", "atalhos", "agora", ""))

    def test_motion_option(self):
        o = s.option("motion")
        self.assertIsNotNone(o)
        self.assertEqual(o.section, "aparencia")
        self.assertEqual(o.kind, "choice")
        self.assertEqual(o.choices, ("sistema", "reduzido", "normal"))
        self.assertEqual(o.store, "audio.json")
        self.assertEqual(o.applies, "agora")
        self.assertEqual(o.handler, "app")
        self.assertEqual(o.attr, "motion_preference")

    def test_panel_and_compact_on_top_options(self):
        for chave in ("panel_on_top", "compact_on_top"):
            with self.subTest(key=chave):
                o = s.option(chave)
                self.assertIsNotNone(o)
                self.assertEqual(o.section, "sistema")
                self.assertEqual(o.kind, "bool")
                self.assertEqual(o.store, "audio.json")
                self.assertEqual(o.applies, "agora")
                self.assertEqual(o.handler, "app")
                self.assertEqual(o.attr, chave)
                self.assertFalse(o.effect)
                self.assertFalse(o.confirm)

    def test_confirm_only_with_confirm_on(self):
        for o in s.OPTIONS:
            with self.subTest(key=o.key):
                if o.confirm:
                    self.assertTrue(o.confirm_on)
                if o.confirm_on:
                    self.assertTrue(o.confirm)

    def test_kind_constraints(self):
        for o in s.OPTIONS:
            with self.subTest(key=o.key):
                if o.kind == "choice":
                    self.assertTrue(o.choices)
                if o.kind in ("number", "integer"):
                    self.assertIsNotNone(o.minimum)
                    self.assertIsNotNone(o.maximum)
                if o.kind == "text":
                    self.assertGreater(o.max_length, 0)

    def test_keys_unique_and_not_group_names(self):
        keys = [o.key for o in s.OPTIONS]
        self.assertEqual(len(keys), len(set(keys)))
        nomes_de_grupo = {g.name for g in s.GROUPS}
        self.assertFalse(set(keys) & nomes_de_grupo)

    def test_groups_are_coherent(self):
        names = [g.name for g in s.GROUPS]
        self.assertEqual(len(names), len(set(names)))
        for g in s.GROUPS:
            with self.subTest(group=g.name):
                self.assertIn(g.section, s.SECTIONS)
                self.assertIn(g.applies, s.APPLIES)
                field_names = [f.name for f in g.fields]
                self.assertEqual(len(field_names), len(set(field_names)))
                for f in g.fields:
                    self.assertIn(f.kind, s.KINDS)
                    if f.kind == "text":
                        self.assertGreater(f.max_length, 0)
                    if f.kind == "choice":
                        self.assertTrue(f.choices)
                if g.confirm_field:
                    self.assertIn(g.confirm_field, field_names)

    def test_actions(self):
        self.assertEqual(set(s.ACTIONS), {
            "pipeline_test", "pick_credentials", "google_connect", "google_client_replace", "google_disconnect",
            "devices_refresh", "mic_test", "voice_test", "pick_knowledge_root", "reindex",
            "remove_knowledge_root", "continuity_restore", "continuity_delete",
            "pick_file_root", "open_data_folder", "personality_reset", "weather_city_search",
            "weather_city_choose", "test_search", "saved_key_delete"})
        com_id = {k for k, (_, leva_id) in s.ACTIONS.items() if leva_id}
        self.assertEqual(com_id, {"google_connect", "remove_knowledge_root", "continuity_restore",
                                  "continuity_delete", "weather_city_search",
                                  "weather_city_choose", "test_search"})
        for nome, (secao, _) in s.ACTIONS.items():
            with self.subTest(action=nome):
                self.assertIn(secao, s.SECTIONS)

    def test_lookup_helpers(self):
        self.assertIsNotNone(s.option("screen_enabled"))
        self.assertIsNone(s.option("nao_existe"))
        self.assertIsNotNone(s.group("connection"))
        self.assertIsNone(s.group("nao_existe"))

    def test_confirmation_texts_match_assistente(self):
        self.assertEqual(s.option("screen_enabled").confirm, TEXTO_SCREEN)
        self.assertEqual(s.option("actions_enabled").confirm, TEXTO_ACTIONS)
        self.assertEqual(s.option("autonomous_mode").confirm, TEXTO_AUTONOMOUS)
        self.assertEqual(s.option("confirmations_enabled").confirm, TEXTO_CONFIRMATIONS)
        self.assertEqual(s.option("local_wake_enabled").confirm, TEXTO_LOCAL_WAKE)

    def test_module_has_no_tkinter(self):
        texto = (ROOT / "settings_schema.py").read_text(encoding="utf-8")
        self.assertNotIn("tkinter", texto)


class CodeLinkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        patcher = mock.patch("assistente.DATA_DIR", self.data_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_every_key_saved_by_save_audio_preferences_is_an_option(self):
        app = make_app()
        self.assertTrue(assistente.App.save_audio_preferences(app))
        gravadas = json.loads((self.data_dir / "audio.json").read_text(encoding="utf-8"))
        excluidas = {"compact_mode", "vision_scope_v2", "voicestudio"}
        for chave in gravadas:
            if chave in excluidas:
                continue
            with self.subTest(key=chave):
                self.assertIsNotNone(s.option(chave), chave)

    def test_live_voice_choices_match_live_audio(self):
        self.assertEqual(s.option("live_voice").choices,
                         tuple(live_audio.LIVE_VOICES.values()))

    def test_conversation_mode_matches_screen_labels(self):
        opcao = s.option("conversation_mode")
        self.assertEqual(opcao.choices, ("economico", "ao_vivo", "local"))
        self.assertEqual(len(opcao.choices), len(assistente.CONVERSATION_MODES))
        rotulos = assistente.CONVERSATION_MODES
        self.assertTrue(rotulos[0].startswith("Econômico"))
        self.assertTrue(rotulos[1].startswith("Natural ao vivo"))
        self.assertTrue(rotulos[2].startswith("Pipeline local"))

    def test_model_profile_presets_match_model_profiles(self):
        campo = next(f for f in s.group("model_profile").fields if f.name == "preset")
        self.assertEqual(campo.choices, tuple(model_profiles._PRESETS))

    def test_connection_mode_matches_providers(self):
        campo = next(f for f in s.group("connection").fields if f.name == "mode")
        self.assertEqual(campo.choices, tuple(providers.PROVIDERS.values()))

    def test_night_study_limits_match_study_config(self):
        campos = {f.name: f for f in s.group("night_study").fields}
        for nome in ("max_minutes", "max_documents", "max_pending", "max_db_mb"):
            with self.subTest(field=nome):
                limite = night_study.StudyConfig._LIMITS[nome]
                self.assertEqual((campos[nome].minimum, campos[nome].maximum), limite)

    def test_personality_max_lengths_match_profile_limits(self):
        campos = {f.name: f for f in s.group("personality").fields}
        for nome in ("idioma", "tom", "detalhe", "diretrizes", "finalidade"):
            with self.subTest(field=nome):
                self.assertEqual(campos[nome].max_length, personality.FIELD_LIMITS[nome])


class CheckValueTests(unittest.TestCase):
    def test_bool_accepts_only_real_bool(self):
        self.assertIs(s.check_value(s.option("memory_enabled"), True), True)
        for ruim in (1, "true", None):
            with self.subTest(value=ruim):
                with self.assertRaises(ValueError):
                    s.check_value(s.option("memory_enabled"), ruim)

    def test_number_rejects_bool_nan_inf_and_out_of_range(self):
        silencio = s.option("silence_seconds")
        for ruim in (True, float("nan"), float("inf"), -float("inf"), 0.1, 3.0, "1.2"):
            with self.subTest(value=ruim):
                with self.assertRaises(ValueError):
                    s.check_value(silencio, ruim)

    def test_number_rounds_to_decimals_and_returns_float(self):
        silencio = s.option("silence_seconds")
        valor = s.check_value(silencio, 1.44)
        self.assertEqual(valor, 1.4)
        self.assertIsInstance(valor, float)
        self.assertIsInstance(s.check_value(silencio, 2), float)

    def test_integer_rejects_bool_float_and_out_of_range(self):
        microfone = s.option("device")
        self.assertEqual(s.check_value(microfone, -1), -1)
        for ruim in (True, 1.0, 1000, -2, "1"):
            with self.subTest(value=ruim):
                with self.assertRaises(ValueError):
                    s.check_value(microfone, ruim)

    def test_tts_backend_accepts_antonio_and_rejects_unknown_engine(self):
        opcao = s.option("tts_backend")
        for valor in ("piper", "antonio", "voicestudio"):
            self.assertEqual(s.check_value(opcao, valor), valor)
        with self.assertRaises(ValueError):
            s.check_value(opcao, "nuvem")

    def test_choice_rejects_value_outside_list(self):
        opcao = s.option("vision_scope")
        self.assertEqual(s.check_value(opcao, "all"), "all")
        with self.assertRaises(ValueError):
            s.check_value(opcao, "tudo")
        with self.assertRaises(ValueError):
            s.check_value(opcao, 1)

    def test_text_rejects_too_long_and_control_characters(self):
        idioma = s.option("language")  # max 16, sem multiline
        self.assertEqual(s.check_value(idioma, "pt-BR"), "pt-BR")
        with self.assertRaises(ValueError):
            s.check_value(idioma, "x" * 17)
        for ruim in ("pt\x00BR", "pt\nBR", "pt\tBR"):
            with self.subTest(value=repr(ruim)):
                with self.assertRaises(ValueError):
                    s.check_value(idioma, ruim)

    def test_text_newline_allowed_only_when_multiline(self):
        diretrizes = next(f for f in s.group("personality").fields if f.name == "diretrizes")
        self.assertTrue(diretrizes.multiline)
        self.assertEqual(s.check_value(diretrizes, "linha 1\nlinha 2"), "linha 1\nlinha 2")
        self.assertEqual(s.check_value(diretrizes, "com\ttab"), "com\ttab")
        with self.assertRaises(ValueError):
            s.check_value(diretrizes, "bad\x07")

    def test_text_rejects_unencodable_utf8(self):
        idioma = s.option("language")
        with self.assertRaises(ValueError):
            s.check_value(idioma, "\ud800")

    def test_pattern_rejects_value_that_does_not_fit(self):
        api_env = next(f for f in s.group("model_profile").fields if f.name == "api_key_env")
        self.assertEqual(s.check_value(api_env, "OPENAI_API_KEY"), "OPENAI_API_KEY")
        for ruim in ("1ABC", "COM ESPACO", "x" * 129):
            with self.subTest(value=ruim):
                with self.assertRaises(ValueError):
                    s.check_value(api_env, ruim)

    def test_empty_text_refused_when_required_and_accepted_when_optional(self):
        idioma = s.option("language")
        self.assertTrue(idioma.required)
        with self.assertRaises(ValueError):
            s.check_value(idioma, "")
        privadas = s.option("private_windows")
        self.assertFalse(privadas.required)
        self.assertEqual(s.check_value(privadas, ""), "")

    def test_error_message_never_echoes_value(self):
        api_key = next(f for f in s.group("connection").fields if f.name == "api_key")
        segredo = "SEGREDO-" + "x" * 600
        with self.assertRaises(ValueError) as contexto:
            s.check_value(api_key, segredo)
        self.assertNotIn("SEGREDO", str(contexto.exception))
        self.assertNotIn("x" * 20, str(contexto.exception))


class CheckGroupTests(unittest.TestCase):
    def test_unknown_group_refused(self):
        with self.assertRaises(ValueError):
            s.check_group("nao_existe", {})

    def test_non_dict_refused(self):
        with self.assertRaises(ValueError):
            s.check_group("weather_city", [("local_name", "x")])

    def test_unknown_field_refused(self):
        with self.assertRaises(ValueError):
            s.check_group("weather_city", {"local_name": "Sao Paulo", "latitude": -23.5,
                                           "longitude": -46.6, "extra": 1})

    def test_missing_required_field_refused(self):
        with self.assertRaises(ValueError):
            s.check_group("weather_city", {"local_name": "Sao Paulo", "latitude": -23.5})

    def test_missing_optional_field_accepted(self):
        valores = {"mode": "gemini"}
        normalizado = s.check_group("connection", valores)
        self.assertEqual(normalizado, {"mode": "gemini"})

    def test_returns_new_dict_with_normalized_values(self):
        entrada = {"local_name": "Sao Paulo", "latitude": -23.5, "longitude": -46.6}
        saida = s.check_group("weather_city", entrada)
        self.assertIsNot(saida, entrada)
        self.assertEqual(saida["latitude"], -23.5)
        self.assertEqual(saida["local_name"], "Sao Paulo")

    def test_invalid_field_value_propagates_as_value_error(self):
        with self.assertRaises(ValueError):
            s.check_group("weather_city", {"local_name": "x", "latitude": 95.0,
                                           "longitude": 0.0})


if __name__ == "__main__":
    unittest.main()
