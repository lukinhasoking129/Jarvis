"""Ponte entre as Configurações da Central e o App, sem interface gráfica.

Valida e grava cada opção pelo esquema (settings_schema). Não importa a biblioteca gráfica:
quem desenha a tela lê o snapshot e chama set_value, apply_group e run_action.
Cada resposta fica em app._settings_state["result"], com sequence e rev para a tela
saber que houve novidade. Cada seção tem um módulo (settings_<secao>.py) com os registros
OPTIONS, GROUPS e ACTIONS; contrato em memoria/spec-loteD-contratos.md.
"""
import queue
import threading

import settings_aparencia
import settings_conexoes
import settings_conversa
import settings_memoria
import settings_schema
import settings_sistema
import settings_voce
import settings_voz

ACTIVE_FLAGS = ("busy", "_pipeline_running", "_pipeline_working", "live_active",
                "recording", "request_inflight")

SECTION_MODULES = {
    "voz": settings_voz,
    "conversa": settings_conversa,
    "conexoes": settings_conexoes,
    "voce": settings_voce,
    "aparencia": settings_aparencia,
    "memoria": settings_memoria,
    "sistema": settings_sistema,
}

NOT_YET = "Esta opção ainda não muda pela Central. Use a janela antiga por enquanto."
GENERIC = "Não consegui concluir. Tente de novo."


def conversation_active(app):
    """True quando algum sinal de conversa ou pipeline está ligado, ou a thread do pipeline está viva."""
    if any(getattr(app, flag, False) for flag in ACTIVE_FLAGS):
        return True
    thread = getattr(app, "pipeline_thread", None)
    return thread is not None and thread.is_alive()


def _blank_result():
    return {"sequence": 0, "key": "", "ok": True, "needs_confirmation": False, "message": ""}


def initialize(app):
    """Cria o estado da Central no app."""
    app._settings_state = {"rev": 0, "open": False, "section": "voce", "result": _blank_result(),
                           "jobs": set(), "queue": queue.SimpleQueue()}


def _state(app):
    if not hasattr(app, "_settings_state"):
        initialize(app)
    return app._settings_state


def _finish(state, key, ok, message="", needs_confirmation=False):
    """Guarda o resultado, soma 1 em sequence e em rev e devolve uma cópia."""
    state["result"] = {
        "sequence": state["result"]["sequence"] + 1,
        "key": key,
        "ok": ok,
        "needs_confirmation": needs_confirmation,
        "message": message,
    }
    state["rev"] += 1
    return dict(state["result"])


def _entry(section, registry, name):
    """Registro (OPTIONS, GROUPS ou ACTIONS) da seção, ou None se a seção não tem módulo."""
    module = SECTION_MODULES.get(section)
    if module is None:
        return None
    return getattr(module, registry, {}).get(name)


def _call(fn, *args):
    """Chama uma função de módulo e devolve (ok, mensagem, pede_confirmacao). Nunca vaza exceção."""
    try:
        return True, (fn(*args) or ""), False
    except settings_schema.NeedsConfirmation as exc:
        return False, str(exc), True
    except ValueError as exc:
        return False, str(exc), False
    except Exception:
        return False, GENERIC, False


def _current(app, opt):
    if opt.handler == "startup":
        return app.startup.enabled()
    if opt.handler == "":
        return _entry(opt.section, "OPTIONS", opt.key)[0](app)
    return getattr(app, opt.attr).get()


def _write(app, opt, value):
    if opt.handler == "startup":
        app.startup.set_enabled(value)
    elif opt.handler == "":
        _entry(opt.section, "OPTIONS", opt.key)[1](app, value)
    else:
        getattr(app, opt.attr).set(value)


def view(app, open_, section):
    """Marca a Central como aberta ou fechada e a seção mostrada."""
    state = _state(app)
    state["open"] = open_
    state["section"] = section
    state["rev"] += 1


def set_value(app, key, value, confirmed=False):
    """Valida e grava uma opção. Devolve o resultado (ok, needs_confirmation, message)."""
    state = _state(app)
    opt = settings_schema.option(key)
    if opt is None:
        return _finish(state, key, False, "Opção desconhecida.")
    if opt.handler == "" and _entry(opt.section, "OPTIONS", key) is None:
        return _finish(state, key, False, NOT_YET)
    try:
        value = settings_schema.check_value(opt, value)
    except ValueError as exc:
        return _finish(state, key, False, str(exc))
    if opt.needs_stop and conversation_active(app):
        return _finish(state, key, False, "Encerre a conversa antes de mudar esta opção.")
    try:
        old = _current(app, opt)
    except Exception:
        return _finish(state, key, False, GENERIC)
    if value == old:
        return _finish(state, key, True)
    if opt.confirm and not confirmed and (
            (opt.confirm_on == "ligar" and old is False and value is True) or
            (opt.confirm_on == "desligar" and old is True and value is False)):
        return _finish(state, key, False, opt.confirm, needs_confirmation=True)
    try:
        _write(app, opt, value)
    except OSError:
        message = ("Não consegui mudar a inicialização com o Windows." if opt.handler == "startup"
                   else GENERIC)
        return _finish(state, key, False, message)
    except ValueError as exc:
        return _finish(state, key, False, str(exc))
    except Exception:
        return _finish(state, key, False, GENERIC)
    if opt.store == "audio.json" and not app.save_audio_preferences():
        _write(app, opt, old)
        return _finish(state, key, False,
                       "Não consegui salvar. Confira a pasta de dados e tente de novo.")
    message = ""
    if opt.effect:
        try:
            app.apply_preferences_effects()
        except Exception:
            message = "Salvo, mas não consegui aplicar agora."
    if key == "local_wake_enabled" and value is True and not app.wake.trained():
        message = "Grave o nome antes: a escuta só liga depois disso."
    return _finish(state, key, True, message)


