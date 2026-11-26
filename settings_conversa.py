"""Seção Conversa e modelo das Configurações. Contrato dos registros: memoria/spec-loteD-contratos.md (seção 1).

Não importa tkinter no topo. Os imports do assistente ficam dentro das funções.
"""
import settings_schema


def _get_mode(app):
    return app.default_conversation_mode


def _set_mode(app, value):
    """Só o modo padrão ao abrir (audio.json). Não mexe no modo atual da barra."""
    from assistente import CONVERSATION_MODE_IDS
    if value not in CONVERSATION_MODE_IDS:
        raise ValueError("Modo de conversa desconhecido.")
    app.default_conversation_mode = value


def _profile_view(app):
    """Perfil de modelo sem segredo: api_key_env é só o nome da variável, nunca o valor."""
    perfil = getattr(app, "model_profile", None) or {}
    return {
        "preset": perfil.get("preset", ""),
        "model": perfil.get("model", ""),
        "base_url": perfil.get("base_url", ""),
        "api_key_env": perfil.get("api_key_env", ""),
        "native_api": bool(perfil.get("native_api", False)),
        "allow_cloud": bool(perfil.get("allow_cloud", False)),
    }


def _read_model_profile(app):
    return _profile_view(app)


def _apply_model_profile(app, values, confirmed):
    from app_advanced import apply_model_profile
    perfil = dict(getattr(app, "model_profile", None) or {})
    perfil.update(values)
    apply_model_profile(app, perfil)
    return "Perfil de modelo salvo. Ele vale na próxima conversa."


def _pipeline_test(app, item_id, confirmed):
    from assistente import conversation_mode_label
    from settings_host import conversation_active
    if conversation_active(app):
        raise ValueError("Encerre a conversa atual antes de testar o pipeline local.")
    if not confirmed:
        raise settings_schema.NeedsConfirmation("Isso carrega o modelo local e inicia uma conversa. Continuar?")
    app.conversation_mode.set(conversation_mode_label("local"))
    app.start_local_pipeline()
    thread = getattr(app, "pipeline_thread", None)
    if thread is not None and thread.is_alive():
        return "Pipeline local iniciado."
    return "O pipeline local não iniciou. Confira o modelo local na janela principal."


def snapshot(app):
    runtime = getattr(app, "_pipeline_runtime", None)
    modo = getattr(app, "conversation_mode", None)
    return {
        "profile": _profile_view(app),
        "responding": {
            "modo": modo.get() if modo is not None else "",
            "provedor": app.connection.label,
        },
        "local_loaded": bool(runtime is not None and runtime.ready.is_set()),
    }


OPTIONS = {"conversation_mode": (_get_mode, _set_mode)}
GROUPS = {"model_profile": (_read_model_profile, _apply_model_profile)}
ACTIONS = {"pipeline_test": (_pipeline_test, False)}
