"""Human-only TTS preferences; opening this form never probes a voice server.

The App owns validation, atomic persistence and provider switching. This module
only edits data on the Tk owner thread; no models, audio, downloads or workers.
"""
from __future__ import annotations

import threading
import tkinter as tk
import appearance
from tkinter import messagebox, ttk


DEFAULT_CONFIG = {
    "base_url": "http://127.0.0.1:3900",
    "profile_id": "",
    "language": "Portuguese",
    "timeout_seconds": 180,
    "num_step": 16,
    "api_key_env": "",
}

_INSTRUCTIONS_TEMPLATE = (
    "VoiceStudio deve estar instalado e em execução em um ambiente separado. "
    "No VoiceStudio, selecione explicitamente o motor OmniVoice como TTS ativo; "
    "escrever apenas o nome do modelo na API não seleciona esse motor. "
    "Use o ID de um perfil de voz autorizado e já salvo no VoiceStudio. "
    "{nome} não envia arquivos nem faz upload ou clonagem de voz neste painel.\n\n"
    "OmniVoice em CPU pode ser lento, sobretudo no primeiro uso. Não há fallback "
    "automático para a nuvem. Piper continua sendo uma opção separada. "
    "Com OmniVoice selecionado, Econômico e Live usam esta saída externa. No Live, "
    "a resposta completa é transcrita antes da síntese; o áudio Gemini descartado pode ser cobrado.\n\n"
    "Abrir ou salvar este formulário não testa conexão, não baixa modelos e não "
    "gera áudio. Salvar apenas solicita a {nome} validar e persistir a seleção "
    "para as próximas sessões compatíveis. Não inicia o servidor VoiceStudio."
)
INSTRUCTIONS = _INSTRUCTIONS_TEMPLATE.format(nome=appearance.DEFAULT["name"])


def instructions(app=None) -> str:
    """Texto do painel com o nome atual do assistente."""
    return _INSTRUCTIONS_TEMPLATE.format(nome=appearance.assistant_name(app))


