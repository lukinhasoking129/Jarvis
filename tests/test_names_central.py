"""Central: comando wake_train, bloco wake do snapshot e rótulo do usuário.

Sem Tk: o app é um SimpleNamespace com fakes. O snapshot completo exige o workspace, então
o bloco wake é testado pela função auxiliar _wake_state, que o snapshot usa.
"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import central_web_host as bridge
from central_web_server import _command


def _body(command: dict) -> bytes:
    return json.dumps(command, ensure_ascii=False).encode("utf-8")


BUSY_TEXT = "Já existe uma gravação ou conversa em andamento. Tente de novo quando terminar."


def _wake_app(training=False, name="Sexta", pref="pref-x", trained=None):
    wake = SimpleNamespace(training=training, train=Mock(return_value=True),
                           trained_name=lambda: trained)
    return SimpleNamespace(
        wake=wake,
        status=Mock(),
        audio_preference=pref,
        _central_appearance={'name': name, 'user_name': ''},
    )


class WakeTrainServerTests(unittest.TestCase):
    def test_wake_train_is_accepted_without_extra_fields(self):
        command = {'type': 'wake_train'}
        self.assertEqual(command, _command(_body(command)))

    def test_wake_train_rejects_extra_fields(self):
        with self.assertRaises(ValueError):
            _command(_body({'type': 'wake_train', 'x': 1}))


class WakeTrainHostTests(unittest.TestCase):
    def test_training_in_progress_refuses_and_does_not_train(self):
        app = _wake_app(training=True)
        bridge._command(app, {'type': 'wake_train'})
        app.wake.train.assert_not_called()
        app.status.set.assert_called_once_with(BUSY_TEXT)

    def test_busy_conversation_refuses_and_does_not_train(self):
        app = _wake_app(training=False)
        app.busy = True
        bridge._command(app, {'type': 'wake_train'})
        app.wake.train.assert_not_called()
        app.status.set.assert_called_once_with(BUSY_TEXT)

    def test_idle_trains_with_saved_assistant_name(self):
        app = _wake_app(training=False, name="Sexta", pref="pref-x")
        bridge._command(app, {'type': 'wake_train'})
        app.wake.train.assert_called_once_with("pref-x", "Sexta")
        app.status.set.assert_not_called()


class WakeStateSnapshotTests(unittest.TestCase):
    def test_wake_state_reports_trained_name_and_flags(self):
        app = _wake_app(training=True, trained="Sexta")
        app.local_wake_enabled = SimpleNamespace(get=lambda: True)
        app._wake_last_message = "Gravado."
        self.assertEqual(
            {'trained_name': 'Sexta', 'training': True, 'enabled': True, 'last_message': 'Gravado.'},
            bridge._wake_state(app))

    def test_training_counts_only_when_it_is_true(self):
        # Um objeto qualquer (ex.: Mock no fixture de teste) não pode travar o botão em "Gravando…".
        app = _wake_app(training=Mock())
        self.assertFalse(bridge._wake_state(app)['training'])

    def test_wake_state_tolerates_app_without_wake(self):
        self.assertEqual(
            {'trained_name': None, 'training': False, 'enabled': False, 'last_message': ''},
            bridge._wake_state(SimpleNamespace()))


class UserLabelTests(unittest.TestCase):
    def _app(self, user_name):
        return SimpleNamespace(
            _central_messages=[],
            _central_message_count=0,
            _central_appearance={'name': 'Jarvis', 'user_name': user_name},
        )

    def _role(self, app, label):
        bridge.remember(app, label, "texto")
        return app._central_messages[-1]['role']

    def test_label_equal_to_user_name_is_user(self):
        self.assertEqual('user', self._role(self._app('Ana'), 'Ana'))

    def test_label_lucas_without_user_name_is_not_user(self):
        self.assertNotEqual('user', self._role(self._app(''), 'Lucas'))

    def test_voce_and_usuario_are_user(self):
        self.assertEqual('user', self._role(self._app(''), 'Você'))
        self.assertEqual('user', self._role(self._app(''), 'Usuário'))

    def test_voce_with_suffix_is_user(self):
        # assistente.py grava "Você (transcrição Live)" e "Você (transcrição local)".
        self.assertEqual('user', self._role(self._app(''), 'Você (transcrição Live)'))
        self.assertEqual('user', self._role(self._app('Ana'), 'Ana (transcrição local)'))

    def test_name_prefix_inside_word_is_not_user(self):
        self.assertNotEqual('user', self._role(self._app('Ana'), 'Anabela'))


if __name__ == "__main__":
    unittest.main()
