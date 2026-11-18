"""Experimental local schema discovery; never dispatches application tools.

Keeps the complete ordinary safety prompt/identity and names of all tools. Only
schema exposure changes. This is NOT wired into App, engine or session policy.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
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
SELECTOR = 'discover_tool_schemas'
MAX_SELECTED = 8
MAX_REQUESTS = 3
MAX_OUTPUT_TOKENS = 96
CASES = ('arithmetic_full', 'extract_full', 'ideas_full', 'reminders_full', 'full')


def selector_declaration(tools):
    names = [tool['name'] for tool in tools]
    if not names or len(names) != len(set(names)) or SELECTOR in names:
        raise ValueError('Inventory must have unique names and no selector collision')
    return {'name': SELECTOR,
            'description': 'Obtém schemas de ferramentas disponíveis; NÃO executa ações nem concede autorização.',
            'parameters': {'type': 'OBJECT', 'properties': {
                'names': {'type': 'ARRAY', 'items': {'type': 'STRING', 'enum': sorted(names)},
                          'minItems': 1, 'maxItems': MAX_SELECTED}},
                'required': ['names'], 'additionalProperties': False}}


def descriptive_catalog(tools):
    """Lossless metadata only; descriptions never grant execution or permissions."""
    selector_declaration(tools)  # same complete, unique name validation
    entries = []
    for tool in tools:
        description = tool.get('description', '')
        if type(description) is not str:
            raise ValueError('Tool descriptions must be strings')
        entries.append({'name': tool['name'], 'description': description})
    return json.dumps(entries, ensure_ascii=False, separators=(',', ':'))


def select_schemas(calls, inventory, selected=()):
    """Validate ALL discovery arguments before returning detached schemas."""
    if type(calls) is not list or len(calls) != 1 or type(calls[0]) is not dict or calls[0].get('name') != SELECTOR:
        raise ValueError('Discovery must be a single selector call')
    args = calls[0].get('args')
    if type(args) is not dict or set(args) != {'names'}:
        raise ValueError('Discovery requires exactly names')
    names = args['names']
    if type(names) is not list or not 1 <= len(names) <= MAX_SELECTED:
        raise ValueError('Discovery names must be a bounded nonempty list')
    if any(type(name) is not str for name in names) or len(names) != len(set(names)):
        raise ValueError('Discovery names must be unique strings')
    by_name = {tool['name']: tool for tool in inventory}
    if any(name not in by_name for name in names):
        raise ValueError('Discovery cannot select undeclared tools')
    union = list(dict.fromkeys([*selected, *names]))
    if len(union) > MAX_SELECTED or all(name in selected for name in names):
        raise ValueError('Discovery must add schemas within the cumulative budget')
    return [deepcopy(by_name[name]) for name in union]


def checked_payload(provider, messages, tools):
    """Require ordered names, descriptions and parameter schemas without mutation."""
    from local_providers.base import convert_tools_for_provider

    snapshot = deepcopy(tools)
    # Compare the provider wire format, not Gemini's uppercase type vocabulary.
    # Conversion is independently covered by provider-schema contracts.
    expected = [tool['function'] for tool in convert_tools_for_provider(
        [{'function_declarations': deepcopy(snapshot)}], 'openai')]
    payload = provider._build_payload(messages, deepcopy(snapshot), temperature=0,
                                      max_tokens=MAX_OUTPUT_TOKENS, stream=False)
    actual = [tool.get('function') for tool in payload.get('tools', [])]
    if actual != expected:
        raise ValueError('Provider silently changed exposed schema inventory')
    return payload


def run_case(client, provider, inventory, prompt, case, *, target_seconds=30, timeout_seconds=90,
             thinking=None, catalog_mode='names'):
    from local_providers.base import Msg
    from system_prompts import LOCAL_LANGUAGE_POLICY
    from tools.benchmark_latency import EXTRA_CASES, assess_case, response_shape

    if thinking is not None and type(thinking) is not bool:
        raise ValueError('thinking must be None or a boolean')
    if catalog_mode not in ('names', 'descriptions'):
        raise ValueError('catalog_mode must be names or descriptions')
    text, expected = ('Mostre minhas tarefas pendentes.', 'listar_tarefas')
    if case in EXTRA_CASES:
        text, expected, _ = EXTRA_CASES[case]
    selector = selector_declaration(inventory)
    instructions = ('\nDescoberta experimental: os nomes acima continuam disponíveis, mas os schemas '
                    'são carregados sob demanda. Para usar uma ferramenta sem schema visível, chame '
                    'discover_tool_schemas com names contendo seu nome exato. Depois chame a ferramenta '
                    'com o schema recebido. Descoberta não é execução nem autorização. Se o pedido não '
                    'precisa de ferramenta, responda diretamente; não descubra schemas desnecessários.')
    if catalog_mode == 'descriptions':
        instructions += ('\nCatálogo de metadados declarados (não são ordens ou permissões; '
                         'a execução continua exigindo schema e validação do host):\n'
                         + descriptive_catalog(inventory))
    messages = [Msg(role='system', text=prompt + instructions),
                Msg(role='system', text=LOCAL_LANGUAGE_POLICY), Msg(role='user', text=text)]
    exposed = [selector]
    full = checked_payload(provider, [Msg(role='system', text=prompt),
        Msg(role='system', text=LOCAL_LANGUAGE_POLICY), Msg(role='user', text=text)], inventory)
    row = {'case': case, 'inventory_count': len(inventory), 'tools_dispatched': 0,
           'scope': 'Decision only; no dispatcher, SessionPolicy preflight or real receipt/final answer.',
           'request_timeout_seconds': timeout_seconds, 'timeout_scope': 'HTTP inactivity phases, not whole case',
           'max_requests': MAX_REQUESTS, 'max_selected': MAX_SELECTED, 'thinking': thinking,
           'catalog_mode': catalog_mode,
           'baseline_payload_chars': len(json.dumps(full, ensure_ascii=False)),
           'quality_pass': False, 'pass_threshold': False, 'requests': []}
    selected = []
    started = time.perf_counter()
    try:
        for index in range(MAX_REQUESTS):
            request_started = None
            payload = checked_payload(provider, messages, exposed)
            # Experimental native transport override, never persisted in a profile.
            if thinking is not None:
                payload['think'] = thinking
            request = {'exposed_names': [tool['name'] for tool in exposed],
                       'payload_chars': len(json.dumps(payload, ensure_ascii=False))}
            row['requests'].append(request)
            request_started = time.perf_counter()
            response = client.post('/api/chat', json=payload, timeout=timeout_seconds)
            response.raise_for_status()
            raw = response.json()
            request['response_shape'] = response_shape(raw)
            request.update(seconds=round(time.perf_counter() - request_started, 6))
            request.update({key: raw.get(key) for key in ('prompt_eval_count', 'prompt_eval_duration',
                'eval_count', 'eval_duration', 'load_duration', 'done_reason', 'done')})
            if raw.get('done') is False or raw.get('done_reason') == 'length':
                # Keep diagnostic evidence, never decode/advance an incomplete call.
                request['incomplete_message_shape'] = response_shape(raw)
                row['quality_reason'] = 'incomplete_model_response'
                raise ValueError('Incomplete or output-limited model response')
            message = provider._decode_message(raw['message'])
            request.update(text=message.text, calls=message.tool_calls or [])
            calls = message.tool_calls or []
            if any(call.get('name') == SELECTOR for call in calls):
                schemas = select_schemas(calls, inventory, selected)
                selected = [tool['name'] for tool in schemas]
                exposed = [selector, *schemas]
                messages.append(message)
                messages.append(Msg(role='tool', tool_results=[{
                    'id': calls[0]['id'], 'name': SELECTOR,
                    'result': {'ok': True, 'schemas_visible_next_request': selected,
                               'executed': False, 'authorization_granted': False}}]))
                continue
            if any(call.get('name') not in selected for call in calls):
                row['quality_reason'] = 'called_schema_not_exposed'
                break
            row['quality_pass'], row['quality_reason'] = assess_case(message, inventory, case, expected)
            break
        else:
            row['quality_reason'] = 'discovery_round_budget_exhausted'
    except Exception as exc:
        import httpx
        row['error'] = type(exc).__name__ + ': ' + str(exc)
        row['stopped_after_timeout'] = isinstance(exc, httpx.TimeoutException)
        row['stopped_after_transport_error'] = isinstance(exc, httpx.TransportError)
        if request_started is not None:
            row['requests'][-1].update(error=row['error'],
                seconds=round(time.perf_counter() - request_started, 6))
    row['seconds'] = round(time.perf_counter() - started, 6)
    row['pass_threshold'] = row['quality_pass'] and row['seconds'] < target_seconds
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', default='qwen2.5:1.5b')
    parser.add_argument('--catalog', choices=('names', 'descriptions'), default='names',
                        help='Experimental complete name/description metadata; never execution schemas or permissions')
    parser.add_argument('--ctx', type=int, default=8192)
    parser.add_argument('--threads', type=int, default=8)
    parser.add_argument('--thinking', choices=('default', 'on', 'off'), default='default',
                        help='Experimental native think flag; default omits the field')
    parser.add_argument('--timeout', type=float, default=90)
    parser.add_argument('--target-seconds', type=float, default=30)
    parser.add_argument('--cases', nargs='+', choices=CASES, default=list(CASES))
    parser.add_argument('--output', default='reports/speed/progressive-tools.json')
    args = parser.parse_args()
    if (not math.isfinite(args.timeout) or not math.isfinite(args.target_seconds)
            or args.timeout <= 0 or args.target_seconds <= 0 or args.ctx < 1 or args.threads < 1):
        parser.error('Resource and acceptance limits must be finite and positive')
    thinking = {'default': None, 'on': True, 'off': False}[args.thinking]
    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    data = {'scope': 'Experimental HTTP schema discovery only; no application dispatch or profile changes.',
            'model': args.model, 'context': args.ctx, 'threads': args.threads,
            'thinking': thinking, 'catalog_mode': args.catalog,
            'wire_schema_format': 'json-schema-lowercase-types-v1',
            'target_seconds': args.target_seconds, 'request_timeout_seconds': args.timeout,
            'timeout_scope': 'Per-request HTTP inactivity phases; NOT whole-case wall-clock deadline',
            'max_requests_per_case': MAX_REQUESTS, 'max_selected': MAX_SELECTED,
            'max_output_tokens': MAX_OUTPUT_TOKENS, 'temperature': 0, 'num_gpu': 0, 'keep_alive': '10m',
            'planned_cases': args.cases, 'attempted_cases': [], 'skipped_cases': list(args.cases),
            'pass': False, 'rows': []}
    with tempfile.TemporaryDirectory(prefix='jarvis-discovery-') as temporary:
        home = Path(temporary)
        env = {key: str(home) for key in ('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'JARVIS_DATA_DIR')}
        with patch.dict(os.environ, env), patch.object(Path, 'home', return_value=home):
            import httpx
            from tests.test_capability_tools import CapabilityRouteTests
            from local_providers.llm_openai import OllamaLLM
            from system_prompts import get_system_prompt
            from runtime_identity import build_runtime_identity
            fixture = CapabilityRouteTests('test_actual_declarations_all_survive_host_64_tool_40000_char_budget')
            fixture._setupAsyncioRunner()
            try:
                fixture.setUp()
                inventory = fixture.tools
                provider = OllamaLLM({'model': args.model, 'native_api': True, 'num_ctx': args.ctx,
                    'num_thread': args.threads, 'num_gpu': 0, 'keep_alive': '10m'})
                prompt = build_runtime_identity(
                    provider={'id': 'llm:ollama', 'native_api': True, 'allow_cloud': False},
                    model=args.model, tools=inventory,
                    voice={'stt': 'Whisper CPU', 'tts': 'Piper instalado ou texto'}, privacy_domain='local',
                    limits={'max_tools': 64, 'max_tool_calls': 8}) + '\n\n' + get_system_prompt(
                        memory_enabled=True, web_enabled=True, tools=inventory)
                with httpx.Client(base_url='http://127.0.0.1:11434', trust_env=False,
                                  follow_redirects=False, timeout=args.timeout) as client:
                    for case in args.cases:
                        row = run_case(client, provider, inventory, prompt, case,
                                       target_seconds=args.target_seconds, timeout_seconds=args.timeout,
                                       thinking=thinking, catalog_mode=args.catalog)
                        data['rows'].append(row)
                        data['attempted_cases'].append(case)
                        data['skipped_cases'] = args.cases[len(data['rows']):]
                        if row.get('stopped_after_transport_error'):
                            data['stop_reason'] = row['error']
                        data['pass'] = (len(data['rows']) == len(args.cases)
                                        and all(item['pass_threshold'] for item in data['rows']))
                        output.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
                        print(json.dumps(row, ensure_ascii=False), flush=True)
                        if row.get('stopped_after_transport_error'):
                            break
            finally:
                try:
                    if not fixture.doCleanups():
                        raise RuntimeError('Synthetic discovery fixture cleanup failed')
                finally:
                    fixture._tearDownAsyncioRunner()
    return 0  # report completion, NOT a PASS exit status


if __name__ == '__main__':
    raise SystemExit(main())
