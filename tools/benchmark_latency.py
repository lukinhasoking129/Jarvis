r"""Synthetic loopback model benchmark; never dispatches tools or reads user data.

Usage: .venv\Scripts\python.exe -B tools/benchmark_latency.py --models qwen2.5:7b --cases text focused full
Reports contain only synthetic prompts/output and provider timing metrics.
"""
from __future__ import annotations
import argparse
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def response_shape(raw):
    """Record structural diagnostics, never raw reasoning or its text fragments."""
    message = raw.get('message')
    if not isinstance(message, dict):
        return {'message_type': type(message).__name__}
    content = message.get('content')
    thinking = message.get('thinking')
    calls = message.get('tool_calls')
    return {'message_type': 'dict', 'content_type': type(content).__name__,
            'content_chars': len(content) if isinstance(content, str) else None,
            'thinking_chars': len(thinking) if isinstance(thinking, str) else None,
            'raw_tool_calls_count': len(calls) if isinstance(calls, list) else None,
            'has_reasoning_tags': (any(tag in content.lower() for tag in
                ('<think>', '<thinking>', '<analysis>')) if isinstance(content, str) else False)}


def context_observation(raw, payload, runtime=None):
    """Numeric observations only; processed tokens cannot prove retained input.

    Ollama may count a prompt after truncation. Even a positive remaining budget
    is NOT proof that the entire serialized input (or its policies) was retained.
    """
    def nonnegative_int(value):
        return value if type(value) is int and value >= 0 else None

    options = payload.get('options', {})
    requested = nonnegative_int(options.get('num_ctx'))
    prompt = nonnegative_int(raw.get('prompt_eval_count'))
    generated = nonnegative_int(raw.get('eval_count'))
    output_limit = nonnegative_int(options.get('num_predict'))
    observed = nonnegative_int((runtime or {}).get('context_length'))
    reference = observed if observed and observed > 0 else requested
    result = {'requested_context_tokens': requested, 'runtime_context_tokens': observed,
              'processed_prompt_tokens': prompt, 'generated_tokens': generated,
              'requested_output_limit': output_limit,
              'input_retention': 'unknown', 'truncation_proven': False}
    if requested is not None and observed is not None:
        result['runtime_matches_requested'] = observed == requested
    if reference and prompt is not None:
        result['context_reference'] = 'runtime' if observed else 'request_only'
        result['prompt_at_or_above_context'] = prompt >= reference
        result['remaining_after_processed_prompt'] = reference - prompt
        if output_limit is not None:
            result['processed_prompt_plus_output_limit_exceeds_context'] = prompt + output_limit > reference
    return result


def observe_runtime(client, model):
    """Read only the selected resident model's numeric context, never prompts."""
    response = client.get('/api/ps', timeout=5)
    response.raise_for_status()
    models = response.json().get('models')
    if not isinstance(models, list):
        raise ValueError('Invalid runtime model list')
    for item in models:
        if isinstance(item, dict) and model in (item.get('name'), item.get('model')):
            # Deliberately omit other model identities, paths and arbitrary fields.
            return {key: item[key] for key in ('context_length', 'size_vram')
                    if type(item.get(key)) is int and item[key] >= 0}
    return {}


def assess_decision(message, tools, expected=None, *, task_status='pendentes'):
    """Check this synthetic task, not merely permissive schema acceptance.

    The host permits unspecified properties in some legacy declarations. They
    must not make an invented argument a successful model-quality benchmark.
    This never executes a tool or changes the host's validation policy.
    """
    calls = message.tool_calls or []
    if expected is None:
        passed = message.text.strip().strip('.!') == 'OK' and not calls
        return passed, 'ok' if passed else 'expected_only_OK'
    if len(calls) != 1 or calls[0].get('name') != expected:
        return False, 'expected_one_' + expected
    arguments = calls[0].get('args')
    if not isinstance(arguments, dict):
        return False, 'arguments_not_object'
    declaration = next((tool for tool in tools if tool['name'] == expected), None)
    if declaration is None:
        return False, 'tool_not_declared'
    schema = declaration['parameters']
    if set(arguments) - set(schema.get('properties', {})):
        return False, 'undeclared_argument'
    from session_policy import validate_arguments
    try:
        validate_arguments(arguments, schema)
    except (TypeError, ValueError):
        return False, 'invalid_schema_arguments'
    # Omitted status means pending in the real executor, never completed/all.
    if expected == 'listar_tarefas' and (
            arguments.get('status', 'pendentes') != task_status or
            arguments.get('prioridade', 'todas') != 'todas' or arguments.get('tag', '') != ''):
        return False, ('wrong_pending_tasks_filter' if task_status == 'pendentes' else 'wrong_requested_tasks_filter')
    return True, 'ok'


