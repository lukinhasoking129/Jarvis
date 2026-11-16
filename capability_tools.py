"""Local-route extensions: private reads and bounded creative specialist jobs.

No network or program is invoked while composing declarations/status.
"""
from __future__ import annotations


def declarations(app):
    tools = []
    creative = getattr(app, 'creative_tasks', None)
    if creative is not None:
        tools.extend(creative.declarations())
    specialists = getattr(app, 'specialist_agents', None)
    if specialists is not None:
        tools.extend(specialists.declarations())
    connectors = getattr(app, 'personal_connectors', None)
    if connectors is not None:
        tools.extend(connectors.declarations())
    return tools


def tool_names(app):
    return {item['name'] for item in declarations(app)}


def write_names():
    from personal_connectors import WRITE_TOOLS
    return {'creative_delegate', 'creative_cancel', 'agent_delegate'} | set(WRITE_TOOLS)


def private_reads():
    return {'google_calendar_events', 'google_gmail_messages'}


def _remote_profile(app):
    from collections.abc import Mapping
    profile = getattr(app, 'model_profile', {})
    return isinstance(profile, Mapping) and profile.get('allow_cloud') is True


def _advanced_names(app):
    # No plugin loading/discovery: these are already-configured declarations.
    import advanced_tools
    return advanced_tools.tool_names(app)


def _remote_blocked(app, name):
    return _remote_profile(app) and (
        name.startswith(('google_', 'agent_', 'creative_')) or name in _advanced_names(app))


def batch_conflict(app, calls):
    """Reject mixed external reads/effects BEFORE any I/O, independent of order."""
    import advanced_tools
    names = {call['name'] for call in calls}
    if _remote_profile(app) and any(_remote_blocked(app, name) for name in names):
        return 'Recursos privados/locais avançados bloqueados para perfil cloud/remoto.'
    plugins = getattr(app, 'skill_plugins', None)
    plugin_names = ({item['name'] for item in plugins.declarations()} if plugins is not None else set())
    external = private_reads() | {'pesquisar_web', 'ler_pagina_web', 'agent_query'} | plugin_names
    external |= {'git_status', 'git_log', 'git_diff', 'buscar_arquivo_local'}
    if any(call['name'] == 'gerar_resumo_diario' and call.get('args', {}).get('incluir_git', False) for call in calls):
        external.add('gerar_resumo_diario')
    effects = write_names() | advanced_tools.write_names(app) | {'propor_aprendizado', 'evolucao_propor_habilidade'} | {
        item['name'] for item in getattr(app, '_pipeline_action_declarations', [])
        if not app.actions.read_only(item['name'])}
    # A single plugin is itself an effect/external read, but must remain callable.
    # Separate calls (even repeated same-name plugins) cannot form a mixed batch.
    if any(call['name'] in external and any(
            other['name'] in effects for j, other in enumerate(calls) if j != i)
           for i, call in enumerate(calls)):
        return 'Não combine leitura externa/privada e alterações/delegação no mesmo lote.'
    if names & private_reads() and names & {'pesquisar_web', 'ler_pagina_web'}:
        return 'Leituras privadas e pesquisa pública exigem lotes separados.'
    return ''


def receipt(result):
    """Adapters retain job-specific status while exposing dispatcher success."""
    result = dict(result)
    result.setdefault('ok', result.get('status') not in {
        'rejected', 'failed', 'cancelled', 'timeout', 'not_found', 'unknown'})
    return result


