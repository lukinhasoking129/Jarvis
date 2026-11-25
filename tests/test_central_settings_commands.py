"""Camada 1 dos comandos de Configurações da Central: formato, tipo, tamanho e lista fechada."""
import json
import unittest

import central_web_server


def parse(command):
    return central_web_server._command(json.dumps(command).encode("utf-8"))


class CentralSettingsCommandTests(unittest.TestCase):
    def assertAccepted(self, command):
        with self.subTest(command=command):
            self.assertEqual(command, parse(command))

    def assertRejected(self, command):
        with self.subTest(command=command):
            with self.assertRaises(ValueError):
                parse(command)

    def assertRejectedBody(self, body):
        with self.subTest(body=body):
            with self.assertRaises(ValueError):
                central_web_server._command(body)

    def test_settings_view_accepts_valid_shapes(self):
        self.assertAccepted({"type": "settings_view", "open": True, "section": "voz"})
        self.assertAccepted({"type": "settings_view", "open": False})

    def test_settings_view_rejects_bad_shapes(self):
        self.assertRejected({"type": "settings_view", "open": True, "extra": 1})
        self.assertRejected({"type": "settings_view", "open": True, "section": "desconhecida"})
        self.assertRejected({"type": "settings_view", "open": True, "section": 3})
        self.assertRejected({"type": "settings_view", "open": "true"})
        self.assertRejected({"type": "settings_view", "open": 1})
        self.assertRejected({"type": "settings_view"})
        self.assertRejected({"type": "settings_view", "section": "voz"})

    def test_settings_set_accepts_valid_values(self):
        self.assertAccepted({"type": "settings_set", "key": "screen_enabled", "value": True})
        self.assertAccepted({"type": "settings_set", "key": "silence_seconds", "value": 1.4})
        self.assertAccepted({"type": "settings_set", "key": "silence_seconds", "value": 2})
        self.assertAccepted({"type": "settings_set", "key": "private_windows", "value": "KeePass"})
        self.assertAccepted({"type": "settings_set", "key": "vision_scope", "value": "all",
                             "confirmed": True})

    def test_settings_set_rejects_bad_shapes_and_types(self):
        self.assertRejected({"type": "settings_set", "key": "screen_enabled", "value": True,
                             "extra": 1})
        self.assertRejected({"type": "settings_set", "key": "nao_existe", "value": True})
        self.assertRejected({"type": "settings_set", "key": "a" * 65, "value": True})
        self.assertRejected({"type": "settings_set", "key": 3, "value": True})
        self.assertRejected({"type": "settings_set", "key": "silence_seconds", "value": True})
        self.assertRejected({"type": "settings_set", "key": "silence_seconds", "value": "1.4"})
        self.assertRejected({"type": "settings_set", "key": "screen_enabled", "value": "true"})
        self.assertRejected({"type": "settings_set", "key": "device", "value": 1.5})
        self.assertRejected({"type": "settings_set", "key": "device", "value": True})
        self.assertRejected({"type": "settings_set", "key": "vision_scope", "value": 3})
        self.assertRejected({"type": "settings_set", "key": "private_windows", "value": "x" * 501})
        self.assertRejected({"type": "settings_set", "key": "private_windows",
                             "value": "\ud800"})
        self.assertRejected({"type": "settings_set", "key": "screen_enabled", "value": True,
                             "confirmed": "sim"})
        self.assertRejected({"type": "settings_set", "key": "screen_enabled"})

    def test_settings_set_rejects_nonfinite_numbers(self):
        self.assertRejectedBody(b'{"type":"settings_set","key":"silence_seconds","value":NaN}')
        self.assertRejectedBody(b'{"type":"settings_set","key":"silence_seconds","value":Infinity}')
        self.assertRejectedBody(b'{"type":"settings_set","key":"silence_seconds","value":1e400}')

    def test_settings_group_accepts_valid_values(self):
        self.assertAccepted({"type": "settings_group", "group": "night_study",
                             "values": {"enabled": True, "max_minutes": 30}})
        self.assertAccepted({"type": "settings_group", "group": "connection",
                             "values": {"api_key": "abc"}})
        self.assertAccepted({"type": "settings_group", "group": "model_profile",
                             "values": {"allow_cloud": False}, "confirmed": True})
        # Campo text com max_length acima de 500 usa o próprio limite do campo.
        self.assertAccepted({"type": "settings_group", "group": "night_study",
                             "values": {"web_topics": "x" * 1500}})

    def test_settings_group_rejects_bad_shapes_and_types(self):
        self.assertRejected({"type": "settings_group", "group": "night_study",
                             "values": {"enabled": True}, "extra": 1})
        self.assertRejected({"type": "settings_group", "group": "nao_existe", "values": {}})
        self.assertRejected({"type": "settings_group", "group": 3, "values": {}})
        self.assertRejected({"type": "settings_group", "group": "night_study",
                             "values": {"nonexistent": 1}})
        # Campo de outro grupo não vale aqui.
        self.assertRejected({"type": "settings_group", "group": "night_study",
                             "values": {"preset": "ollama"}})
        self.assertRejected({"type": "settings_group", "group": "night_study", "values": ["a"]})
        self.assertRejected({"type": "settings_group", "group": "night_study", "values": "x"})
        self.assertRejected({"type": "settings_group", "group": "night_study",
                             "values": {"max_minutes": "30"}})
        self.assertRejected({"type": "settings_group", "group": "night_study",
                             "values": {"max_minutes": True}})
        self.assertRejected({"type": "settings_group", "group": "night_study",
                             "values": {"enabled": "true"}})
        self.assertRejected({"type": "settings_group", "group": "night_study",
                             "values": {"web_topics": "x" * 2001}})
        self.assertRejected({"type": "settings_group", "group": "connection",
                             "values": {"api_key": "x" * 513}})
        self.assertRejected({"type": "settings_group", "group": "connection",
                             "values": {"mode": "x" * 501}})
        self.assertRejected({"type": "settings_group", "group": "personality",
                             "values": {"idioma": "x" * 81}})
        self.assertRejected({"type": "settings_group", "group": "night_study",
                             "values": {"enabled": True}, "confirmed": "sim"})

    def test_settings_action_accepts_valid_ids_and_plain_actions(self):
        self.assertAccepted({"type": "settings_action", "action": "devices_refresh"})
        self.assertAccepted({"type": "settings_action", "action": "remove_knowledge_root", "id": 3})

    def test_settings_action_rejects_bad_action_and_id_rules(self):
        self.assertRejected({"type": "settings_action", "action": "rm_rf"})
        self.assertRejected({"type": "settings_action"})
        self.assertRejected({"type": "settings_action", "action": 3})
        self.assertRejected({"type": "settings_action", "action": "remove_knowledge_root"})
        self.assertRejected({"type": "settings_action", "action": "devices_refresh", "id": 3})
        self.assertRejected({"type": "settings_action", "action": "remove_knowledge_root", "id": 0})
        self.assertRejected({"type": "settings_action", "action": "remove_knowledge_root", "id": -1})
        self.assertRejected({"type": "settings_action", "action": "remove_knowledge_root", "id": True})
        self.assertRejected({"type": "settings_action", "action": "remove_knowledge_root", "id": "3"})
        self.assertRejected({"type": "settings_action", "action": "remove_knowledge_root", "id": 1.0})
        self.assertRejected({"type": "settings_action", "action": "remove_knowledge_root", "id": 3,
                             "extra": 1})
        self.assertRejected({"type": "settings_action", "action": "devices_refresh", "extra": 1})

    def test_older_command_types_keep_their_behavior(self):
        self.assertAccepted({"type": "stop"})
        self.assertRejected({"type": "settings_unknown"})


if __name__ == "__main__":
    unittest.main()