# Each task has an exact oracle; these are HTTP decisions, not tool execution.
EXTRA_CASES = {
    'arithmetic_full': ('Quanto é 17 + 25? Responda somente o número.', None, '42'),
    'extract_full': ('Do texto "Projeto: Aurora; prazo: sexta" extraia o nome do projeto. '
                     'Responda somente JSON: {"projeto":"Aurora"}.', None, {'projeto': 'Aurora'}),
    'ideas_full': ('Consulte e liste minhas ideias cadastradas.', 'listar_ideias', None),
    'reminders_full': ('Consulte meus lembretes ativos.', 'listar_lembretes', None),
    'reminders_all_full': ('Consulte todos os meus lembretes, incluindo os passados.', 'listar_lembretes', None),
    'tasks_pending_full': ('Consulte todas as minhas tarefas pendentes, sem filtro de prioridade ou tag.', 'listar_tarefas', None),
    'tasks_completed_full': ('Consulte todas as minhas tarefas concluídas, sem filtro de prioridade ou tag.', 'listar_tarefas', None),
}


def assess_case(message, tools, case, expected=None):
    if case not in EXTRA_CASES:
        return assess_decision(message, tools, expected)
    _, name, answer = EXTRA_CASES[case]
    if name is None:
        if message.tool_calls:
            return False, 'unexpected_tool_call'
        text = message.text.strip()
        if isinstance(answer, dict):
            try:
                passed = json.loads(text) == answer
            except (ValueError, TypeError):
                passed = False
        else:
            passed = text == answer
        return passed, 'ok' if passed else 'wrong_exact_answer'
    passed, reason = assess_decision(message, tools, name,
        task_status='concluidas' if case == 'tasks_completed_full' else 'pendentes')
    if not passed:
        return passed, reason
    arguments = message.tool_calls[0]['args']
    if name == 'listar_ideias' and arguments:
        return False, 'unexpected_ideas_filter'
    if name == 'listar_lembretes':
        requested_active = case != 'reminders_all_full'
        if arguments.get('apenas_ativos', True) is not requested_active:
            return False, ('wrong_active_reminders_filter' if requested_active else 'wrong_all_reminders_filter')
    return True, 'ok'


