"""Offline host tuning contracts: no App construction, models, network or Tk root."""
import ast
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import advanced_controls as controls
from model_profiles import validate_profile


class Value:
    def __init__(self, value="", **_kwargs):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


RESOURCE_SETTINGS = {
    "num_ctx": 8192, "num_thread": 3, "num_gpu": 0, "max_tokens": 192,
    "temperature": 0.2, "top_p": 0.9, "timeout": 180.0, "keep_alive": "10m",
}


class SpeedHostTests(unittest.TestCase):
    def panel(self, selected=None):
        panel = controls.AdvancedControlsPanel.__new__(controls.AdvancedControlsPanel)
        panel.app = SimpleNamespace(apply_model_profile=Mock(return_value={"saved": True}))
        if selected is not None:
            panel.app.model_profile = deepcopy(selected)
        panel.notice = Mock()
        panel._confirm = Mock(return_value=True)
        panel._var = lambda value="", **kwargs: Value(value, **kwargs)
        panel._label = Mock()
        # Exercise real profile initialization without creating any Tk object.
        with patch.object(controls.ttk, "Label"), patch.object(controls.ttk, "Entry"), \
                patch.object(controls.ttk, "Combobox"), patch.object(controls.ttk, "Checkbutton"), \
                patch.object(controls.ttk, "Button"):
            panel._profile_tab(Mock())
        return panel

    @staticmethod
    def selected(**updates):
        return validate_profile({"preset": "ollama", "model": "fixture:7b",
                                 **RESOURCE_SETTINGS, **updates})

    def test_startup_warmup_hook_has_no_calls_or_attribute_access(self):
        # Loading assistente imports has data-directory side effects: compile only
        # the exact production hook from the source AST, never import App.
        source = Path(__file__).resolve().parents[1] / "assistente.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        app = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "App")
        method = next(node for node in app.body if isinstance(node, ast.FunctionDef)
                      and node.name == "_start_background_warmup")
        self.assertFalse(any(isinstance(node, (ast.Call, ast.Import, ast.ImportFrom, ast.Attribute))
                             for node in ast.walk(method)))
        namespace = {}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        self.assertIsNone(namespace[method.name](object()))

    def test_model_dialog_initializes_from_selected_validated_profile(self):
        selected = self.selected(api_key_env="FIXTURE_KEY")
        panel = self.panel(selected)
        for field in ("preset", "model", "url", "env", "native", "cloud"):
            key = {"url": "base_url", "env": "api_key_env", "native": "native_api",
                   "cloud": "allow_cloud"}.get(field, field)
            self.assertEqual(getattr(panel, "profile_" + field).get(), selected[key])
        panel.app.apply_model_profile.assert_not_called()
        panel._confirm.assert_not_called()

    def test_saving_model_change_preserves_every_resource_setting(self):
        original = self.selected()
        panel = self.panel(original)
        panel.profile_model.set("fixture:3b")
        panel.save_model_profile()
        saved = panel.app.apply_model_profile.call_args.args[0]
        self.assertEqual(saved["model"], "fixture:3b")
        for key, value in RESOURCE_SETTINGS.items():
            self.assertEqual(saved[key], value, key)
        self.assertEqual(panel.app.model_profile, original)
        self.assertFalse(saved["trust_env"])
        self.assertFalse(saved["follow_redirects"])
        self.assertNotIn("api_key", saved)

    def test_provider_change_preserves_resources_not_old_credential_reference(self):
        panel = self.panel(self.selected(api_key_env="OLD_FIXTURE_KEY"))
        panel.profile_preset.set("openai")
        panel.profile_cloud.set(True)
        panel._preset_selected()
        self.assertFalse(panel.profile_cloud.get())
        with self.assertRaises(ValueError):
            panel.save_model_profile()
        panel.app.apply_model_profile.assert_not_called()
        panel.profile_cloud.set(True)
        panel.profile_model.set("remote-fixture")
        panel.save_model_profile()
        saved = panel.app.apply_model_profile.call_args.args[0]
        self.assertEqual(saved["api_key_env"], "OPENAI_API_KEY")
        self.assertEqual(saved["api_key_dpapi"], "")
        for key, value in RESOURCE_SETTINGS.items():
            self.assertEqual(saved[key], value, key)

    def test_cancelled_save_does_not_apply_or_mutate_profile(self):
        original = self.selected()
        panel = self.panel(original)
        panel._confirm.return_value = False
        panel.profile_model.set("fixture:3b")
        self.assertIsNone(panel.save_model_profile())
        panel.app.apply_model_profile.assert_not_called()
        self.assertEqual(panel.app.model_profile, original)

    def test_missing_profile_keeps_legacy_dialog_defaults(self):
        panel = self.panel()
        panel.profile_model.set("fixture")
        panel.save_model_profile()
        saved = panel.app.apply_model_profile.call_args.args[0]
        self.assertEqual(saved, validate_profile({"preset": "ollama", "model": "fixture"}))

    def test_invalid_existing_profile_fails_closed_before_apply(self):
        panel = self.panel(self.selected())
        panel.app.model_profile["num_ctx"] = 1
        with self.assertRaises(ValueError):
            panel.save_model_profile()
        panel._confirm.assert_not_called()
        panel.app.apply_model_profile.assert_not_called()

    def test_connection_edit_cannot_enable_environment_proxy(self):
        panel = self.panel(self.selected())
        panel.app.model_profile["trust_env"] = True
        with self.assertRaises(ValueError):
            panel.save_model_profile()
        panel.app.apply_model_profile.assert_not_called()


if __name__ == "__main__":
    unittest.main()
