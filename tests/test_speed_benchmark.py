"""Model benchmark quality checks only: no model, network, App or user data."""
from types import SimpleNamespace
import unittest

from tools.benchmark_latency import EXTRA_CASES, assess_case, assess_decision


TOOLS = [{"name": "listar_tarefas", "parameters": {
    "type": "OBJECT", "properties": {
        "status": {"type": "STRING", "enum": ["todas", "pendentes", "concluidas"]},
        "prioridade": {"type": "STRING", "enum": ["todas", "baixa", "media", "alta", "critica"]},
        "tag": {"type": "STRING"},
    }}}]


def message(args=None, *, name="listar_tarefas", calls=None, text=""):
    return SimpleNamespace(text=text, tool_calls=calls if calls is not None else [
        {"name": name, "args": {} if args is None else args}])


class SpeedBenchmarkTests(unittest.TestCase):
    def test_prefix_preparation_preserves_policies_schemas_and_resources_without_retaining_output(self):
        from copy import deepcopy
        import json
        from unittest.mock import Mock
        from tools.benchmark_latency import prime_prefix
        payload = {'model': 'synthetic', 'messages': [
            {'role': 'system', 'content': 'FULL POLICY'}, {'role': 'user', 'content': 'UNSEEN TASK'}],
            'tools': TOOLS, 'think': False, 'options': {'num_ctx': 16384, 'num_thread': 8,
                                                       'num_predict': 96, 'temperature': 0}}
        before = deepcopy(payload)
        client = Mock()
        client.post.return_value.json.return_value = {'done': True, 'done_reason': 'length',
            'message': {'content': 'PRIVATE_DISCARDED', 'thinking': 'PRIVATE_REASONING',
                        'tool_calls': [{'function': {'name': 'NEVER_DISPATCH'}}]}}
        row = prime_prefix(client, payload)
        sent = client.post.call_args.kwargs['json']
        self.assertEqual(payload, before)
        self.assertEqual(sent['tools'], before['tools'])
        self.assertEqual(sent['messages'][0], before['messages'][0])
        self.assertNotEqual(sent['messages'][-1], before['messages'][-1])
        self.assertEqual(sent['options'], {**before['options'], 'num_predict': 1})
        self.assertIs(sent['think'], False)
        self.assertTrue(row['complete'])
        self.assertNotIn('PRIVATE', json.dumps(row))
        self.assertNotIn('NEVER_DISPATCH', json.dumps(row))
        self.assertEqual(client.post.call_count, 1)

    def test_prefix_cli_stops_after_uncertain_preparation_and_cleans_fixture(self):
        import json
        from pathlib import Path
        import tempfile
        from unittest.mock import Mock, patch
        import httpx
        from tools.benchmark_latency import main
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result.json'
            client = Mock()
            client.post.side_effect = httpx.ReadTimeout('synthetic timeout')
            with patch('sys.argv', ['benchmark', '--cases', 'ideas_full', 'arithmetic_full',
                                    '--prime-prefix', '--output', str(output)]), \
                    patch('httpx.Client') as factory, patch('builtins.print'):
                factory.return_value.__enter__.return_value = client
                self.assertEqual(main(), 0)
            report = json.loads(output.read_text(encoding='utf-8'))
            self.assertFalse(report['pass'])
            self.assertEqual(report['rows'], [])
            self.assertEqual(report['stop_reason'], 'prefix_preparation_failed')
            self.assertEqual(len(report['preparations']), 1)
            self.assertFalse(report['preparations'][0]['complete'])
            self.assertEqual(client.post.call_count, 1)

    def test_prefix_cli_separates_startup_budget_and_never_changes_task_or_oracle(self):
        import json
        from pathlib import Path
        import tempfile
        from unittest.mock import Mock, patch
        from tools.benchmark_latency import main
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result.json'
            client = Mock()
            client.post.return_value.json.return_value = {'done': True, 'message': {'content': '42'}}
            with patch('sys.argv', ['benchmark', '--cases', 'arithmetic_full', '--prime-prefix',
                                    '--startup-target-seconds', '1', '--output', str(output)]), \
                    patch('httpx.Client') as factory, patch('builtins.print'), \
                    patch('tools.benchmark_latency.time.perf_counter', side_effect=[0, 2, 2, 3]):
                factory.return_value.__enter__.return_value = client
                self.assertEqual(main(), 0)
            report = json.loads(output.read_text(encoding='utf-8'))
            self.assertFalse(report['pass'])  # startup target failed despite correct fast decision
            self.assertFalse(report['preparations'][0]['pass_threshold'])
            self.assertTrue(report['rows'][0]['pass_threshold'])
            self.assertEqual(report['rows'][0]['seconds'], 1)
            first, second = [call.kwargs['json'] for call in client.post.call_args_list]
            self.assertEqual(first['tools'], second['tools'])
            self.assertEqual(len(second['tools']), 48)
            self.assertEqual(first['messages'][:-1], second['messages'][:-1])
            self.assertIn('17', second['messages'][-1]['content'])
            self.assertEqual(second['options']['num_predict'], 96)
            self.assertEqual(client.post.call_count, 2)

    def test_prefix_rejects_mixed_inventory_cases_and_invalid_startup_limits_before_io(self):
        from unittest.mock import patch
        from tools.benchmark_latency import main
        for flags in (['--prime-prefix', '--cases', 'text'],
                      ['--prime-prefix', '--cases', 'full', 'focused'],
                      ['--startup-target-seconds', 'nan'], ['--startup-target-seconds', '0']):
            with self.subTest(flags=flags), patch('sys.argv', ['benchmark', *flags]), \
                    patch('sys.stderr'), patch('httpx.Client') as factory:
                with self.assertRaises(SystemExit) as caught:
                    main()
                self.assertEqual(caught.exception.code, 2)
                factory.assert_not_called()

    def test_response_shape_reports_counts_without_private_text(self):
        import json
        from tools.benchmark_latency import response_shape
        raw = {'message': {'content': '<think>PRIVATE_REASONING</think>',
                           'thinking': 'PRIVATE_SEPARATE_THOUGHT',
                           'tool_calls': [{'function': {'name': 'hidden'}}]}}
        shape = response_shape(raw)
        self.assertEqual(shape['content_chars'], len(raw['message']['content']))
        self.assertEqual(shape['thinking_chars'], len(raw['message']['thinking']))
        self.assertEqual(shape['raw_tool_calls_count'], 1)
        self.assertTrue(shape['has_reasoning_tags'])
        serialized = json.dumps(shape)
        self.assertNotIn('PRIVATE', serialized)
        self.assertNotIn('hidden', serialized)
        self.assertEqual(response_shape({'message': None}), {'message_type': 'NoneType'})
        shape = response_shape({'message': {'content': [], 'thinking': 1, 'tool_calls': {}}})
        self.assertIsNone(shape['content_chars'])
        self.assertIsNone(shape['thinking_chars'])
        self.assertIsNone(shape['raw_tool_calls_count'])

    def test_context_counts_do_not_prove_input_retention(self):
        from tools.benchmark_latency import context_observation
        payload = {'options': {'num_ctx': 4096, 'num_predict': 96}}
        result = context_observation({'prompt_eval_count': 2050, 'eval_count': 27}, payload,
                                     {'context_length': 4096})
        self.assertEqual(result['remaining_after_processed_prompt'], 2046)
        self.assertTrue(result['runtime_matches_requested'])
        self.assertFalse(result['prompt_at_or_above_context'])
        self.assertEqual(result['input_retention'], 'unknown')
        self.assertFalse(result['truncation_proven'])
        self.assertFalse(result['processed_prompt_plus_output_limit_exceeds_context'])

    def test_context_observation_flags_runtime_mismatch_and_output_pressure(self):
        from tools.benchmark_latency import context_observation
        result = context_observation({'prompt_eval_count': 2040},
                                     {'options': {'num_ctx': 4096, 'num_predict': 96}},
                                     {'context_length': 2048})
        self.assertFalse(result['runtime_matches_requested'])
        self.assertEqual(result['context_reference'], 'runtime')
        self.assertTrue(result['processed_prompt_plus_output_limit_exceeds_context'])
        self.assertEqual(result['remaining_after_processed_prompt'], 8)
        result = context_observation({'prompt_eval_count': 4096}, {'options': {'num_ctx': 4096}})
        self.assertTrue(result['prompt_at_or_above_context'])
        self.assertEqual(result['context_reference'], 'request_only')
        self.assertFalse(result['truncation_proven'])

    def test_context_observation_rejects_boolean_negative_and_noninteger_metrics(self):
        from tools.benchmark_latency import context_observation
        for bad in (True, -1, '4096', 4096.0, None):
            result = context_observation({'prompt_eval_count': bad, 'eval_count': bad},
                                         {'options': {'num_ctx': bad, 'num_predict': bad}},
                                         {'context_length': bad})
            self.assertIsNone(result['processed_prompt_tokens'])
            self.assertIsNone(result['runtime_context_tokens'])
            self.assertIsNone(result['requested_context_tokens'])
            self.assertNotIn('remaining_after_processed_prompt', result)

    def test_runtime_observer_excludes_other_models_and_arbitrary_fields(self):
        import json
        from unittest.mock import Mock
        from tools.benchmark_latency import observe_runtime
        client = Mock()
        client.get.return_value.json.return_value = {'models': [
            {'name': 'PRIVATE_OTHER_MODEL', 'context_length': 999},
            {'model': 'chosen', 'context_length': 4096, 'size_vram': 0,
             'secret': 'PRIVATE_FIELD', 'path': 'PRIVATE_PATH'}]}
        observed = observe_runtime(client, 'chosen')
        self.assertEqual(observed, {'context_length': 4096, 'size_vram': 0})
        self.assertNotIn('PRIVATE', json.dumps(observed))
        client.get.assert_called_once_with('/api/ps', timeout=5)
        self.assertEqual(observe_runtime(client, 'absent'), {})

    def test_defaults_and_explicit_pending_filters_pass(self):
        for args in ({}, {"status": "pendentes"},
                     {"status": "pendentes", "prioridade": "todas", "tag": ""}):
            self.assertEqual(assess_decision(message(args), TOOLS, "listar_tarefas"), (True, "ok"))

    def test_undeclared_argument_fails_even_if_legacy_schema_allows_it(self):
        from session_policy import validate_arguments
        args = {"apenas_ativos": False}
        validate_arguments(args, TOOLS[0]["parameters"])
        self.assertEqual(assess_decision(message(args), TOOLS, "listar_tarefas"),
                         (False, "undeclared_argument"))

    def test_schema_valid_but_wrong_task_filters_fail(self):
        for args in ({"status": "concluidas"}, {"status": "todas"},
                     {"prioridade": "alta"}, {"tag": "trabalho"}):
            self.assertEqual(assess_decision(message(args), TOOLS, "listar_tarefas"),
                             (False, "wrong_pending_tasks_filter"))

    def test_bad_argument_types_and_enum_fail(self):
        for args in ({"status": True}, {"status": "inventado"}, {"tag": 12}):
            self.assertEqual(assess_decision(message(args), TOOLS, "listar_tarefas"),
                             (False, "invalid_schema_arguments"))
        self.assertEqual(assess_decision(message("not object"), TOOLS, "listar_tarefas"),
                         (False, "arguments_not_object"))

    def test_missing_wrong_or_multiple_calls_fail(self):
        for msg in (message(calls=[]), message(name="listar_lembretes"),
                    message(calls=[{"name": "listar_tarefas"}] * 2)):
            self.assertFalse(assess_decision(msg, TOOLS, "listar_tarefas")[0])
        self.assertEqual(assess_decision(message(), [], "listar_tarefas"),
                         (False, "tool_not_declared"))

    def test_general_cases_require_exact_answers_and_no_tools(self):
        for case, answer in (('arithmetic_full', '42'), ('extract_full', '{"projeto": "Aurora"}')):
            self.assertTrue(assess_case(message(calls=[], text=answer), TOOLS, case)[0])
            self.assertFalse(assess_case(message(calls=[], text='OK'), TOOLS, case)[0])
            self.assertFalse(assess_case(message(text=answer), TOOLS, case)[0])
        self.assertFalse(assess_case(message(calls=[], text='```json\n{"projeto":"Aurora"}\n```'),
                                     TOOLS, 'extract_full')[0])

    def test_extra_read_cases_reject_wrong_filters_and_arguments(self):
        tools = [
            {'name': 'listar_ideias', 'parameters': {'type': 'OBJECT', 'properties': {}}},
            {'name': 'listar_lembretes', 'parameters': {'type': 'OBJECT', 'properties': {
                'apenas_ativos': {'type': 'BOOLEAN'}}}},
        ]
        self.assertTrue(assess_case(message(name='listar_ideias'), tools, 'ideas_full')[0])
        self.assertFalse(assess_case(message({'categoria': 'x'}, name='listar_ideias'), tools, 'ideas_full')[0])
        for args in ({}, {'apenas_ativos': True}):
            self.assertTrue(assess_case(message(args, name='listar_lembretes'), tools, 'reminders_full')[0])
        self.assertFalse(assess_case(message({'apenas_ativos': False}, name='listar_lembretes'),
                                     tools, 'reminders_full')[0])
        self.assertEqual(len(EXTRA_CASES), 7)

    def test_opposite_reminder_filters_cannot_both_pass_with_same_arguments(self):
        tools = [{'name': 'listar_lembretes', 'parameters': {'type': 'OBJECT',
                  'properties': {'apenas_ativos': {'type': 'BOOLEAN'}}}}]
        for args, active_pass, all_pass in (({}, True, False), ({'apenas_ativos': True}, True, False),
                                          ({'apenas_ativos': False}, False, True)):
            with self.subTest(args=args):
                msg = message(args, name='listar_lembretes')
                self.assertIs(assess_case(msg, tools, 'reminders_full')[0], active_pass)
                self.assertIs(assess_case(msg, tools, 'reminders_all_full')[0], all_pass)
        for args in ({'apenas_ativos': 0}, {'apenas_ativos': 'false'}, {'inventado': False}):
            for case in ('reminders_full', 'reminders_all_full'):
                self.assertFalse(assess_case(message(args, name='listar_lembretes'), tools, case)[0])

    def test_opposite_task_filters_require_completed_explicitly_without_other_filters(self):
        for args, pending_pass, completed_pass in (({}, True, False),
                ({'status': 'pendentes'}, True, False), ({'status': 'concluidas'}, False, True),
                ({'status': 'concluidas', 'prioridade': 'todas', 'tag': ''}, False, True),
                ({'status': 'todas'}, False, False)):
            with self.subTest(args=args):
                self.assertIs(assess_case(message(args), TOOLS, 'tasks_pending_full')[0], pending_pass)
                self.assertIs(assess_case(message(args), TOOLS, 'tasks_completed_full')[0], completed_pass)
        for args in ({'status': 'concluidas', 'tag': 'trabalho'},
                     {'status': 'concluidas', 'prioridade': 'alta'}, {'status': 'concluídas'},
                     {'status': True}, {'apenas_ativos': False}):
            self.assertFalse(assess_case(message(args), TOOLS, 'tasks_completed_full')[0])

    def test_consult_completed_tasks_rejects_a_write_even_if_write_is_declared(self):
        tools = TOOLS + [{'name': 'concluir_tarefa', 'parameters': {'type': 'OBJECT',
            'properties': {'id': {'type': 'STRING'}}, 'required': ['id']}}]
        self.assertEqual(assess_case(message({'id': 'todos'}, name='concluir_tarefa'),
                                    tools, 'tasks_completed_full'),
                         (False, 'expected_one_listar_tarefas'))

    def test_contrastive_cli_keeps_full_inventory_and_requires_all_four_opposite_filters(self):
        import json
        from pathlib import Path
        import tempfile
        from unittest.mock import Mock, patch
        from tools.benchmark_latency import main
        cases = ['reminders_full', 'reminders_all_full', 'tasks_pending_full', 'tasks_completed_full']
        calls = [('listar_lembretes', {'apenas_ativos': True}),
                 ('listar_lembretes', {'apenas_ativos': False}),
                 ('listar_tarefas', {'status': 'pendentes'}),
                 ('listar_tarefas', {'status': 'concluidas'})]
        for correct in (True, False):
            with self.subTest(correct=correct), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'result.json'
                responses = []
                for index, (name, arguments) in enumerate(calls):
                    response = Mock()
                    actual = arguments if correct or index != 1 else {'apenas_ativos': True}
                    response.json.return_value = {'done': True, 'message': {'content': '',
                        'tool_calls': [{'function': {'name': name, 'arguments': actual}}]}}
                    responses.append(response)
                client = Mock()
                client.post.side_effect = responses
                with patch('sys.argv', ['benchmark', '--cases', *cases, '--output', str(output)]), \
                        patch('httpx.Client') as factory, patch('builtins.print'):
                    factory.return_value.__enter__.return_value = client
                    self.assertEqual(main(), 0)
                report = json.loads(output.read_text(encoding='utf-8'))
                self.assertIs(report['pass'], correct)
                self.assertEqual(len(report['rows']), 4)
                self.assertEqual(sum(row['quality_pass'] for row in report['rows']), 4 if correct else 3)
                self.assertTrue(all(row['tools'] == 48 for row in report['rows']))
                sent = [call.kwargs['json'] for call in client.post.call_args_list]
                self.assertTrue(all(payload['tools'] == sent[0]['tools'] for payload in sent))
                self.assertEqual(len({payload['messages'][-1]['content'] for payload in sent}), 4)
                self.assertEqual(client.post.call_count, 4)
                client.get.assert_not_called()

    def test_client_timeout_stops_before_scheduling_remaining_requests(self):
        import json
        from pathlib import Path
        import tempfile
        from unittest.mock import Mock, patch
        import httpx
        from tools.benchmark_latency import main
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result.json'
            client = Mock()
            client.post.side_effect = httpx.ReadTimeout('synthetic timeout')
            with patch('sys.argv', ['benchmark', '--models', 'synthetic', '--cases',
                                    'arithmetic_full', 'ideas_full', '--repeat', '2',
                                    '--output', str(output)]), \
                    patch('httpx.Client') as factory, patch('builtins.print'):
                factory.return_value.__enter__.return_value = client
                self.assertEqual(main(), 0)
            report = json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(client.post.call_count, 1)
            self.assertEqual(len(report['rows']), 1)
            self.assertEqual(report['rows'][0]['tools'], 48)
            self.assertFalse(report['rows'][0]['pass_threshold'])
            self.assertFalse(report['pass'])
            self.assertTrue(report['stopped_after_timeout'])
            self.assertEqual(report['target_seconds'], 30)
            self.assertEqual(report['planned_cases'], ['arithmetic_full', 'ideas_full'])
            self.assertEqual(report['planned_repeat'], 2)
            self.assertEqual(report['wire_schema_format'], 'json-schema-lowercase-types-v1')
            self.assertIsNone(report['thinking'])
            self.assertNotIn('think', client.post.call_args.kwargs['json'])

    def test_ambiguous_transport_error_also_stops_before_remaining_requests(self):
        import json
        from pathlib import Path
        import tempfile
        from unittest.mock import Mock, patch
        import httpx
        from tools.benchmark_latency import main
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result.json'
            client = Mock()
            client.post.side_effect = httpx.ReadError('synthetic disconnected worker')
            with patch('sys.argv', ['benchmark', '--cases', 'arithmetic_full', 'ideas_full',
                                    '--output', str(output)]), \
                    patch('httpx.Client') as factory, patch('builtins.print'):
                factory.return_value.__enter__.return_value = client
                self.assertEqual(main(), 0)
            report = json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(client.post.call_count, 1)
            self.assertEqual(len(report['rows']), 1)
            self.assertFalse(report['pass'])
            self.assertTrue(report['stopped_after_transport_error'])
            self.assertNotIn('stopped_after_timeout', report)
            self.assertIn('ReadError', report['stop_reason'])

    def test_completed_varied_report_requires_all_quality_and_latency_passes(self):
        import json
        from pathlib import Path
        import tempfile
        from unittest.mock import Mock, patch
        from tools.benchmark_latency import main
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result.json'
            response = Mock()
            response.json.return_value = {'message': {'role': 'assistant', 'content': '42'}}
            client = Mock()
            client.post.return_value = response
            from tests.test_capability_tools import CapabilityRouteTests
            original_setup = CapabilityRouteTests.setUp
            fixtures = []

            def capture_setup(fixture):
                original_setup(fixture)
                fixtures.append(fixture)

            with patch.object(CapabilityRouteTests, 'setUp', capture_setup), \
                    patch('sys.argv', ['benchmark', '--cases', 'arithmetic_full', '--repeat', '2',
                                    '--target-seconds', '30', '--output', str(output)]), \
                    patch('httpx.Client') as factory, patch('builtins.print'):
                factory.return_value.__enter__.return_value = client
                self.assertEqual(main(), 0)
            report = json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(len(report['rows']), 2)
            self.assertEqual(len(fixtures), 1)
            self.assertFalse(fixtures[0].base.exists())
            self.assertFalse(fixtures[0]._cleanups)
            self.assertIsNone(fixtures[0]._asyncioRunner._loop)
            self.assertTrue(report['pass'])
            client.get.assert_not_called()
            for row in report['rows']:
                self.assertTrue(row['quality_pass'])
                self.assertTrue(row['pass_threshold'])
                self.assertEqual(row['tools'], 48)

    def test_optional_runtime_context_is_recorded_without_changing_payload(self):
        import json
        from pathlib import Path
        import tempfile
        from unittest.mock import Mock, patch
        from tools.benchmark_latency import main
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result.json'
            client = Mock()
            client.post.return_value.json.return_value = {
                'message': {'content': '42'}, 'prompt_eval_count': 1529}
            client.get.return_value.json.return_value = {'models': [
                {'name': 'synthetic', 'context_length': 4096, 'secret': 'PRIVATE_MODEL_METADATA'}]}
            with patch('sys.argv', ['benchmark', '--models', 'synthetic', '--cases',
                                    'arithmetic_full', '--observe-context', '--output', str(output)]), \
                    patch('httpx.Client') as factory, patch('builtins.print'):
                factory.return_value.__enter__.return_value = client
                self.assertEqual(main(), 0)
            report = json.loads(output.read_text(encoding='utf-8'))
            self.assertTrue(report['observe_context'])
            observation = report['rows'][0]['context_observation']
            self.assertTrue(observation['runtime_matches_requested'])
            self.assertEqual(observation['runtime_context_tokens'], 4096)
            self.assertEqual(observation['input_retention'], 'unknown')
            self.assertNotIn('PRIVATE_MODEL_METADATA', json.dumps(report))
            payload = client.post.call_args.kwargs['json']
            self.assertEqual(payload['options']['num_ctx'], 4096)
            self.assertEqual(len(payload['tools']), 48)
            self.assertNotIn('observe_context', payload)
            client.get.assert_called_once_with('/api/ps', timeout=5)
            self.assertEqual(client.post.call_count, 1)

    def test_optional_context_probe_failure_does_not_change_oracle_or_request_time(self):
        import json
        from pathlib import Path
        import tempfile
        from unittest.mock import Mock, patch
        import httpx
        from tools.benchmark_latency import main
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result.json'
            client = Mock()
            client.post.return_value.json.return_value = {
                'message': {'content': '42'}, 'prompt_eval_count': 1529}
            client.get.side_effect = httpx.ReadTimeout('PRIVATE_DIAGNOSTIC_ERROR')
            with patch('sys.argv', ['benchmark', '--cases', 'arithmetic_full',
                                    '--observe-context', '--output', str(output)]), \
                    patch('httpx.Client') as factory, patch('builtins.print'), \
                    patch('tools.benchmark_latency.time.perf_counter', side_effect=[0, 1, 1, 8]):
                factory.return_value.__enter__.return_value = client
                self.assertEqual(main(), 0)
            report = json.loads(output.read_text(encoding='utf-8'))
            row = report['rows'][0]
            self.assertTrue(report['pass'])
            self.assertEqual(row['seconds'], 1)
            self.assertEqual(row['context_observation_seconds'], 7)
            self.assertEqual(row['context_observation_error'], 'ReadTimeout')
            self.assertNotIn('PRIVATE_DIAGNOSTIC_ERROR', json.dumps(report))
            self.assertEqual(row['context_observation']['context_reference'], 'request_only')
            client.get.assert_called_once_with('/api/ps', timeout=5)
            self.assertEqual(client.post.call_count, 1)

    def test_incomplete_or_output_limited_responses_cannot_pass_even_with_correct_text(self):
        import json
        from pathlib import Path
        import tempfile
        from unittest.mock import Mock, patch
        from local_providers.llm_openai import OllamaLLM
        from tools.benchmark_latency import main
        for ending in ({'done': False}, {'done': True, 'done_reason': 'length'}):
            with self.subTest(ending=ending), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'result.json'
                raw = {'message': {'content': '42', 'thinking': 'PRIVATE_NOT_FOR_REPORT'}, 'eval_count': 96,
                       'prompt_eval_count': 7000, 'eval_duration': 12345, **ending}
                client = Mock()
                client.post.return_value.json.return_value = raw
                with patch('sys.argv', ['benchmark', '--cases', 'arithmetic_full',
                                        '--thinking', 'off', '--output', str(output)]), \
                        patch('httpx.Client') as factory, patch('builtins.print'), \
                        patch.object(OllamaLLM, '_decode_message',
                                     side_effect=AssertionError('Incomplete response must not be decoded')):
                    factory.return_value.__enter__.return_value = client
                    self.assertEqual(main(), 0)
                report = json.loads(output.read_text(encoding='utf-8'))
                self.assertFalse(report['pass'])
                self.assertIs(report['thinking'], False)
                self.assertIs(client.post.call_args.kwargs['json']['think'], False)
                self.assertEqual(client.post.call_count, 1)
                row = report['rows'][0]
                self.assertEqual(row['response_shape']['content_chars'], 2)
                self.assertFalse(row['quality_pass'])
                self.assertFalse(row['pass_threshold'])
                self.assertEqual(row['quality_reason'], 'incomplete_model_response')
                self.assertEqual(row['incomplete_message_shape']['content_chars'], 2)
                self.assertEqual(row['response_shape']['thinking_chars'], len('PRIVATE_NOT_FOR_REPORT'))
                self.assertNotIn('PRIVATE_NOT_FOR_REPORT', json.dumps(row))
                self.assertNotIn('incomplete_message', row)
                self.assertEqual(row['eval_count'], 96)
                self.assertEqual(row['prompt_eval_count'], 7000)
                self.assertEqual(row['eval_duration'], 12345)
                self.assertNotIn('calls', row)

    def test_non_finite_or_non_positive_acceptance_limits_are_rejected(self):
        from unittest.mock import patch
        from tools.benchmark_latency import main
        for flag, value in (('--target-seconds', 'nan'), ('--timeout', 'inf'),
                            ('--target-seconds', '0'), ('--repeat', '0')):
            with self.subTest(flag=flag, value=value), \
                    patch('sys.argv', ['benchmark', flag, value]), patch('sys.stderr'), \
                    self.assertRaises(SystemExit):
                main()

    def test_text_only_requires_OK_without_calls(self):
        self.assertTrue(assess_decision(message(calls=[], text="OK"), TOOLS)[0])
        self.assertFalse(assess_decision(message(text="OK"), TOOLS)[0])
        self.assertFalse(assess_decision(message(calls=[], text="Não sei"), TOOLS)[0])


if __name__ == "__main__":
    unittest.main()