def prime_prefix(client, payload, *, target_seconds=180):
    """Experimental prefix preparation only; no decoding, receipts or dispatch.

    Keeps system messages and complete wire schemas. Replaces only the current
    synthetic user input; one generated token is discarded without interpretation.
    Startup cost must be accepted separately, never hidden inside a warm SLA.
    """
    from copy import deepcopy
    prepared = deepcopy(payload)
    if not prepared.get('messages') or prepared['messages'][-1].get('role') != 'user':
        raise ValueError('Prefix preparation requires a final synthetic user message')
    prepared['messages'][-1] = {'role': 'user', 'content': 'Preparação sintética; responda apenas OK, sem executar ações.'}
    prepared.setdefault('options', {})['num_predict'] = 1
    row = {'scope': 'Discarded synthetic prefix preparation; no decoding or dispatch.',
           'target_seconds': target_seconds, 'max_output_tokens': 1,
           'payload_chars': len(json.dumps(prepared, ensure_ascii=False)),
           'complete': False, 'pass_threshold': False}
    started = time.perf_counter()
    try:
        response = client.post('/api/chat', json=prepared)
        response.raise_for_status()
        raw = response.json()
        row['response_shape'] = response_shape(raw)
        row.update({key: raw.get(key) for key in ('done', 'done_reason', 'prompt_eval_count',
            'prompt_eval_duration', 'eval_count', 'eval_duration', 'load_duration')})
        # Output-limit endings are expected ONLY for preparation, never a decision PASS.
        row['complete'] = raw.get('done') is True
        if not row['complete']:
            row['error'] = 'Incomplete prefix preparation'
    except Exception as exc:
        row['error'] = type(exc).__name__ + ': ' + str(exc)
    row['seconds'] = round(time.perf_counter() - started, 6)
    row['pass_threshold'] = row['complete'] and row['seconds'] < target_seconds
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--models', nargs='+', default=['qwen2.5:7b'])
    parser.add_argument('--cases', nargs='+', choices=('text', 'focused', 'full', *EXTRA_CASES),
                        default=['text', 'focused', 'full'])
    parser.add_argument('--target-seconds', type=float, default=30,
                        help='Per-request acceptance threshold, including load and prompt evaluation')
    parser.add_argument('--ctx', type=int, default=4096)
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--thinking', choices=('default', 'on', 'off'), default='default',
                        help='Experimental native think flag; default omits the field')
    parser.add_argument('--compact', action='store_true', help='Use candidate compact wording; policies remain.')
    parser.add_argument('--identity', action='store_true', help='Include the actual host runtime identity snapshot.')
    parser.add_argument('--observe-context', action='store_true',
                        help='Read selected model context from /api/ps after a response; does not prove input retention.')
    parser.add_argument('--prime-prefix', action='store_true',
                        help='Experimental full-prefix preparation, cost and output discarded separately; full inventory cases only')
    parser.add_argument('--startup-target-seconds', type=float, default=180,
                        help='Separate acceptance limit for experimental prefix preparation')
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--timeout', type=float, default=90)
    parser.add_argument('--output', default='reports/speed/baseline.json')
    args = parser.parse_args()
    if (not math.isfinite(args.target_seconds) or not math.isfinite(args.timeout)
            or args.target_seconds <= 0 or args.timeout <= 0 or args.repeat < 1):
        parser.error('target-seconds, timeout and repeat must be finite and positive')
    if not math.isfinite(args.startup_target_seconds) or args.startup_target_seconds <= 0:
        parser.error('startup-target-seconds must be finite and positive')
    if args.prime_prefix and any(case not in ('full', *EXTRA_CASES) for case in args.cases):
        parser.error('prime-prefix requires the same full inventory for every planned case')
    thinking = {'default': None, 'on': True, 'off': False}[args.thinking]
    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='jarvis-speed-') as temporary:
        home = Path(temporary)
        env = {key: str(home) for key in ('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'JARVIS_DATA_DIR')}
        with patch.dict(os.environ, env), patch.object(Path, 'home', return_value=home):
            from tests.test_capability_tools import CapabilityRouteTests
            from local_providers.llm_openai import OllamaLLM
            from local_providers.base import Msg
            from system_prompts import get_system_prompt, LOCAL_LANGUAGE_POLICY
            import httpx
            fixture = CapabilityRouteTests('test_actual_declarations_all_survive_host_64_tool_40000_char_budget')
            # Manual IsolatedAsyncioTestCase fixtures need their runner for cleanups.
            fixture._setupAsyncioRunner()
            try:
                fixture.setUp()
                all_tools = fixture.tools
                rows = []
                data = {'scope': 'Synthetic HTTP model decisions only; no tools dispatched, no personal data, no audio.',
                        'context': args.ctx, 'threads': args.threads, 'compact': args.compact,
                        'identity': args.identity, 'target_seconds': args.target_seconds,
                        'observe_context': args.observe_context,
                        'thinking': thinking, 'prime_prefix': args.prime_prefix,
                        'startup_target_seconds': args.startup_target_seconds, 'preparations': [],
                        'wire_schema_format': 'json-schema-lowercase-types-v1',
                        'planned_cases': list(args.cases), 'planned_models': list(args.models),
                        'planned_repeat': args.repeat,
                        'pass': False, 'rows': rows}
                with httpx.Client(base_url='http://127.0.0.1:11434', trust_env=False,
                                  timeout=args.timeout, follow_redirects=False) as client:
                    for model in args.models:
                        provider = OllamaLLM({'model': model, 'native_api': True,
                            'num_ctx': args.ctx, 'num_thread': args.threads, 'num_gpu': 0,
                            'keep_alive': '10m'})
                        prepared_model = False
                        for repeat in range(args.repeat):
                            for case in args.cases:
                                text = 'Responda apenas: OK'
                                tools = []
                                expected = None
                                if case in EXTRA_CASES:
                                    text, expected, _ = EXTRA_CASES[case]
                                    tools = all_tools
                                elif case != 'text':
                                    text = 'Mostre minhas tarefas pendentes.'
                                    expected = 'listar_tarefas'
                                    tools = all_tools if case == 'full' else [t for t in all_tools if t['name'] == expected]
                                composer = get_system_prompt
                                if args.compact:
                                    from system_prompts import get_compact_system_prompt
                                    composer = get_compact_system_prompt
                                prompt = composer(memory_enabled=True, web_enabled=case == 'full' or case in EXTRA_CASES, tools=tools)
                                if args.identity:
                                    from runtime_identity import build_runtime_identity
                                    prompt = build_runtime_identity(
                                        provider={'id': 'llm:ollama', 'native_api': True, 'allow_cloud': False},
                                        model=model, tools=tools,
                                        voice={'stt': 'Whisper CPU', 'tts': 'Piper instalado ou texto'},
                                        privacy_domain='local', limits={'max_tools': 64, 'max_tool_calls': 8}) + '\n\n' + prompt
                                payload = provider._build_payload([Msg(role='system', text=prompt),
                                    Msg(role='system', text=LOCAL_LANGUAGE_POLICY), Msg(role='user', text=text)],
                                    tools, temperature=0, max_tokens=96, stream=False)
                                if thinking is not None:
                                    payload['think'] = thinking
                                if args.prime_prefix and not prepared_model:
                                    preparation = prime_prefix(client, payload, target_seconds=args.startup_target_seconds)
                                    preparation['model'] = model
                                    data['preparations'].append(preparation)
                                    prepared_model = True
                                    output.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
                                    print(json.dumps({'preparation': preparation}, ensure_ascii=False), flush=True)
                                    if not preparation['complete']:
                                        data['stop_reason'] = 'prefix_preparation_failed'
                                        output.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
                                        return 0  # no request may queue behind uncertain preparation work
                                row = {'model': model, 'case': case, 'repeat': repeat, 'tools': len(tools),
                                       'system_chars': len(prompt), 'payload_chars': len(json.dumps(payload, ensure_ascii=False))}
                                started = time.perf_counter()
                                response_seconds = None
                                try:
                                    response = client.post('/api/chat', json=payload)
                                    response.raise_for_status()
                                    raw = response.json()
                                    response_seconds = time.perf_counter() - started
                                    row['response_shape'] = response_shape(raw)
                                    runtime = None
                                    if args.observe_context:
                                        observation_started = time.perf_counter()
                                        try:
                                            runtime = observe_runtime(client, model)
                                        except Exception as exc:
                                            # Auxiliary diagnostics must not change the model oracle.
                                            row['context_observation_error'] = type(exc).__name__
                                        finally:
                                            row['context_observation_seconds'] = round(
                                                time.perf_counter() - observation_started, 6)
                                    row['context_observation'] = context_observation(raw, payload, runtime)
                                    row.update({k: raw.get(k) for k in ('done', 'done_reason', 'prompt_eval_count',
                                        'prompt_eval_duration', 'eval_count', 'eval_duration', 'load_duration')})
                                    if raw.get('done') is False or raw.get('done_reason') == 'length':
                                        row['incomplete_message_shape'] = response_shape(raw)
                                        row['quality_reason'] = 'incomplete_model_response'
                                        raise ValueError('Incomplete or output-limited model response')
                                    message = provider._decode_message(raw['message'])
                                    calls = message.tool_calls or []
                                    row.update(text=message.text, calls=calls)
                                    row['quality_pass'], row['quality_reason'] = assess_case(message, tools, case, expected)
                                except Exception as exc:
                                    row.update(error=type(exc).__name__ + ': ' + str(exc), quality_pass=False)
                                    if isinstance(exc, httpx.TransportError):
                                        # A failed HTTP phase does not stop Ollama's worker.
                                        # Never queue a second request behind unobserved work.
                                        data['stopped_after_transport_error'] = True
                                        data['stop_reason'] = row['error']
                                        if isinstance(exc, httpx.TimeoutException):
                                            data['stopped_after_timeout'] = True
                                row['seconds'] = round(response_seconds if response_seconds is not None
                                                       else time.perf_counter() - started, 3)
                                row['pass_threshold'] = bool(row['quality_pass'] and row['seconds'] < args.target_seconds)
                                rows.append(row)
                                expected_rows = len(args.models) * args.repeat * len(args.cases)
                                data['pass'] = (len(rows) == expected_rows and all(r['pass_threshold'] for r in rows)
                                                and all(p['pass_threshold'] for p in data['preparations']))
                                output.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
                                print(json.dumps(row, ensure_ascii=False), flush=True)
                                if data.get('stopped_after_transport_error'):
                                    return 0
            finally:
                try:
                    if not fixture.doCleanups():
                        raise RuntimeError('Synthetic benchmark fixture cleanup failed')
                finally:
                    fixture._tearDownAsyncioRunner()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
