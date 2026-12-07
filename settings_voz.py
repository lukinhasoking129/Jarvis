"""Seção Voz das Configurações. Contrato dos registros: memoria/spec-loteD-contratos.md (seção 1).

Sem tkinter no topo. Só `snapshot` roda na thread do Tk e só lê o cache. A lista de dispositivos
e de vozes é preenchida fora do Tk: por devices_refresh ou pela thread única
`jarvis-settings-voz-cache`. Nada de segredo aqui: api_key_env é só o nome da variável.
"""
import threading
from pathlib import Path

DEFAULT_LABEL = "Padrão atual do Windows / PortAudio"
AUTO_VOICE_LABEL = "Automática pelo idioma"
PIPER_DIR = Path(__file__).parent / "piper_models"
SAVE_MSG = "Não consegui salvar. Confira a pasta de dados e tente de novo."
ACTIVE_MSG = "Encerre a conversa antes de testar o áudio."
MIC_SILENCE = 0.02
UNAVAILABLE = -2  # valor do item "salvo, fora da lista": a tela só mostra rótulos com valor não nulo
VS_FIELDS = ("base_url", "profile_id", "language", "timeout_seconds", "num_step", "api_key_env")
LANGUAGES = (
    {"value": "auto", "label": "Detectar automaticamente"},
    {"value": "pt-BR", "label": "Português (Brasil)"},
    {"value": "en-US", "label": "Inglês (Estados Unidos)"},
    {"value": "es-ES", "label": "Espanhol (Espanha)"},
    {"value": "fr-FR", "label": "Francês (França)"},
    {"value": "de-DE", "label": "Alemão (Alemanha)"},
    {"value": "it-IT", "label": "Italiano (Itália)"},
)

_LOCK = threading.Lock()
_CACHE = {"state": "vazio", "input": (), "output": (), "voices": (), "mic_level": None}
_BEFORE = {}  # valor anterior de audio_preference/output_preference, para o desfazer do host


def _cache():
    with _LOCK:
        return dict(_CACHE)


def _set(**values):
    with _LOCK:
        _CACHE.update(values)


def _fill():
    """Enumera dispositivos e vozes. Pode demorar: nunca chamar na thread do Tk."""
    import device_audio
    import voice_policy
    try:
        entrada = tuple(device_audio.input_devices())
        saida = tuple(device_audio.output_devices())
        vozes = tuple(voice_policy.discover_piper_voices(PIPER_DIR))
    except Exception:
        _set(state="erro")
        return False
    _set(input=entrada, output=saida, voices=vozes, state="pronto")
    return True


def _start_fill_once():
    """Dispara uma única thread de preenchimento; o cache só sai de 'vazio' uma vez."""
    with _LOCK:
        if _CACHE["state"] != "vazio":
            return
        _CACHE["state"] = "carregando"
    threading.Thread(target=_fill, name="jarvis-settings-voz-cache", daemon=True).start()


def _unique(devices):
    """Nome repetido não entra: device_audio não resolve duplicata (como voice_integration.device_choices)."""
    return [d for d in devices if sum(x["identity"] == d["identity"] for x in devices) == 1]


def _refuse_if_active(app, message=ACTIVE_MSG):
    import settings_host  # import tardio: settings_host importa este módulo
    if settings_host.conversation_active(app):
        raise ValueError(message)


def _device_get(app, attr, key):
    saved = getattr(app, attr, None)
    if saved is None or saved == {}:
        return -1
    cache = _cache()
    if cache["state"] != "pronto":
        return UNAVAILABLE
    for device in _unique(cache[key]):
        if device["identity"] == saved:
            return device["index"]
    return UNAVAILABLE  # salvo mas não encontrado: a lista mostra "(indisponível)"


def _device_set(app, value, attr, key):
    if value == UNAVAILABLE:  # só o desfazer do host chega aqui (o esquema recusa -2): volta ao salvo
        identity = _BEFORE.get(attr)
    elif value == -1:
        identity = None
    else:
        cache = _cache()
        found = [d for d in _unique(cache[key]) if d["index"] == value]
        if cache["state"] != "pronto" or not found:
            raise ValueError("Atualize a lista de dispositivos e escolha de novo.")
        identity = dict(found[0]["identity"])
    _BEFORE[attr] = getattr(app, attr, None)
    setattr(app, attr, identity)
    if attr == "output_preference":  # o tocador guardado ainda leva o alto-falante antigo
        import voicestudio_host
        voicestudio_host.stop_remote(app, close=True)


def _language_set(app, value):
    from voice_policy import normalize_language
    try:
        normalized = normalize_language(value)  # levanta ValueError em inglês para formato ruim
    except ValueError:
        raise ValueError("Idioma inválido. Use um código como pt-BR.") from None
    if normalized is None and value != "auto":
        raise ValueError("Idioma inválido. Use um código como pt-BR.")
    app.language_preference = normalized or "auto"


def _tts_set(app, value):
    import voicestudio_host
    try:
        voicestudio_host.apply(app, value, getattr(app, "voicestudio_config", {}))
    except voicestudio_host.VoicePreferencesSaveError:
        raise ValueError(SAVE_MSG) from None


