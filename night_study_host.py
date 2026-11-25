"""Human-only host lifecycle for optional bounded night study.

No model tools, background service, Windows wakeup or cloud fallback. The model is
always the local Ollama. Web reading is a SEPARATE opt-in (config.web_enabled) limited
to the topics/URLs the human listed, through WebResearch (HTTPS only, SSRF/DNS pin,
quotas). The owner thread schedules; one worker owns the provider and its event loop.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import datetime as dt
import threading
import time

import appearance
from app_advanced import _idle, runtime_llm_config
from night_study import NightStudy, StudyConfig, StudyWebError


def initialize(app):
    app.night_study = NightStudy(
        app.data_dir / "estudo_noturno.sqlite3",
        knowledge=app.knowledge,
        learning=app.learning,
        config_path=app.data_dir / "estudo_noturno.json",
    )
    app._night_lock = threading.RLock()
    app._night_thread = None
    app._night_stop = threading.Event()
    app._night_result = None
    app._night_status = "Desativado; nenhum estudo foi iniciado."
    app._night_next_tick = None
    app._night_deadline = None
    app._night_scheduled_window = None
    app._night_manual = False
    app._night_budget = None          # {'window': data, 'used': segundos} da janela agendada
    app._night_budget_window = None
    app._night_last_busy = ""         # último motivo de "host ocupado" (diagnóstico)


def _busy_reason(app):
    """'' se o host está ocioso; senão o motivo exato (usado no diagnóstico)."""
    try:
        _idle(app)  # mesmo critério de ociosidade de todas as demais operações do host
    except ValueError as exc:
        return f"host: {exc}"
    for name in ("creative_tasks", "specialist_agents"):
        service = getattr(app, name, None)
        if service is None:
            continue
        try:
            status = service.status()
        except Exception as exc:
            return f"{name}.status() falhou: {type(exc).__name__}: {exc}"
        if status.get("active") or status.get("pending"):
            return f"{name} ocupado: {status}"
    return ""


def _busy(app):
    reason = _busy_reason(app)
    if reason:
        app._night_last_busy = reason
    return bool(reason)


def snapshot(app):
    with app._night_lock:
        running = app._night_thread is not None and app._night_thread.is_alive()
        status = app._night_status
        result = deepcopy(app._night_result)
    latest = app.night_study.latest()
    session = latest.get("session") or {}
    return {"config": app.night_study.config.__dict__.copy(),
            "status": {"running": running, "message": status},
            "latest": {"summary": latest.get("summary", ""),
                       "receipt": result,
                       "session": {key: session.get(key) for key in (
                           "status", "reason", "documents", "proposals", "skipped",
                           "duplicates", "finished_at")}}}


def apply_config(app, values):
    # Mescla sobre a configuração ATUAL: o diálogo só edita 7 campos, e antes cada Salvar
    # devolvia os demais (max_tokens, max_facts, max_sessions…) aos valores padrão.
    config = StudyConfig.from_mapping({**app.night_study.config.__dict__, **values})
    app.night_study.save_config(config)
    with app._night_lock:
        app._night_status = (f"Estudo noturno ativado; aguardando a janela com {appearance.assistant_name(app)} aberto."
                             if config.enabled else "Estudo noturno desativado.")
    return True, "Configuração salva. Propostas continuam pendentes de revisão."


def _provider_config(app):
    provider, config = runtime_llm_config(app, autonomous=False)
    if provider != "llm:ollama" or config.get("native_api") is not True:
        raise ValueError("O estudo noturno aceita somente o Ollama nativo local; selecione esse perfil primeiro.")
    if config.get("allow_cloud"):
        raise ValueError("Estudo noturno não permite provedor de nuvem.")
    config = dict(config)
    config["keep_alive"] = 0
    config["num_ctx"] = min(int(config.get("num_ctx", 4096)), 4096)
    config["num_thread"] = min(int(config.get("num_thread", 4)), 4)
    config["max_tokens"] = min(int(config.get("max_tokens", 256)), 256)
    config["temperature"] = 0.1
    return config


def start(app, *, manual=False, window=None):
    if type(manual) is not bool:
        return False, "Origem de início inválida."
    if app.closed:
        return False, f"{appearance.assistant_name(app)} está sendo fechado."
    if not app.night_study.config.enabled and not manual:
        return False, "Estudo noturno desativado."
    if _busy(app):
        return False, f"Aguardando {appearance.assistant_name(app)} ficar ocioso; nenhum estudo foi iniciado."
    with app._night_lock:
        if app._night_thread is not None and app._night_thread.is_alive():
            return False, "Já existe uma sessão de estudo em andamento."
        try:
            config = _provider_config(app)
        except (ValueError, OSError) as exc:
            return False, str(exc)
        total = app.night_study.config.max_minutes * 60
        remaining = float(total)
        scheduled = window is not None and not manual
        if scheduled:
            # max_minutes vale para a JANELA inteira: pausas por uso do Jarvis consomem o saldo.
            budget = getattr(app, "_night_budget", None)
            used = budget["used"] if isinstance(budget, dict) and budget.get("window") == window else 0.0
            remaining = total - used
            app._night_scheduled_window = window
            if remaining < 60:
                return False, "Orçamento de tempo desta janela esgotado."
        app._night_budget_window = window if scheduled else None
        app._night_stop = threading.Event()
        app._night_result = None
        app._night_status = "Preparando uma sessão local limitada…"
        app._night_deadline = time.monotonic() + remaining
        app._night_manual = manual
        app._night_thread = threading.Thread(
            target=_worker, args=(app, config, remaining), daemon=True, name="jarvis-night-study")
        app._night_thread.start()
    return True, f"Estudo local iniciado; ele será interrompido quando você usar {appearance.assistant_name(app)}."


def _worker(app, provider_config, max_seconds=None):
    began = time.monotonic()
    try:
        # Importar dentro do try: um ImportError aqui antes deixava o status em "Preparando…" para sempre.
        from local_providers.llm_openai import OllamaLLM
        result = asyncio.run(_run(app, provider_config, OllamaLLM, max_seconds))
    except Exception as exc:
        result = {"status": "failed", "error": f"{type(exc).__name__}: {exc}",
                  "documents": 0, "proposals": 0}
    elapsed = time.monotonic() - began
    with app._night_lock:
        app._night_result = deepcopy(result)
        app._night_deadline = None
        window = getattr(app, "_night_budget_window", None)
        if window is not None:
            budget = getattr(app, "_night_budget", None)
            used = budget["used"] if isinstance(budget, dict) and budget.get("window") == window else 0.0
            app._night_budget = {"window": window, "used": used + elapsed}
            if result.get("reason") == "host_busy":
                app._night_scheduled_window = None  # retoma quando o Jarvis voltar a ficar ocioso
        if result.get("status") == "completed":
            # A mensagem do motor explica casos como índice vazio, nada novo ou fila cheia.
            app._night_status = (str(result.get("message") or "")
                                 or "Estudo concluído; revise as propostas em Memórias/Aprendizado.")
        else:
            detail = result.get("error") or result.get("message") or result.get("status", "cancelado")
            if result.get("reason") == "host_busy":
                detail = f"{detail} Motivo: {getattr(app, '_night_last_busy', '') or 'desconhecido'}"
            app._night_status = "Estudo interrompido: " + str(detail)
    # O aviso final sai por night_study.drain_events() (consumido em drain). O antigo
    # app.events.put(("night_study", …)) era descartado por poll() e foi removido.


_WEB_WAIT_TRIES = 35                      # ~35 s: cobre o cooldown de 30 s após falha de rede
_WEB_FATAL = {"rate_limited", "quota", "disabled", "cancelled", "cooldown"}


def _web_call(web, stop_event, call):
    """Chama o WebResearch respeitando intervalo mínimo e cooldown; cancelável a cada segundo."""
    result = {}
    for _ in range(_WEB_WAIT_TRIES):
        if stop_event.wait(1.0):
            raise StudyWebError("Pesquisa cancelada.", fatal=True)
        result = call()
        if result.get("code") != "cooldown":
            break
    if result.get("ok"):
        return result
    code = str(result.get("code") or "fetch_failed")
    raise StudyWebError(str(result.get("erro") or "Falha ao ler a fonte HTTPS."),
                        fatal=code in _WEB_FATAL)


def _fetch_topic(web, stop_event, topic, seen):
    """Síncrono (roda em thread). Um tópico de busca lê UMA página ainda não estudada;
    uma URL https:// direta (já autorizada por estar na lista do usuário) lê essa página."""
    web.reset_turn()
    if topic.lower().startswith("https://"):
        result = _web_call(web, stop_event,
                           lambda: web.read_authorized_page(topic, authorized=True))
        source = result["fontes"][0]
        return [{"url": source["url"], "title": source.get("titulo") or "",
                 "text": source.get("trecho") or ""}]
    found = _web_call(web, stop_event,
                      lambda: web.execute_tool("pesquisar_web", {"consulta": topic}))
    sources = found.get("fontes") or []
    if not sources:
        raise StudyWebError("a busca não retornou fontes para: " + topic[:60])
    pick = next((item for item in sources if not seen(item["url"])), None)
    if pick is None:
        return []
    result = _web_call(web, stop_event,
                       lambda: web.execute_tool("ler_pagina_web", {"url": pick["url"]}))
    source = result["fontes"][0]
    return [{"url": source["url"], "title": pick.get("titulo") or source.get("titulo") or "",
             "text": source.get("trecho") or ""}]


