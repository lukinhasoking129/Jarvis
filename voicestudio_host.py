"""Optional speech preferences; no model imports, downloads or network at startup.

The installed VoiceStudio service is a separate, trusted local application. Only
an explicit profile selection enables it. Remote routes may use external speech
without changing their inference/authentication provider.
"""
from __future__ import annotations

import copy
import threading
from pathlib import Path

DEFAULT_CONFIG = {"base_url": "http://127.0.0.1:3900", "profile_id": "",
                  "language": "Portuguese", "timeout_seconds": 180.0,
                  "api_key_env": "", "num_step": 16}
PIPER_DIR = Path(__file__).resolve().parent / "piper_models"


class VoicePreferencesError(ValueError):
    """Known local refusal with a fixed, credential-free explanation."""


class VoicePreferencesSaveError(OSError):
    """Persistence failed; original backend has been restored."""


def load(app, value):
    """Load only nonsecret preferences; an invalid saved choice never enables TTS."""
    app._tts_owner = threading.get_ident()
    app.tts_backend = "piper"
    app.voicestudio_config = dict(DEFAULT_CONFIG)
    app.tts_config_error = ""
    if not isinstance(value, dict):
        return
    backend = value.get("tts_backend", "piper")
    config = value.get("voicestudio", DEFAULT_CONFIG)
    try:
        if backend not in ("piper", "antonio", "voicestudio"):
            raise ValueError("Motor de voz salvo inválido.")
        # No server/model/client creation. Provider module imports only httpx.
        if backend == "voicestudio" or config != DEFAULT_CONFIG:
            from local_providers.tts_voicestudio import validate_config
            config = validate_config(config)
        app.tts_backend = backend
        app.voicestudio_config = copy.deepcopy(config)
    except (ValueError, TypeError):
        # Do NOT silently route an invalid saved OmniVoice selection to Piper.
        app.tts_backend = backend if backend in ("voicestudio", "antonio") else "piper"
        app.tts_config_error = "Configuração de voz inválida. Revise VoiceStudio / OmniVoice antes de iniciar."


def apply(app, backend, config):
    """Validate/persist on the Tk owner while stopped; rollback on disk failure."""
    if threading.get_ident() != getattr(app, "_tts_owner", None):
        raise VoicePreferencesError("Altere a voz somente na interface principal.")
    if any(getattr(app, key, False) for key in (
            "busy", "_pipeline_running", "_pipeline_working", "live_active",
            "recording", "request_inflight")):
        raise VoicePreferencesError("A conversa ou o pipeline de voz ainda está aberto. Encerre a conversa pelo botão de parar/pausar, aguarde o encerramento e clique em Salvar novamente. Nenhuma preferência foi alterada.")
    if backend not in ("piper", "antonio", "voicestudio"):
        raise VoicePreferencesError("Selecione Piper, Antônio ou VoiceStudio / OmniVoice.")
    if not isinstance(config, dict):
        raise VoicePreferencesError("Configuração de voz inválida. Reabra o formulário.")
    from local_providers.tts_voicestudio import validate_config
    # Switching back to Piper or Antônio must work without a configured VoiceStudio profile.
    normalized = (dict(DEFAULT_CONFIG) if backend in ("piper", "antonio") and not config.get("profile_id")
                  else validate_config(copy.deepcopy(config)))
    stop_remote(app, close=True)
    previous = (app.tts_backend, app.voicestudio_config, app.tts_config_error)
    app.tts_backend, app.voicestudio_config, app.tts_config_error = backend, normalized, ""
    try:
        if app.save_audio_preferences() is not True:
            raise OSError("Preference writer did not confirm persistence")
    except Exception:
        app.tts_backend, app.voicestudio_config, app.tts_config_error = previous
        raise VoicePreferencesSaveError("Não foi possível gravar as preferências de áudio no disco. Verifique espaço livre e permissão de escrita na pasta de dados do Jarvis. O motor anterior foi mantido.") from None
    return True


def remote_speech(app, *, force=False):
    """Owner-side snapshot; selection changes require stopped sessions."""
    if (getattr(app, 'tts_backend', 'piper') != 'voicestudio'
            or (not force and not app.speak_enabled.get())):
        return None
    if getattr(app, 'tts_config_error', ''):
        raise VoicePreferencesError(app.tts_config_error)
    worker = getattr(app, '_selected_speech', None)
    if worker is None or getattr(worker, 'engine', 'voicestudio') != 'voicestudio':
        stop_remote(app, close=True)
        from selected_speech import SelectedSpeech
        worker = SelectedSpeech(app.events, app.voicestudio_config,
                                getattr(app, 'output_preference', None),
                                signals=getattr(app, '_central_signals', None),
                                gain=lambda: getattr(app, 'voice_volume', 1.0))
        app._selected_speech = worker
    return worker


def text_speech(app, *, force=False):
    """Speaker for the text route: VoiceStudio, local Piper, or None for Antônio (the Speaker's own voice).

    Live mode keeps using remote_speech, which never returns Piper.
    """
    backend = getattr(app, 'tts_backend', 'piper')
    if backend == 'voicestudio':
        return remote_speech(app, force=force)
    if backend != 'piper' or (not force and not app.speak_enabled.get()):
        return None
    if getattr(app, 'tts_config_error', ''):
        raise VoicePreferencesError(app.tts_config_error)
    # Voice is chosen on every call, so changing Voz Piper or the language takes effect next speech.
    from voice_policy import choose_language, discover_piper_voices
    voice = choose_language(app.language_preference, discover_piper_voices(PIPER_DIR),
                            preferred_id=app.piper_voice or None).tts_voice
    if voice is None:
        raise VoicePreferencesError("Nenhuma voz Piper instalada para este idioma. Escolha outra voz em Configurações › Voz e áudio.")
    worker = getattr(app, '_selected_speech', None)
    if (worker is None or getattr(worker, 'engine', 'voicestudio') != 'piper'
            or worker.config.get('voice') != voice.id):
        stop_remote(app, close=True)
        from selected_speech import SelectedSpeech
        # 600 s is the Piper maximum: the limit covers the whole utterance, not one chunk.
        config = {"voice": voice.id, "model_dir": str(voice.model_path.parent),
                  "sample_rate": voice.sample_rate, "timeout_seconds": 600}
        worker = SelectedSpeech(app.events, config, app.output_preference,
                                signals=getattr(app, '_central_signals', None),
                                gain=lambda: app.voice_volume, engine='piper')
        app._selected_speech = worker
    return worker


def stop_remote(app, *, close=False):
    worker = getattr(app, '_selected_speech', None)
    if worker is not None:
        worker.close() if close else worker.stop()
        if close:
            app._selected_speech = None


def pipeline_selection(app, voice_session):
    """Return explicit provider/config; never send text to a fallback service."""
    if not app.speak_enabled.get():
        return None, {}
    if getattr(app, "tts_config_error", ""):
        raise ValueError(app.tts_config_error)
    if getattr(app, "tts_backend", "piper") == "voicestudio":
        from local_providers.tts_voicestudio import validate_config
        return "tts:voicestudio", validate_config(copy.deepcopy(app.voicestudio_config))
    config = voice_session.tts_config()
    return ("tts:piper", config) if config else (None, {})
