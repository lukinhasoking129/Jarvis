"""Sincronização do nome do assistente sem Tk: perfil, título da janela e avisos de status.

Nada aqui grava em disco: appearance.save é substituído por mock e o perfil usa um store falso.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import appearance
import assistant_names
from personality import ProfileError

VOICE_TEXT = ("A conversa por voz em andamento continua com o nome anterior. "
              "O nome novo vale na próxima.")


class FakeStatus:
    def __init__(self):
        self.value = ""

    def set(self, value):
        self.value = value


class FakeRoot:
    def __init__(self):
        self.titles = []

    def title(self, text=None):
        if text is None:
            return self.titles[-1] if self.titles else ""
        self.titles.append(text)


class FakeProfileStore:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def save(self, profile):
        self.calls.append(dict(profile))
        if self.error is not None:
            raise self.error
        return dict(profile)


def make_app(profile_name="Jarvis", error=None, live=False, pipeline=False):
    return SimpleNamespace(
        profile={"nome": profile_name, "idioma": "português"},
        profile_store=FakeProfileStore(error),
        status=FakeStatus(),
        root=FakeRoot(),
        live_active=live,
        _pipeline_running=pipeline,
        _central_appearance=dict(appearance.DEFAULT),
        _applied_assistant_name="Jarvis",
    )


def wire_hook(app):
    # Em assistente.py, App.apply_appearance chama assistant_names.apply_to_app.
    app.apply_appearance = lambda data: assistant_names.apply_to_app(app, data)
    return app


class SyncNameTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(appearance, "_current", None)
        patcher.start()
        self.addCleanup(patcher.stop)
        save_patcher = patch("appearance.save")
        self.disk_save = save_patcher.start()
        self.addCleanup(save_patcher.stop)

    def test_apply_to_app_saves_profile_title_and_status(self):
        app = make_app()
        assistant_names.apply_to_app(app, {"name": "Sexta"})
        self.assertEqual(app.profile_store.calls[-1]["nome"], "Sexta")
        self.assertEqual(app.profile["nome"], "Sexta")
        self.assertEqual(app.root.titles[-1], "Sexta • 0.15.2")
        self.assertEqual(app.status.value, "Nome do assistente: Sexta.")

    def test_window_title_and_version(self):
        self.assertEqual(assistant_names.APP_VERSION, "0.15.2")
        self.assertEqual(assistant_names.window_title("Sexta"), "Sexta • 0.15.2")

    def test_save_oserror_keeps_name_in_memory_and_warns(self):
        app = make_app(error=OSError("disco cheio"))
        assistant_names.apply_to_app(app, {"name": "Sexta"})
        self.assertEqual(app.profile["nome"], "Sexta")
        self.assertTrue(app.status.value.startswith("Nome aplicado nesta sessão"))
        self.assertEqual(app.root.titles[-1], "Sexta • 0.15.2")

    def test_corrupt_profile_profileerror_keeps_name_and_warns(self):
        app = make_app(error=ProfileError("perfil corrompido"))
        self.assertFalse(assistant_names.sync_profile_name(app, "Sexta"))
        self.assertEqual(app.profile["nome"], "Sexta")
        self.assertTrue(app.status.value.startswith("Nome aplicado nesta sessão"))

    def test_active_live_voice_gets_exact_warning(self):
        app = make_app(live=True)
        assistant_names.apply_to_app(app, {"name": "Sexta"})
        self.assertEqual(app.status.value, VOICE_TEXT)
        self.assertTrue(assistant_names.voice_session_active(app))

    def test_active_local_pipeline_also_counts_as_voice_session(self):
        app = make_app(pipeline=True)
        assistant_names.apply_to_app(app, {"name": "Sexta"})
        self.assertEqual(app.status.value, VOICE_TEXT)

    def test_idle_app_is_not_a_voice_session(self):
        self.assertFalse(assistant_names.voice_session_active(make_app()))

    def test_same_name_does_not_call_save(self):
        app = make_app()
        assistant_names.apply_to_app(app, {"name": "Jarvis"})
        self.assertEqual(app.profile_store.calls, [])
        assistant_names.apply_to_app(app, {"name": "Sexta"})
        assistant_names.apply_to_app(app, {"name": "Sexta"})
        self.assertEqual(len(app.profile_store.calls), 1)

    def test_sync_skips_save_when_profile_already_has_name(self):
        app = make_app(profile_name="Sexta")
        self.assertTrue(assistant_names.sync_profile_name(app, "Sexta"))
        self.assertEqual(app.profile_store.calls, [])

    def test_user_label(self):
        self.assertEqual(assistant_names.user_label(""), "Você")
        self.assertEqual(assistant_names.user_label("Ana"), "Ana")


class PanelFollowTests(unittest.TestCase):
    """app_panels salva o perfil e chama follow_profile_name; não pode haver laço de gravação."""

    def setUp(self):
        patcher = patch.object(appearance, "_current", None)
        patcher.start()
        self.addCleanup(patcher.stop)
        save_patcher = patch("appearance.save")
        self.disk_save = save_patcher.start()
        self.addCleanup(save_patcher.stop)

    def test_panel_name_change_updates_appearance_once_without_loop(self):
        app = wire_hook(make_app())
        previous = app.profile["nome"]
        # Simula o que o painel faz: salva o perfil com o nome novo.
        app.profile = app.profile_store.save({**app.profile, "nome": "Sexta"})
        assistant_names.follow_profile_name(app, previous)
        self.assertEqual(appearance.assistant_name(app), "Sexta")
        self.assertEqual(len(app.profile_store.calls), 1)
        self.assertEqual(app.root.titles[-1], "Sexta • 0.15.2")

    def test_unchanged_panel_name_does_not_apply(self):
        app = make_app()
        with patch("appearance.apply") as apply:
            assistant_names.follow_profile_name(app, "Jarvis")
        apply.assert_not_called()

    def test_name_outside_appearance_limits_is_not_synced(self):
        # Perfil aceita 80 caracteres; a aparência aceita 24. Não corta nem regrava o perfil.
        long_name = "Ana Maria Silva Souza Oliveira Santos Pereira"
        app = make_app()
        app.profile = app.profile_store.save({**app.profile, "nome": long_name})
        assistant_names.follow_profile_name(app, "Jarvis")
        self.assertEqual(app.profile["nome"], long_name)
        self.assertEqual(len(app.profile_store.calls), 1)


if __name__ == "__main__":
    unittest.main()
