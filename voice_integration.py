"""Small voice adapters and explicit owner-thread device preferences dialog.

No automatic recording/playback, downloads, model load, settings writes or app
imports. Parent App owns persistence, actual audio lifecycle and consent. Device
queries and the explicitly confirmed test tone run in workers, never in Tk.

Advanced: VoiceManager com streaming TTS, keep-alive 10min, fallback, sentence grouping.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import device_audio
from voice_policy import (SelfEchoGuard, choose_ack, choose_language,
                          discover_piper_voices, normalize_language, InstalledVoice)
from voice_advanced import VoiceManager, split_into_sentence_groups


class VoiceSessionPolicy:
    """Adapter, not a session runner. Parent reports real playback start/end.

    Register actual played chunks, not a generated whole response; always call
    playback_finished in audio finally/stop. PTT must pass explicit_user=True.
    Language changes affect configs for the next model instance; they do not
    mutate/reload an already-running provider. Auto recognition is not automatic
    TTS language detection: pass genuine detected metadata to set_language.
    """
    def __init__(self, language_preference="pt-BR", *, model_dir=None, voices=None,
                 clock=time.monotonic):
        self.voices = tuple(voices) if voices is not None else (
            discover_piper_voices(model_dir) if model_dir is not None else ())
        self.echo_guard = SelfEchoGuard(clock=clock)
        self._lock = threading.RLock()
        self._playing = set()
        self.set_language(language_preference)

    def set_language(self, preference, *, detected_language=None):
        language = normalize_language(preference)
        choice = choose_language(language, self.voices, detected_language=detected_language)
        with self._lock:
            self.language_preference = language or "auto"
            self.language_choice = choice
        return choice

    def stt_config(self, base=None):
        """Copy provider config, setting Whisper base ISO or empty auto-detect."""
        with self._lock:
            language = self.language_choice.stt_language
        return {**dict(base or {}), "language": language or ""}

    def tts_config(self, base=None):
        """Copy Piper config or None for text-only (never foreign-voice fallback)."""
        with self._lock:
            voice = self.language_choice.tts_voice
        if voice is None:
            return None
        return {**dict(base or {}), "voice": voice.id,
                "model_dir": str(voice.model_path.parent), "sample_rate": voice.sample_rate}

    @property
    def playback_active(self):
        with self._lock:
            return bool(self._playing)

    def playback_started(self, text, *, started_at=None, duration_seconds=None):
        with self._lock:
            ident = self.echo_guard.register_playback(text, started_at=started_at,
                                                      duration_seconds=duration_seconds)
            if ident is not None:
                self._playing.add(ident)
            return ident

    def playback_finished(self, playback_id=None, *, at=None):
        with self._lock:
            self.echo_guard.finish_playback(playback_id, at=at)
            if playback_id is None:
                self._playing.clear()
            else:
                self._playing.discard(playback_id)

    def clear_playback(self):
        """Forget the old session on teardown; no operation on audio devices."""
        with self._lock:
            self._playing.clear()
            self.echo_guard.clear()

    def filter_transcript(self, text, explicit_user=False, captured_at=None):
        """Return stripped input, or None for empty/recent long self-echo only.

        captured_at must share the monotonic clock used for playback timestamps.
        No transcript logging, mic muting or speaker-identification claims.
        """
        if not isinstance(text, str) or not text.strip():
            return None
        if self.echo_guard.is_echo(text, now=captured_at, explicit_user=explicit_user):
            return None
        return text.strip()

    def acceptance_ack(self, text, *, context=None, playback_active=False):
        """Optional accepted-request intention. Does not enqueue or play audio.

        Parent calls only after accepting a real step; accepted=False suppresses.
        Never overlap reported playback, or speak with an absent-language voice.
        Parent must still recheck its playback generation before using the string.
        """
        context = dict(context) if isinstance(context, Mapping) else {}
        with self._lock:
            if (playback_active or self._playing or context.get("accepted") is False
                    or self.language_choice.tts_voice is None):
                return None
            language = self.language_choice.tts_language
        return choose_ack(text, language, context)


@dataclass(frozen=True)
class DeviceChoice:
    label: str
    preference: dict | int | None
    available: bool = True


def device_choices(devices, current=None):
    """Preserve a missing saved identity; never silently select OS default.

    Duplicate exact identities are not selectable: PortAudio indices are volatile
    and device_audio cannot resolve duplicates safely. Only named identities may
    be newly saved; legacy integer preferences remain visibly unavailable.
    """
    rows = [DeviceChoice("Padrão atual do Windows / PortAudio", None)]
    devices = tuple(devices)
    for device in devices:
        identity = dict(device["identity"])
        duplicates = sum(item["identity"] == identity for item in devices)
        if duplicates != 1:
            continue
        rows.append(DeviceChoice(f"{identity['name']} — {identity['hostapi']}", identity))
    if current == {}:
        current = None
    if current is not None and not any(row.preference == current for row in rows):
        name = current.get("name", "identidade inválida") if isinstance(current, Mapping) else "seleção antiga por índice"
        rows.append(DeviceChoice(f"Indisponível: {name} (selecione explicitamente)",
                                 dict(current) if isinstance(current, Mapping) else current, False))
    return tuple(rows)


def _enumerate_devices(results, stop_event, model_dir):
    """Worker inputs/results contain no Tk objects, variables or callbacks."""
    try:
        inputs = device_audio.input_devices()
        outputs = device_audio.output_devices()
        voices = discover_piper_voices(model_dir)
        result = ("devices", (inputs, outputs, voices))
    except Exception:
        result = ("devices_error", "Não foi possível listar áudio. Confira sounddevice/PortAudio e o Windows.")
    if not stop_event.is_set():
        results.put(result)


def _preview_worker(results, stop_event, preference):
    try:
        receipt = device_audio.preview_output(preference, confirmed=True, stop_event=stop_event)
        result = ("preview", {key: receipt.get(key) for key in
                  ("cancelled", "duration_seconds", "rms", "frames_written")})
    except Exception:
        result = ("preview_error", "O teste não pôde usar a saída escolhida; não houve redirecionamento.")
    if not stop_event.is_set():
        results.put(result)


def audio_devices_dialog(app):
    """Owner-thread singleton preferences, separate from the legacy silence UI.

    App contract: root; audio_preference/output_preference/language_preference;
    apply_voice_preferences(input_preference, output_preference, language). That
    callback owns validation/persistence/restarting its session, and False means
    not applied. Optional piper_model_dir controls local metadata discovery.
    Opening only enumerates metadata; tone requires its own explicit confirmation.
    
    Advanced: VoiceManager com volume slider, lista de vozes com preview,
    first-run config review, streaming TTS, keep-alive, fallback.
    """
    from app_panels import _window
    from dialog_focus import activate_child

    existing = getattr(app, "_audio_devices_dialog", None)
    if existing is not None and existing.winfo_exists():
        activate_child(existing, app.root)
        return existing
    dialog, frame = _window(app, "Voz • entrada, saída, idioma e voz", "900x720")
    app._audio_devices_dialog = dialog
    footer = dialog._jarvis_footer
    state = {"closed": False, "loaded": False, "preview": False, "voices": (),
             "inputs": (), "outputs": (), "choices": {}, "voice_manager": None}
    results = queue.Queue()
    stopped = threading.Event()
    input_var = tk.StringVar(dialog)
    output_var = tk.StringVar(dialog)
    language_var = tk.StringVar(dialog, value=getattr(app, "language_preference", "pt-BR") or "auto")
    volume_var = tk.DoubleVar(dialog, value=getattr(app, "voice_volume", 1.0))
    voice_var = tk.StringVar(dialog)
    variables = {"input": input_var, "output": output_var, "language": language_var}
    ttk.Label(frame, text="DISPOSITIVOS NOMEADOS · ESCOLHA EXPLÍCITA",
              style="Jarvis.Title.TLabel").pack(anchor="w")
    ttk.Label(frame, text="Nenhuma gravação será iniciada nesta janela. A seleção salva nome + hostapi, "
              "não índices temporários. Um dispositivo ausente nunca é trocado silenciosamente pelo padrão.",
              wraplength=680, justify="left").pack(fill="x", pady=8)
    boxes = {}
    for kind, label in (("input", "Microfone de entrada"), ("output", "Saída para reprodução")):
        ttk.Label(frame, text=label).pack(anchor="w", pady=(12, 4))
        boxes[kind] = ttk.Combobox(frame, textvariable=variables[kind], state="disabled", width=65)
        boxes[kind].pack(fill="x")
    ttk.Label(frame, text="Idioma do reconhecimento / resposta local (auto ou código ISO)").pack(anchor="w", pady=(16, 4))
    language_box = ttk.Combobox(frame, textvariable=language_var,
                              values=("auto", "pt-BR", "en", "es", "fr", "de", "it", "ja", "zh"), width=30)
    language_box.pack(fill="x")
    
    # Volume slider
    ttk.Label(frame, text="Volume da voz (0.0 a 1.0)").pack(anchor="w", pady=(16, 4))
    volume_frame = ttk.Frame(frame)
    volume_frame.pack(fill="x")
    volume_scale = ttk.Scale(volume_frame, from_=0.0, to=1.0, variable=volume_var, orient="horizontal")
    volume_scale.pack(side="left", fill="x", expand=True)
    volume_label = ttk.Label(volume_frame, text="1.0")
    volume_label.pack(side="left", padx=8)
    def on_volume_change(*_):
        volume_label.configure(text=f"{volume_var.get():.1f}")
    volume_var.trace_add("write", on_volume_change)
    
    # Voice selection with preview
    ttk.Label(frame, text="Voz Piper (local, offline)").pack(anchor="w", pady=(16, 4))
    voice_frame = ttk.Frame(frame)
    voice_frame.pack(fill="x", pady=4)
    voice_box = ttk.Combobox(voice_frame, textvariable=voice_var, state="disabled", width=40)
    voice_box.pack(side="left", fill="x", expand=True)
    preview_voice_btn = ttk.Button(voice_frame, text="Testar voz…", state="disabled")
    preview_voice_btn.pack(side="left", padx=8)
    
    voice_status = ttk.Label(frame, text="Carregando metadados das vozes locais…", wraplength=680, justify="left")
    voice_status.pack(fill="x", pady=10)
    ttk.Label(frame, text="Whisper reconhece muitos idiomas, conforme o modelo. Isso não instala vozes. "
              "Piper só fala com arquivos locais do idioma selecionado; sem voz compatível, use texto. "
              "Auto mantém o STT em detecção automática; não inventa idioma detectado. Nada é baixado. "
              "As vozes do Gemini ao vivo são configuradas separadamente.",
              wraplength=680, justify="left").pack(fill="x", pady=8)
    status = ttk.Label(frame, text="Listando dispositivos (sem abrir fluxos de áudio)…", wraplength=680, justify="left")
    status.pack(fill="x", pady=8)

    def update_voice(_event=None):
        if state["closed"]:
            return
        try:
            choice = choose_language(variables["language"].get(), state["voices"])
            installed = ", ".join(sorted({voice.language for voice in state["voices"]})) or "nenhum"
            if choice.tts_voice is None:
                detail = "Sem voz Piper compatível instalada: saída local somente texto."
            else:
                detail = f"Piper: {choice.tts_voice.id} ({choice.tts_language}); arquivos presentes, carga não testada."
            voice_status.configure(text=f"Idiomas Piper encontrados: {installed}.\n{detail}")
            
            # Atualiza lista de vozes disponíveis
            voice_list = state["voices"]
            voice_box.configure(values=tuple(v.id for v in voice_list), state="readonly" if voice_list else "disabled")
            if voice_list:
                current_voice = getattr(app, "current_voice_id", "") or voice_list[0].id
                voice_var.set(current_voice)
                preview_voice_btn.configure(state="normal")
            else:
                preview_voice_btn.configure(state="disabled")
        except ValueError:
            voice_status.configure(text="Código inválido. Exemplos: auto, pt-BR, en, es. Use um código ISO, não o nome do idioma.")
    language_box.bind("<<ComboboxSelected>>", update_voice, add="+")
    language_box.bind("<KeyRelease>", update_voice, add="+")

    def on_voice_change(*_):
        if state["voice_manager"]:
            state["voice_manager"].set_voice(voice_var.get())
    
    voice_var.trace_add("write", on_voice_change)

    def preview_voice():
        if not state["voice_manager"]:
            return
        voice_id = voice_var.get()
        if not voice_id:
            messagebox.showerror("Voz não selecionada", "Escolha uma voz antes de testar.", parent=dialog)
            return
        if not messagebox.askyesno("Testar voz", f"Reproduzir amostra da voz '{voice_id}'? Confira o volume.", parent=dialog):
            return
        preview_voice_btn.configure(state="disabled")
        status.configure(text=f"Testando voz {voice_id}…")
        
        def test_worker():
            try:
                import asyncio
                async def run_test():
                    await state["voice_manager"].primary_provider.warmup()
                    import tempfile
                    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                        temp_path = Path(f.name)
                    try:
                        await state["voice_manager"].primary_provider.speak(
                            f"Olá, esta é a voz {voice_id} para teste.", temp_path)
                        
                        from device_audio import play_wav
                        output_pref = getattr(app, "output_preference", None)
                        stop_event = threading.Event()
                        signals = getattr(app, "_central_signals", None)
                        key = f"voice-preview-{time.monotonic_ns()}"
                        try:
                            receipt = await asyncio.to_thread(
                                play_wav, temp_path.read_bytes(), output_pref, stop_event,
                                on_started=(lambda: signals.playback(key, True)) if signals else None,
                                on_level=signals.output if signals else None)
                        finally:
                            if signals:
                                signals.playback(key, False)
                    finally:
                        temp_path.unlink(missing_ok=True)
                
                asyncio.run(run_test())
                if not state["closed"]:
                    dialog.after(0, lambda: status.configure(text=f"Teste da voz {voice_id} concluído."))
            except Exception as e:
                if not state["closed"]:
                    dialog.after(0, lambda: status.configure(text=f"Erro no teste: {e}"))
            finally:
                if not state["closed"]:
                    dialog.after(0, lambda: preview_voice_btn.configure(state="normal"))
        
        threading.Thread(target=test_worker, daemon=True, name="jarvis-voice-preview").start()
    
    preview_voice_btn.configure(command=preview_voice)

    def selected(kind):
        value = variables[kind].get()
        row = next((row for row in state["choices"][kind] if row.label == value), None)
        if row is None or not row.available:
            raise ValueError("Escolha explicitamente um dispositivo disponível ou o padrão atual.")
        return dict(row.preference) if row.preference else None

    def save():
        if not state["loaded"] or state["preview"]:
            return
        try:
            language = normalize_language(variables["language"].get()) or "auto"
            
            # Salva volume
            app.voice_volume = volume_var.get()
            
            # Salva voz atual
            app.current_voice_id = voice_var.get()
            
            if app.apply_voice_preferences(selected("input"), selected("output"), language) is False:
                status.configure(text="Preferências não aplicadas; verifique o estado da conversa.")
                return
        except Exception:
            messagebox.showerror("Voz não salva", "Não foi possível aplicar. Confira o idioma e selecione dispositivos disponíveis.", parent=dialog)
            return
        dialog.destroy()

    def preview():
        if not state["loaded"] or state["preview"]:
            return
        try:
            preference = selected("output")
        except ValueError as error:
            messagebox.showerror("Saída indisponível", str(error), parent=dialog)
            return
        if not messagebox.askyesno("Testar saída de áudio", "Reproduzir um tom suave de 350 ms na saída selecionada? "
                                 "Confira o volume físico antes. O teste mede PCM digital, não audibilidade nem dB SPL.", parent=dialog):
            return
        if state["closed"]:
            return
        state["preview"] = True
        preview_button.configure(state="disabled")
        save_button.configure(state="disabled")
        status.configure(text="Testando somente a saída escolhida…")
        threading.Thread(target=_preview_worker, args=(results, stopped, preference),
                         daemon=True, name="jarvis-output-preview").start()

    preview_button = ttk.Button(footer, text="Testar saída…", command=preview, state="disabled")
    preview_button.pack(side="left")
    save_button = ttk.Button(footer, text="Salvar preferências", command=save, state="disabled")
    save_button.pack(side="left", padx=8)
    ttk.Button(footer, text="Fechar", command=dialog.destroy).pack(side="right")

    def poll():
        if state["closed"]:
            return
        for _ in range(16):
            try:
                kind, payload = results.get_nowait()
            except queue.Empty:
                break
            if kind == "devices":
                state["inputs"], state["outputs"], state["voices"] = payload
                for direction, current in (("input", getattr(app, "audio_preference", None)),
                                           ("output", getattr(app, "output_preference", None))):
                    rows = device_choices(state["inputs" if direction == "input" else "outputs"], current)
                    state["choices"][direction] = rows
                    boxes[direction].configure(values=tuple(row.label for row in rows), state="readonly")
                    normalized_current = None if current is None or current == {} else current
                    variables[direction].set(next((row.label for row in rows if row.preference == normalized_current), rows[-1].label))
                state["loaded"] = True
                save_button.configure(state="normal")
                preview_button.configure(state="normal")
                status.configure(text="Seleções prontas. Salvar não testa hardware nem inicia gravação.")
                update_voice()
            elif kind == "devices_error":
                status.configure(text=payload)
            elif kind in ("preview", "preview_error"):
                state["preview"] = False
                save_button.configure(state="normal")
                preview_button.configure(state="normal")
                if kind == "preview_error":
                    status.configure(text=payload)
                elif payload.get("cancelled"):
                    status.configure(text="Teste cancelado; nenhum outro dispositivo foi usado.")
                else:
                    status.configure(text=f"PCM enviado: {payload.get('frames_written', 0)} quadros; "
                                     "audição física não verificada. Você ouviu na saída esperada?")
        dialog._jarvis_after(80, poll)

    def cleanup(event):
        if event.widget is dialog:
            state["closed"] = True
            stopped.set()
            variables.clear()  # StringVar finalizers stay on this owner thread.
            if getattr(app, "_audio_devices_dialog", None) is dialog:
                app._audio_devices_dialog = None
    dialog.bind("<Destroy>", cleanup, add="+")
    # Do not keep extra local StringVar references in callbacks/worker closures.
    input_var = output_var = language_var = None
    model_dir = Path(getattr(app, "piper_model_dir", None) or Path(__file__).parent / "piper_models")
    threading.Thread(target=_enumerate_devices, args=(results, stopped, model_dir),
                     daemon=True, name="jarvis-device-metadata").start()
    dialog._jarvis_after(80, poll)
    activate_child(dialog, app.root)
    return dialog