class VoiceStudioDialog:
    """Short-lived data editor; all Tk variables are released by their owner."""

    def __init__(self, app):
        from app_panels import _window
        from dialog_focus import activate_child

        self.app = app
        self.closed = False
        self.busy = False
        self.dialog, frame = _window(app, "Voz · Piper / VoiceStudio OmniVoice", "820x680")
        app._voicestudio_dialog = self.dialog
        self.dialog._voicestudio_controller = self
        self.backend = tk.StringVar(master=self.dialog, value=getattr(app, "tts_backend", "piper"))
        saved = getattr(app, "voicestudio_config", {})
        saved = saved if isinstance(saved, dict) else {}
        self.fields = {
            key: tk.StringVar(master=self.dialog, value=str(saved.get(key, default)))
            for key, default in DEFAULT_CONFIG.items()
        }
        ttk.Label(frame, text="SAÍDA DE VOZ · ESCOLHA EXPLÍCITA",
                  style="Jarvis.Title.TLabel").pack(anchor="w")
        ttk.Label(frame, text=instructions(self.app), wraplength=740, justify="left").pack(fill="x", pady=(8, 12))
        ttk.Radiobutton(frame, text="Piper · voz local atual", value="piper",
                        variable=self.backend).pack(anchor="w", pady=3)
        ttk.Radiobutton(frame, text="VoiceStudio · OmniVoice local HTTP (CPU pode ser lento)",
                        value="voicestudio", variable=self.backend).pack(anchor="w", pady=(3, 10))
        self.entries = {}
        for key, label in (
            ("base_url", "URL base do servidor VoiceStudio local"),
            ("profile_id", "ID do perfil autorizado já salvo no VoiceStudio (obrigatório para OmniVoice)"),
            ("language", "Idioma da síntese (ex.: Portuguese)"),
            ("timeout_seconds", "Tempo limite em segundos (ex.: 180; CPU pode precisar de mais tempo)"),
            ("num_step", "Etapas de síntese (menos = mais rápido)"),
            ("api_key_env", "Nome da variável de ambiente da chave API (opcional; não cole a chave)"),
        ):
            ttk.Label(frame, text=label, wraplength=740, justify="left").pack(fill="x", pady=(8, 2))
            entry = ttk.Entry(frame, textvariable=self.fields[key])
            entry.pack(fill="x")
            self.entries[key] = entry
            if key == "num_step":
                ttk.Label(frame, text="Inteiro de 1 a 32; padrão 16. Em CPU, experimente 8: menos etapas "
                          "pode reduzir a qualidade. Não há garantia de velocidade.",
                          wraplength=740, justify="left").pack(fill="x", pady=(3, 0))
        ttk.Label(frame, text=f"A chave, se necessária, deve ser definida fora de {appearance.assistant_name(self.app)}, na variável "
                  "de ambiente indicada. Este painel não lê nem exibe seu valor.",
                  wraplength=740, justify="left").pack(fill="x", pady=(8, 0))
        self.buttons = {}
        for key, label, command in (("save", "Salvar", self.save), ("close", "Fechar", self.dialog.destroy)):
            button = ttk.Button(self.dialog._jarvis_footer, text=label, command=command)
            button.pack(side="left", padx=(0, 8))
            self.buttons[key] = button
        self.dialog.bind("<Destroy>", self._destroyed, add="+")
        activate_child(self.dialog, app.root)

    def _destroyed(self, event):
        if event.widget is not self.dialog:
            return
        self.closed = True
        if getattr(self.app, "_voicestudio_dialog", None) is self.dialog:
            self.app._voicestudio_dialog = None
        self.dialog._voicestudio_controller = None
        # Destroy bindings run on the owner. Drop every Variable now, not later
        # in worker GC; there are deliberately no traces, timers or worker refs.
        self.fields.clear()
        self.backend = None
        self.entries.clear()
        self.buttons.clear()

    def save(self):
        if self.closed or self.busy:
            return
        self.busy = True
        self.buttons["save"].configure(state="disabled")
        try:
            from local_providers.tts_voicestudio import VoiceStudioConfigError
            config = {key: variable.get().strip() for key, variable in self.fields.items()}
            try:
                config["timeout_seconds"] = float(config["timeout_seconds"])
            except ValueError:
                raise VoiceStudioConfigError("timeout_seconds", "Informe um tempo limite numérico em segundos.") from None
            try:
                config["num_step"] = int(config["num_step"])
            except ValueError:
                raise VoiceStudioConfigError("num_step", "Informe um número inteiro de etapas de síntese entre 1 e 32, por exemplo 16.") from None
            # Domain/security validation stays with the host/provider. No probing
            # or reads of environment secrets here, even when selecting OmniVoice.
            result = self.app.apply_tts_preferences(self.backend.get(), config)
            if self.closed:
                return
            if result is not True:
                messagebox.showerror("Preferências de voz não salvas",
                                     f"{appearance.assistant_name(self.app)} não confirmou a gravação. A seleção permanece neste "
                                     "formulário; confira os campos e tente novamente.", parent=self.dialog)
                return
            self.dialog.destroy()
        except Exception as exc:
            # Only fixed, locally authored error types are public. Never echo
            # arbitrary ValueError/OSError text (URLs, tokens or response bodies).
            from voicestudio_host import VoicePreferencesError, VoicePreferencesSaveError
            from local_providers.tts_voicestudio import VoiceStudioConfigError
            message = ("Ocorreu uma falha inesperada ao salvar as preferências. "
                       "A seleção foi preservada neste formulário; o motor anterior foi mantido.")
            if type(exc) is VoiceStudioConfigError:
                message = exc.public_message
                entry = self.entries.get(exc.field)
                if entry is not None:
                    entry.focus_set()
                    entry.selection_range(0, "end")
            elif type(exc) in (VoicePreferencesError, VoicePreferencesSaveError):
                message = str(exc)
            if not self.closed:
                messagebox.showerror("Preferências de voz não salvas", message,
                                     parent=self.dialog)
        finally:
            self.busy = False
            if not self.closed:
                self.buttons["save"].configure(state="normal")


def show(app):
    """Open/focus one owner-thread dialog; only Save calls the host callback.

    App contract: root, tts_backend ('piper'/'voicestudio'), voicestudio_config
    (dict), apply_tts_preferences(backend, config) -> bool. Only True confirms
    persistence; False/None/exception preserve the edited form and selection.
    """
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("As preferências de voz só podem abrir na thread principal da UI.")
    from dialog_focus import activate_child

    existing = getattr(app, "_voicestudio_dialog", None)
    if existing is not None:
        try:
            if existing.winfo_exists():
                activate_child(existing, app.root)
                return existing
        except tk.TclError:
            pass
    return VoiceStudioDialog(app).dialog
