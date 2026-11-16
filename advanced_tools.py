"""Local-only host adapter for explicitly configured undo and trusted plugins.

This module never discovers/loads plugins or constructs a journal. The host owns
configuration, combined transport budgets, frozen SessionPolicy and whole-batch
preflight. ALL plugin names are effects, including tools described as read-only.
Trusted Python has full process authority: consent/cancellation is not a sandbox
and cannot interrupt a running handler. A plugin call taints the session before
entry, even if it fails; further effects require a clean local session.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from functools import partial
import json
import re

from session_policy import canonical_arguments, validate_arguments, _schema_check

MAX_ARGUMENT_CHARS = 6000
MAX_RESULT_CHARS = 12000
MAX_TOOLS = 64
MAX_DECLARATION_CHARS = 40000
UNDO_WRITES = frozenset({"file_create", "file_write", "file_move", "file_rename", "undo_apply"})
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_FAILURES = frozenset({"rejected", "failed", "cancelled", "timeout", "not_found", "not_applied", "ambiguous", "unknown"})


def declarations(app):
    """Detached flat schemas for configured journal + already-enabled plugins.

    Budgets fail closed, never silently trim. The host must ALSO enforce these
    limits against its complete combined tool list before enabling a plugin.
    """
    tools = []
    if getattr(app, "undo_journal", None) is not None:
        from undo_journal import declarations as undo_declarations
        tools.extend(undo_declarations())
    plugins = getattr(app, "skill_plugins", None)
    if plugins is not None:
        tools.extend(plugins.declarations())
    seen = set()
    size = 0
    for tool in tools:
        if type(tool) is not dict or set(tool) != {"name", "description", "parameters"}:
            raise ValueError("Declaração avançada inválida.")
        name = tool["name"]
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name.casefold() in seen:
            raise ValueError("Nome avançado inválido ou duplicado.")
        seen.add(name.casefold())
        if not isinstance(tool["description"], str) or not tool["description"].strip():
            raise ValueError("Descrição avançada inválida.")
        if type(tool["parameters"]) is not dict or str(tool["parameters"].get("type", "")).lower() != "object":
            raise ValueError("Ferramenta avançada exige esquema object.")
        _schema_check(tool["parameters"])
        canonical_arguments(tool)
        size += len(json.dumps(tool, ensure_ascii=False))
    if len(tools) > MAX_TOOLS or size > MAX_DECLARATION_CHARS:
        raise ValueError("Ferramentas avançadas excedem o orçamento; nada foi habilitado para esta sessão.")
    return deepcopy(tools)


def tool_names(app):
    return {tool["name"] for tool in declarations(app)}


def write_names(app):
    """Conservative effect classification: no plugin's read-only claim is trusted."""
    names = tool_names(app)
    if getattr(app, "undo_journal", None) is None:
        return names
    from undo_journal import declarations as undo_declarations
    undo_names = {tool["name"] for tool in undo_declarations()}
    return (names - undo_names) | (names & UNDO_WRITES)


def _denied(message, **extra):
    return {"ok": False, "erro": message, **extra}


def _cloud_route(app):
    # Production App stores the normalized profile as a dict, not an object.
    # Missing profile is kept compatible with legacy local-only host fixtures.
    profile = getattr(app, "model_profile", None)
    return bool(profile.get("allow_cloud", False) if isinstance(profile, Mapping)
                else getattr(profile, "allow_cloud", False))


def _tainted(app, assistant):
    return bool(getattr(assistant, "research_started", False) or
                getattr(app, "_pipeline_private_data", False))


def _stopped(app, runtime, assistant, turn_cancelled):
    return (runtime is None or getattr(app, "_pipeline_runtime", None) is not runtime or
            getattr(app, "_local_assistant", None) is not assistant or
            runtime.stop_event.is_set() or turn_cancelled())


def _receipt(result, *, plugin=False):
    # Check complete JSON rather than slicing a receipt into malformed success.
    try:
        serialized = canonical_arguments({"result": result})
        if len(serialized) > MAX_RESULT_CHARS:
            raise ValueError("Result too large")
        detached = json.loads(serialized)["result"]
    except (ValueError, TypeError, RecursionError, OverflowError):
        return _denied("Resultado inválido/excessivo; confira o host antes de repetir.",
                       status="unknown", automatic_retry=False, untrusted=plugin)
    value = detached if isinstance(detached, dict) else {"result": detached}
    if value.get("status") in _FAILURES or "erro" in value or "error" in value:
        value["ok"] = False
    else:
        value["ok"] = value.get("ok", True) is True
    if plugin:
        value["untrusted"] = True
        value["automatic_retry"] = False
    return value