def _web_fetcher(app):
    """Função assíncrona injetada no motor. Modo PADRÃO do WebResearch (não autônomo):
    2 requisições por tópico, 12 por sessão e 24 por dia (orçamento próprio do estudo)."""
    from web_research import WebResearch
    stop_event = app._night_stop
    web = WebResearch(enabled=True, stop_event=stop_event,
                      budget_path=app.data_dir / "estudo_web.sqlite3")

    async def fetch(topic, seen):
        return await asyncio.to_thread(_fetch_topic, web, stop_event, topic, seen)
    return fetch


async def _run(app, provider_config, provider_class, max_seconds=None):
    model = provider_class(provider_config)
    try:
        async def generate(prompt, max_tokens):
            from local_providers.base import Msg
            return await model.complete([Msg(role="user", text=prompt)],
                                        max_tokens=max_tokens, temperature=0.1)
        study = app.night_study
        # ~3 caracteres/token, reservando a resposta e o enquadramento: o prompt PRECISA caber em
        # num_ctx, senão o Ollama descarta o início dele (justamente as instruções).
        budget = int((int(provider_config.get("num_ctx", 4096)) - study.config.max_tokens - 256) * 3)
        web_fetch = _web_fetcher(app) if study.config.web_enabled else None
        return await study.run(generate, stop_event=app._night_stop, should_pause=lambda: _busy(app),
                               prompt_char_budget=max(budget, 0), max_seconds=max_seconds,
                               web_fetch=web_fetch)
    finally:
        await model.shutdown()


