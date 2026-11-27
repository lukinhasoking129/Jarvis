"""Lote E, E1: a janela Tk vira recuperação.

Sem Tk de verdade: o app é um MagicMock (ou SimpleNamespace) e as janelas são substituídas
por mocks. A única porta para o Tk de Preferências com a Central aberta é o comando 'panel'.
"""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import central_web_host
import central_web_server
import desktop_surface
import settings_schema
import settings_ui

ROOT = Path(__file__).resolve().parents[1]


def _payloads():
    """Um exemplo válido por tipo de comando aceito pelo servidor (validado abaixo)."""
    action = next(name for name, (_group, takes_id) in settings_schema.ACTIONS.items() if not takes_id)
    return [
        {"type": "send", "text": "oi"},
        {"type": "draft", "text": "oi"},
        {"type": "select", "key": "n1"},
        {"type": "layout", "mode": "central"},
        {"type": "presence", "active": True},
        {"type": "conversation_mode", "mode": settings_schema.option("conversation_mode").choices[0]},
        {"type": "appearance", "name": "Vera"},
        {"type": "refresh"},
        {"type": "review"},
        {"type": "panel"},
        {"type": "listen"},
        {"type": "stop"},
        {"type": "logo_reset"},
        {"type": "wake_train"},
        {"type": "hub", "action": "open_skills"},
        {"type": "link", "source_id": 1, "target_id": 2, "label": "rel"},
        {"type": "unlink", "relation_id": 1},
        {"type": "group_update", "key": "g1", "name": "Grupo", "description": ""},
        {"type": "subgroup_create", "parent_key": "g1", "name": "Sub", "description": ""},
        {"type": "subgroup_delete", "key": "s1"},
        {"type": "node_subgroup", "node_key": "n1", "subgroup_key": "s1"},
        {"type": "node_proposal_approve", "proposal_id": 1, "action": "wait"},
        {"type": "settings_view", "open": False},
        {"type": "settings_set", "key": "desktop_shortcut", "value": False},
        {"type": "settings_group", "group": "connection", "values": {}},
        {"type": "settings_action", "action": action},
    ]


def _fake_app():
    app = MagicMock(name="app")
    app._central_send_result = {"sequence": 0}
    app._central_message_count = 0
    app._pipeline_working = False
    app._pipeline_running = False
    app.request_inflight = False
    app.busy = False
    app._central_relation_result = {"sequence": 0}
    app._central_relations = None
    app._central_group_result = {"sequence": 0}
    app._central_groups = None
    return app


class OnlyPanelReachesTkTests(unittest.TestCase):
    def test_only_panel_opens_the_tk_controls_for_every_server_command(self):
        kinds = set()
        for payload in _payloads():
            # Valida com o próprio servidor: se o formato não for aceito, o teste falha aqui.
            command = central_web_server._command(json.dumps(payload).encode("utf-8"))
            kind = command["type"]
            kinds.add(kind)
            with self.subTest(kind=kind):
                app = _fake_app()
                with patch.object(central_web_host, "appearance"), \
                        patch.object(central_web_host, "settings_host"), \
                        patch.object(central_web_host, "snapshot", return_value={}), \
                        patch.object(settings_ui, "open_settings") as open_settings:
                    central_web_host._command(app, command)
                open_settings.assert_not_called()
                if kind == "panel":
                    app.open_desktop_controls.assert_called_once_with()
                else:
                    app.open_desktop_controls.assert_not_called()
        # Garante que a lista cobre os tipos que o servidor aceita hoje.
        self.assertTrue({"panel", "review", "hub", "settings_view", "settings_action"} <= kinds)


class ConsolidationRemovedTests(unittest.TestCase):
    def test_suspended_consolidation_text_and_methods_are_gone(self):
        source = (ROOT / "assistente.py").read_text(encoding="utf-8")
        self.assertNotIn("Consolidação suspensa", source)
        self.assertNotIn("def run_memory_consolidation", source)
        self.assertNotIn("def run_manual_memory_consolidation", source)


class RecoveryTitleTests(unittest.TestCase):
    def test_settings_window_title_uses_the_name_and_says_recovery(self):
        app = SimpleNamespace(_central_appearance={"name": "Vera"})
        title = settings_ui.window_title(app)
        self.assertEqual(title, "Configurações (recuperação) · Vera")
        self.assertIn("recuperação", title)

    def test_recovery_window_title_uses_the_name_and_says_recovery(self):
        app = SimpleNamespace(
            root=MagicMock(), status=MagicMock(), closed=False, _surface_recovery=None,
            _central_appearance={"name": "Vera"},
            configure_web_mode=MagicMock(), open_desktop_controls=MagicMock(),
            exit_app=MagicMock(), hide_window=MagicMock())
        with patch.object(desktop_surface, "tk") as tk, \
                patch.object(desktop_surface, "ttk"), \
                patch.object(desktop_surface, "install_theme"):
            desktop_surface.show_recovery(app)
        title = tk.Toplevel.return_value.title.call_args[0][0]
        self.assertEqual(title, "Vera · recuperação")


if __name__ == "__main__":
    unittest.main()