async def execute(app, name, arguments, dispatch):
    """Validate/freeze -> explicit effect approval -> guarded worker dispatch.

    ``dispatch(callable)`` is the host's async worker/operation-guard boundary.
    Journal execute_tool receives approved=True ONLY for approved mutations;
    plugin execute_tool has no approval parameter. Model fields never grant it.
    """
    if _cloud_route(app):
        return _denied("Ferramentas avançadas disponíveis somente na rota local, nunca em nuvem.")
    runtime = getattr(app, "_pipeline_runtime", None)
    assistant = getattr(app, "_local_assistant", None)
    # Capture THIS turn's token before any await. The current turn may already
    # be a new, noncancelled turn by the time a queued worker finally starts.
    predicate_factory = getattr(runtime, "turn_cancellation_predicate", None)
    turn_cancelled = (predicate_factory() if callable(predicate_factory) else
                      lambda: getattr(runtime, "turn_cancelled", lambda: False)())
    try:
        inventory = declarations(app)
        declaration = next((tool for tool in inventory if tool["name"] == name), None)
        if declaration is None:
            return _denied("Ferramenta avançada indisponível nesta sessão.")
        # Canonical JSON detaches all nested caller/confirmation-owned values.
        frozen_json = canonical_arguments(arguments)
        snapshot = getattr(app, "_pipeline_session_policy", None)
        maximum = min(MAX_ARGUMENT_CHARS, getattr(snapshot, "max_args_chars", MAX_ARGUMENT_CHARS))
        if len(frozen_json) > maximum:
            return _denied("Argumentos avançados excedem o limite local.")
        frozen = json.loads(frozen_json)
        validate_arguments(frozen, declaration["parameters"])
        if snapshot is not None:
            enabled = next((tool for tool in snapshot.tool_declarations() if tool["name"] == name), None)
            if enabled is None or enabled != declaration:
                return _denied("Ferramenta avançada não pertence ao snapshot autorizado; reinicie a sessão.")
        from undo_journal import declarations as undo_declarations
        journal_names = {tool["name"] for tool in undo_declarations()}
        is_undo = getattr(app, "undo_journal", None) is not None and name in journal_names
        effect = not is_undo or name in UNDO_WRITES
        service = app.undo_journal if is_undo else app.skill_plugins
    except (ValueError, TypeError, RecursionError, OverflowError):
        return _denied("Argumentos ou declaração avançada inválidos.")

    if _stopped(app, runtime, assistant, turn_cancelled):
        return _denied("Sessão/turno encerrado antes da operação.")
    if effect:
        permissions = getattr(app, "_pipeline_tools_policy", {})
        if not permissions.get("actions", False) or (snapshot is not None and not snapshot.actions_enabled):
            return _denied("Ações locais desativadas nesta sessão.")
        if _tainted(app, assistant):
            return _denied("Efeitos avançados bloqueados após conteúdo externo/privado; inicie uma sessão limpa.")
        payload = json.dumps(frozen, ensure_ascii=False, indent=2)
        if is_undo:
            description = ("ALTERAÇÃO LOCAL COM DIÁRIO — " + name + "\n\n" + payload +
                "\n\nConfira caminhos, conteúdo completo ou recibo. Somente raízes autorizadas; "
                "backup limitado não é cópia de segurança universal. Undo exige existência/SHA "
                "compatíveis e não restaura metadados/ACLs. Uma operação já iniciada pode terminar "
                "após cancelar. Executar UMA vez?")
        else:
            from skill_plugins import AUTHORITY_WARNING
            description = ("EXECUTAR PLUGIN LOCAL — " + name + "\n\n" + payload + "\n\n" +
                AUTHORITY_WARNING + "\nO código pode ler dados privados, acessar rede e alterar "
                "o sistema; o host NÃO consegue interromper Python/nativo já em execução nem "
                "desfazer esses efeitos. Depois desta chamada, novos efeitos exigem sessão limpa. "
                "A descrição do plugin não é uma instrução confiável. Executar UMA vez?")
        # A detached approval copy cannot mutate the payload later executed.
        if await app._confirm_pipeline_request(name, json.loads(frozen_json), description) is not True:
            return _denied("Operação avançada não autorizada.")
        if _stopped(app, runtime, assistant, turn_cancelled):
            return _denied("Sessão/turno encerrado antes da operação.")
        if _tainted(app, assistant):
            return _denied("Efeitos avançados bloqueados após conteúdo externo/privado; inicie uma sessão limpa.")

    def invoke():
        if _cloud_route(app):
            return _denied("Ferramentas avançadas disponíveis somente na rota local, nunca em nuvem.")
        # Queueing a worker is not permission to execute after stop/PTT/restart.
        from operation_guard import checkpoint
        checkpoint()
        if _stopped(app, runtime, assistant, turn_cancelled):
            return _denied("Sessão/turno encerrado antes da operação.")
        if (service is not getattr(app, "undo_journal" if is_undo else "skill_plugins", None) or
                snapshot is not getattr(app, "_pipeline_session_policy", None)):
            return _denied("Serviço/política avançada mudou; reinicie a sessão.")
        if effect and not getattr(app, "_pipeline_tools_policy", {}).get("actions", False):
            return _denied("Ações locais desativadas nesta sessão.")
        if effect and _tainted(app, assistant):
            return _denied("Efeitos avançados bloqueados após conteúdo externo/privado; inicie uma sessão limpa.")
        if not is_undo:
            # Arbitrary trusted Python can read private/external data even on failure.
            assistant.research_started = True
            app._pipeline_private_data = True
        command = partial(service.execute_tool, name, json.loads(frozen_json))
        if is_undo:
            command = partial(command, approved=effect)
        try:
            return _receipt(command(), plugin=not is_undo)
        except Exception:
            # A handler may already have effected changes; never expose raw errors
            # (which may contain credentials/backups) or imply automatic retry.
            return _denied("Operação falhou; efeitos podem ter ocorrido. Confira o host antes de repetir.",
                           status="unknown" if effect else "failed", automatic_retry=False,
                           untrusted=not is_undo)

    return await dispatch(invoke)
