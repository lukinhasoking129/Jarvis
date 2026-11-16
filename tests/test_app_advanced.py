"""Host-only adapters use temporary data; never models/network/real credentials."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import warnings

import app_advanced as advanced
from model_profiles import validate_profile
from skill_plugins import SkillPluginError


class AdvancedHostTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.data = self.base / "data"
        self.data.mkdir()
        self.files = self.base / "files"
        self.files.mkdir()
        self.app = SimpleNamespace(data_dir=self.data, busy=False, _pipeline_running=False,
                                   live_active=False, _get_pipeline_tools=Mock(return_value=[]))
        advanced.initialize(self.app)
        self.addCleanup(lambda: self.app.undo_journal.close() if self.app.undo_journal else None)

    def plugin(self, name="trusted_example", prefix=""):
        directory = self.data / "skills"
        directory.mkdir(exist_ok=True)
        path = directory / "example.py"
        declaration = {"name": name, "description": "Synthetic trusted local plugin.", "parameters": {
            "type": "object", "properties": {}, "additionalProperties": False}}
        path.write_text(prefix + "\nTOOL = " + repr(declaration) + "\ndef handler(arguments):\n    return {'ok': True}\n", encoding="utf-8")
        return path

    def test_initialize_default_has_no_discovery_journal_credentials_or_new_directories(self):
        app = self.app
        self.assertEqual(app.model_profile["model"], "qwen2.5:7b")
        self.assertEqual(app.model_profile["preset"], "ollama")
        self.assertIsNone(app.undo_journal)
        self.assertEqual(app.skill_plugins.max_files, 8)
        self.assertEqual(app.skill_plugins.declarations(), [])
        self.assertEqual(list(self.data.iterdir()), [])
        self.assertFalse((self.base / "dataUndo").exists())
        self.assertEqual(advanced.runtime_llm_config(app)[0], "llm:ollama")

    def test_initialize_reads_saved_nonsecret_selection_without_resolving_env(self):
        profile = validate_profile({"preset": "openai", "model": "chosen-model", "allow_cloud": True})
        (self.data / "modelo.json").write_text(json.dumps(profile), encoding="utf-8")
        with patch.dict(os.environ, {}, clear=True):
            advanced.initialize(self.app)
        self.assertEqual(self.app.model_profile, profile)
        self.assertEqual(self.app.model_profile_error, "")
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "Variável"):
            advanced.runtime_llm_config(self.app)
        self.assertIsNone(self.app.undo_journal)

    def test_invalid_or_dpapi_saved_profile_blocks_runtime_not_silent_fallback(self):
        for content in ("invalid JSON", json.dumps({"preset": "openai", "model": "x", "allow_cloud": True, "api_key_dpapi": "secret-ref"})):
            (self.data / "modelo.json").write_text(content, encoding="utf-8")
            advanced.initialize(self.app)
            self.assertTrue(self.app.model_profile_error)
            with self.assertRaises(ValueError):
                advanced.runtime_llm_config(self.app)
        advanced.apply_model_profile(self.app, {"preset": "ollama", "model": "fixed"})
        self.assertEqual(self.app.model_profile_error, "")
        self.assertEqual(advanced.runtime_llm_config(self.app)[1]["model"], "fixed")

    def test_model_profile_saves_nonsecret_only_and_runtime_resolves_env(self):
        profile = {"preset": "openai", "model": "chosen", "allow_cloud": True, "api_key_env": "TEST_MODEL_TOKEN"}
        with patch.dict(os.environ, {"TEST_MODEL_TOKEN": "synthetic-secret"}):
            advanced.apply_model_profile(self.app, profile)
            provider, config = advanced.runtime_llm_config(self.app)
        self.assertEqual(provider, "llm:openai-compatible")
        self.assertEqual(config["api_key"], "synthetic-secret")
        self.assertFalse(config["trust_env"])
        text = (self.data / "modelo.json").read_text(encoding="utf-8")
        self.assertNotIn("synthetic-secret", text)
        self.assertIn("TEST_MODEL_TOKEN", text)
        self.assertFalse((self.base / "dataUndo").exists())

    def test_cloud_consent_and_unsupported_dpapi_fail_before_save_or_assignment(self):
        before = self.app.model_profile.copy()
        for profile in ({"preset": "openai", "model": "x"},
                        {"preset": "openai", "model": "x", "allow_cloud": True, "api_key_dpapi": "separate-store"},
                        {"preset": "ollama", "model": "x", "api_key": "should-not-store"}):
            with self.assertRaises(ValueError):
                advanced.apply_model_profile(self.app, profile)
        self.assertEqual(self.app.model_profile, before)
        self.assertFalse((self.data / "modelo.json").exists())

    def test_model_save_failure_preserves_previous_selection(self):
        before = self.app.model_profile.copy()
        with patch.object(advanced, "save_profile", side_effect=OSError("disk full")), self.assertRaises(OSError):
            advanced.apply_model_profile(self.app, {"model": "replacement"})
        self.assertEqual(self.app.model_profile, before)

    def test_native_autonomous_keepalive_only_explicit_boolean(self):
        self.assertEqual(advanced.runtime_llm_config(self.app)[1]["keep_alive"], "2m")
        self.assertEqual(advanced.runtime_llm_config(self.app, autonomous=True)[1]["keep_alive"], "24h")
        self.assertEqual(self.app.model_profile["keep_alive"], "2m")
        for value in (1, "yes", None):
            with self.assertRaises(ValueError):
                advanced.runtime_llm_config(self.app, autonomous=value)

    def test_configure_file_root_lazy_private_sibling_and_setting_undo(self):
        result = advanced.configure_file_root(self.app, self.files)
        self.assertTrue(result["enabled"])
        undo = self.app.undo_journal
        self.assertEqual(undo.directory, self.base / "dataUndo")
        target = self.data / "arquivos-autorizados.json"
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["root"], str(self.files))
        self.assertTrue(json.loads(target.read_text(encoding="utf-8"))["requires_human_opt_in_each_run"])
        undo.create(self.files / "managed", "text", approved=True)
        advanced.apply_model_profile(self.app, {"model": "replacement"})
        self.assertEqual(undo.latest()["kind"], "settings")
        undo.undo(approved=True)
        self.assertFalse((self.data / "modelo.json").exists())
        # Saving the same root again should not fail a no-op write.
        advanced.configure_file_root(self.app, self.files)
        self.assertEqual(self.app.authorized_file_root, str(self.files))

    def test_startup_does_not_reenable_saved_authorized_root(self):
        advanced.configure_file_root(self.app, self.files)
        self.app.undo_journal.close()
        advanced.initialize(self.app)
        self.assertIsNone(self.app.undo_journal)
        self.assertIsNone(self.app.authorized_file_root)
        self.assertTrue((self.data / "arquivos-autorizados.json").exists())

    def test_configure_root_rejects_data_ancestors_descendants_and_missing(self):
        nested = self.data / "nested"
        nested.mkdir()
        for path in (self.data, self.base, nested, self.base / "missing", self.base / "dataUndo"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                advanced.configure_file_root(self.app, path)
        self.assertIsNone(self.app.undo_journal)
        self.assertFalse((self.data / "arquivos-autorizados.json").exists())

    def test_root_change_failure_restores_previous_root_and_does_not_widen(self):
        advanced.configure_file_root(self.app, self.files)
        other = self.base / "other"
        other.mkdir()
        original = advanced.UndoJournal
        calls = 0
        def fail_new(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError("cannot open")
            return original(*args, **kwargs)
        with patch.object(advanced, "UndoJournal", side_effect=fail_new), self.assertRaises(OSError):
            advanced.configure_file_root(self.app, other)
        self.assertEqual(self.app.authorized_file_root, str(self.files))
        self.app.undo_journal.create(self.files / "works", "yes", approved=True)
        with self.assertRaises(ValueError):
            self.app.undo_journal.create(other / "blocked", "no", approved=True)

    def test_active_states_reject_all_human_configuration_before_effects(self):
        for flag in ("busy", "_pipeline_running", "_pipeline_working", "live_active", "recording", "request_inflight"):
            setattr(self.app, flag, True)
            for function, value in ((advanced.configure_file_root, self.files),
                                    (advanced.apply_model_profile, {"model": "new"}),
                                    (advanced.approve_plugin, "example.py")):
                with self.subTest(flag=flag, function=function.__name__), self.assertRaises(ValueError):
                    function(self.app, value)
            setattr(self.app, flag, False)
        self.app.pipeline_thread = SimpleNamespace(is_alive=lambda: True)
        with self.assertRaises(ValueError):
            advanced.apply_model_profile(self.app, {"model": "new"})
        self.assertFalse((self.data / "modelo.json").exists())
        self.assertIsNone(self.app.undo_journal)

    def test_plugin_requires_prior_discovery_then_explicit_load_and_host_budget(self):
        path = self.plugin()
        with self.assertRaises(SkillPluginError):
            advanced.approve_plugin(self.app, path)
        self.assertEqual(len(self.app.skill_plugins.discover()), 1)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            result = advanced.approve_plugin(self.app, path)
        self.assertTrue(result["enabled"])
        self.assertEqual(self.app.skill_plugins.execute_tool("trusted_example", {}), {"ok": True})

    def test_plugin_budget_refuses_before_import(self):
        marker = self.base / "import-marker"
        path = self.plugin(prefix=f"from pathlib import Path\nPath({str(marker)!r}).write_text('imported')")
        self.app.skill_plugins.discover()
        declaration = {"description": "x", "parameters": {"type": "object", "properties": {}}}
        self.app._get_pipeline_tools.return_value = [{**declaration, "name": f"builtin_{n}"} for n in range(64)]
        with self.assertRaises(SkillPluginError):
            advanced.approve_plugin(self.app, path)
        self.assertFalse(marker.exists())
        self.app._get_pipeline_tools.return_value = [{**declaration, "name": "large", "description": "x" * 40000}]
        with self.assertRaises(SkillPluginError):
            advanced.approve_plugin(self.app, path)
        self.assertFalse(marker.exists())

    def test_plugin_changed_after_discovery_never_repin_or_import(self):
        path = self.plugin()
        self.app.skill_plugins.discover()
        path.write_text(path.read_text(encoding="utf-8") + "\n# changed after human review\n", encoding="utf-8")
        with self.assertRaises(SkillPluginError):
            advanced.approve_plugin(self.app, path)
        self.assertEqual(self.app.skill_plugins.declarations(), [])

    def test_all_disabled_host_names_remain_reserved(self):
        for name in ("google_gmail_send_message", "creative_delegate", "agent_delegate", "file_write", "undo_apply",
                     "propor_aprendizado", "consultar_memoria", "pesquisar_web", "abrir_aplicativo"):
            self.plugin(name=name)
            self.assertEqual(self.app.skill_plugins.discover(), [])
            self.assertTrue(self.app.skill_plugins.status()["errors"])


if __name__ == "__main__":
    unittest.main()
