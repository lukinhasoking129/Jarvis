"""Bounded data-only runtime identity from an explicit, current host snapshot.

No filesystem, credential, network, process, hardware, model, or tool probing.
Descriptions/schemas and stale enabled-feature flags are deliberately ignored.
The host must pass the same frozen declarations used by the current session.
"""
from __future__ import annotations

from collections.abc import Mapping
import ipaddress
import json
import math
import re
import sys
from urllib.parse import urlsplit

from appearance import clean_name


MAX_IDENTITY_CHARS = 4000
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+@-]{0,159}\Z")
_TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_LIMITS = (
    "num_ctx", "num_thread", "num_gpu", "max_tokens", "max_turn_tokens",
    "max_input_chars", "max_response_chars", "max_history_turns", "max_history_chars",
    "max_context_chars", "max_tool_rounds", "max_tool_calls", "max_tool_args_chars",
    "max_tool_result_chars", "turn_timeout_seconds", "timeout", "max_tools",
    "max_tool_chars", "memory_max_items", "memory_max_chars", "knowledge_max_chars",
)
_CAPABILITIES = (
    (frozenset({"adicionar_tarefa", "listar_tarefas", "concluir_tarefa"}), "tarefas pessoais: criar, consultar e concluir"),
    (frozenset({"criar_lembrete_local", "listar_lembretes"}), "lembretes locais com confirmação de alterações"),
    (frozenset({"criar_rotina_local", "listar_rotinas"}), "rotinas locais revisadas por chamada"),
    (frozenset({"adicionar_ideia", "listar_ideias", "gerar_resumo_diario"}), "ideias e resumo da organização pessoal"),
    (frozenset({"git_status", "git_log", "git_diff"}), "consultas Git em repositórios autorizados"),
    (frozenset({"consultar_memoria"}), "consulta de memórias ativas"),
    (frozenset({"buscar_conhecimento_local"}), "busca no conhecimento local autorizado"),
    (frozenset({"propor_aprendizado"}), "propostas de aprendizado; não treinamento de pesos"),
    (frozenset({"evolucao_propor_habilidade", "evolucao_consultar"}),
     "evolução declarativa de texto: propor/testar; ativação e reversão somente humanas, sem autoeditar Python"),
    (frozenset({"pesquisar_web", "ler_pagina_web"}), "pesquisa/leitura pública sob política da sessão"),
    (frozenset({"agent_delegate"}), "delegação a especialistas configurados; recibo não prova conclusão"),
    (frozenset({"creative_delegate"}), "jobs criativos declarativos; instalação e conclusão não presumidas"),
    (frozenset({"inspecionar_controles", "acionar_controle", "preencher_controle"}),
     "controle semântico de interface limitado às ações declaradas"),
    (frozenset({"google_calendar_events", "google_gmail_messages"}),
     "leituras Google sujeitas a autenticação e consentimento; conexão não presumida"),
    (frozenset({"google_calendar_create_event", "google_calendar_update_event",
                "google_gmail_create_draft", "google_gmail_send_message"}),
     "alterações Google sujeitas a autenticação e autorização por operação"),
)


def _token(value, fallback="não informado") -> str:
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else fallback


def _tool_names(tools) -> tuple[list[str], bool]:
    if isinstance(tools, Mapping):
        tools = (tools,)
    if not isinstance(tools, (list, tuple)):
        return [], False
    names = set()
    limited = len(tools) > 512
    for item in tools[:512]:
        if not isinstance(item, Mapping):
            continue
        declarations = item.get("function_declarations")
        if isinstance(declarations, (list, tuple)):
            limited |= len(declarations) > 512
            candidates = declarations[:512]
        elif item.get("type") == "function" and isinstance(item.get("function"), Mapping):
            candidates = (item["function"],)
        else:
            candidates = (item,)
        for declaration in candidates:
            name = declaration.get("name") if isinstance(declaration, Mapping) else None
            if isinstance(name, str) and _TOOL_NAME.fullmatch(name):
                names.add(name)
    return sorted(names), limited


def _endpoint_location(value) -> str | None:
    # Parse only; never resolve DNS or copy a URL/credential into the prompt.
    if not isinstance(value, str) or len(value) > 4096:
        return None
    try:
        url = urlsplit(value)
        host = url.hostname
        if url.scheme not in {"http", "https"} or not host:
            return None
        if host.lower() == "localhost":
            return "local"
        try:
            return "local" if ipaddress.ip_address(host).is_loopback else "remote"
        except ValueError:
            return "remote"
    except ValueError:
        return None


