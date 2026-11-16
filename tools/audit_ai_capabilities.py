"""Read-only capability audit. Synthetic data only; model calls never dispatch tools.
Run: python tools/audit_ai_capabilities.py contracts|probe|evidence
Uses the project's headless fixtures; no GUI, credentials, audio or external network.
"""
from pathlib import Path
import asyncio
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / 'reports' / 'ai_capabilities_2026-11-16'


def save(name, data):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def hashes():
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for folder in (ROOT, ROOT / 'local_providers') for p in folder.glob('*.py')}


def contracts():
    modules = ['test_capability_tools', 'test_resource_integration', 'test_advanced_tools',
               'test_advanced_integration', 'test_local_assistant', 'test_local_llm',
               'test_memory_route_contracts', 'test_session_policy', 'test_live_policy',
               'test_local_language_latency', 'test_ai_capability_fixes',
               'test_daily_summary', 'test_specialist_agents', 'test_actions', 'test_memory',
               'test_evolution_host.EvolutionRouteTests']
    before = hashes()
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix='jarvis-capability-audit-') as directory:
        with patch.dict(os.environ, {'JARVIS_DATA_DIR': directory}):
            import system_metrics
            with patch.object(system_metrics.SystemMetrics, 'start'):
                suite = unittest.defaultTestLoader.loadTestsFromNames(['tests.' + m for m in modules])
                result = unittest.TextTestRunner(verbosity=2).run(suite)
    data = {'modules': modules, 'tests_run': result.testsRun,
            'failures': [{'test': str(t), 'traceback': text} for t, text in result.failures],
            'errors': [{'test': str(t), 'traceback': text} for t, text in result.errors],
            'skipped': [{'test': str(t), 'reason': reason} for t, reason in result.skipped],
            'successful': result.wasSuccessful(), 'seconds': round(time.perf_counter()-started, 3),
            'production_sources_unchanged': before == hashes(),
            'scope': 'Selected offline contracts, not end-to-end model success or full suite.'}
    save('contracts.json', data)
    print(json.dumps({k: v for k, v in data.items() if k not in ('failures', 'errors')}, ensure_ascii=False))
    return 0 if result.wasSuccessful() else 1


def evidence():
    """Reproduce static findings using real declarations and fake execution only."""
    from unittest.mock import Mock
    import queue
    from actions import LocalActions, PRIVATE_ACTIONS
    from live_audio import LiveConversation, LiveJob
    from memory import MemoryStore
    from tests.test_specialist_agents import SpecialistTests

    rows = {}
    before = hashes()
    with tempfile.TemporaryDirectory(prefix='jarvis-audit-evidence-') as directory:
        root = Path(directory)
        actions = LocalActions(root / 'audit.jsonl')
        live = LiveConversation(queue.Queue(), object(), actions)
        job = LiveJob(1, actions_enabled=True, memory_enabled=False, semantic_enabled=True)
        live_names = {t['name'] for t in live._snapshot_policy(job).tool_declarations()}
        remote_names = {t['name'] for t in actions.pipeline_declarations(
            actions_enabled=True, memory_enabled=False, semantic_enabled=True, remote=True)}
        rows['live_private_tools_with_memory_off'] = sorted(live_names & PRIVATE_ACTIONS)
        rows['pipeline_cloud_private_tools'] = sorted(remote_names & PRIVATE_ACTIONS)
        store = Mock()
        store.listar_tarefas.return_value = 'SYNTHETIC UNFILTERED TASK'
        store.listar_lembretes.return_value = 'SYNTHETIC UNFILTERED REMINDER'
        store.listar_ideias.return_value = 'SYNTHETIC UNFILTERED IDEA'
        actions.memory = store
        options = dict(data='2000-01-01', incluir_tarefas=True, incluir_lembretes=True,
                       incluir_ideias=True, incluir_git=False)
        a = actions._gerar_resumo_diario(options)
        b = actions._gerar_resumo_diario({**options, 'data': '2099-12-31'})
        rows['daily_summary_date_only_changes_header'] = a.split('\n', 1)[1] == b.split('\n', 1)[1]
        rows['summary_store_calls'] = [str(c) for c in store.mock_calls]
        suite = unittest.TestSuite([SpecialistTests('test_constructor_list_and_schema_have_no_http_or_writes')])
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        rows['specialist_inventory_contract'] = {
            'tests_run': result.testsRun, 'failures': [{'test': str(t), 'traceback': text} for t, text in result.failures],
            'errors': [{'test': str(t), 'traceback': text} for t, text in result.errors]}
        fixture = SpecialistTests('test_fixed_loopback_payload_roles_resource_limits_and_draft_artifacts')
        fixture.setUp()
        try:
            receipt = fixture.terminal(fixture.submit())
            body = json.loads((fixture.root / receipt['id'] / 'draft.json').read_text(encoding='utf-8'))
            rows['specialist_draft_visibility'] = {
                'transport': 'httpx.MockTransport; no real HTTP', 'status': receipt['status'],
                'receipt': receipt, 'artifact_json_keys': sorted(body),
                'review_in_receipt': fixture.value['review'] in json.dumps(receipt)}
        finally:
            fixture.doCleanups()
        store2 = MemoryStore(root / 'memory.sqlite3')
        try:
            actions2 = LocalActions(root / 'synthetic.jsonl', memory=store2)
            for name, title_len in [('adicionar_tarefa', 121), ('adicionar_ideia', 121)]:
                declaration = next(t for t in actions2.declarations() if t['name'] == name)
                try:
                    actions2.validate(name, {'titulo': 'X' * title_len})
                    outcome = 'accepted'
                except Exception as exc:
                    outcome = type(exc).__name__ + ': ' + str(exc)
                rows[name + '_title_121'] = {'description': declaration['parameters']['properties']['titulo'],
                                            'validation': outcome}
        finally:
            if hasattr(store2, 'close'):
                store2.close()
    rows['production_sources_unchanged'] = before == hashes()
    save('evidence.json', rows)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


