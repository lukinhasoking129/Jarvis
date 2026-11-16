"""Actual App/Tk configuration and captured runtime; no models, server or audio."""
import copy
import json
import threading
import unittest
from unittest.mock import Mock, patch

from tests import test_advanced_app_startup as fixtures
import voicestudio_host as host_api

CONFIG = dict(host_api.DEFAULT_CONFIG, profile_id="authorized-profile")


class VoiceStudioHostTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.AdvancedAppStartupTests()

    def test_default_remains_optional_and_without_voice_disables_tts(self):
        with self.fixture.host() as h, patch('voice_integration.discover_piper_voices', return_value=()):
            self.assertEqual(h.app.tts_backend, "piper")
            self.assertEqual(h.app.voicestudio_config, host_api.DEFAULT_CONFIG)
            runtime = self.fixture.start(h)
            self.assertIsNotNone(runtime)
            self.assertIsNone(runtime.config.tts_id)  # no installed Piper in fixture

    def test_saved_explicit_profile_reaches_real_pipeline_without_piper_voice(self):
        with self.fixture.host(audio={"tts_backend": "voicestudio", "voicestudio": CONFIG}) as h:
            runtime = self.fixture.start(h)
            self.assertEqual(runtime.config.tts_id, "tts:voicestudio")
            self.assertEqual(runtime.config.tts_config["profile_id"], CONFIG["profile_id"])
            self.assertEqual(runtime.config.tts_config["base_url"], "http://127.0.0.1:3900")
            self.assertEqual(runtime.config.llm_id, "llm:ollama")
            self.assertNotIn("api_key", runtime.config.tts_config)

    def test_disabled_speech_never_builds_voicestudio_provider(self):
        with self.fixture.host(audio={"tts_backend": "voicestudio", "voicestudio": CONFIG}) as h:
            h.app.speak_enabled.set(False)
            runtime = self.fixture.start(h)
            self.assertIsNone(runtime.config.tts_id)
            self.assertEqual(runtime.config.tts_config, {})

    def test_invalid_saved_profile_never_silently_falls_back(self):
        with self.fixture.host(audio={"tts_backend": "voicestudio", "voicestudio": {"profile_id": ""}}) as h:
            self.assertEqual(h.app.tts_backend, "voicestudio")
            self.assertTrue(h.app.tts_config_error)
            self.assertIsNone(self.fixture.start(h))
            self.assertIn("voz inválido", h.app.status.get())

    def test_apply_persists_nonsecret_selection_and_piper_switch_back(self):
        with self.fixture.host() as h:
            config = dict(CONFIG, api_key_env="VOICE_TOKEN")
            self.assertIs(h.app.apply_tts_preferences("voicestudio", config), True)
            config["profile_id"] = "mutated-caller"
            saved = json.loads((h.folder / "audio.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["tts_backend"], "voicestudio")
            self.assertEqual(saved["voicestudio"]["profile_id"], "authorized-profile")
            self.assertEqual(saved["voicestudio"]["api_key_env"], "VOICE_TOKEN")
            self.assertIs(h.app.apply_tts_preferences("piper", host_api.DEFAULT_CONFIG), True)
            self.assertEqual(h.app.tts_backend, "piper")

    def test_busy_and_wrong_thread_refused_before_save(self):
        with self.fixture.host() as h:
            with patch.object(h.app, "save_audio_preferences") as save:
                for name in ("busy", "_pipeline_running", "_pipeline_working", "live_active", "recording", "request_inflight"):
                    with self.subTest(name=name):
                        setattr(h.app, name, True)
                        with self.assertRaises(ValueError):
                            h.app.apply_tts_preferences("voicestudio", CONFIG)
                        setattr(h.app, name, False)
                errors = []
                def worker():
                    try:
                        h.app.apply_tts_preferences("voicestudio", CONFIG)
                    except ValueError as exc:
                        errors.append(str(exc))
                thread = threading.Thread(target=worker)
                thread.start(); thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertEqual(len(errors), 1)
                save.assert_not_called()

    def test_save_failure_rolls_back_and_invalid_endpoint_does_not_write(self):
        with self.fixture.host() as h:
            previous = copy.deepcopy((h.app.tts_backend, h.app.voicestudio_config))
            with patch.object(h.app, "save_audio_preferences", return_value=False):
                with self.assertRaises(OSError):
                    h.app.apply_tts_preferences("voicestudio", CONFIG)
            self.assertEqual((h.app.tts_backend, h.app.voicestudio_config), previous)
            with patch.object(h.app, "save_audio_preferences") as save:
                with self.assertRaises(ValueError):
                    h.app.apply_tts_preferences("voicestudio", dict(CONFIG, base_url="https://example.com"))
                save.assert_not_called()

    def test_owner_dialog_reuses_same_window_and_form_does_not_apply(self):
        with self.fixture.host() as h:
            with patch.object(h.app, "apply_tts_preferences") as apply:
                first = h.app.configure_tts()
                self.assertIs(h.app.configure_tts(), first)
                h.root.update()
                apply.assert_not_called()
                first.destroy()
                self.assertIsNone(h.app._voicestudio_dialog)

    def test_actual_form_reports_open_pipeline_then_saves_after_stop(self):
        with self.fixture.host() as h, patch('voicestudio_ui.messagebox.showerror') as error:
            view = h.app.configure_tts()._voicestudio_controller
            h.root.update()  # Real user input happens after initial layout callbacks.
            view.backend.set('voicestudio')
            view.fields['profile_id'].set(CONFIG['profile_id'])
            # A running session is unsafe to reconfigure, even between turns.
            h.app._pipeline_running = True
            view.save()
            self.assertIn('pipeline de voz ainda está aberto', error.call_args.args[1])
            self.assertFalse((h.folder / 'audio.json').exists())
            self.assertEqual(h.app.tts_backend, 'piper')
            self.assertFalse(view.closed)
            h.app._pipeline_running = False
            view.save()
            self.assertTrue(view.closed)
            saved = json.loads((h.folder / 'audio.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['voicestudio']['profile_id'], CONFIG['profile_id'])

    def test_actual_form_invalid_field_and_disk_failure_are_specific_and_safe(self):
        with self.fixture.host() as h, patch('voicestudio_ui.messagebox.showerror') as error:
            view = h.app.configure_tts()._voicestudio_controller
            h.root.update()  # Real user input happens after initial layout callbacks.
            view.backend.set('voicestudio')
            view.fields['profile_id'].set('"private-profile"')
            view.save()
            self.assertIn('somente o ID', error.call_args.args[1])
            self.assertNotIn('private-profile', error.call_args.args[1])
            self.assertEqual(view.entries['profile_id'].index('sel.first'), 0)
            view.fields['profile_id'].set(CONFIG['profile_id'])
            with patch.object(h.app, 'save_audio_preferences', side_effect=OSError('private-token')):
                view.save()
            self.assertIn('no disco', error.call_args.args[1])
            self.assertNotIn('private-token', error.call_args.args[1])
            self.assertEqual(h.app.tts_backend, 'piper')
            self.assertEqual(h.app.voicestudio_config, host_api.DEFAULT_CONFIG)
            self.assertFalse(view.closed)

    def test_app_close_with_unlaid_out_dialog_does_not_double_delete_tcl_timer(self):
        # Leave the child-owned after_idle command pending on purpose. App.close
        # must cancel delivery without deleting another widget's command twice.
        with self.fixture.host() as h:
            h.app.configure_tts()
            self.assertTrue(h.root.tk.splitlist(h.root.tk.call('after', 'info')))

    def test_registry_discovers_and_builds_exact_provider_without_http(self):
        import asyncio
        # Windows asyncio creates its own loopback self-pipe. Create the loop
        # before the fixture blocks external socket APIs, not a failed half-loop.
        with asyncio.Runner() as runner:
            runner.get_loop()
            with self.fixture.host():
                from local_providers import registry
                from local_providers.tts_voicestudio import VoiceStudioTTS
                self.assertIn('local_providers.tts_voicestudio', registry._MODULES['tts'])
                fingerprint = registry._fingerprint_module('local_providers.tts_voicestudio')
                self.assertTrue(fingerprint.deps_ok)
                self.assertIn('tts:voicestudio', [d['id'] for d in fingerprint.decls])
                async def construct():
                    provider = await registry.build_tts('tts:voicestudio', CONFIG)
                    self.assertIsInstance(provider, VoiceStudioTTS)
                    self.assertFalse(provider._warmed)
                    await provider.shutdown()
                runner.run(construct())

    def test_selection_uses_original_piper_config(self):
        app = Mock(tts_backend="piper", tts_config_error="")
        app.speak_enabled.get.return_value = True
        voice = Mock()
        voice.tts_config.return_value = {"model_path": "local-fixture.onnx"}
        self.assertEqual(host_api.pipeline_selection(app, voice),
                         ("tts:piper", {"model_path": "local-fixture.onnx"}))


if __name__ == "__main__":
    unittest.main()