def _piper_set(app, value):
    _refuse_if_active(app, "Encerre a conversa antes de trocar a voz.")
    ids = {voice.id for voice in _cache()["voices"]}
    if value != "" and value not in ids:
        raise ValueError("Esta voz não está instalada. Atualize a lista de vozes.")
    app.piper_voice = value


def _read_voicestudio(app):
    import voicestudio_host
    config = getattr(app, "voicestudio_config", None) or {}
    return {key: config.get(key, voicestudio_host.DEFAULT_CONFIG.get(key)) for key in VS_FIELDS}


def _apply_voicestudio(app, values, confirmed):
    import voicestudio_host
    try:
        voicestudio_host.apply(app, getattr(app, "tts_backend", "piper"), dict(values))
    except voicestudio_host.VoicePreferencesSaveError:
        raise ValueError(SAVE_MSG) from None
    return "Configuração do VoiceStudio salva."


def _choices(devices, saved, state):
    rows = [{"value": -1, "label": DEFAULT_LABEL}]
    unique = _unique(devices)
    rows += [{"value": d["index"], "label": f"{d['name']} — {d['hostapi']}"} for d in unique]
    if saved and state == "pronto" and not any(d["identity"] == saved for d in unique):
        name = saved.get("name", "dispositivo salvo") if isinstance(saved, dict) else "seleção antiga"
        rows.append({"value": UNAVAILABLE, "label": f"{name} (indisponível)", "disabled": True})
    return rows


def _input_index(app):
    saved = getattr(app, "audio_preference", None)
    if not saved:
        return None
    import device_audio
    matches = [d for d in _unique(device_audio.input_devices()) if d["identity"] == saved]
    if not matches:
        raise ValueError("Escolha um microfone da lista antes.")
    return matches[0]["index"]


def _devices_refresh(app, item_id, confirmed):
    _refuse_if_active(app)
    if not _fill():
        return "Não consegui listar os dispositivos. Tente de novo."
    return "Lista de dispositivos atualizada."


def _voice_test(app, item_id, confirmed):
    _refuse_if_active(app)
    import device_audio
    device_audio.preview_output(getattr(app, "output_preference", None), confirmed=True,
                                stop_event=threading.Event())
    return "Som de teste tocado."


def _mic_test(app, item_id, confirmed):
    _refuse_if_active(app)
    import device_audio
    level = float(device_audio.measure_input_level(_input_index(app), seconds=3.0))
    percent = round(level * 100)
    _set(mic_level=percent)
    if level < MIC_SILENCE:
        return "Não ouvi nada. Confira o microfone escolhido."
    return f"Nível máximo: {percent}%."


OPTIONS = {
    "device": (lambda app: _device_get(app, "audio_preference", "input"),
               lambda app, value: _device_set(app, value, "audio_preference", "input")),
    "output_device": (lambda app: _device_get(app, "output_preference", "output"),
                      lambda app, value: _device_set(app, value, "output_preference", "output")),
    "language": (lambda app: getattr(app, "language_preference", "auto"), _language_set),
    "tts_backend": (lambda app: getattr(app, "tts_backend", "piper"), _tts_set),
    "speak_enabled": (lambda app: app.speak_enabled.get(),
                      lambda app, value: app.speak_enabled.set(value)),
    "voice_volume": (lambda app: float(getattr(app, "voice_volume", 1.0)),
                     lambda app, value: setattr(app, "voice_volume", round(float(value), 2))),
    "piper_voice": (lambda app: getattr(app, "piper_voice", ""), _piper_set),
    "live_voice": (lambda app: app.live_voice,
                   lambda app, value: setattr(app, "live_voice", value)),
}

GROUPS = {
    "voicestudio": (_read_voicestudio, _apply_voicestudio),
}

ACTIONS = {
    "devices_refresh": (_devices_refresh, True),
    "voice_test": (_voice_test, True),
    "mic_test": (_mic_test, True),
}


def snapshot(app):
    """Só lê o cache. Na primeira vez dispara a thread de preenchimento e marca 'carregando'."""
    _start_fill_once()
    cache = _cache()
    state = cache["state"]
    voices = [{"value": "", "label": AUTO_VOICE_LABEL}]
    voices += [{"value": voice.id, "label": f"{voice.id} ({voice.language})"}
               for voice in cache["voices"]]
    saved_voice = getattr(app, "piper_voice", "") or ""
    if saved_voice and state == "pronto" and saved_voice not in {v["value"] for v in voices}:
        voices.append({"value": saved_voice, "label": f"{saved_voice} (indisponível)", "disabled": True})
    return {
        "devices": {
            "state": state,
            "input": _choices(cache["input"], getattr(app, "audio_preference", None), state),
            "output": _choices(cache["output"], getattr(app, "output_preference", None), state),
        },
        "piper_voices": voices,
        "languages": [dict(language) for language in LANGUAGES],
        "mic_level": cache["mic_level"],
    }