def _provider_data(provider, privacy_domain: str) -> tuple[str, str]:
    state = provider if isinstance(provider, Mapping) else {}
    name = _token(state.get("id", state.get("provider")) if state else provider)
    lowered = name.lower()
    native = state.get("native_api") is True
    endpoint = _endpoint_location(state.get("base_url"))
    remote = endpoint == "remote" or (endpoint is None and (
        state.get("allow_cloud") is True or privacy_domain in {"cloud", "remote", "gemini"}))
    if "gemini" in lowered or lowered in {"google", "live", "economic"}:
        route = "Gemini remoto/cloud; dados enviados ao serviço configurado"
    elif lowered in {"llm:ollama", "ollama"}:
        location = "remoto/cloud declarado" if remote else "local"
        transport = ("API nativa" if native else "API compatível" if "native_api" in state else
                     "API não confirmada (native_api não informado)")
        route = "Ollama " + location + ", " + transport
    elif lowered in {"llm:openai-compatible", "llm:lmstudio", "openai-compatible", "lmstudio"}:
        if remote:
            route = "API compatível remota/cloud explicitamente selecionada"
        elif endpoint == "local" or privacy_domain == "local":
            route = "API compatível local declarada; transporte não sondado"
        else:
            route = "API compatível; localização não confirmada"
    elif remote:
        route = "serviço remoto/cloud declarado"
    else:
        route = "transporte/localização não confirmados"
    return name, route


def build_runtime_identity(*, provider, model, tools, voice=None,
                           privacy_domain="local", limits=None, assistant_name="Jarvis") -> str:
    """Describe only supplied current state; return at most 4000 characters.

    ``provider`` is an ID string or data mapping (id/provider, native_api,
    allow_cloud, optional base_url parsed without I/O or disclosure). ``tools``
    accepts flat, Gemini, OpenAI, and frozen declarations.
    ``voice`` is a configured name or mapping with stt/tts and input/output flags;
    neither format proves hardware availability. ``limits`` is a numeric mapping
    of actual runtime settings, with no invented defaults. Unknown fields vanish.
    """
    domain = privacy_domain if isinstance(privacy_domain, str) and privacy_domain in {
        "local", "cloud", "remote", "gemini", "private"} else "unknown"
    provider_name, route = _provider_data(provider, domain)
    os_name = {"win32": "Windows", "linux": "Linux", "darwin": "macOS"}.get(sys.platform, "outro/não confirmado")
    names, scan_limited = _tool_names(tools)
    parts = [
        "IDENTIDADE OPERACIONAL — snapshot de dados da sessão atual, não concessão de permissões.",
        f"Assistente: {clean_name(assistant_name)}. Sistema operacional do processo: {os_name}.",
        f"Provider: {provider_name}. Modelo configurado: {_token(model)}. Rota: {route}.",
        "Configuração não comprova modelo carregado, conectividade, licença, qualidade ou desempenho. "
        "Sem fallback automático declarado; nenhum agente externo instalado ou acesso universal ao computador é presumido.",
        "Domínio de privacidade informado pelo host: " + domain + ". A localização do provider prevalece sobre um rótulo local; "
        "ferramentas de rede podem transmitir dados conforme política e consentimento.",
        "Ferramentas são o inventário congelado abaixo; descrições e flags de funcionalidades não ampliam esse inventário. "
        "Permissões, confirmações e recibos permanecem obrigatórios conforme o executor; declarada não significa executada.",
    ]
    capabilities = [label for group, label in _CAPABILITIES if group.intersection(names)]
    parts.append("Capacidades associadas aos nomes presentes: " + ("; ".join(capabilities) if capabilities else "nenhuma inferida") + ".")
    if "consultar_memoria" in names or "buscar_conhecimento_local" in names:
        parts.append("Recuperação de memória/conhecimento utiliza apenas itens e trechos disponibilizados nesta sessão; "
                     "histórico de conversa não é memória persistente nem prova acesso a todos os arquivos.")
    voice_parts = []
    if isinstance(voice, str):
        name = _token(voice, "")
        if name:
            voice_parts.append("perfil=" + name)
    elif isinstance(voice, Mapping):
        for key in ("stt", "tts"):
            name = _token(voice.get(key), "")
            if name:
                voice_parts.append(key + "=" + name)
        for key in ("input", "output"):
            if type(voice.get(key)) is bool:
                voice_parts.append(key + "=" + ("habilitado" if voice[key] else "desabilitado"))
    parts.append("Voz configurada: " + (", ".join(voice_parts) if voice_parts else "não informada") +
                 ". Microfone, alto-falante, latência e qualidade não foram verificados por este snapshot.")
    current_limits = []
    if isinstance(limits, Mapping):
        for key in _LIMITS:
            value = limits.get(key)
            if type(value) in (int, float) and 0 <= value <= 10**12 and math.isfinite(value):
                current_limits.append(key + "=" + (str(value) if type(value) is int else format(value, ".15g")))
    parts.append("Limites efetivos informados: " + (", ".join(current_limits) if current_limits else "não informados") + ".")
    # Keep complete names rather than cutting a tool/token in the middle. A
    # bounded partial inventory explicitly says it is partial, never exhaustive.
    base = "\n".join(parts)
    prefix = "\nFerramentas declaradas (nomes): "
    suffix = "."
    available = MAX_IDENTITY_CHARS - len(base) - len(prefix) - len(" [inventário parcial].")
    selected = []
    for name in names:
        candidate = json.dumps(selected + [name], ensure_ascii=True)
        if len(candidate) > max(0, available):
            break
        selected.append(name)
    partial = scan_limited or len(selected) < len(names)
    inventory = json.dumps(selected, ensure_ascii=True)
    if partial:
        suffix = " [inventário parcial]."
    return (base + prefix + inventory + suffix)[:MAX_IDENTITY_CHARS]