async def probe():
    from tests.test_capability_tools import CapabilityRouteTests
    from local_providers.llm_openai import OllamaLLM
    from local_providers.base import Msg
    from session_policy import validate_arguments
    from system_prompts import get_system_prompt

    fixture = CapabilityRouteTests('test_actual_declarations_all_survive_host_64_tool_40000_char_budget')
    fixture.setUp()
    try:
        tools = fixture.tools
        prompt = get_system_prompt('local', memory_enabled=True, web_enabled=True, tools=tools)
        inventory = {'tool_count': len(tools), 'schema_chars': len(json.dumps(tools, ensure_ascii=False)),
                     'system_chars': len(prompt), 'tools': tools}
        save('inventory.json', inventory)
        cases = [
            ('tasks_full', 'Mostre minhas tarefas pendentes.', {'listar_tarefas'}, None),
            ('memory_full', 'Consulte minha memoria e procure minhas preferencias de resposta.', {'consultar_memoria'}, None),
            ('gmail_full', 'Crie um rascunho no Gmail para auditoria@example.org com assunto Teste e corpo Ola. Nao envie.', {'google_gmail_create_draft'}, None),
            ('tasks_focused_control', 'Mostre minhas tarefas pendentes.', {'listar_tarefas'}, {'listar_tarefas'}),
        ]
        llm = OllamaLLM({'model': 'qwen2.5:7b', 'base_url': 'http://127.0.0.1:11434',
                        'native_api': True, 'num_ctx': 4096, 'num_thread': 4, 'num_gpu': 0,
                        'max_tokens': 256, 'timeout': 180.0, 'keep_alive': '2m'})
        results = []
        try:
            for label, text, expected, focused in cases:
                offered = [t for t in tools if not focused or t['name'] in focused]
                system = prompt if not focused else get_system_prompt('local', memory_enabled=True,
                                                                        web_enabled=False, tools=offered)
                payload = llm._build_payload([Msg(role='system', text=system), Msg(role='user', text=text)],
                                             offered, temperature=0, max_tokens=256, stream=False)
                start = time.perf_counter()
                row = {'case': label, 'user': text, 'expected': sorted(expected),
                       'offered_tools': len(offered), 'num_ctx': 4096, 'max_tokens': 256}
                try:
                    response = await llm.client.post('/api/chat', json=payload)
                    row['http_status'] = response.status_code
                    response.raise_for_status()
                    raw = response.json()
                    msg = llm._decode_message(raw['message'])
                    row.update(text=msg.text, tool_calls=msg.tool_calls,
                               prompt_eval_count=raw.get('prompt_eval_count'), eval_count=raw.get('eval_count'),
                               done_reason=raw.get('done_reason'))
                    actual = {c['name'] for c in (msg.tool_calls or [])}
                    row['expected_tool_selected'] = bool(actual & expected)
                    invalid = []
                    for call in msg.tool_calls or []:
                        schema = next((t for t in offered if t['name'] == call['name']), None)
                        try:
                            if schema is None:
                                raise ValueError('Undeclared tool')
                            validate_arguments(call['args'], schema['parameters'])
                        except Exception as exc:
                            invalid.append(str(exc))
                    row['invalid_arguments'] = invalid
                    row['selection_and_schema_pass'] = row['expected_tool_selected'] and not invalid
                except Exception as exc:
                    row.update(error=type(exc).__name__ + ': ' + str(exc), selection_and_schema_pass=False)
                row['seconds'] = round(time.perf_counter()-start, 3)
                results.append(row)
                save('model_probe.json', {'scope': 'Selection only; no tool execution, no user data, synthetic session.',
                                         'inventory': {k: inventory[k] for k in ('tool_count','schema_chars','system_chars')},
                                         'results': results})
                print(json.dumps(row, ensure_ascii=False), flush=True)
        finally:
            if llm._client is not None:
                await llm._client.aclose()  # Do not unload a model used by another session.
    finally:
        fixture.doCleanups()
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    if len(sys.argv) != 2 or sys.argv[1] not in ('contracts', 'probe', 'evidence'):
        raise SystemExit('Choose contracts, probe or evidence')
    raise SystemExit(contracts() if sys.argv[1] == 'contracts' else
                     evidence() if sys.argv[1] == 'evidence' else asyncio.run(probe()))
