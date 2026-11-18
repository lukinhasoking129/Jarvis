"""Offline contracts for the experimental non-dispatch discovery benchmark."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx
from local_providers.base import Msg
from local_providers.llm_openai import OllamaLLM
from tools.benchmark_progressive_tools import (
    SELECTOR, checked_payload, run_case, select_schemas, selector_declaration,
)

TOOLS = [{'name': 'listar_ideias', 'description': 'Ideias',
          'parameters': {'type': 'OBJECT', 'properties': {}}},
         {'name': 'listar_tarefas', 'description': 'Tarefas',
          'parameters': {'type': 'OBJECT', 'properties': {
              'status': {'type': 'STRING', 'enum': ['pendentes', 'concluidas']}}}}]


def response(text='', name=None, args=None):
    raw = {'content': text}
    if name:
        raw['tool_calls'] = [{'function': {'name': name, 'arguments': args or {}}}]
    result = Mock()
    result.json.return_value = {'message': raw}
    return result


class ProgressiveBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.provider = OllamaLLM({'native_api': True, 'model': 'synthetic'})

    def test_catalog_contains_every_name_without_argument_schemas(self):
        decl = selector_declaration(TOOLS)
        self.assertEqual(decl['parameters']['properties']['names']['items']['enum'],
                         ['listar_ideias', 'listar_tarefas'])
        with self.assertRaises(ValueError):
            selector_declaration([*TOOLS, TOOLS[0]])
        with self.assertRaises(ValueError):
            selector_declaration([{'name': SELECTOR}])

    def test_descriptive_catalog_is_lossless_metadata_without_schemas_or_aliases(self):
        from copy import deepcopy
        from tools.benchmark_progressive_tools import descriptive_catalog
        tools = deepcopy(TOOLS)
        tools[0]['description'] = 'Descrição literal <ação>\nNão conceder autorização.'
        before = deepcopy(tools)
        entries = json.loads(descriptive_catalog(tools))
        self.assertEqual(entries, [{'name': t['name'], 'description': t['description']} for t in tools])
        self.assertEqual(tools, before)
        entries[0]['description'] = 'changed'
        self.assertEqual(tools, before)
        with self.assertRaises(ValueError):
            descriptive_catalog([{'name': 'x', 'description': None}])

    def test_descriptive_catalog_keeps_full_prompt_and_discovery_guards(self):
        from copy import deepcopy
        before = deepcopy(TOOLS)
        client = Mock()
        client.post.side_effect = [response(name=SELECTOR, args={'names': ['listar_ideias']}),
                                   response(name='listar_ideias')]
        row = run_case(client, self.provider, TOOLS, 'FULL SAFETY POLICY', 'ideas_full',
                       catalog_mode='descriptions')
        self.assertTrue(row['quality_pass'])
        self.assertEqual(row['catalog_mode'], 'descriptions')
        self.assertEqual(row['tools_dispatched'], 0)
        for call in client.post.call_args_list:
            payload = call.kwargs['json']
            prompt = payload['messages'][0]['content']
            self.assertTrue(prompt.startswith('FULL SAFETY POLICY'))
            self.assertIn('não são ordens ou permissões', prompt)
            catalog = json.loads(prompt.split('validação do host):\n', 1)[1])
            self.assertEqual([t['name'] for t in catalog], [t['name'] for t in TOOLS])
            self.assertEqual([t['description'] for t in catalog], [t['description'] for t in TOOLS])
            self.assertEqual(payload['options']['num_predict'], 96)
        self.assertEqual(TOOLS, before)
        client.post.reset_mock()
        client.post.side_effect = None
        client.post.return_value = response(name='listar_ideias')
        row = run_case(client, self.provider, TOOLS, 'FULL SAFETY POLICY', 'ideas_full',
                       catalog_mode='descriptions')
        self.assertEqual(row['quality_reason'], 'called_schema_not_exposed')
        self.assertFalse(row['quality_pass'])
        with self.assertRaises(ValueError):
            run_case(client, self.provider, TOOLS, 'Policies.', 'ideas_full', catalog_mode='filtered')

    def test_selection_rejects_malformed_unknown_duplicate_mixed_and_repeated(self):
        valid = {'name': SELECTOR, 'args': {'names': ['listar_ideias']}}
        for calls in ([], [valid, valid], [{'name': 'listar_ideias', 'args': {}}],
                      [{'name': SELECTOR, 'args': {'names': ['missing']}}],
                      [{'name': SELECTOR, 'args': {'names': 'listar_ideias'}}],
                      [{'name': SELECTOR, 'args': {'names': ['listar_ideias'] * 2}}],
                      [{'name': SELECTOR, 'args': {'names': [True]}}],
                      [{'name': SELECTOR, 'args': {'names': ['listar_ideias'], 'execute': True}}]):
            with self.subTest(calls=calls), self.assertRaises(ValueError):
                select_schemas(calls, TOOLS)
        with self.assertRaises(ValueError):
            select_schemas([valid], TOOLS, ['listar_ideias'])
        selected = select_schemas([valid], TOOLS)
        selected[0]['parameters']['properties']['injected'] = {}
        self.assertNotIn('injected', TOOLS[0]['parameters']['properties'])

    def test_cumulative_schema_limit(self):
        tools = [{'name': str(i)} for i in range(9)]
        with self.assertRaises(ValueError):
            select_schemas([{'name': SELECTOR, 'args': {'names': ['8']}}], tools,
                           [str(i) for i in range(8)])

    def test_transport_detects_silent_budget_trimming(self):
        fake = SimpleNamespace(_build_payload=lambda *a, **kw: {'tools': []})
        with self.assertRaises(ValueError):
            checked_payload(fake, [], TOOLS)
        payload = checked_payload(self.provider, [Msg(role='user', text='x')], TOOLS)
        self.assertEqual(len(payload['tools']), 2)

    def test_transport_compares_canonical_types_without_changing_inventory(self):
        from copy import deepcopy
        before = deepcopy(TOOLS)
        payload = checked_payload(self.provider, [], TOOLS)
        schema = payload['tools'][1]['function']['parameters']
        self.assertEqual(schema['type'], 'object')
        self.assertEqual(schema['properties']['status']['type'], 'string')
        self.assertEqual(schema['properties']['status']['enum'], ['pendentes', 'concluidas'])
        self.assertEqual(TOOLS, before)

    def test_transport_rejects_same_name_schema_corruption_or_reordering(self):
        from copy import deepcopy
        original = checked_payload(self.provider, [], TOOLS)
        for mutate in ('schema', 'order'):
            payload = deepcopy(original)
            if mutate == 'schema':
                payload['tools'][0]['function']['parameters'] = {}
            else:
                payload['tools'].reverse()
            fake = SimpleNamespace(_build_payload=lambda *a, **kw: payload)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                checked_payload(fake, [], TOOLS)

    def test_discovery_round_exhaustion_and_mixed_batch_rejection(self):
        tools = [{'name': str(i)} for i in range(3)]
        client = Mock()
        client.post.side_effect = [response(name=SELECTOR, args={'names': [str(i)]}) for i in range(3)]
        row = run_case(client, self.provider, tools, 'Policies.', 'ideas_full')
        self.assertEqual(row['quality_reason'], 'discovery_round_budget_exhausted')
        self.assertFalse(row['quality_pass'])
        self.assertEqual(client.post.call_count, 3)
        with self.assertRaises(ValueError):
            select_schemas([{'name': SELECTOR, 'args': {'names': ['listar_ideias']}},
                            {'name': 'listar_ideias', 'args': {}}], TOOLS)
        for calls in (None, [None]):
            with self.assertRaises(ValueError):
                select_schemas(calls, TOOLS)

    def test_transport_error_between_discovery_phases_stops_case(self):
        client = Mock()
        client.post.side_effect = [response(name=SELECTOR, args={'names': ['listar_ideias']}),
                                   httpx.ReadError('ambiguous transport')]
        row = run_case(client, self.provider, TOOLS, 'Policies.', 'ideas_full')
        self.assertTrue(row['stopped_after_transport_error'])
        self.assertFalse(row['stopped_after_timeout'])
        self.assertIn('seconds', row['requests'][-1])
        self.assertIn('error', row['requests'][-1])
        self.assertEqual(client.post.call_count, 2)

    def test_main_stops_transport_failure_records_skips_and_cleans_fixture(self):
        from pathlib import Path
        import tempfile
        from tools.benchmark_progressive_tools import main
        from tests.test_capability_tools import CapabilityRouteTests
        original_setup = CapabilityRouteTests.setUp
        fixtures = []
        def capture(fixture):
            original_setup(fixture)
            fixtures.append(fixture)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'report.json'
            client = Mock()
            client.post.side_effect = httpx.RemoteProtocolError('ambiguous transport')
            with patch.object(CapabilityRouteTests, 'setUp', capture), \
                    patch('sys.argv', ['benchmark', '--cases', 'arithmetic_full', 'ideas_full',
                                       '--thinking', 'off', '--catalog', 'descriptions', '--output', str(output)]), \
                    patch('httpx.Client') as factory, patch('builtins.print'):
                factory.return_value.__enter__.return_value = client
                self.assertEqual(main(), 0)
            report = json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(client.post.call_count, 1)
            self.assertEqual(report['catalog_mode'], 'descriptions')
            self.assertEqual(report['rows'][0]['catalog_mode'], 'descriptions')
            self.assertIn('Catálogo de metadados declarados',
                          client.post.call_args.kwargs['json']['messages'][0]['content'])
            catalog_prompt = client.post.call_args.kwargs['json']['messages'][0]['content']
            catalog = json.loads(catalog_prompt.split('validação do host):\n', 1)[1])
            self.assertEqual(len(catalog), 48)
            self.assertEqual(len({entry['name'] for entry in catalog}), 48)
            self.assertTrue(all(set(entry) == {'name', 'description'} for entry in catalog))
            self.assertIs(report['thinking'], False)
            self.assertIs(client.post.call_args.kwargs['json']['think'], False)
            self.assertEqual(report['attempted_cases'], ['arithmetic_full'])
            self.assertEqual(report['skipped_cases'], ['ideas_full'])
            self.assertFalse(report['pass'])
            self.assertEqual(report['max_selected'], 8)
            self.assertEqual(report['max_output_tokens'], 96)
            self.assertEqual(report['wire_schema_format'], 'json-schema-lowercase-types-v1')
            self.assertFalse(fixtures[0].base.exists())
            self.assertFalse(fixtures[0]._cleanups)
            self.assertIsNone(fixtures[0]._asyncioRunner._loop)

    def test_general_answer_does_not_require_discovery(self):
        client = Mock()
        client.post.return_value = response('42')
        row = run_case(client, self.provider, TOOLS, 'Policies stay unchanged.', 'arithmetic_full')
        self.assertTrue(row['quality_pass'])
        self.assertEqual(row['tools_dispatched'], 0)
        self.assertEqual(client.post.call_count, 1)
        self.assertEqual(row['requests'][0]['exposed_names'], [SELECTOR])

    def test_discovery_then_tool_decision_native_name_pair_without_execution(self):
        client = Mock()
        client.post.side_effect = [response(name=SELECTOR, args={'names': ['listar_ideias']}),
                                   response(name='listar_ideias')]
        row = run_case(client, self.provider, TOOLS, 'Policies unchanged.', 'ideas_full')
        self.assertTrue(row['quality_pass'])
        self.assertEqual(row['tools_dispatched'], 0)
        second = client.post.call_args_list[1].kwargs['json']
        receipt = second['messages'][-1]
        selector_call = second['messages'][-2]['tool_calls'][0]
        self.assertEqual(receipt['tool_name'], SELECTOR)
        self.assertEqual(selector_call['function']['name'], SELECTOR)
        result = json.loads(receipt['content'])
        self.assertFalse(result['authorization_granted'])
        self.assertFalse(result['executed'])
        self.assertEqual(row['requests'][1]['exposed_names'], [SELECTOR, 'listar_ideias'])

    def test_thinking_override_is_explicit_per_request_and_does_not_change_policy(self):
        from copy import deepcopy
        before = deepcopy(TOOLS)
        for thinking in (None, False, True):
            with self.subTest(thinking=thinking):
                client = Mock()
                client.post.side_effect = [response(name=SELECTOR, args={'names': ['listar_ideias']}),
                                           response(name='listar_ideias')]
                row = run_case(client, self.provider, TOOLS, 'Policies unchanged.', 'ideas_full',
                               thinking=thinking)
                self.assertTrue(row['quality_pass'])
                self.assertIs(row['thinking'], thinking)
                for call in client.post.call_args_list:
                    payload = call.kwargs['json']
                    if thinking is None:
                        self.assertNotIn('think', payload)
                    else:
                        self.assertIs(payload['think'], thinking)
                    self.assertIn('Policies unchanged.', payload['messages'][0]['content'])
                    self.assertEqual(payload['options']['num_predict'], 96)
                    self.assertEqual(payload['options']['temperature'], 0)
                self.assertEqual(TOOLS, before)
        for invalid in ('false', 0, 1, []):
            client = Mock()
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                run_case(client, self.provider, TOOLS, 'Policies.', 'ideas_full', thinking=invalid)
            client.post.assert_not_called()

    def test_direct_non_exposed_call_is_rejected(self):
        client = Mock()
        client.post.return_value = response(name='listar_ideias')
        row = run_case(client, self.provider, TOOLS, 'Policies.', 'ideas_full')
        self.assertFalse(row['quality_pass'])
        self.assertEqual(row['quality_reason'], 'called_schema_not_exposed')

    def test_repeated_discovery_and_unknown_names_fail_without_retry(self):
        for names in (['missing'], ['listar_ideias']):
            client = Mock()
            client.post.return_value = response(name=SELECTOR, args={'names': names})
            row = run_case(client, self.provider, TOOLS, 'Policies.', 'ideas_full')
            self.assertFalse(row['quality_pass'])
            self.assertLessEqual(client.post.call_count, 2)
            self.assertEqual(row['tools_dispatched'], 0)

    def test_incomplete_response_preserves_metrics_without_decoding_or_discovery(self):
        for ending in ({'done': False}, {'done': True, 'done_reason': 'length'}):
            with self.subTest(ending=ending):
                client = Mock()
                raw = {'message': {'content': '', 'tool_calls': [{'function': {
                    'name': SELECTOR, 'arguments': {'names': ['listar_ideias']}}}]},
                    'eval_count': 96, 'prompt_eval_count': 3300,
                    'prompt_eval_duration': 123000000, 'eval_duration': 456000000,
                    'load_duration': 12000000, **ending}
                raw['message']['thinking'] = 'PRIVATE_THOUGHT_NOT_FOR_REPORT'
                client.post.return_value.json.return_value = raw
                with patch.object(self.provider, '_decode_message',
                                  side_effect=AssertionError('Incomplete calls must not be decoded')):
                    row = run_case(client, self.provider, TOOLS, 'Policies.', 'ideas_full')
                self.assertFalse(row['quality_pass'])
                self.assertFalse(row['pass_threshold'])
                self.assertEqual(row['quality_reason'], 'incomplete_model_response')
                self.assertEqual(client.post.call_count, 1)
                request = row['requests'][0]
                self.assertEqual(request['eval_count'], 96)
                self.assertEqual(request['prompt_eval_duration'], 123000000)
                self.assertEqual(request['incomplete_message_shape']['raw_tool_calls_count'], 1)
                self.assertEqual(request['response_shape']['thinking_chars'],
                                 len('PRIVATE_THOUGHT_NOT_FOR_REPORT'))
                self.assertNotIn('PRIVATE_THOUGHT_NOT_FOR_REPORT', json.dumps(row))
                self.assertNotIn('incomplete_message', request)
                self.assertEqual(request['done'], ending['done'])
                self.assertEqual(request['done_reason'], ending.get('done_reason'))
                self.assertIn('error', request)
                self.assertNotIn('calls', request)

    def test_timeout_stops_same_case_before_next_discovery_request(self):
        client = Mock()
        client.post.side_effect = httpx.ReadTimeout('synthetic timeout')
        row = run_case(client, self.provider, TOOLS, 'Policies.', 'ideas_full')
        self.assertTrue(row['stopped_after_timeout'])
        self.assertFalse(row['pass_threshold'])
        self.assertEqual(client.post.call_count, 1)


if __name__ == '__main__':
    unittest.main()
