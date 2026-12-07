"""Nome do usuário em appearance (dados, acessores, cache) e na validação do comando da Central.

Nada aqui grava em disco fora de pasta temporária: save é substituído por mock e load é substituído
quando preciso. A classe de arquivo estragado usa uma pasta temporária própria.
"""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import appearance
from central_web_server import _command


def _body(command: dict) -> bytes:
    return json.dumps(command, ensure_ascii=False).encode("utf-8")


class UserNameDataTests(unittest.TestCase):
    def test_default_user_name_is_empty(self):
        self.assertEqual('', appearance.DEFAULT['user_name'])
        self.assertEqual('', appearance.normalize({})['user_name'])

    def test_user_name_is_a_command_key(self):
        self.assertIn('user_name', appearance.COMMAND_KEYS)

    def test_normalize_keeps_valid_user_name(self):
        self.assertEqual('Ana', appearance.normalize({'user_name': '  Ana  '})['user_name'])

    def test_normalize_turns_invalid_user_name_into_empty(self):
        self.assertEqual('', appearance.normalize({'user_name': 5})['user_name'])
        self.assertEqual('', appearance.normalize({'user_name': 'A'})['user_name'])

    def test_clean_user_name_uses_same_cleaning_as_clean_name(self):
        self.assertEqual('Ana', appearance.clean_user_name('  Ana  '))
        self.assertEqual("D'Artagnan", appearance.clean_user_name("D'Artagnan"))
        self.assertEqual('Ana-Lu', appearance.clean_user_name('Ana-Lu'))
        self.assertEqual('', appearance.clean_user_name('A'))
        self.assertEqual('', appearance.clean_user_name('<<>>'))
        self.assertEqual('', appearance.clean_user_name(None))
        self.assertEqual('', appearance.clean_user_name(['Ana']))

    def test_user_line_only_when_name_present(self):
        self.assertEqual('O usuário se chama Ana.', appearance.user_line('Ana'))
        self.assertEqual('', appearance.user_line(''))
        self.assertEqual('', appearance.user_line('<<>>'))


class UserNameCacheTests(unittest.TestCase):
    def test_initialize_fills_cache_read_by_accessors(self):
        app = SimpleNamespace()
        loaded = {**appearance.DEFAULT, 'user_name': 'Ana'}
        with patch.object(appearance, '_current', None), \
                patch('appearance.load', return_value=loaded), \
                patch('appearance.load_logo', return_value=None):
            appearance.initialize(app)
            self.assertEqual('Ana', appearance.user_name())
            self.assertEqual('Ana', appearance.user_name(app))
            self.assertEqual('Jarvis', appearance.assistant_name())

    def test_current_loads_on_first_call_only(self):
        with patch.object(appearance, '_current', None), \
                patch('appearance.load', return_value={**appearance.DEFAULT, 'user_name': 'Ana'}) as load:
            self.assertEqual('Ana', appearance.current()['user_name'])
            self.assertEqual('Ana', appearance.current()['user_name'])
            load.assert_called_once()

    def test_accessors_prefer_app_central_appearance(self):
        app = SimpleNamespace(_central_appearance={'name': 'Sexta', 'user_name': 'Ana'})
        self.assertEqual('Sexta', appearance.assistant_name(app))
        self.assertEqual('Ana', appearance.user_name(app))

    def test_assistant_name_without_app_uses_current(self):
        with patch.object(appearance, '_current', {'name': 'Sexta', 'user_name': ''}):
            self.assertEqual('Sexta', appearance.assistant_name())
            self.assertEqual('', appearance.user_name())

    def test_apply_updates_app_cache_and_module_cache(self):
        app = SimpleNamespace(_central_appearance=dict(appearance.normalize({})))
        with patch.object(appearance, '_current', None), patch('appearance.save') as save:
            changed = appearance.apply(app, {'user_name': 'Ana'})
            self.assertTrue(changed)
            self.assertEqual('Ana', app._central_appearance['user_name'])
            self.assertEqual('Ana', appearance.current()['user_name'])
            self.assertEqual('Ana', appearance.user_name(app))
            save.assert_called_once()

    def test_apply_same_user_name_changes_nothing(self):
        app = SimpleNamespace(_central_appearance=dict(appearance.normalize({'user_name': 'Ana'})))
        with patch('appearance.save') as save:
            self.assertFalse(appearance.apply(app, {'user_name': 'Ana'}))
            save.assert_not_called()


class BrokenAppearanceFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.target = Path(self._tmp.name) / 'appearance.json'
        self.broken = self.target.with_name('appearance.json.estragado')

    def test_broken_file_is_copied_before_overwrite(self):
        old_bytes = b'{ isto nao e json'
        self.target.write_bytes(old_bytes)
        appearance.save({'name': 'Sexta'}, path=self.target)
        self.assertEqual(old_bytes, self.broken.read_bytes())
        self.assertEqual('Sexta', json.loads(self.target.read_text(encoding='utf-8'))['name'])

    def test_valid_file_makes_no_broken_copy(self):
        self.target.write_text(json.dumps({'name': 'Antiga'}), encoding='utf-8')
        appearance.save({'name': 'Sexta'}, path=self.target)
        self.assertFalse(self.broken.exists())
        self.assertEqual('Sexta', json.loads(self.target.read_text(encoding='utf-8'))['name'])

    def test_missing_file_makes_no_broken_copy(self):
        appearance.save({'name': 'Sexta'}, path=self.target)
        self.assertFalse(self.broken.exists())
        self.assertTrue(self.target.exists())

    def test_apply_notifies_when_disk_write_fails(self):
        app = SimpleNamespace(_central_appearance=dict(appearance.normalize({})))
        message = 'Não consegui gravar a aparência em disco; ela vale só até fechar o Jarvis.'
        with patch.object(appearance, '_current', None), \
                patch('appearance.save', side_effect=OSError('disco cheio')), \
                patch('appearance._notify') as notify:
            self.assertTrue(appearance.apply(app, {'name': 'Sexta'}))
            notify.assert_called_once_with(app, message)
            self.assertEqual('Sexta', app._central_appearance['name'])


class UserNameCommandTests(unittest.TestCase):
    def test_empty_user_name_is_accepted(self):
        command = {'type': 'appearance', 'user_name': ''}
        self.assertEqual(command, _command(_body(command)))

    def test_text_user_name_is_accepted(self):
        command = {'type': 'appearance', 'user_name': "D'Artagnan"}
        self.assertEqual(command, _command(_body(command)))

    def test_user_name_limit_is_200_characters(self):
        command = {'type': 'appearance', 'user_name': 'x' * 200}
        self.assertEqual(command, _command(_body(command)))
        with self.assertRaises(ValueError):
            _command(_body({'type': 'appearance', 'user_name': 'x' * 201}))

    def test_non_text_user_name_is_rejected(self):
        for value in (5, None, ['Ana'], {'n': 'Ana'}, True):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    _command(_body({'type': 'appearance', 'user_name': value}))


if __name__ == '__main__':
    unittest.main()
