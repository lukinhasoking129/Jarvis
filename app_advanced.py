"""Owner-thread host adapters for opt-in files, model profiles and trusted skills.

These are HUMAN UI entry points, never model tools. Caller owns confirmation for
cloud opt-in, file root and full-process Python plugin authority. initialize does
not import/discover plugins, resolve credentials, create a journal or start I/O.
A saved file-root record is informational: each process must opt in again.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import stat

from model_profiles import build_llm_config, load_profile, save_profile, validate_profile
from skill_plugins import SkillPluginRegistry, SkillPluginError
from undo_journal import UndoJournal, _lexical, _no_links, _inside, declarations as undo_declarations

MAX_HOST_TOOLS = 64
MAX_HOST_TOOL_CHARS = 40000


def _idle(app):
    if (getattr(app, "busy", False) or getattr(app, "_pipeline_running", False)
            or getattr(app, "_pipeline_working", False) or getattr(app, "live_active", False)
            or getattr(app, "recording", False) or getattr(app, "request_inflight", False)):
        raise ValueError("Encerre a sessão/áudio/pedido antes de alterar arquivos, modelo ou plugins.")
    thread = getattr(app, "pipeline_thread", None)
    if thread is not None and thread.is_alive():
        raise ValueError("Aguarde o encerramento completo do pipeline local.")


def _data(app):
    path = _lexical(app.data_dir)
    if not stat.S_ISDIR(_no_links(path).st_mode):
        raise ValueError("Diretório de dados local deve existir e não conter links/reparse points.")
    return path.resolve(strict=True)


def _unsupported_secret(profile):
    if profile.get("api_key_dpapi"):
        raise ValueError("Referência DPAPI de modelo ainda não tem resolvedor neste host; use uma variável de ambiente existente (api_key_env), sem colar a chave no perfil.")


def _host_declarations(app):
    """Reserve disabled as well as enabled built-ins, without constructing services."""
    from actions import LocalActions
    from creative_tasks import declarations as creative_declarations
    from specialist_agents import declarations as specialist_declarations
    from personal_connectors import GooglePersonalConnector
    from memory import MemoryStore
    from learning import LearningInbox, LEARNING_DECLARATION
    from knowledge import KnowledgeBase
    from web_research import WebResearch
    from capability_tools import declarations as extensions
    result = (LocalActions.declarations(include_semantic=True) + MemoryStore.declarations()
              + LearningInbox.tool_declarations() + [deepcopy(LEARNING_DECLARATION)]
              + KnowledgeBase.declarations() + WebResearch.declarations()
              + creative_declarations() + specialist_declarations()
              + GooglePersonalConnector.declarations() + undo_declarations())
    assistant = getattr(app, "_local_assistant", None)
    if assistant is not None:
        result += assistant.declarations()
    result += extensions(app)
    from evolution_store import tool_declarations
    result += tool_declarations()
    evolution = getattr(app, 'evolution', None)
    if evolution is not None:
        result += evolution.declarations()
    return result


def initialize(app):
    """Load only nonsecret selected profile; register no implicit capabilities."""
    data = _data(app)
    app.model_profile = validate_profile({"preset": "ollama", "model": "qwen2.5:7b"})
    app.model_profile_error = ""
    app.undo_journal = None
    app.authorized_file_root = None
    path = data / "modelo.json"
    try:
        info = _no_links(path, missing=True)
        if info is not None:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Perfil deve ser arquivo regular sem hardlinks.")
            selected = load_profile(path)
            _unsupported_secret(selected)
            app.model_profile = selected
    except (OSError, ValueError):
        # No fallback: runtime_llm_config refuses until human applies a valid profile.
        app.model_profile_error = "Perfil salvo inválido ou credencial DPAPI sem resolvedor; revise Modelo local/compatível antes de iniciar."
    reserved = {item["name"] for item in _host_declarations(app)}
    app.skill_plugins = SkillPluginRegistry(data / "skills", reserved_names=reserved, max_files=8)


def configure_file_root(app, path):
    """Human-approved existing tool root; enable ONLY after durable settings receipt."""
    _idle(app)
    data = _data(app)
    root = _lexical(path)
    if not stat.S_ISDIR(_no_links(root).st_mode):
        raise ValueError("Selecione uma pasta local existente sem links/reparse points.")
    root = root.resolve(strict=True)
    if _inside(root, data) or _inside(data, root):
        raise ValueError("Pasta autorizada deve ser separada dos dados/configurações do Jarvis.")
    journal_dir = data.with_name(data.name + "Undo")
    if _inside(root, journal_dir) or _inside(journal_dir, root):
        raise ValueError("Pasta autorizada deve ser separada do diário privado de undo.")
    existing = getattr(app, "undo_journal", None)
    previous_root = getattr(app, "authorized_file_root", None)
    if existing is not None:
        existing.close()
    app.undo_journal = None
    app.authorized_file_root = None
    new = None
    try:
        new = UndoJournal(journal_dir, roots=[root], settings_roots=[data])
        target = data / "arquivos-autorizados.json"
        value = {"version": 1, "root": str(root), "requires_human_opt_in_each_run": True}
        # Re-selecting an unchanged root is allowed without creating a no-op receipt.
        encoded = (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
        if not target.exists() or new._read_bytes(target) != encoded:
            new.write_json(target, value, settings=True, create=not target.exists(), approved=True)
        app.undo_journal = new
        app.authorized_file_root = str(root)
        return {"root": str(root), "enabled": True, "requires_human_opt_in_each_run": True}
    except BaseException:
        if new is not None:
            new.close()
        # Best-effort restore the prior configuration, never silently widen access.
        if existing is not None and previous_root:
            try:
                app.undo_journal = UndoJournal(journal_dir, roots=[previous_root], settings_roots=[data])
                app.authorized_file_root = previous_root
            except (OSError, ValueError):
                pass
        raise


def apply_model_profile(app, profile):
    """Persist only validated nonsecret references, then change current selection."""
    _idle(app)
    selected = validate_profile(profile)
    _unsupported_secret(selected)
    data = _data(app)
    path = data / "modelo.json"
    info = _no_links(path, missing=True)
    if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError("Perfil deve ser arquivo regular sem links/hardlinks.")
    undo = getattr(app, "undo_journal", None)
    if undo is None:
        save_profile(path, selected)
    else:
        encoded = (json.dumps(selected, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
        if info is None or undo._read_bytes(path) != encoded:
            undo.write_json(path, selected, settings=True, create=info is None, approved=True)
    app.model_profile = deepcopy(selected)
    app.model_profile_error = ""
    return deepcopy(selected)


def approve_plugin(app, path):
    """Approve a previously reviewed, hash-pinned candidate AFTER full budget check."""
    _idle(app)
    registry = app.skill_plugins
    # Never discover here: rediscovery would silently repin a changed file after
    # the human reviewed it. load() verifies bytes against the prior descriptor.
    candidate_path = Path(path)
    if not candidate_path.is_absolute():
        candidate_path = registry.directory / candidate_path
    candidates = registry.status()["discovered"]
    candidate = next((row for row in candidates if Path(row["path"]) == candidate_path), None)
    if candidate is None:
        raise SkillPluginError("Descubra e revise o plugin antes de aprovar; nada foi importado.")
    base = deepcopy(app._get_pipeline_tools())
    tools = []
    by_name = {}
    # _get_pipeline_tools may already include enabled plugins; count once.
    for declaration in base + registry.declarations() + [candidate["declaration"]]:
        name = declaration["name"].casefold()
        if name in by_name:
            if by_name[name] != declaration:
                raise SkillPluginError("Nome de ferramenta duplicado no conjunto do host.")
            continue
        by_name[name] = declaration
        tools.append(declaration)
    if (len(tools) > MAX_HOST_TOOLS or
            sum(len(json.dumps(tool, ensure_ascii=False)) for tool in tools) > MAX_HOST_TOOL_CHARS):
        raise SkillPluginError("Plugin excede orçamento total do host (64 ferramentas/40000 caracteres); nada foi importado.")
    return registry.load(candidate_path, approved=True)


def runtime_llm_config(app, autonomous=False):
    """Resolve only an existing env ref at explicit runtime start, never persist key."""
    if type(autonomous) is not bool:
        raise ValueError("autonomous deve ser booleano explícito.")
    if getattr(app, "model_profile_error", ""):
        raise ValueError(app.model_profile_error)
    selected = validate_profile(app.model_profile)
    _unsupported_secret(selected)
    key = ""
    reference = selected.get("api_key_env", "")
    if reference:
        key = os.environ.get(reference, "")
        if not key:
            raise ValueError("Variável de ambiente da credencial do modelo não está definida; configure-a fora do perfil e reinicie explicitamente.")
    provider, config = build_llm_config(selected, api_key=key)
    if selected["native_api"]:
        config["keep_alive"] = "24h" if autonomous else selected["keep_alive"]
    return provider, config