def stop(app):
    with app._night_lock:
        running = app._night_thread is not None and app._night_thread.is_alive()
        app._night_stop.set()
        app._night_status = "Parada solicitada; aguardando encerramento cooperativo…"
    return True, ("Parada solicitada; a geração atual pode demorar para responder."
                  if running else "Nenhum estudo estava em execução.")


def tick(app):
    """Tk-owner scheduler. It never wakes Windows or runs with the app closed."""
    if app.closed:
        return
    config = app.night_study.config
    with app._night_lock:
        running = app._night_thread is not None and app._night_thread.is_alive()
    now = dt.datetime.now()
    inside = app.night_study.in_window(now)
    expired = app._night_deadline is not None and time.monotonic() >= app._night_deadline
    if not inside:
        app._night_scheduled_window = None
    start_minutes = int(config.start[:2]) * 60 + int(config.start[3:])
    window_date = now.date() if now.hour * 60 + now.minute >= start_minutes else (now.date() - dt.timedelta(days=1))
    if config.enabled and not running and inside and app._night_scheduled_window != window_date:
        start(app, manual=False, window=window_date)
    elif running and (expired or (not app._night_manual and (not config.enabled or not inside))):
        # Uso do Jarvis NÃO para aqui: run() consulta should_pause a cada segundo e registra
        # host_busy, o que permite retomar a janela depois (antes a parada daqui era definitiva).
        stop(app)
    app._night_next_tick = app.root.after(30000, app._night_tick)


def drain(app):
    for receipt in app.night_study.drain_events():
        success = receipt.get("status") == "completed"
        app._completion_notice("night:" + str(receipt.get("session_id", "")),
            "Estudo noturno concluído; revise as propostas" if success else "Estudo noturno interrompido",
            success=success)
        app.append("Estudo noturno", str(receipt.get("message", receipt.get("status", ""))))


def close(app):
    if not hasattr(app, "_night_lock"):
        return
    stop(app)
    with app._night_lock:
        thread = app._night_thread
    if thread is not None and thread is not threading.current_thread():
        thread.join(5)
        if thread.is_alive():
            raise RuntimeError("Estudo noturno ainda não confirmou encerramento; não houve descarregamento garantido.")
    if hasattr(app, "night_study") and app.night_study is not None:
        app.night_study.close()