async def execute(app, name, arguments, dispatch):
    assistant = app._local_assistant
    runtime = getattr(app, '_pipeline_runtime', None)
    # Capture THIS turn's event before awaiting consent or queueing a worker.
    # Never consult mutable runtime.turn_cancelled after a new turn has started.
    factory = getattr(runtime, 'turn_cancellation_predicate', None)
    turn_cancelled = factory() if callable(factory) else lambda: False

    def stopped():
        return (runtime is None or getattr(app, '_pipeline_runtime', None) is not runtime or
                getattr(app, '_local_assistant', None) is not assistant or
                runtime.stop_event.is_set() or turn_cancelled())

    def denied():
        return {'ok': False, 'erro': 'Sessão encerrada ou turno cancelado antes da operação.'}

    def guarded(function):
        def invoke():
            from operation_guard import checkpoint
            checkpoint()
            if stopped():
                return denied()
            if _remote_blocked(app, name):
                return {'ok': False, 'erro': 'Recurso privado/local bloqueado para perfil cloud/remoto.'}
            return function()
        return invoke

    if _remote_blocked(app, name):
        return {'ok': False, 'erro': 'Recurso privado/local bloqueado para perfil cloud/remoto.'}
    if stopped():
        return denied()
    from personal_connectors import WRITE_TOOLS, MutationOutcomeUnknown
    if name in WRITE_TOOLS:
        import copy
        import json
        if assistant.research_started or getattr(app, '_pipeline_private_data', False):
            return {'ok': False, 'erro': 'Escrita Google bloqueada após conteúdo externo/privado; inicie uma sessão limpa.'}
        # Freeze the exact validated payload BEFORE displaying human approval.
        frozen = copy.deepcopy(arguments)
        app.personal_connectors.validate_tool(name, frozen)
        description = ('ALTERAR SUA CONTA GOOGLE — ' + name + '\n\n' +
            json.dumps(frozen, ensure_ascii=False, indent=2) +
            '\n\nConfirme destinatários/datas/conteúdo. Enviar e-mail pode ser irreversível. '
            'Esta operação não será repetida automaticamente se houver falha de rede. Executar UMA vez?')
        if not await app._confirm_pipeline_request(name, frozen, description):
            return {'ok': False, 'erro': 'Alteração Google não autorizada.'}
        if stopped():
            return denied()
        def write_private():
            assistant.research_started = True
            app._pipeline_private_data = True
            return app.personal_connectors.execute_tool(name, frozen, approved=True, cancelled=stopped)
        try:
            result = await dispatch(guarded(write_private))
        except MutationOutcomeUnknown:
            assistant.research_started = True
            app._pipeline_private_data = True
            # Retrying send/create after an ambiguous transport outcome duplicates effects.
            return {'ok': False, 'status': 'unknown', 'outcome': 'unknown',
                'automatic_retry': False, 'erro': 'Resultado desconhecido. Confira sua conta Google antes de tentar novamente.'}
        return receipt(result)
    if name in {'google_calendar_events', 'google_gmail_messages'}:
        # Explicit on every read, including autonomous sessions. These data go
        # only to the local model, not the Gemini economic/Live transports.
        description = ('Ler dados privados do Google (somente leitura) e enviar o resultado ao '
                       'Ollama local desta sessão. Nada será enviado ao Gemini. '
                       'O Google recebe a consulta e pode renovar o token autorizado. '
                       'Não serão enviados e-mails nem alterados eventos. Autorizar esta leitura?')
        if not await app._confirm_pipeline_request(name, arguments, description):
            return {'ok': False, 'erro': 'Leitura privada não autorizada.'}
        if stopped():
            return denied()
        # Set taint only when a still-authorized worker actually enters the read.
        def read_private():
            assistant.research_started = True
            app._pipeline_private_data = True
            return app.personal_connectors.execute_tool(name, arguments)
        return receipt(await dispatch(guarded(read_private)))
    if name.startswith('agent_'):
        if name == 'agent_delegate':
            if assistant.research_started or getattr(app, '_pipeline_private_data', False):
                return {'ok': False, 'erro': 'Delegação bloqueada após conteúdo externo/privado.'}
            if not await app._confirm_pipeline_request(name, arguments,
                    'Enviar esta tarefa ao especialista IA no Ollama local (mesmo modelo, papel separado). '
                    'Ele cria somente um rascunho, sem executar Blender/FFmpeg. '
                    'Não há busca de agentes na internet nem Codex/Claude instalado.\n\n' +
                    __import__('json').dumps(arguments, ensure_ascii=False)[:6000]):
                return {'ok': False, 'erro': 'Delegação não autorizada.'}
            if stopped():
                return denied()
        def invoke_agent():
            if name == 'agent_query':
                assistant.research_started = True
            return app.specialist_agents.execute_tool(name, arguments, approved=name == 'agent_delegate')
        return receipt(await dispatch(guarded(invoke_agent)))
    if name.startswith('creative_'):
        if name in write_names():
            if assistant.research_started:
                return {'ok': False, 'erro': 'Efeitos bloqueados em turno com conteúdo externo.'}
            if not await app._confirm_pipeline_request(
                    name, arguments, 'Executar tarefa criativa local com limites de CPU/RAM/tempo. '
                    'Os parâmetros abaixo definem a cena/edição e os arquivos usados:\n\n' +
                    __import__('json').dumps(arguments, ensure_ascii=False)[:6000]):
                return {'ok': False, 'erro': 'Tarefa não autorizada.'}
            if stopped():
                return denied()
        from functools import partial
        return receipt(await dispatch(guarded(partial(app.creative_tasks.execute_tool, name, arguments,
                                              approved=name in write_names()))))
    return {'ok': False, 'erro': 'Extensão indisponível.'}
