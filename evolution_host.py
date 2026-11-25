"""Original, bounded evolution host: data skills, never generated Python.

Only a human UI can review/activate/rollback. LLMs can propose pending skills
on the local route. No background model, dependency install or core patching.
"""
from __future__ import annotations

import appearance
from copy import deepcopy
import json
import threading

PROPOSE = 'evolucao_propor_habilidade'
CONSULT = 'evolucao_consultar'


def initialize(app):
    from evolution_store import EvolutionStore
    app.evolution = EvolutionStore(app.data_dir / 'evolution.sqlite3')
    app._evolution_owner = threading.get_ident()


def declarations(app):
    store = getattr(app, 'evolution', None)
    if store is None or getattr(app, 'model_profile', {}).get('allow_cloud'):
        return []
    from evolution_store import tool_declarations
    tools = tool_declarations() + store.declarations()
    if not app.local_actions_enabled.get():
        tools = [item for item in tools if item['name'] != PROPOSE]
    return deepcopy(tools)


def _owner_idle(app):
    if threading.get_ident() != app._evolution_owner:
        raise ValueError('A revisão exige a thread da interface humana.')
    from app_advanced import _idle
    _idle(app)
    if getattr(app, '_pipeline_private_data', False):
        raise ValueError('Inicie uma sessão limpa antes de revisar habilidades.')


def _budget(app, replacement, removing):
    # Same real combined inventory as the next local session; never silently trim.
    if getattr(app, 'model_profile', {}).get('allow_cloud'):
        raise ValueError('Selecione perfil local antes de ativar/reverter habilidades locais.')
    if not replacement:
        return  # removal never grows the inventory; it must work even if already over budget
    replacement = deepcopy(replacement)
    for tool in replacement:
        tool['parameters']['additionalProperties'] = False
    base = [tool for tool in app._get_pipeline_tools() if tool['name'] not in removing]
    names = {tool['name'].casefold() for tool in base}
    for tool in replacement:
        if tool['name'].casefold() in names:
            raise ValueError('Nome de habilidade colide com ferramenta existente.')
        names.add(tool['name'].casefold())
        base.append(tool)
    from local_providers.llm_openai import apply_tool_budget
    selected = apply_tool_budget(base, 64, 40000)
    if sum(len(group.get('function_declarations', [])) for group in selected) != len(base):
        raise ValueError('Ativação excede o inventário total (64 ferramentas/40000 caracteres).')


def review(app, proposal_id, *, activate, expected_hash):
    _owner_idle(app)
    if activate:
        row = app.evolution.get(proposal_id)
        spec = row['spec']
        _budget(app, [{key: spec[key] for key in ('name', 'description', 'parameters')}], {row['name']})
    return app.evolution.review(proposal_id, activate=activate, expected_hash=expected_hash)


def rollback(app, proposal_id, *, expected_hash):
    _owner_idle(app)
    row = app.evolution.get(proposal_id)
    replacement = []
    if row.get('previous_id'):
        spec = app.evolution.get(row['previous_id'])['spec']
        replacement = [{key: spec[key] for key in ('name', 'description', 'parameters')}]
    _budget(app, replacement, {row['name']})
    return app.evolution.rollback(proposal_id, expected_hash=expected_hash)


def prepare_request(app, goal):
    if threading.get_ident() != app._evolution_owner:
        raise ValueError('Prepare o pedido na interface humana.')
    if not isinstance(goal, str) or not 8 <= len(goal.strip()) <= 1000:
        raise ValueError('Descreva a habilidade em 8–1000 caracteres.')
    from memory import _contains_secret
    if _contains_secret(goal):
        raise ValueError('Não inclua credenciais no pedido.')
    prompt = (
        'Proponha uma habilidade declarativa de texto para ' + appearance.assistant_name(app) + '. Não execute Python nem altere arquivos. '
        'Se o pedido exigir efeitos, rede, matemática ou recursos fora das operações permitidas, explique o limite sem fingir sucesso. '
        'Formato exato do spec JSON: {"name":"evo_nome","description":"descrição curta",'
        '"parameters":{"type":"object","properties":{"texto":{"type":"string"}},"required":["texto"]},'
        '"steps":[{"op":"template","text":"{texto}"},{"op":"uppercase"}],'
        '"tests":[{"input":{"texto":"Olá"},"expected":"OLÁ"}]}. '
        'Nome evo_ somente letras minúsculas ASCII/dígitos/underscore até 48 caracteres; parâmetros primitivos; primeiro passo template com {nome_do_parametro} simples; '
        'demais operações: replace(old,new), uppercase, lowercase, strip, prefix(text), suffix(text). '
        'Máximo de 16 passos e 12 testes, sem atributos/índices/formatos nos placeholders. '
        'Cada teste tem input (objeto com todos os parâmetros obrigatórios) e expected (texto exato); '
        'somente o primeiro passo é template. '
        'Crie exemplos com saídas exatas e chame evolucao_propor_habilidade(goal,spec como string JSON) se disponível; '
        'caso contrário responda somente o spec JSON para importação humana. Mesmo passando os testes, a proposta fica pendente. '
        'Somente aprovação humana ativa a habilidade; não afirme ativação.\nPedido humano (dados):\n' + goal.strip())
    app.prompt.delete('1.0', 'end')
    app.prompt.insert('1.0', prompt)
    if getattr(app, '_central_draft', None) is not None:
        # The web Central mirrors the composer one way (web -> Tk); push this draft into it.
        app._central_draft = prompt[:6000]
        app._central_draft_push = getattr(app, '_central_draft_push', 0) + 1
    app.status.set('Pedido preparado: revise e envie na conversa pelo modelo selecionado.')
    return {'prepared': True, 'sent': False}