def apply_group(app, name, values, confirmed=False):
    """Valida um grupo pelo esquema e entrega ao módulo da seção, se ele tiver o registro."""
    state = _state(app)
    try:
        normalized = settings_schema.check_group(name, values)
    except ValueError as exc:
        return _finish(state, name, False, str(exc))
    grupo = settings_schema.group(name)
    entry = _entry(grupo.section, "GROUPS", name)
    if entry is None:
        return _finish(state, name, False, NOT_YET)
    read, apply = entry
    if grupo.needs_stop and conversation_active(app):
        return _finish(state, name, False, "Encerre a conversa antes de mudar esta opção.")
    if grupo.confirm_field and not confirmed and normalized.get(grupo.confirm_field) is True:
        try:
            atual = read(app).get(grupo.confirm_field)
        except Exception:
            return _finish(state, name, False, GENERIC)
        if atual is False:
            return _finish(state, name, False, grupo.confirm, needs_confirmation=True)
    ok, message, confirm = _call(apply, app, normalized, confirmed)
    return _finish(state, name, ok, message, needs_confirmation=confirm)


def _work(results, action, run, app, item_id, confirmed):
    """Roda a ação numa thread: não toca no Tk, só devolve o resultado para a fila."""
    results.put((action,) + _call(run, app, item_id, confirmed))


def run_action(app, action, item_id=None, confirmed=False):
    """Valida uma ação pelo esquema e executa pelo módulo; ação em segundo plano vai para a fila."""
    state = _state(app)
    if action not in settings_schema.ACTIONS:
        return _finish(state, action, False, "Ação desconhecida.")
    section, needs_id = settings_schema.ACTIONS[action]
    if needs_id and item_id is None:
        return _finish(state, action, False, "Esta ação precisa de um item.")
    entry = _entry(section, "ACTIONS", action)
    if entry is None:
        return _finish(state, action, False, NOT_YET)
    run, background = entry
    if action in state["jobs"]:
        return _finish(state, action, False, "Já está em andamento.")
    if not background:
        ok, message, confirm = _call(run, app, item_id, confirmed)
        return _finish(state, action, ok, message, needs_confirmation=confirm)
    state["jobs"].add(action)
    threading.Thread(target=_work, args=(state["queue"], action, run, app, item_id, confirmed),
                     daemon=True, name=f"jarvis-settings-{action}").start()
    return dict(state["result"])


def poll(app):
    """Passa os resultados prontos das ações em segundo plano para o estado (thread do Tk).

    Devolve True se algum resultado entrou, para quem chama publicar a mudança.
    """
    state = _state(app)
    changed = False
    while True:
        try:
            action, ok, message, confirm = state["queue"].get_nowait()
        except queue.Empty:
            return changed
        state["jobs"].discard(action)
        _finish(state, action, ok, message, needs_confirmation=confirm)
        changed = True


def snapshot(app):
    """Estado para a tela. Fechada: rev, open e result. Aberta: também values, meta e lock.

    Com a tela aberta, a seção aberta também traz groups, section_data e jobs.
    Nunca inclui campos secretos: só opções com handler (ou com registro do módulo) entram em values.
    """
    state = _state(app)
    snap = {"rev": state["rev"], "open": state["open"], "result": dict(state["result"])}
    if not state["open"]:
        return snap
    active = conversation_active(app)
    secao = state["section"]
    snap["section"] = secao
    # Falha de módulo isola só o que falhou: a chave/grupo vai para "unavailable", sem texto de erro.
    unavailable = []
    values = {}
    for opt in settings_schema.OPTIONS:
        if not (opt.handler or _entry(opt.section, "OPTIONS", opt.key) is not None):
            continue
        try:
            values[opt.key] = _current(app, opt)
        except Exception:
            unavailable.append(opt.key)
    snap["values"] = values
    snap["meta"] = {opt.key: {"applies": opt.applies, "locked": opt.needs_stop and active}
                    for opt in settings_schema.OPTIONS}
    snap["lock"] = {
        "active": active,
        "reason": "Conversa em andamento." if active else "",
        "keys": [opt.key for opt in settings_schema.OPTIONS if opt.needs_stop],
    }
    groups = {}
    for grupo in settings_schema.GROUPS:
        entry = _entry(grupo.section, "GROUPS", grupo.name) if grupo.section == secao else None
        if entry is None:
            continue
        segredos = {campo.name for campo in grupo.fields if campo.secret}
        try:
            groups[grupo.name] = {k: v for k, v in entry[0](app).items() if k not in segredos}
        except Exception:
            unavailable.append(grupo.name)
    snap["groups"] = groups
    module = SECTION_MODULES.get(secao)
    snap["section_data"] = {}
    if module is not None:
        try:
            snap["section_data"] = module.snapshot(app)
        except Exception:
            snap["section_error"] = "Esta seção não carregou. Tente reabrir."
    snap["jobs"] = {nome: {"running": nome in state["jobs"]}
                    for nome, (sec, _needs_id) in settings_schema.ACTIONS.items() if sec == secao}
    snap["unavailable"] = unavailable
    return snap
