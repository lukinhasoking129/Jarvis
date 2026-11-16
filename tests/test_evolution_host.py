"""Real App/policy/store contracts; temporary data, fake model/audio/consent only."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import evolution_host
from evolution_store import EvolutionStore
from session_policy import SessionPolicy
from tests import test_capability_tools as fixtures
from tests import test_advanced_app_startup as startup


def spec(name='evo_greeting', text='Olá {nome}'):
    return {'name': name, 'description': 'Formata uma saudação de texto.',
            'parameters': {'type': 'object', 'properties': {'nome': {'type': 'string'}}, 'required': ['nome']},
            'steps': [{'op': 'template', 'text': text}],
            'tests': [{'input': {'nome': 'Ana'}, 'expected': text.replace('{nome}', 'Ana')}]}


class EvolutionRouteTests(unittest.IsolatedAsyncioTestCase):
    turn = fixtures.CapabilityRouteTests.turn
    call = staticmethod(fixtures.CapabilityRouteTests.call)
    execute = fixtures.CapabilityRouteTests.execute

    def setUp(self):
        fixtures.CapabilityRouteTests.setUp(self)
        self.app.evolution = EvolutionStore(self.base / 'evolution.sqlite3')
        self.app._evolution_owner = threading.get_ident()
        self.freeze()

    def freeze(self, *, actions=True, autonomous=False):
        fixtures.CapabilityRouteTests.freeze(self, actions=actions, autonomous=autonomous)
        app = self.app
        tools = self.tools
        app._pipeline_session_policy = SessionPolicy.from_declarations(
            tools, session_id=app._local_assistant.session_id, actions_enabled=actions,
            action_tools=['evolucao_propor_habilidade'], memory_enabled=True)
        app._pipeline_turn = None

    def proposal(self, **changes):
        args = {'goal': 'Formatar saudações de texto.', 'spec': json.dumps(spec(), ensure_ascii=False)}
        args.update(changes)
        return self.call('evolucao_propor_habilidade', args)

    async def test_real_app_proposes_only_pending_and_inventory_next_session(self):
        result = await self.execute(self.proposal())
        self.assertTrue(result['ok'], result)
        row = self.app.evolution.get(result['id'])
        self.assertEqual(row['status'], 'pending')
        self.assertNotIn('evo_greeting', {t['name'] for t in self.app._get_pipeline_tools()})
        self.confirm.assert_awaited_once()
        self.app.evolution.review(row['id'], activate=True, expected_hash=row['sha256'])
        self.freeze()
        self.turn()
        output = await self.execute(self.call('evo_greeting', {'nome': 'Bia'}))
        self.assertTrue(output['ok'], output)
        self.assertEqual(output['result'], 'Olá Bia')
        self.assertTrue(output['untrusted'])
        self.assertEqual(self.confirm.await_count, 1)

    async def test_denied_cancelled_and_private_never_propose(self):
        for mode in ('denied', 'cancelled', 'private', 'external'):
            self.turn()
            self.confirm.reset_mock()
            self.confirm.return_value = mode != 'denied'
            self.app._pipeline_private_data = mode == 'private'
            self.app._local_assistant.research_started = mode == 'external'
            self.app._pipeline_runtime.stop_event.clear()
            if mode == 'cancelled':
                self.app._pipeline_runtime.stop_event.set()
            result = await self.execute(self.proposal())
            self.assertFalse(result['ok'], (mode, result))
            self.assertEqual(self.app.evolution.list(), [])

    async def test_frozen_payload_not_mutated_by_confirmation(self):
        args = self.proposal()['args']
        async def mutate(*_):
            args['spec'] = 'invalid'
            return True
        self.confirm.side_effect = mutate
        result = await self.execute(self.call('evolucao_propor_habilidade', args))
        self.assertTrue(result['ok'], result)
        self.assertEqual(self.app.evolution.get(result['id'])['name'], 'evo_greeting')

    async def test_write_not_in_disabled_inventory_or_cloud(self):
        self.freeze(actions=False)
        self.assertNotIn('evolucao_propor_habilidade', {t['name'] for t in self.tools})
        self.assertFalse((await self.execute(self.proposal()))['ok'])
        self.app.model_profile = {'allow_cloud': True}
        self.freeze()
        self.assertEqual(self.app._pipeline_evolution_declarations, [])
        self.assertFalse((await self.execute(self.proposal()))['ok'])
        self.confirm.assert_not_awaited()

    async def test_replaced_version_refused_until_new_snapshot(self):
        first = self.app.evolution.propose('Primeira saudação.', spec())
        self.app.evolution.review(first['id'], activate=True, expected_hash=first['sha256'])
        self.freeze()
        second = self.app.evolution.propose('Segunda saudação.', spec(text='Bem-vinda {nome}'))
        self.app.evolution.review(second['id'], activate=True, expected_hash=second['sha256'])
        result = await self.execute(self.call('evo_greeting', {'nome': 'Ana'}))
        self.assertFalse(result['ok'], result)
        self.freeze()
        self.turn()
        self.assertEqual((await self.execute(self.call('evo_greeting', {'nome': 'Ana'})))['result'], 'Bem-vinda Ana')

    async def test_old_turn_token_stays_cancelled_after_worker_queued(self):
        old = threading.Event()
        self.app._pipeline_runtime.turn_cancellation_predicate = lambda: old.is_set
        async def dispatch(function):
            old.set()
            self.app._pipeline_runtime.turn_cancellation_predicate = lambda: lambda: False
            return function()
        result = await evolution_host.execute(self.app, 'evolucao_propor_habilidade', self.proposal()['args'], dispatch)
        self.assertFalse(result['ok'])
        self.assertEqual(self.app.evolution.list(), [])

    async def test_profile_change_after_consent_blocks(self):
        async def change(*_):
            self.app.model_profile = {'allow_cloud': True}
            return True
        self.confirm.side_effect = change
        self.assertFalse((await self.execute(self.proposal()))['ok'])
        self.assertEqual(self.app.evolution.list(), [])

    async def test_private_read_mixed_with_proposal_is_rejected_before_dispatch(self):
        calls = [self.call('google_calendar_events', {}), self.proposal()]
        results = await self.app._handle_pipeline_tools(calls)
        self.assertTrue(all(not row['result']['ok'] for row in results))
        self.assertEqual(self.app.evolution.list(), [])
        self.confirm.assert_not_awaited()
        self.google.assert_not_called()

    async def test_model_cannot_activate_or_rollback(self):
        names = {t['name'] for t in self.tools}
        self.assertNotIn('evolucao_ativar', names)
        self.assertFalse((await self.execute(self.call('evolucao_ativar', {'id': 'x'})))['ok'])

    async def test_consult_exposes_complete_bounded_inventory_hashes_and_verdicts(self):
        for index in range(31):
            self.app.evolution.propose('Saudação de teste.', spec(name=f'evo_test_{index}'))
        result = await self.execute(self.call('evolucao_consultar', {}))
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['total'], 31)
        self.assertEqual(result['limit'], 5)
        self.assertEqual(len(result['habilidades']), 5)
        rows = list(result['habilidades'])
        while result['next_offset'] is not None:
            self.turn()
            result = await self.execute(self.call('evolucao_consultar', {'offset': result['next_offset']}))
            self.assertTrue(result['ok'], result)
            rows.extend(result['habilidades'])
        self.assertEqual(len({row['id'] for row in rows}), 31)
        for row in rows:
            original = self.app.evolution.get(row['id'])
            self.assertEqual(row['sha256'], original['sha256'])
            self.assertEqual(row['test_results'], [{'index': 1, 'passed': True}])
            self.assertNotIn('spec', row)
            self.assertNotIn('actual', json.dumps(row))
        self.confirm.assert_not_awaited()

    async def test_failed_examples_never_return_success(self):
        bad = spec()
        bad['tests'][0]['expected'] = 'wrong'
        result = await self.execute(self.proposal(spec=json.dumps(bad)))
        self.assertFalse(result['ok'], result)
        self.assertEqual(result['status'], 'rejected_tests')


class EvolutionAppTests(unittest.TestCase):
    def test_actual_app_human_review_idle_and_next_session_identity(self):
        fixture = startup.AdvancedAppStartupTests()
        with fixture.host() as host:
            app = host.app
            self.assertFalse((host.folder / 'evolution.sqlite3').exists())
            row = app.evolution.propose('Saudar pelo nome.', spec())
            app.busy = True
            with self.assertRaises(ValueError):
                app.review_evolution(row['id'], activate=True, expected_hash=row['sha256'])
            app.busy = False
            app.review_evolution(row['id'], activate=True, expected_hash=row['sha256'])
            self.assertEqual(app.evolution.run('evo_greeting', {'nome': 'Ana'})['result'], 'Olá Ana')
            self.assertIn('evo_greeting', {t['name'] for t in app._get_pipeline_tools()})
            self.assertIn('evolução declarativa', app._build_system_prompt())
            app.rollback_evolution(row['id'], expected_hash=row['sha256'])
            self.assertNotIn('evo_greeting', {t['name'] for t in app._get_pipeline_tools()})

    def test_budget_cloud_and_wrong_thread_fail_before_activation(self):
        fixture = startup.AdvancedAppStartupTests()
        with fixture.host() as host:
            app = host.app
            row = app.evolution.propose('Saudar pelo nome.', spec())
            def activate():
                return app.review_evolution(row['id'], activate=True, expected_hash=row['sha256'])
            app.model_profile = {'allow_cloud': True}
            with self.assertRaises(ValueError):
                activate()
            app.model_profile = {'allow_cloud': False}
            with patch.object(app, '_get_pipeline_tools', return_value=[
                    {'name': 'tool_' + str(i), 'description': 'x', 'parameters': {'type': 'object'}}
                    for i in range(64)]):
                with self.assertRaises(ValueError):
                    activate()
            errors = []
            def worker():
                try:
                    activate()
                except ValueError:
                    errors.append(True)
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [True])
            self.assertEqual(app.evolution.get(row['id'])['status'], 'pending')

    def test_prepare_composer_never_sends_or_starts_network(self):
        fixture = startup.AdvancedAppStartupTests()
        with fixture.host() as host:
            with patch.object(host.app, 'send') as send:
                result = host.app.prepare_evolution_request('Remover espaços das extremidades de um texto.')
                self.assertFalse(result['sent'])
                self.assertIn('Remover espaços', host.app.prompt.get('1.0', 'end'))
                self.assertIn('evolucao_propor_habilidade', host.app.prompt.get('1.0', 'end'))
                send.assert_not_called()
            host.app.configure_evolution()
            host.root.update()
            dialog = host.app._evolution_dialog
            self.assertTrue(dialog.winfo_exists())
            dialog.destroy()

    def test_plugin_evolution_prefix_reserved_without_import(self):
        from skill_plugins import SkillPluginRegistry, SkillPluginError
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            registry = SkillPluginRegistry(Path(temp))
            for name in ('evo_x', 'EVO_x', 'evolucao_ativar'):
                with self.assertRaises(SkillPluginError):
                    registry._declaration({'name': name, 'description': 'no', 'parameters': {'type': 'object'}})


if __name__ == '__main__':
    unittest.main()
