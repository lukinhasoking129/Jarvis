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
        self.assertEqual(len(EXTRA_CASES), 4)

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
            for row in report['rows']:
                self.assertTrue(row['quality_pass'])
                self.assertTrue(row['pass_threshold'])
                self.assertEqual(row['tools'], 48)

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
