"""Daily-summary contracts: synthetic SQLite only; Git subprocesses are mocked."""
import datetime as dt
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from actions import ACTION_DECLARATIONS, ActionError, LocalActions
from memory import MemoryStore, local_calendar_date
from session_policy import validate_arguments


_REAL_DATETIME = dt.datetime
_TEST_TZ = dt.timezone(dt.timedelta(hours=-3))


class LocalDatetime(_REAL_DATETIME):
    """Deterministic OS-local conversion without changing the machine timezone."""
    def astimezone(self, tz=None):
        if self.tzinfo is None:
            return self.replace(tzinfo=_TEST_TZ).astimezone(tz)
        return super().astimezone(_TEST_TZ if tz is None else tz)


class DailySummaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.memory = MemoryStore(self.base / 'memory.db')
        self.knowledge = SimpleNamespace(roots=Mock(return_value=[]))
        self.actions = LocalActions(self.base / 'audit.jsonl', platform_name='nt',
                                    memory=self.memory, knowledge=self.knowledge)
        self.git_process = self.enterContext(patch('actions.subprocess.run'))
        self.git_process.side_effect = AssertionError('Unconfigured Git process')

    def record(self, kind, title, created='2026-11-16T09:00:00',
               updated=None, due=None, status='active', recurrence=''):
        saved = self.memory.upsert(kind, title, 'Synthetic content')
        with self.memory.connect() as db:
            db.execute('UPDATE memories SET created_at=?, updated_at=?, due_at=?, '
                       'status=?, recurrence=? WHERE id=?',
                       (created, updated or created, due, status, recurrence, saved['id']))
        return saved['id']

    def summary(self, day='2026-11-16', **flags):
        result = self.actions.execute('gerar_resumo_diario', {'data': day, **flags})
        self.assertTrue(result['ok'], result)
        return result['resultado']

    def test_each_source_uses_persisted_date_not_general_body(self):
        self.record('tarefa', 'Task created today')
        self.record('tarefa', 'Task latest change today', created='2020-01-01T10:00',
                    updated='2026-11-16T18:00', status='done')
        self.record('tarefa', 'Unrelated old task', created='2020-01-01T10:00')
        self.record('ideia', 'Idea born today')
        self.record('ideia', 'Old idea edited today', created='2020-01-01T10:00',
                    updated='2026-11-16T18:00')
        self.record('lembrete', 'Reminder due today', created='2020-01-01T10:00',
                    due='2026-11-16T23:59', status='done')
        self.record('lembrete', 'Reminder due tomorrow', due='2026-11-17T00:00')
        self.record('lembrete', 'Undated reminder')
        self.record('lembrete', 'Advanced recurring reminder', due='2026-11-17T09:00',
                    recurrence='diario')
        text = self.summary()
        for title in ('Task created today', 'Task latest change today',
                      'Idea born today', 'Reminder due today'):
            self.assertIn(title, text)
        for title in ('Unrelated old task', 'Old idea edited today', 'Reminder due tomorrow',
                      'Undated reminder', 'Advanced recurring reminder'):
            self.assertNotIn(title, text)
        self.assertIn('Não há data de conclusão própria', text)
        self.assertIn('não podem ser reconstruídas', text)
        old = self.summary('2020-01-01')
        self.assertIn('Unrelated old task', old)
        self.assertIn('Old idea edited today', old)
        self.assertNotIn('Task created today', old)
        self.assertNotEqual(text.split('\n', 1)[1], old.split('\n', 1)[1])
        self.git_process.assert_not_called()

    def test_local_day_boundaries_offsets_and_missing_dates(self):
        self.record('tarefa', 'Midnight local', created='2026-11-16T00:00:00')
        self.record('tarefa', 'Last microsecond', created='2026-11-16T23:59:59.999999')
        self.record('tarefa', 'Next midnight', created='2026-11-17T00:00:00')
        self.record('ideia', 'Offset in local day', created='2026-11-17T02:59:59Z')
        self.record('ideia', 'Offset next local day', created='2026-11-17T03:00:00+00:00')
        self.record('lembrete', 'Offset previous day', due='2026-11-16T02:59:59Z')
        self.record('lembrete', 'Offset midnight', due='2026-11-16T03:00:00Z')
        self.record('ideia', 'Invalid timestamp', created='not-a-date')
        with patch('memory.dt.datetime', LocalDatetime):
            text = self.summary()
            self.assertEqual(local_calendar_date('2026-11-17T02:59:59Z'), '2026-11-16')
            self.assertIsNone(local_calendar_date(None))
            self.assertIsNone(local_calendar_date('not-a-date'))
        for title in ('Midnight local', 'Last microsecond', 'Offset in local day', 'Offset midnight'):
            self.assertIn(title, text)
        for title in ('Next midnight', 'Offset next local day', 'Offset previous day', 'Invalid timestamp'):
            self.assertNotIn(title, text)

    def test_disabled_sections_do_not_query_stores_or_git(self):
        with patch.object(self.memory, 'listar_tarefas') as tasks, \
             patch.object(self.memory, 'listar_ideias') as ideas, \
             patch.object(self.memory, 'listar_lembretes') as reminders:
            text = self.summary(incluir_tarefas=False, incluir_ideias=False,
                                incluir_lembretes=False, incluir_git=False)
        for mocked in (tasks, ideas, reminders, self.git_process):
            mocked.assert_not_called()
        self.assertNotIn('--- Tarefas ---', text)

    def test_only_canonical_calendar_dates_and_booleans_are_accepted(self):
        for day in ('2026-11-16T12:00', '20261116', '2026-02-30', '2026-1-2', None, 7):
            with self.subTest(day=day), self.assertRaises(ActionError):
                self.actions.validate('gerar_resumo_diario', {'data': day})
        self.assertEqual(self.actions.validate('gerar_resumo_diario', {})['data'],
                         dt.date.today().isoformat())
        with self.assertRaises(ActionError):
            self.actions.validate('gerar_resumo_diario', {'incluir_git': 'false'})

    def test_title_schema_and_domain_agree_at_120_and_121(self):
        for name in ('adicionar_tarefa', 'adicionar_ideia'):
            schema = next(d['parameters'] for d in ACTION_DECLARATIONS if d['name'] == name)
            title = schema['properties']['titulo']
            self.assertEqual(title['maxLength'], 120)
            self.assertIn('120', title['description'])
            args = {'titulo': 'x' * 120, 'descricao': 'Synthetic description'}
            validate_arguments(args, schema)
            validated = self.actions.validate(name, args)
            self.assertEqual(len(validated['titulo']), 120)
            if name == 'adicionar_tarefa':
                self.memory.adicionar_tarefa(validated['titulo'], '', 'media', '', [])
            else:
                self.memory.adicionar_ideia(validated['titulo'], 'Synthetic description',
                                            'outro', 'media', [])
            args['titulo'] += 'x'
            with self.assertRaisesRegex(ValueError, 'maxLength'):
                validate_arguments(args, schema)
            with self.assertRaises(ActionError):
                self.actions.validate(name, args)

    def test_reminders_default_active_and_description_is_accurate(self):
        self.record('lembrete', 'Active reminder')
        self.record('lembrete', 'Past reminder', status='done')
        result = self.actions.execute('listar_lembretes', {})
        self.assertIn('Active reminder', result['resultado'])
        self.assertNotIn('Past reminder', result['resultado'])
        self.assertIn('Past reminder', self.memory.listar_lembretes(False))
        declaration = next(d for d in ACTION_DECLARATIONS if d['name'] == 'listar_lembretes')
        self.assertIn('ativos por padrão', declaration['description'])

    def test_git_filters_committer_day_with_limit_and_readonly_arguments(self):
        repo = self.base / 'authorized'
        repo.mkdir()
        self.knowledge.roots.return_value = [str(repo)]
        records = ['2026-11-15T23:59:59-03:00\told\tOutside day']
        records += [f'2026-11-16T12:00:00-03:00\th{i}\tCommit {i}' for i in range(11)]
        records += ['2026-11-17T03:00:00Z\tnext\tNext day']
        self.git_process.side_effect = [
            SimpleNamespace(returncode=0, stdout=str(repo), stderr=''),
            SimpleNamespace(returncode=0, stdout='\n'.join(records), stderr='')]
        with patch('actions.dt.datetime', LocalDatetime):
            text = self.summary(incluir_git=True)
        self.assertIn('h0 Commit 0', text)
        self.assertIn('h9 Commit 9', text)
        self.assertNotIn('h10 Commit 10', text)
        self.assertNotIn('Outside day', text)
        self.assertNotIn('Next day', text)
        commands = [call.args[0] for call in self.git_process.call_args_list]
        self.assertIn('rev-parse', commands[0])
        self.assertIn('log', commands[1])
        self.assertIn('--format=%cI%x09%h%x09%s', commands[1])
        self.assertIn('-10', commands[1])
        self.assertIn('--until=2026-11-16T23:59:59-03:00', commands[1])
        self.assertIn('--since-as-filter=2026-11-16T00:00:00-03:00', commands[1])
        self.assertTrue(set(commands[1]).isdisjoint({'commit', 'status', 'diff', 'add'}))
        self.assertEqual(self.git_process.call_args.kwargs['cwd'], repo)
        self.assertEqual(self.git_process.call_args.kwargs['timeout'], 15)

    def test_git_authorization_and_parent_repository_checks_remain(self):
        self.assertFalse(self.actions.execute('gerar_resumo_diario', {'incluir_git': True})['ok'])
        self.git_process.assert_not_called()
        repo = self.base / 'authorized'
        repo.mkdir()
        self.knowledge.roots.return_value = [str(repo)]
        self.git_process.side_effect = [SimpleNamespace(returncode=0, stdout=str(self.base), stderr='')]
        result = self.actions.execute('gerar_resumo_diario', {'incluir_git': True})
        self.assertFalse(result['ok'])
        self.assertIn('superior não autorizada', result['erro'])
        self.git_process.assert_called_once()


if __name__ == '__main__':
    unittest.main()
