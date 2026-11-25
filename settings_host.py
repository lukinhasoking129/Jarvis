"""Ponte entre as Configurações da Central e o App, sem interface gráfica.

Valida e grava cada opção pelo esquema (settings_schema). Não importa a biblioteca gráfica:
quem desenha a tela lê o snapshot e chama set_value, apply_group e run_action.
Cada resposta fica em app._settings_state["result"], com sequence e rev para a tela
saber que houve novidade.
"""
import settings_schema

ACTIVE_FLAGS = ("busy", "_pipeline_running", "_pipeline_working", "live_active",
                "recording", "request_inflight")

NOT_YET = "Esta opção ainda não muda pela Central. Use a janela antiga por enquanto."


def conversation_active(app):
    """True quando algum sinal de conversa ou pipeline está ligado."""
    return any(getattr(app, flag, False) for flag in ACTIVE_FLAGS)


def _blank_result():
    return {"sequence": 0, "key": "", "ok": True, "needs_confirmation": False, "message": ""}


def initialize(app):
    """Cria o estado da Central no app."""
    app._settings_state = {"rev": 0, "open": False, "section": "voce", "result": _blank_result()}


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


def _current(app, opt):
    if opt.handler == "startup":
        return app.startup.enabled()
    return getattr(app, opt.attr).get()


def _write(app, opt, value):
    if opt.handler == "startup":
        app.startup.set_enabled(value)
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
    if opt.handler == "":
        return _finish(state, key, False, NOT_YET)
    try:
        value = settings_schema.check_value(opt, value)
    except ValueError as exc:
        return _finish(state, key, False, str(exc))
    if opt.needs_stop and conversation_active(app):
        return _finish(state, key, False, "Encerre a conversa antes de mudar esta opção.")
    old = _current(app, opt)
    if value == old:
        return _finish(state, key, True)
    if opt.confirm and not confirmed and (
            (opt.confirm_on == "ligar" and old is False and value is True) or
            (opt.confirm_on == "desligar" and old is True and value is False)):
        return _finish(state, key, False, opt.confirm, needs_confirmation=True)
    try:
        _write(app, opt, value)
    except OSError:
        return _finish(state, key, False, "Não consegui mudar a inicialização com o Windows.")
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
    """Valida um grupo pelo esquema. Ainda não grava: a fase dona troca a resposta."""
    state = _state(app)
    try:
        settings_schema.check_group(name, values)
    except ValueError as exc:
        return _finish(state, name, False, str(exc))
    return _finish(state, name, False, NOT_YET)


def run_action(app, action, item_id=None):
    """Valida uma ação pelo esquema. Ainda não executa: a fase dona troca a resposta."""
    state = _state(app)
    if action not in settings_schema.ACTIONS:
        return _finish(state, action, False, "Ação desconhecida.")
    _section, needs_id = settings_schema.ACTIONS[action]
    if needs_id and item_id is None:
        return _finish(state, action, False, "Esta ação precisa de um item.")
    return _finish(state, action, False, NOT_YET)


def snapshot(app):
    """Estado para a tela. Fechada: rev, open e result. Aberta: também values, meta e lock.

    Nunca inclui campos secretos: só opções com handler entram em values.
    """
    state = _state(app)
    snap = {"rev": state["rev"], "open": state["open"], "result": dict(state["result"])}
    if not state["open"]:
        return snap
    active = conversation_active(app)
    snap["section"] = state["section"]
    snap["values"] = {opt.key: _current(app, opt)
                      for opt in settings_schema.OPTIONS if opt.handler}
    snap["meta"] = {opt.key: {"applies": opt.applies, "locked": opt.needs_stop and active}
                    for opt in settings_schema.OPTIONS}
    snap["lock"] = {
        "active": active,
        "reason": "Conversa em andamento." if active else "",
        "keys": [opt.key for opt in settings_schema.OPTIONS if opt.needs_stop],
    }
    return snap