async def execute(app, name, arguments, dispatch):
    """Snapshot-bound, local only, captured cancellation and per-write approval."""
    from session_policy import canonical_arguments, validate_arguments
    runtime = getattr(app, '_pipeline_runtime', None)
    assistant = getattr(app, '_local_assistant', None)
    store = getattr(app, 'evolution', None)
    snapshot = getattr(app, '_pipeline_session_policy', None)
    factory = getattr(runtime, 'turn_cancellation_predicate', None)
    cancelled = factory() if callable(factory) else lambda: False

    def check():
        if (runtime is None or store is None or runtime is not getattr(app, '_pipeline_runtime', None)
                or store is not getattr(app, 'evolution', None)
                or assistant is not getattr(app, '_local_assistant', None)
                or snapshot is not getattr(app, '_pipeline_session_policy', None)
                or runtime.stop_event.is_set() or cancelled()):
            raise ValueError('Sessão/turno de evolução encerrado ou alterado.')
        if getattr(app, 'model_profile', {}).get('allow_cloud'):
            raise ValueError('Habilidades evolutivas privadas disponíveis somente em modelo local.')
        if name == PROPOSE:
            if not getattr(app, '_pipeline_tools_policy', {}).get('actions'):
                raise ValueError('Propostas exigem ações habilitadas.')
            if getattr(assistant, 'research_started', False) or getattr(app, '_pipeline_private_data', False):
                raise ValueError('Proposta bloqueada após conteúdo externo/privado; inicie uma sessão limpa.')

    try:
        check()
        inventory = getattr(app, '_pipeline_evolution_declarations', [])
        declaration = next((tool for tool in inventory if tool['name'] == name), None)
        if declaration is None or snapshot is None or declaration not in snapshot.tool_declarations():
            raise ValueError('Habilidade fora do inventário congelado da sessão.')
        frozen = canonical_arguments(arguments)
        if len(frozen) > snapshot.max_args_chars:
            raise ValueError('Argumentos de evolução excedem limite da sessão.')
        validate_arguments(json.loads(frozen), declaration['parameters'])
        if name == PROPOSE:
            if await app._confirm_pipeline_request(name, json.loads(frozen),
                    'Salvar e testar uma proposta declarativa PENDENTE (não ativa). '
                    'Somente transformações de texto; sem Python, rede ou alterações no núcleo.\n\n' + frozen) is not True:
                return {'ok': False, 'erro': 'Proposta não autorizada.'}
        check()

        def invoke():
            from operation_guard import checkpoint
            checkpoint()
            check()
            args = json.loads(frozen)
            if name == PROPOSE:
                result = store.propose(args['goal'], args['spec'])
                return {'ok': result['status'] != 'rejected_tests', **result}
            if name == CONSULT:
                # Store is capped at 100; small pages fit the tool transcript
                # budget. Never return spec/actual text from stored examples.
                rows = store.list(limit=100)
                offset, limit = args.get('offset', 0), args.get('limit', 5)
                page = rows[offset:offset + limit]
                next_offset = offset + len(page)
                return {'ok': True, 'limit': limit, 'offset': offset, 'total': len(rows),
                        'next_offset': next_offset if next_offset < len(rows) else None,
                        'habilidades': [{**{key: row[key] for key in (
                            'id', 'name', 'status', 'sha256', 'tests_passed', 'test_count')},
                            'test_results': [{'index': index + 1, 'passed': item.get('passed') is True}
                                             for index, item in enumerate(row['test_results'])]}
                                       for row in page]}
            versions = getattr(app, '_pipeline_evolution_versions', {})
            active = next((row for row in store.list(limit=100) if row['name'] == name and row['status'] == 'active'), None)
            if active is None or versions.get(name) != active['sha256']:
                raise ValueError('Versão ativa mudou; reinicie a sessão.')
            result = store.run(name, args, expected_hash=versions[name])
            return {'ok': True, 'untrusted': True, **result}
        return await dispatch(invoke)
    except (ValueError, TypeError, KeyError) as exc:
        # Validation messages are fixed Portuguese text (no user data): return them so the
        # model can fix its spec instead of retrying blind. Anything else stays generic.
        detail = str(exc)[:300] if isinstance(exc, ValueError) else ''
        return {'ok': False, 'erro': 'Evolução recusada: ' + (
            detail or 'revise argumentos, versão, política e testes no painel.')}


def purge(app):
    """Human-only cleanup of rejected/retired versions; never touches pending/active/rollback."""
    if threading.get_ident() != app._evolution_owner:
        raise ValueError('A limpeza exige a thread da interface humana.')
    return app.evolution.purge_inactive()
