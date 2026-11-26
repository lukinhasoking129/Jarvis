"""B5b: ligação dos comandos settings_* e do bloco 'settings' do snapshot ao host da Central. Sem Tk."""
import inspect
import json
import types
import unittest
from unittest import mock

import central_web_host
import settings_host


def make_app():
    app = types.SimpleNamespace()
    app._central_server = mock.Mock()
    settings_host.initialize(app)
    return app


FALLBACK = {"rev": 0, "open": False,
            "result": {"sequence": 0, "key": "", "ok": False, "needs_confirmation": False,
                       "message": "Configurações indisponíveis no momento."}}


class SettingsCommandTests(unittest.TestCase):
    def setUp(self):
        self.app = make_app()
        self.server = self.app._central_server
        patcher = mock.patch.object(central_web_host, "snapshot", return_value={"ok": 1})
        self.snapshot = patcher.start()
        self.addCleanup(patcher.stop)

    def run_with_host(self, host_name, command):
        with mock.patch.object(settings_host, host_name) as host_fn:
            central_web_host._command(self.app, command)
        return host_fn

    def test_settings_view_uses_given_section_and_publishes(self):
        host_fn = self.run_with_host("view", {"type": "settings_view", "open": True, "section": "voz"})
        host_fn.assert_called_once_with(self.app, True, "voz")
        self.server.publish.assert_called_once_with({"ok": 1})

    def test_settings_view_keeps_current_section_when_missing(self):
        self.app._settings_state["section"] = "voz"
        host_fn = self.run_with_host("view", {"type": "settings_view", "open": False})
        host_fn.assert_called_once_with(self.app, False, "voz")
        self.server.publish.assert_called_once_with({"ok": 1})

    def test_settings_set_passes_confirmed_false_when_missing(self):
        host_fn = self.run_with_host("set_value", {"type": "settings_set", "key": "k", "value": 1})
        host_fn.assert_called_once_with(self.app, "k", 1, False)
        self.server.publish.assert_called_once_with({"ok": 1})

    def test_settings_set_passes_confirmed_true_when_present(self):
        host_fn = self.run_with_host("set_value", {"type": "settings_set", "key": "k", "value": 1,
                                                   "confirmed": True})
        host_fn.assert_called_once_with(self.app, "k", 1, True)
        self.server.publish.assert_called_once_with({"ok": 1})

    def test_settings_group_passes_values_and_confirmed(self):
        host_fn = self.run_with_host("apply_group", {"type": "settings_group", "group": "g",
                                                     "values": {"a": 1}})
        host_fn.assert_called_once_with(self.app, "g", {"a": 1}, False)
        self.server.publish.assert_called_once_with({"ok": 1})

        host_fn = self.run_with_host("apply_group", {"type": "settings_group", "group": "g",
                                                     "values": {"a": 1}, "confirmed": True})
        host_fn.assert_called_once_with(self.app, "g", {"a": 1}, True)

    def test_settings_action_passes_id_none_when_missing(self):
        host_fn = self.run_with_host("run_action", {"type": "settings_action", "action": "a"})
        host_fn.assert_called_once_with(self.app, "a", None, False)
        self.server.publish.assert_called_once_with({"ok": 1})

    def test_settings_action_passes_id_when_present(self):
        host_fn = self.run_with_host("run_action", {"type": "settings_action", "action": "a",
                                                    "id": "x"})
        host_fn.assert_called_once_with(self.app, "a", "x", False)
        self.server.publish.assert_called_once_with({"ok": 1})

        host_fn = self.run_with_host("run_action", {"type": "settings_action", "action": "a",
                                                    "id": "x", "confirmed": True})
        host_fn.assert_called_once_with(self.app, "a", "x", True)

    def test_commands_run_without_server(self):
        self.app._central_server = None
        host_fn = self.run_with_host("view", {"type": "settings_view", "open": True, "section": "voz"})
        host_fn.assert_called_once_with(self.app, True, "voz")
        self.snapshot.assert_not_called()


class SettingsBlockTests(unittest.TestCase):
    def test_closed_block_has_exact_keys(self):
        app = make_app()
        block = central_web_host._settings_block(app)
        self.assertEqual(set(block), {"rev", "open", "result"})
        self.assertFalse(block["open"])

    def test_exception_gives_fallback_without_error_text(self):
        app = make_app()
        with mock.patch.object(settings_host, "snapshot", side_effect=RuntimeError("segredo")):
            block = central_web_host._settings_block(app)
        self.assertEqual(block, FALLBACK)
        self.assertNotIn("segredo", json.dumps(block, ensure_ascii=False))


class ContractTests(unittest.TestCase):
    def test_initialize_starts_settings_host(self):
        self.assertIn("settings_host.initialize(app)", inspect.getsource(central_web_host.initialize))

    def test_snapshot_includes_settings_block(self):
        self.assertIn("result['settings'] = _settings_block(app)",
                      inspect.getsource(central_web_host.snapshot))


if __name__ == "__main__":
    unittest.main()
