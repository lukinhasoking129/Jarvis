"""Jarvis 0.15.2 — assistente residente, semântico e personalizado."""
from __future__ import annotations

import copy
import datetime as dt
import io
import json
import os
import sys
import time
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from PIL import Image, ImageGrab, ImageTk
from actions import ActionRequest, LocalActions
from core import Ledger, MONTHLY_LIMIT_USD, UserError, ask
from providers import AUTH_MODES, PROVIDERS, Connection
from audio import Speaker, VoiceInput, input_devices
from live_audio import (DEFAULT_LIVE_VOICE, LIVE_VOICES, LiveConversation,
                        foreground_window)
from memory import KIND_LABELS, KINDS, MemoryError, MemoryStore, _normalize
from knowledge import KnowledgeBase, KnowledgeError
from learning import LearningInbox
from local_assistant import LocalAssistant
from personality import ProfileStore, compose_prompt
from system_prompts import get_system_prompt
from memory_ui import show_memory_learning_dialog
from autonomous_metrics import init_metrics_logger, get_metrics_logger
from desktop import GlobalHotkey, ShortcutManager, StartupManager, TrayController, build_shortcut_icon
from wakeword import WakeWordEngine, model_path
import appearance
import connection_key
import assistant_names


def _resolve_data_dir() -> Path:
    """Pasta de dados: JARVIS_DATA_DIR se definida, senão <projeto>\\data."""
    override = os.environ.get("JARVIS_DATA_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / "data"


def data_dir_problem(path: Path) -> str:
    """Devolve "" se a pasta aceita gravação; senão a mensagem para o usuário."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError:
        return f"Não consigo gravar em {path}. As mudanças desta sessão não serão salvas."
    return ""


DATA_DIR = _resolve_data_dir()
# Rodando como `python assistente.py`, os módulos que fazem `from assistente import ...`
# recebem este mesmo módulo em vez de executar uma segunda cópia do arquivo.
sys.modules.setdefault("assistente", sys.modules[__name__])
DATA_DIR_PROBLEM = data_dir_problem(DATA_DIR)
from desktop_theme import (BG, PANEL, FG, MUTED, CYAN, BORDER, SURFACE,
                           install_theme)
ACCENT = CYAN
DEEP = BG
GLASS = PANEL
CONVERSATION_MODES = (
    "Econômico — áudio por turnos",
    "Natural ao vivo — Gemini Live",
    "Pipeline local — STT→LLM→TTS (offline)",
)
# Ids salvos em audio.json; mesma ordem de CONVERSATION_MODES.
CONVERSATION_MODE_IDS = ("economico", "ao_vivo", "local")


def conversation_mode_label(mode_id):
    return CONVERSATION_MODES[CONVERSATION_MODE_IDS.index(mode_id)]


def _load_voice_prefs(app, value):
    """Lê as chaves de voz de audio.json; valor inválido ou de tipo errado cai no padrão."""
    if isinstance(value.get("speak_enabled"), bool):
        app.saved_speak_enabled = value["speak_enabled"]
    volume = value.get("voice_volume")
    if isinstance(volume, (int, float)) and not isinstance(volume, bool) and 0 <= volume <= 1:
        app.voice_volume = round(float(volume), 2)
    voice = value.get("piper_voice")
    if isinstance(voice, str) and len(voice) <= 128:
        app.piper_voice = voice
    if value.get("conversation_mode") in CONVERSATION_MODE_IDS:
        app.default_conversation_mode = value["conversation_mode"]


# Mensagem que wakeword.py emite quando a escuta (não a gravação) falha.
_WAKE_LISTENER_ERROR = "A escuta local foi interrompida. Confira o microfone."


def save_connection_preferences(connection):
    """Único gravador de conexao.json: só provedor, projeto, autenticação e caminho. Nunca a chave."""
    prefs = {name: getattr(connection, name) for name in ("mode", "project", "auth_mode", "credentials_path")}
    target = DATA_DIR / "conexao.json"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(prefs, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)


OPENING_SETUP = "Pronto. Para escolher seu acesso à IA, abra Configurações › Conexões."


def opening_status(connection):
    try:
        copy.copy(connection).validate()
    except UserError:
        return OPENING_SETUP
    return "Pronto."


class App:
    def __init__(self, root):
        self.root = root
        self.data_dir = DATA_DIR
        self.profile_store = ProfileStore(DATA_DIR / "personalidade.json")
        self.profile = self.profile_store.load()
        from job_supervisor import JobSupervisor
        self.events = queue.Queue()
        self.jobs = JobSupervisor(DATA_DIR / "tarefas", events=lambda result:
                                  self.events.put(("job_completed", result)))
        from completion_notices import CompletionNotices
        self.completion_notices = CompletionNotices()
        from creative_tasks import CreativeTaskService
        from personal_connectors import GooglePersonalConnector
        self.creative_tasks = CreativeTaskService(DATA_DIR / "criativos")
        self.personal_connectors = GooglePersonalConnector(DATA_DIR / "conectores")
        from specialist_agents import SpecialistAgents
        self.specialist_agents = SpecialistAgents(DATA_DIR / "especialistas")
        self.night_study = None  # replaced after memory/knowledge construction
        if not hasattr(self, '_central_appearance'):
            appearance.initialize(self)
        self._applied_assistant_name = appearance.assistant_name(self)
        root.title(assistant_names.window_title(appearance.assistant_name(self)))
        root.configure(bg=BG)
        self.speaker = Speaker(self.events, output=lambda: getattr(self, 'output_preference', None),
                               gain=lambda: getattr(self, 'voice_volume', 1.0))
        self.voice = VoiceInput(self.events)
        self.ledger = Ledger(DATA_DIR / "consumo.sqlite3")
        self.memory = MemoryStore(DATA_DIR / "memoria.sqlite3")
        self.learning = LearningInbox(self.memory)
        from central_web_host import initialize as initialize_central
        initialize_central(self)
        # Consent is deliberately session-only: every application restart is offline-first.
        self.web_research_enabled = tk.BooleanVar(value=False)
        self._local_assistant = None
        self.knowledge = KnowledgeBase(DATA_DIR / "conhecimento.sqlite3",
                                       DATA_DIR / "conhecimento.json")
        from night_study_host import initialize as initialize_night_study
        initialize_night_study(self)
        # A galáxia principal vive na Central Tk; não inicia servidor/browser.
        self.galaxy_server = None
        self.actions = LocalActions(DATA_DIR / "acoes.jsonl",
                                    file_resolver=self.knowledge.resolve_code_file,
                                    memory=self.memory,
                                    knowledge=self.knowledge)
        self.live = LiveConversation(self.events, self.ledger, self.actions,
                                     self.memory, self.knowledge, learning=self.learning)
        self.history = []
        self.screenshot = None
        self.capture_time = None
        self.last_answer = ""
        self.busy = False
        self.recording = False
        self.voice_state = "idle"
        self.voice_job = None
        self.conversation = False
        self.live_active = False
        self.live_job = None
        self.rearm_epoch = 0
        self.waiting_for_speech = None
        self.request_cancel = None
        self.force_speech = False
        self.request_inflight = False
        self.audio_preference = None
        self.output_preference = None
        self.language_preference = 'pt-BR'
        self.live_voice = DEFAULT_LIVE_VOICE
        self.saved_screen_enabled = False
        self.saved_actions_enabled = True
        self.saved_confirmations_enabled = True
        self.saved_wake_word_enabled = False
        self.saved_memory_enabled = True
        self.saved_semantic_enabled = True
        self.saved_resident_enabled = True
        self.saved_local_wake_enabled = False
        self.saved_always_on_top = False
        self.saved_panel_on_top = True
        self.saved_compact_on_top = True
        self.saved_compact_mode = False
        self.saved_vision_scope = "main"
        self.saved_motion = "sistema"
        self.saved_private_windows = "Bitwarden, KeePass, 1Password, Gerenciador de Senhas"
        self.saved_autonomous_mode = False
        self.saved_notifications_enabled = True
        self.saved_speak_enabled = True
        self.voice_volume = 1.0
        self.piper_voice = ""
        self.default_conversation_mode = "economico"
        from voicestudio_host import load as load_tts_preferences
        load_tts_preferences(self, {})
        try:
            value = json.loads((DATA_DIR / "audio.json").read_text(encoding="utf-8"))
            load_tts_preferences(self, value)
            if isinstance(value, dict) and set(value) == {"name", "hostapi"}:
                self.audio_preference = value  # formato da versão 0.3
            elif isinstance(value, dict):
                device = value.get("device")
                if device is None or (isinstance(device, dict) and set(device) == {"name", "hostapi"}):
                    self.audio_preference = device
                output = value.get('output_device')
                if output is None or (isinstance(output, dict) and set(output) == {'name', 'hostapi'}):
                    self.output_preference = output
                from voice_policy import normalize_language
                try:
                    self.language_preference = normalize_language(value.get('language', 'pt-BR')) or 'auto'
                except ValueError:
                    self.language_preference = 'pt-BR'
                pause = value.get("silence_seconds")
                if isinstance(pause, (int, float)) and 0.8 <= pause <= 2.5:
                    self.saved_silence_seconds = float(pause)
                voice = value.get("live_voice")
                if voice in LIVE_VOICES.values():
                    self.live_voice = voice
                if isinstance(value.get("screen_enabled"), bool):
                    self.saved_screen_enabled = value["screen_enabled"]
                if isinstance(value.get("actions_enabled"), bool):
                    self.saved_actions_enabled = value["actions_enabled"]
                if isinstance(value.get("confirmations_enabled"), bool):
                    self.saved_confirmations_enabled = value["confirmations_enabled"]
                if isinstance(value.get("wake_word_enabled"), bool):
                    self.saved_wake_word_enabled = value["wake_word_enabled"]
                if isinstance(value.get("memory_enabled"), bool):
                    self.saved_memory_enabled = value["memory_enabled"]
                if isinstance(value.get("semantic_enabled"), bool):
                    self.saved_semantic_enabled = value["semantic_enabled"]
                if isinstance(value.get("resident_enabled"), bool):
                    self.saved_resident_enabled = value["resident_enabled"]
                if isinstance(value.get("local_wake_enabled"), bool):
                    self.saved_local_wake_enabled = value["local_wake_enabled"]
                if isinstance(value.get("always_on_top"), bool):
                    self.saved_always_on_top = value["always_on_top"]
                if isinstance(value.get("panel_on_top"), bool):
                    self.saved_panel_on_top = value["panel_on_top"]
                if isinstance(value.get("compact_on_top"), bool):
                    self.saved_compact_on_top = value["compact_on_top"]
                if isinstance(value.get("compact_mode"), bool):
                    self.saved_compact_mode = value["compact_mode"]
                # Versões anteriores usavam apenas a janela ativa por padrão. A migração
                # muda uma única vez para o monitor inteiro; escolhas futuras são preservadas.
                if (value.get("vision_scope_v2") is True and
                        value.get("vision_scope") in ("active", "main", "all")):
                    self.saved_vision_scope = value["vision_scope"]
                if value.get("motion") in ("sistema", "reduzido", "normal"):
                    self.saved_motion = value["motion"]
                if isinstance(value.get("private_windows"), str):
                    self.saved_private_windows = value["private_windows"][:500]
                if isinstance(value.get("notifications_enabled"), bool):
                    self.saved_notifications_enabled = value["notifications_enabled"]
                if isinstance(value.get("autonomous_mode"), bool):
                    self.saved_autonomous_mode = value["autonomous_mode"]
                _load_voice_prefs(self, value)
        except (OSError, ValueError):
            pass
        self.selecting = False
        self.closed = False
        self.preview_photo = None
        from app_advanced import initialize
        initialize(self)
        from evolution_host import initialize as initialize_evolution
        initialize_evolution(self)
        from voice_policy import SelfEchoGuard
        from session_continuity import SessionContinuityStore
        self.echo_guard = SelfEchoGuard()
        self.continuity_store = SessionContinuityStore(DATA_DIR / 'continuidade', enabled=False)
        self._continuity_enabled = False
        self._pending_history = []
        self._continuity_metadata = None
        self._pending_local_approvals = {}
        self._approval_lock = threading.RLock()
        self._audio_explicit_user = threading.Event()
        self._ptt_held = False
        self._ptt_key_down = False
        self._ptt_mode = False
        settings = {}
        try:
            settings = json.loads((DATA_DIR / "conexao.json").read_text(encoding="utf-8"))
            if not isinstance(settings, dict):
                settings = {}
        except (OSError, ValueError):
            pass
        mode = settings.get("mode", "vertex")
        if mode not in PROVIDERS.values():
            mode = "vertex"
        self.connection = Connection(mode=mode,
            project=str(settings.get("project", os.environ.get("GOOGLE_CLOUD_PROJECT", ""))),
            auth_mode=str(settings.get("auth_mode", "adc")),
            credentials_path=str(settings.get("credentials_path", "")),
            api_key=os.environ.get("GEMINI_API_KEY" if mode == "gemini" else "VERTEX_API_KEY", "")
            or connection_key.load(DATA_DIR, mode))
        self.connection_label = tk.StringVar()
        self.speak_enabled = tk.BooleanVar(value=self.saved_speak_enabled)
        self.status = tk.StringVar(value=opening_status(self.connection))
        self.speech_status = tk.StringVar(value="Voz econômica: Antônio · voz natural ao vivo: Gacrux")
        self.mic_level = tk.DoubleVar(value=0)
        self.silence_seconds = tk.DoubleVar(value=getattr(self, "saved_silence_seconds", 1.4))
        self.conversation_mode = tk.StringVar(
            value=conversation_mode_label(self.default_conversation_mode))
        self.live_screen_enabled = tk.BooleanVar(value=self.saved_screen_enabled)
        self.local_actions_enabled = tk.BooleanVar(value=self.saved_actions_enabled)
        self.action_confirmations_enabled = tk.BooleanVar(
            value=self.saved_confirmations_enabled)
        self.wake_word_enabled = tk.BooleanVar(value=self.saved_wake_word_enabled)
        self.memory_enabled = tk.BooleanVar(value=self.saved_memory_enabled)
        self.semantic_ui_enabled = tk.BooleanVar(value=self.saved_semantic_enabled)
        self.resident_enabled = tk.BooleanVar(value=self.saved_resident_enabled)
        self.local_wake_enabled = tk.BooleanVar(value=self.saved_local_wake_enabled)
        self.always_on_top = tk.BooleanVar(value=self.saved_always_on_top)
        self.panel_on_top = tk.BooleanVar(value=self.saved_panel_on_top)
        self.compact_on_top = tk.BooleanVar(value=self.saved_compact_on_top)
        self.compact_mode = tk.BooleanVar(value=self.saved_compact_mode)
        self.vision_scope = tk.StringVar(value=self.saved_vision_scope)
        self.motion_preference = tk.StringVar(value=self.saved_motion)
        self.private_windows = tk.StringVar(value=self.saved_private_windows)
        # Modo autônomo
        self.autonomous_mode = tk.BooleanVar(value=self.saved_autonomous_mode)
        self.notifications_enabled = tk.BooleanVar(value=self.saved_notifications_enabled)
        self.usage = tk.StringVar()
        self.capture_label = tk.StringVar(value="Nenhuma captura anexada")
        self.live_option_widgets = []
        self.exiting = False
        # Pipeline local attributes
        self.pipeline_thread = None
        self._pipeline_components = None
        self._pipeline_audio_queue = queue.Queue()
        self._pipeline_result_queue = queue.Queue()
        self._pipeline_running = False
        self._pipeline_capture_thread = None
        self._pipeline_runtime = None
        self._pipeline_working = False
        self._pipeline_tools_policy = {}
        self.drag_origin = None
        self.startup = StartupManager(Path(__file__), name=appearance.assistant_name(self))
        self.shortcuts = ShortcutManager(Path(__file__), DATA_DIR / "atalhos.json",
                                         name=appearance.assistant_name(self))
        try:
            # Ícone dos atalhos segue a Aparência; atalhos antigos com o J são trocados aqui.
            self.shortcuts.set_icon(build_shortcut_icon(DATA_DIR, appearance.load_logo()))
        except Exception:
            pass
        try:
            # Ligada: regrava o .cmd com o Python e o script atuais (ex.: projeto movido).
            self.startup.refresh()
        except OSError:
            pass
        self.hotkey = GlobalHotkey(self.events)
        self.wake = WakeWordEngine(model_path(DATA_DIR), self.events)
        self.tray = None
        self.make_ui()
        self.update_connection_label()
        self.update_usage()
        if DATA_DIR_PROBLEM and getattr(self, "status", None) is not None:
            self.status.set(DATA_DIR_PROBLEM)
        if self.profile_store.last_error:
            self.append("Perfil não carregado", self.profile_store.last_error + " — padrão temporário; arquivo preservado.")
        root.protocol("WM_DELETE_WINDOW", self.hide_window)
        root.bind("<Control-Return>", lambda e: self.send())
        root.after(100, self.poll)
        root.after(1000, self.check_reminders)
        root.after(30000, self._night_tick)
        root.after(150, self.animate_orb)
        self.hotkey.start()
        self.ensure_tray()
        root.after(1200, self.refresh_wake_listener)
        # Inicia warmup assíncrono do modelo local em background (não bloqueia UI)
        root.after(2000, self._start_background_warmup)

    def make_ui(self):
        style = ttk.Style()
        style.theme_use("clam")
        install_theme(self.root)
        # Dense utility controls stay compact; primary actions remain prominent.
        style.configure("Jarvis.TButton", padding=(8, 4))

        self.root.overrideredirect(True)
        self.root.configure(bg=DEEP)
        # Opaque surfaces avoid Windows compositor/withdraw capture artifacts.
        self.root.attributes("-alpha", 1.0)
        self.root.attributes("-topmost", self.always_on_top.get())
        self.panel_width = 468
        self.panel_height = max(650, min(820, self.root.winfo_screenheight() - 32))
        self.root.geometry(f"{self.panel_width}x{self.panel_height}")

        shell = tk.Frame(self.root, bg=BORDER, padx=1, pady=1)
        shell.pack(fill="both", expand=True)
        interior = tk.Frame(shell, bg=DEEP)
        interior.pack(fill="both", expand=True)

        header = tk.Frame(interior, bg=BG, height=52)
        header.pack(fill="x")
        header.pack_propagate(False)
        header.bind("<ButtonPress-1>", self.start_drag)
        header.bind("<B1-Motion>", self.drag_window)
        brand = tk.Frame(header, bg=BG)
        brand.pack(side="left", padx=14)
        tk.Label(brand, text=" ".join(appearance.assistant_name(self).upper()), fg=CYAN, bg=BG,
                 font=("Segoe UI Semibold", 15)).pack(anchor="w")
        tk.Label(brand, text="RECUPERAÇÃO", fg=MUTED, bg=BG,
                 font=("Segoe UI", 7)).pack(anchor="w")
        for widget in brand.winfo_children():
            widget.bind("<ButtonPress-1>", self.start_drag)
            widget.bind("<B1-Motion>", self.drag_window)
        self.pin_button = tk.Button(header, text="◇", command=self.toggle_topmost,
            bg=BG, fg=ACCENT, activebackground=SURFACE, activeforeground=CYAN,
            relief="flat", font=("Segoe UI Symbol", 12), width=3, bd=0)
        self.pin_button.pack(side="right")
        if self.always_on_top.get():
            self.pin_button.configure(text="◆")
        tk.Button(header, text="×", command=self.exit_app, bg=BG, fg="#d9959b",
            activebackground="#522631", activeforeground="#ffffff", relief="flat", width=3,
            bd=0, font=("Segoe UI", 11)).pack(side="right")
        tk.Button(header, text="—", command=self.hide_window, bg=BG, fg=MUTED,
            activebackground=SURFACE, activeforeground=FG, relief="flat", width=3,
            bd=0).pack(side="right")
        self.compact_button = tk.Button(header, text="◫", command=self.toggle_compact,
            bg=BG, fg=ACCENT, activebackground=SURFACE, activeforeground=CYAN,
            relief="flat", font=("Segoe UI Symbol", 11), width=3, bd=0)
        self.compact_button.pack(side="right")
        # Fixed 52px clipped the brand subtitle at enlarged Tk font scales.
        # Fit both label lines and header controls before allocating the body.
        header.update_idletasks()
        header.configure(height=max(52, brand.winfo_reqheight() + 8,
                                    *(widget.winfo_reqheight() + 8
                                      for widget in header.winfo_children())))

        self.body = tk.Frame(interior, bg=DEEP, padx=14, pady=8)
        self.body.pack(fill="both", expand=True)
        # Only the transcript absorbs height changes. Pack would satisfy its
        # requested 14 text lines first and push all input controls off-screen.
        self.body.columnconfigure(0, weight=1)
        self.body.rowconfigure(2, weight=1, minsize=36)

        hero = tk.Frame(self.body, bg=DEEP)
        hero.grid(row=0, column=0, sticky="ew")
        self.orb = tk.Canvas(hero, width=64, height=64, bg=DEEP,
                             highlightthickness=0)
        self.orb.pack(side="left")
        telemetry = tk.Frame(hero, bg=DEEP)
        telemetry.pack(side="left", fill="x", expand=True, padx=(10, 0))
        self.state_title = tk.StringVar(value="SISTEMA PRONTO")
        tk.Label(telemetry, textvariable=self.state_title, fg=CYAN, bg=DEEP,
                 font=("Segoe UI Semibold", 10)).pack(anchor="w")
        tk.Label(telemetry, textvariable=self.status, fg=FG, bg=DEEP,
                 justify="left", wraplength=320, font=("Segoe UI", 9)).pack(
                     anchor="w", fill="x", pady=(3, 0))
        self.level_bar = tk.Canvas(telemetry, height=4, bg=BORDER,
                                   highlightthickness=0)
        self.level_bar.pack(fill="x", pady=(8, 0))

        toolbar = tk.Frame(self.body, bg=DEEP)
        toolbar.grid(row=1, column=0, sticky="ew", pady=(4, 4))
        for column in range(3):
            toolbar.columnconfigure(column, weight=1, uniform="tools")
        self.connection_button = ttk.Button(toolbar, text="Conexões",
            command=self.configure_connection, style="Jarvis.TButton")
        self.connection_button.grid(row=0, column=0, sticky="ew", padx=(0, 2), pady=1)
        self.providers_button = ttk.Button(toolbar, text="Modelo",
            command=self.configure_providers, style="Jarvis.TButton")
        self.providers_button.grid(row=0, column=1, sticky="ew", padx=2, pady=1)
        self.audio_button = ttk.Button(toolbar, text="Voz", command=self.configure_audio,
                                       style="Jarvis.TButton")
        self.audio_button.grid(row=0, column=2, sticky="ew", padx=(2, 0), pady=1)
        self.memory_button = ttk.Button(toolbar, text="Memória", command=self.configure_memory,
                                        style="Jarvis.TButton")
        self.memory_button.grid(row=1, column=0, sticky="ew", padx=(0, 2), pady=1)
        self.experience_button = ttk.Button(toolbar, text="Configurações",
            command=self.configure_experience, style="Jarvis.TButton")
        self.experience_button.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(2, 0), pady=1)

        self.chat = ScrolledText(self.body, wrap="word", height=14, state="disabled",
            bg=GLASS, fg=FG, insertbackground=FG, selectbackground="#25485a",
            relief="flat", borderwidth=0, font=("Segoe UI", 10), padx=14, pady=12, spacing1=4, spacing3=6)
        self.chat.grid(row=2, column=0, sticky="nsew")
        self.chat.tag_config("speaker", foreground=CYAN,
                             font=("Segoe UI Semibold", 9), spacing1=10)
        self.chat.tag_config("user_speaker", foreground="#edbb79",
                             font=("Segoe UI Semibold", 9), spacing1=10)
        self.chat.tag_config("message", foreground=FG, spacing3=10)
        self.append(appearance.assistant_name(self).upper(), "Seu espaço está pronto. Para trocar o modo de conversa, use o seletor Modo, abaixo da caixa de mensagem; "
                    "na Central, explore suas memórias.")

        utility = tk.Frame(self.body, bg=DEEP)
        utility.grid(row=3, column=0, sticky="ew", pady=(4, 2))
        self.capture_button = ttk.Button(utility, text="Captura", command=self.capture,
                                         style="Jarvis.TButton", width=0)
        self.capture_button.pack(side="left")
        self.remove_button = ttk.Button(utility, text="Remover", command=self.clear_capture,
                                        style="Jarvis.TButton", width=0)
        self.remove_button.pack(side="left", padx=4)
        self.replay_button = ttk.Button(utility, text="Ouvir", command=self.replay,
                                        style="Jarvis.TButton", width=0)
        self.replay_button.pack(side="left")
        self.new_button = ttk.Button(utility, text="Nova", command=self.new_chat,
                                     style="Jarvis.TButton", width=0)
        self.new_button.pack(side="right")
        preview = tk.Frame(self.body, bg=DEEP)
        preview.grid(row=4, column=0, sticky="ew")
        self.preview = tk.Label(preview, bg=DEEP)
        self.preview.pack(side="left", padx=(0, 6))
        tk.Label(preview, textvariable=self.capture_label, fg=MUTED, bg=DEEP,
                 justify="left", wraplength=360, font=("Segoe UI", 8)).pack(side="left")

        prompt_shell = tk.Frame(self.body, bg=BORDER, padx=1, pady=1)
        prompt_shell.grid(row=5, column=0, sticky="ew", pady=(4, 4))
        self.prompt = tk.Text(prompt_shell, height=2, wrap="word", bg=PANEL,
            fg=FG, insertbackground=CYAN, relief="flat", padx=9, pady=7,
            font=("Segoe UI", 10))
        self.prompt.pack(fill="x")
        self.prompt.bind('<KeyRelease>', lambda event: self._central_signals.typing(), add='+')

        primary = tk.Frame(self.body, bg=DEEP)
        primary.grid(row=6, column=0, sticky="ew")
        self.mic_button = ttk.Button(primary, text="●  Falar", command=self.toggle_mic,
                                     style="Primary.TButton")
        self.mic_button.pack(side="left", fill="x", expand=True)
        self.send_button = ttk.Button(primary, text="Enviar  ↗", command=self.send,
                                      style="Primary.TButton")
        self.send_button.pack(side="left", fill="x", expand=True, padx=(6, 0))

        mode_row = tk.Frame(self.body, bg=DEEP)
        mode_row.grid(row=7, column=0, sticky="ew", pady=(4, 2))
        self.mode_box = ttk.Combobox(mode_row, textvariable=self.conversation_mode,
            values=CONVERSATION_MODES, state="readonly", style="Jarvis.TCombobox")
        self.mode_box.pack(side="left", fill="x", expand=True)
        self.conversation_button = ttk.Button(mode_row, text="Iniciar",
            command=self.start_conversation, style="Jarvis.TButton")
        self.conversation_button.pack(side="left", padx=(6, 0))
        self.stop_button = ttk.Button(mode_row, text="■", command=self.pause_conversation,
                                      style="Jarvis.TButton", width=3)
        self.stop_button.pack(side="left", padx=(4, 0))

        tk.Label(self.body, textvariable=self.speech_status, fg=MUTED, bg=DEEP,
                 anchor="w", wraplength=430, font=("Segoe UI", 8)).grid(row=8, column=0, sticky="ew")
        tk.Label(self.body, text="Ctrl+Alt+J painel · Ctrl+Alt+V visão Live",
                 fg=MUTED, bg=DEEP, anchor="w", wraplength=430,
                 font=("Segoe UI", 8)).grid(row=9, column=0, sticky="ew")
        tk.Label(self.body, textvariable=self.connection_label, fg=MUTED, bg=DEEP,
                 anchor="w", wraplength=430, font=("Segoe UI", 8)).grid(row=10, column=0, sticky="ew")
        tk.Label(self.body, textvariable=self.usage, fg=MUTED, bg=DEEP,
                 anchor="w", font=("Segoe UI", 8)).grid(row=11, column=0, sticky="ew")

        self.dock_right()
        from cinematic_ui import CinematicWorkspace
        learning_service = self.learning
        def detail_reader(record):
            history = (learning_service.history_for(record["id"], limit=20)
                       if record.get("_node_type") == "memoria" and record.get("id") else [])
            return {"source": str(record.get("source", "")),
                    "evidence": str(record.get("evidence", "")),
                    "history": json.dumps(history, ensure_ascii=False, indent=2)
                    if history else "Sem revisões aprovadas para este nó."}
        self.cinematic_detail_reader = detail_reader
        self.workspace = CinematicWorkspace(self, interior, self.body, header)
        # The Tk widgets remain private backend adapters, never the startup surface.

    def configure_personality(self):
        from app_panels import personality_dialog
        personality_dialog(self)

    def open_analysis(self):
        from app_panels import analysis_dialog
        analysis_dialog(self)

    def open_jobs(self):
        from app_panels import jobs_dialog
        jobs_dialog(self)

    def configure_phone(self):
        from app_panels import phone_dialog
        phone_dialog(self)

    def cinematic_node_details(self, record):
        # Proposal ids and memory ids belong to different SQLite namespaces.
        history = []
        if record.get("_node_type") == "memoria" and record.get("id"):
            history = self.learning.history_for(record["id"], limit=20)
        return {"source": str(record.get("source", "")),
                "evidence": str(record.get("evidence", "")),
                "history": json.dumps(history, ensure_ascii=False, indent=2) if history else "Sem revisões aprovadas para este nó."}

    def _refresh_memory_nodes(self):
        workspace = getattr(self, "workspace", None)
        if workspace is not None:
            workspace.refresh_nodes()

    def _prepare_interaction(self):
        jobs = getattr(self, "jobs", None)
        if jobs is not None and not jobs.prepare_interaction(timeout=2):
            self.status.set("A tarefa ainda está encerrando. Aguarde antes de iniciar o modelo.")
            return False
        return True

    def start_drag(self, event):
        self.drag_origin = (event.x_root - self.root.winfo_x(),
                            event.y_root - self.root.winfo_y())

    def drag_window(self, event):
        if self.drag_origin is None:
            return
        x = event.x_root - self.drag_origin[0]
        y = event.y_root - self.drag_origin[1]
        self.root.geometry(f"+{max(0, x)}+{max(0, y)}")

    def dock_right(self):
        self.root.update_idletasks()
        width = 360 if self.compact_mode.get() else self.panel_width
        height = 54 if self.compact_mode.get() else self.panel_height
        x = max(0, self.root.winfo_screenwidth() - width - 18)
        y = 16
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def apply_compact_state(self, compact):
        # Compact is a web layout, not a collapsed copy of the old Tk chat.
        if self.configure_web_mode('compact' if compact else 'panel'):
            self.compact_mode.set(bool(compact))
            self.save_audio_preferences()
            return True
        return False

    def toggle_compact(self):
        self.apply_compact_state(not self.compact_mode.get())

    def toggle_topmost(self):
        self.always_on_top.set(not self.always_on_top.get())
        self.root.attributes("-topmost", self.always_on_top.get())
        self.pin_button.configure(text="◆" if self.always_on_top.get() else "◇")
        self.save_audio_preferences()

    def ensure_tray(self):
        if not self.resident_enabled.get() or self.tray is not None:
            return
        self.tray = TrayController(
            lambda: self.root.after(0, self.show_window),
            lambda: self.root.after(0, self.hide_window),
            lambda: self.root.after(0, self.activate_voice),
            lambda: self.root.after(0, self.exit_app),
            name=appearance.assistant_name(self))
        if not self.tray.start():
            self.tray = None

    def start_interface(self):
        """Real launcher entry: only the web surface is mapped, never the Tk chat."""
        if self.closed:
            return False
        return self.configure_web_mode('compact' if self.compact_mode.get() else 'panel')

    def show_window(self):
        """Tray/hotkey/reminders reopen the current web layout, not the retired panel."""
        if self.closed:
            return False
        return self.configure_web_mode(getattr(self, '_central_layout', 'panel'))

    def show_recovery(self):
        from desktop_surface import show_recovery
        return show_recovery(self)

    def open_desktop_controls(self):
        # Active sessions must retain a Stop control even while settings are locked.
        if self.busy:
            from desktop_surface import show_session_controls
            return show_session_controls(self)
        from settings_ui import open_settings
        return open_settings(self, 'experience')

    def hide_window(self):
        if self.closed:
            return
        if self.resident_enabled.get() and not self.exiting:
            self.root.withdraw()
            self.status.set(f"{appearance.assistant_name(self)} residente em segundo plano · Ctrl+Alt+J para abrir.")
            self.refresh_wake_listener()
        else:
            self.close()

    def activate_voice(self):
        if self.closed:
            return
        from central_web_host import central_visible
        if not central_visible(self) or self._central_desktop_visible:
            self.show_window()
        if self.busy or self.live_active or self.recording:
            return
        mode = self.conversation_mode.get()
        if mode == CONVERSATION_MODES[1]:
            self.start_live_conversation()
        elif mode == CONVERSATION_MODES[2]:
            self.start_local_pipeline()
        else:
            self.begin_mic()

    def show_live_detail(self):
        """Envia o monitor principal sem trazer o painel para a frente."""
        if not self.live_active:
            self.events.put(("system_notice",
                             "Ctrl+Alt+V funciona durante uma sessão Natural ao vivo."))
            return
        if not self.live_screen_enabled.get():
            self.events.put(("system_notice",
                             "Ative Visão no Live em SISTEMA para mostrar a tela."))
            return
        if self.live.request_detail():
            self.status.set("Preparando quadro detalhado do monitor e da posição do cursor…")
        else:
            self.events.put(("system_notice",
                             "A sessão Live ainda não está pronta para receber a tela."))

    def exit_app(self):
        self.exiting = True
        self.close()

    def animate_orb(self):
        """Retained vector items: no Canvas allocation per animation frame."""
        if self.closed:
            return
        interval = 1000
        try:
            if not self.root.winfo_viewable() or self.compact_mode.get():
                return
            level = max(0.0, min(100.0, float(self.mic_level.get())))
            active = bool(self.live_active or self.recording or self.request_inflight
                          or getattr(self, "_pipeline_working", False))
            reduced = getattr(getattr(self, "workspace", None), "reduced_motion", None)
            still = bool(reduced.get()) if reduced is not None else False
            interval = 1000 if still else 50
            items = getattr(self, "_orb_items", None)
            if items is None:
                items = self._orb_items = {
                    "outer": self.orb.create_oval(5, 5, 59, 59, outline=BORDER, width=1),
                    "arc": self.orb.create_arc(10, 10, 54, 54, start=20, extent=240,
                                               style="arc", outline=CYAN, width=2),
                    "inner": self.orb.create_oval(19, 19, 45, 45, outline="#365769", width=1),
                    "core": self.orb.create_oval(28, 28, 36, 36, fill=CYAN, outline=""),
                    "meter": self.level_bar.create_rectangle(0, 0, 0, 4, fill=CYAN, outline=""),
                }
            phase = 20 if still else (time.monotonic() * (32 if active else 8)) % 360
            self.orb.itemconfigure(items["arc"], start=phase)
            radius = 4 + level * .055
            self.orb.coords(items["core"], 32-radius, 32-radius, 32+radius, 32+radius)
            self.level_bar.coords(items["meter"], 0, 0,
                                  max(1, self.level_bar.winfo_width()) * level / 100, 4)
            state = ("CONVERSA AO VIVO" if self.live_active else "OUVINDO" if self.recording
                     else "PROCESSANDO" if active else "PRONTO PARA CONVERSAR")
            if self.state_title.get() != state:
                self.state_title.set(state)
        finally:
            if not self.closed:
                self.root.after(interval, self.animate_orb)

    def refresh_wake_listener(self):
        if self.closed:
            return
        if (self.local_wake_enabled.get() and self.wake.trained() and not self.busy
                and not self.live_active and not self.recording
                and not self._pipeline_running):
            self.wake.start(self.audio_preference)
        else:
            self.wake.stop()

    def _start_background_warmup(self):
        """Compatibility hook: opening the UI must not discover or warm a model.

        The explicitly started local runtime warms its frozen selected provider
        with the validated resource/transport settings. An automatic second
        warmup could load a different model and compete for this CPU's memory.
        """
        return None

    def append(self, who, text):
        from central_web_host import remember
        remember(self, who, text)
        self.chat.configure(state="normal")
        who_key = who.casefold()
        user_key = appearance.user_name(self).casefold()
        is_user = (who_key in ("você", "usuario", "usuário") or who_key.startswith("você ")
                   or (bool(user_key) and who_key == user_key))
        speaker_tag = "user_speaker" if is_user else "speaker"
        self.chat.insert("end", who + "\n", speaker_tag)
        self.chat.insert("end", text + "\n\n", "message")
        self.chat.configure(state="disabled")
        self.chat.see("end")

    def update_connection_label(self):
        label = self.connection.label
        if self.connection.mode == "vertex":
            label += " · " + (self.connection.project or "projeto não configurado")
        self.connection_label.set(label)

    def configure_connection(self):
        if self.busy:
            msg = "Encerre a conversa atual antes de mudar a conexão."
            self.status.set(msg)
            messagebox.showinfo("Configurações", msg)
            return
        from settings_ui import settings_page
        dialog, frame, footer = settings_page(self, "connection")
        frame.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=0)
        selected = next(name for name, code in PROVIDERS.items() if code == self.connection.mode)
        mode = tk.StringVar(value=selected)
        project = tk.StringVar(value=self.connection.project)
        auth = tk.StringVar(value=AUTH_MODES[1] if self.connection.auth_mode == "service_account" else AUTH_MODES[0])
        path = tk.StringVar(value=self.connection.credentials_path)
        key = tk.StringVar(value=self.connection.api_key)
        ttk.Label(frame, text="Provedor").grid(row=0, column=0, sticky="w")
        provider_box = ttk.Combobox(frame, textvariable=mode, values=list(PROVIDERS), state="readonly", width=48)
        provider_box.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(3, 12))
        ttk.Label(frame, text="ID do projeto Google Cloud").grid(row=2, column=0, sticky="w")
        project_entry = ttk.Entry(frame, textvariable=project, width=52)
        project_entry.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(3, 12))
        ttk.Label(frame, text="Autenticação do Vertex por projeto").grid(row=4, column=0, sticky="w")
        auth_box = ttk.Combobox(frame, textvariable=auth, values=AUTH_MODES, state="readonly", width=48)
        auth_box.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(3, 12))
        path_entry = ttk.Entry(frame, textvariable=path, width=39)
        path_entry.grid(row=6, column=0, sticky="ew")
        def browse():
            chosen = filedialog.askopenfilename(parent=dialog, title="JSON da conta de serviço",
                                                filetypes=[("Credencial JSON", "*.json")])
            if chosen:
                path.set(chosen)
        browse_button = ttk.Button(frame, text="Selecionar JSON", command=browse)
        browse_button.grid(row=6, column=1, padx=(8, 0))
        ttk.Label(frame, text="Chave de API (somente Gemini API ou Vertex Express)").grid(row=7, column=0,
                                                        columnspan=2, sticky="w", pady=(12, 0))
        key_entry = ttk.Entry(frame, textvariable=key, show="•", width=52)
        key_entry.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(3, 12))
        hint = tk.StringVar()
        ttk.Label(frame, textvariable=hint, wraplength=475, justify="left").grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(0, 12))
        def refresh(event=None):
            vertex = PROVIDERS[mode.get()] == "vertex"
            use_file = vertex and auth.get() == AUTH_MODES[1]
            project_entry.configure(state="normal" if vertex else "disabled")
            auth_box.configure(state="readonly" if vertex else "disabled")
            path_entry.configure(state="normal" if use_file else "disabled")
            browse_button.configure(state="normal" if use_file else "disabled")
            key_entry.configure(state="disabled" if vertex else "normal")
            if vertex:
                hint.set("Vertex: ative aiplatform.googleapis.com e conceda roles/aiplatform.user "
                    "à identidade utilizada. ADC usa seu login local do Google Cloud. "
                    "Consulte LEIA-ME.md. Texto: global; conversa Live: us-central1.")
            else:
                hint.set("Use a chave emitida pelo provedor selecionado. Uma chave do AI Studio "
                    "não é automaticamente uma chave do Vertex Express. A chave fica só nesta sessão.")
        def changed(event=None):
            key.set("")
            refresh()
        provider_box.bind("<<ComboboxSelected>>", changed)
        auth_box.bind("<<ComboboxSelected>>", refresh)
        def save():
            vertex = PROVIDERS[mode.get()] == "vertex"
            connection = Connection(mode=PROVIDERS[mode.get()], project=project.get().strip() if vertex else "",
                auth_mode="service_account" if auth.get() == AUTH_MODES[1] else "adc",
                credentials_path=path.get().strip() if vertex and auth.get() == AUTH_MODES[1] else "",
                api_key="" if vertex else key.get().strip())
            try:
                connection.validate()
                save_connection_preferences(connection)
            except UserError as exc:
                messagebox.showerror("Conexão", str(exc), parent=dialog)
                return
            except OSError:
                messagebox.showerror("Conexão", "Não foi possível salvar a preferência local.", parent=dialog)
                return
            self.connection = connection
            self.update_connection_label()
            self.status.set("Conexão configurada. Envie Olá para testar autenticação e modelo.")
            dialog.destroy()
        ttk.Button(footer, text="Salvar conexão", command=save, style="Primary.TButton").pack(side="left")
        ttk.Button(footer, text="Cancelar", command=dialog.destroy).pack(side="right")
        refresh()
        dialog.grab_set()

    def configure_providers(self):
        """Configure local LLM/STT/TTS providers for offline mode."""
        if self.busy:
            msg = "Encerre a conversa atual antes de mudar os provedores."
            self.status.set(msg)
            messagebox.showinfo("Configurações", msg)
            return
        try:
            from core import get_available_providers
        except ImportError:
            messagebox.showinfo("Provedores", "Arquitetura de provedores não disponível. "
                            "Instale as dependências: pip install -r requirements-voice.txt")
            return

        from settings_ui import settings_page
        dialog, frame, footer = settings_page(self, "providers")

        ttk.Label(frame, text="ARQUITETURA DE PROVEDORES (OFFLINE-FIRST)",
                  font=("Segoe UI Semibold", 11)).pack(anchor="w", pady=(0, 10))
        ttk.Label(frame, text=(
            "Configure provedores locais para funcionar sem internet. O modo 'Pipeline local' "
            "usa STT→LLM→TTS localmente. O modo 'Econômico' e 'Natural ao vivo' usam a nuvem."),
            wraplength=650, justify="left").pack(anchor="w", pady=(0, 10))

        # Get available providers
        providers = get_available_providers()

        # LLM Providers
        ttk.Label(frame, text="LLM (Modelo de Linguagem)", font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(10, 5))

        llm_frame = ttk.Frame(frame)
        llm_frame.pack(fill="x", pady=(0, 10))

        llm_providers = providers.get("llm", [])
        if llm_providers:
            for p in llm_providers:
                p_frame = ttk.Frame(llm_frame)
                p_frame.pack(fill="x", pady=2)
                ttk.Label(p_frame, text=f"• {p.label} ({p.id})",
                          foreground=FG).pack(side="left")
                caps = p.caps or {}
                cap_text = []
                if caps.get("vision"): cap_text.append("👁 visão")
                if caps.get("tools"): cap_text.append("🔧 tools")
                if caps.get("audio_out"): cap_text.append("🔊 audio")
                if cap_text:
                    ttk.Label(p_frame, text=" · ".join(cap_text), foreground=MUTED).pack(side="left", padx=(5, 0))
        else:
            ttk.Label(llm_frame, text="Nenhum provedor LLM local detectado.\n"
                          "Instale Ollama (porta 11434) ou LM Studio/LocalAI/Jan (porta 1234).",
                          foreground=MUTED, justify="left").pack(anchor="w")

        # STT Providers
        ttk.Label(frame, text="STT (Reconhecimento de Fala)", font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(10, 5))

        stt_frame = ttk.Frame(frame)
        stt_frame.pack(fill="x", pady=(0, 10))

        stt_providers = providers.get("stt", [])
        if stt_providers:
            for p in stt_providers:
                ttk.Label(stt_frame, text=f"• {p.label} ({p.id})",
                          foreground=FG).pack(anchor="w")
        else:
            ttk.Label(stt_frame, text="Nenhum provedor STT local detectado.\n"
                          "Instale faster-whisper para WhisperSTT ou Vosk para VoskSTT.",
                          foreground=MUTED, justify="left").pack(anchor="w")

        # TTS Providers
        ttk.Label(frame, text="TTS (Síntese de Fala)", font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(10, 5))

        tts_frame = ttk.Frame(frame)
        tts_frame.pack(fill="x", pady=(0, 10))

        tts_providers = providers.get("tts", [])
        if tts_providers:
            for p in tts_providers:
                ttk.Label(tts_frame, text=f"• {p.label} ({p.id})",
                          foreground=FG).pack(anchor="w")
        else:
            ttk.Label(tts_frame, text="Nenhum provedor TTS local detectado.\n"
                          "Instale piper-tts para PiperTTS ou kokoro-onnx para KokoroTTS.",
                          foreground=MUTED, justify="left").pack(anchor="w")

        # Engine
        ttk.Label(frame, text="Engine (Pipeline Local)", font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(10, 5))

        engine_frame = ttk.Frame(frame)
        engine_frame.pack(fill="x", pady=(0, 10))

        engine_providers = providers.get("engine", [])
        if engine_providers:
            for p in engine_providers:
                ttk.Label(engine_frame, text=f"• {p.label} ({p.id})",
                          foreground=FG).pack(anchor="w")
        else:
            ttk.Label(engine_frame, text="PipelineEngine disponível (STT→LLM→TTS local).",
                      foreground=FG).pack(anchor="w")

        # Actual selected profile; the unused fallback ladder is not session state.
        ttk.Separator(frame).pack(fill="x", pady=10)
        ttk.Label(frame, text="MODELO SELECIONADO", font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(5, 5))
        profile = getattr(self, 'model_profile', {})
        ttk.Label(frame, text="Modelo: " + str(profile.get('model', 'não configurado')),
                  foreground=FG).pack(anchor="w")
        ttk.Label(frame, text="Rota: " + ("remota autorizada" if profile.get('allow_cloud') else "local") +
                  ". Disponibilidade verificada ao iniciar a sessão.", foreground=MUTED).pack(anchor="w")
        ttk.Label(frame, text="Resumos, explicações e programação usam o modelo da conversa. "
                  "Tarefas, lembretes, ideias, rotinas e Git têm permissões próprias.",
                  wraplength=650, foreground=MUTED).pack(anchor="w", pady=8)

        # Buttons
        button_row = ttk.Frame(footer)
        button_row.pack(fill="x", pady=(15, 0))
        ttk.Button(button_row, text="Testar Pipeline Local",
                   command=lambda: self.test_local_pipeline(dialog)).pack(side="left")
        ttk.Button(button_row, text="Fechar", command=dialog.destroy).pack(side="right")

        dialog.grab_set()

    def test_local_pipeline(self, parent):
        """Start the actual local route, not a metadata-only discovery test."""
        if self.busy:
            return
        if not messagebox.askyesno("Pipeline local",
                                   "Isso carrega o modelo local e inicia uma conversa. Continuar?",
                                   parent=parent):
            return
        parent.destroy()
        self.conversation_mode.set(CONVERSATION_MODES[2])
        self.start_local_pipeline()

    def set_busy(self, value):
        self.busy = value
        state = "disabled" if value else "normal"
        for widget in [self.send_button, self.capture_button, self.remove_button,
                       self.new_button, self.connection_button, self.providers_button,
                       self.replay_button, self.audio_button, self.memory_button,
                       self.experience_button, self.conversation_button]:
            widget.configure(state=state)
        self.mode_box.configure(state="disabled" if value else "readonly")
        for widget in self.live_option_widgets:
            widget.configure(state="disabled" if value else "normal")
        self.mic_button.configure(state="normal" if self.voice_state == "listening" else state)
        if self.conversation or self.live_active:
            self.conversation_button.configure(state="disabled")

    def update_usage(self):
        total, uncertain, count = self.ledger.summary()
        self.usage.set(f"Estimativa mensal: US$ {total:.4f} / {MONTHLY_LIMIT_USD:.2f} · "
                       f"{count} pedidos · {uncertain} reservas sem confirmação · Total dos provedores")

    def clear_capture(self):
        self.screenshot = None
        self.capture_time = None
        self.preview_photo = None
        self.preview.configure(image="")
        self.capture_label.set("Nenhuma captura anexada")

    def capture(self):
        if self.busy:
            return
        self.pause_conversation()
        self.set_busy(True)
        self.selecting = True
        self.root.withdraw()
        self.root.after(400, self.capture_overlay)

    def capture_overlay(self):
        overlay = None
        def restore():
            if overlay:
                overlay.destroy()
            self.selecting = False
            self.set_busy(False)
            self.show_window()
        try:
            screen = ImageGrab.grab(all_screens=False).convert("RGB")
            width, height = screen.size
            overlay = tk.Toplevel(self.root)
            overlay.overrideredirect(True)
            overlay.geometry(f"{width}x{height}+0+0")
            overlay.attributes("-topmost", True)
            canvas = tk.Canvas(overlay, width=width, height=height, highlightthickness=0, cursor="crosshair")
            canvas.pack(fill="both", expand=True)
            photo = ImageTk.PhotoImage(screen)
            canvas.image = photo
            canvas.create_image(0, 0, anchor="nw", image=photo)
            canvas.create_rectangle(0, 0, width, 42, fill=BG, outline="")
            canvas.create_text(20, 21, anchor="w", fill=FG, font=("Segoe UI", 12),
                text="Arraste sobre a região que deseja mostrar. Esc cancela. Monitor principal.")
            start = []
            rectangle = [None]
            def press(event):
                start[:] = [event.x, event.y]
                if rectangle[0]:
                    canvas.delete(rectangle[0])
                rectangle[0] = canvas.create_rectangle(event.x, event.y, event.x, event.y,
                                                       outline=ACCENT, width=3)
            def motion(event):
                if start:
                    canvas.coords(rectangle[0], start[0], start[1], event.x, event.y)
            def release(event):
                if not start:
                    return
                x1, x2 = sorted((max(0, min(width, start[0])), max(0, min(width, event.x))))
                y1, y2 = sorted((max(0, min(height, start[1])), max(0, min(height, event.y))))
                if x2 - x1 < 30 or y2 - y1 < 30:
                    return
                cropped = screen.crop((x1, y1, x2, y2))
                cropped.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                buffer = io.BytesIO()
                cropped.save(buffer, format="JPEG", quality=88)
                self.screenshot = buffer.getvalue()
                self.capture_time = dt.datetime.now().isoformat(timespec="seconds")
                thumb = cropped.copy()
                thumb.thumbnail((180, 92), Image.Resampling.LANCZOS)
                self.preview_photo = ImageTk.PhotoImage(thumb)
                self.preview.configure(image=self.preview_photo)
                self.capture_label.set(f"Captura de {self.capture_time[11:]} · {cropped.width}×{cropped.height}\n"
                    "Será enviada ao Google junto da próxima pergunta.\nConfira a seleção antes de enviar.")
                restore()
            canvas.bind("<ButtonPress-1>", press)
            canvas.bind("<B1-Motion>", motion)
            canvas.bind("<ButtonRelease-1>", release)
            overlay.bind("<Escape>", lambda e: restore())
            overlay.protocol("WM_DELETE_WINDOW", restore)
            overlay.focus_force()
            self.status.set("Selecione uma região para anexar à próxima pergunta.")
        except Exception:
            restore()
            messagebox.showerror("Captura", "Não consegui capturar o monitor principal. "
                                 "Confira a sessão de área de trabalho do Windows.")

    def configure_capabilities(self):
        from capabilities_ui import show_capabilities
        return show_capabilities(self)

    def configure_specialists(self):
        from specialists_ui import show_specialists
        return show_specialists(self)

    def configure_advanced(self):
        from advanced_controls import advanced_controls_dialog
        return advanced_controls_dialog(self)

    def configure_evolution(self):
        from evolution_ui import open_evolution
        return open_evolution(self)

    def prepare_evolution_request(self, goal):
        from evolution_host import prepare_request
        return prepare_request(self, goal)

    def review_evolution(self, proposal_id, *, activate, expected_hash):
        from evolution_host import review
        return review(self, proposal_id, activate=activate, expected_hash=expected_hash)

    def rollback_evolution(self, proposal_id, *, expected_hash):
        from evolution_host import rollback
        return rollback(self, proposal_id, expected_hash=expected_hash)

    def configure_voice_devices(self):
        from voice_integration import audio_devices_dialog
        return audio_devices_dialog(self)

    def configure_continuity(self):
        from continuity_ui import continuity_dialog
        return continuity_dialog(self)

    def configure_night_study(self, owner=None):
        from night_study_ui import show_night_study_dialog
        return show_night_study_dialog(self, owner=owner)

    def night_study_snapshot(self):
        from night_study_host import snapshot
        return snapshot(self)

    def apply_night_study_config(self, config):
        from night_study_host import apply_config
        return apply_config(self, config)

    def start_night_study(self, *, manual=True):
        from night_study_host import start
        return start(self, manual=manual)

    def stop_night_study(self):
        from night_study_host import stop
        return stop(self)

    def _night_tick(self):
        from night_study_host import tick
        tick(self)

    def _init_galaxy(self):
        """Compatibilidade: abre a Central ligada à sessão, nunca o chat legado."""
        return self.configure_galaxy()

    def configure_galaxy(self):
        """Compatibility entry point for the shared web Central."""
        return self.configure_web_mode('central')

    def configure_web_mode(self, mode):
        """Human mode buttons share the same server/window/session, not Tk layouts."""
        from central_web_host import open_central
        aliases = {'central': 'central', 'painel': 'panel', 'panel': 'panel',
                   'compacto': 'compact', 'compact': 'compact'}
        if type(mode) is not str or mode not in aliases:
            raise ValueError('Invalid web layout')
        try:
            opened = open_central(self, mode=aliases[mode])
            if opened:
                from desktop_surface import dismiss
                dismiss(self)
            return opened
        except Exception:
            self.status.set('Não foi possível abrir a janela nativa. Confira o runtime instalado e tente Abrir interface novamente.')
            self.show_recovery()
            return False

    def configure_file_root(self, path):
        from app_advanced import configure_file_root
        return configure_file_root(self, path)

    def apply_model_profile(self, profile):
        from app_advanced import apply_model_profile
        return apply_model_profile(self, profile)

    def approve_plugin(self, path):
        from app_advanced import approve_plugin
        return approve_plugin(self, path)

    def configure_tts(self):
        from voicestudio_ui import show
        return show(self)

    def apply_tts_preferences(self, backend, config):
        from voicestudio_host import apply
        return apply(self, backend, config)

    def apply_voice_preferences(self, input_preference, output_preference, language):
        if self.busy or self._pipeline_running or self.live_active:
            raise ValueError('Encerre a conversa antes de alterar dispositivos/idioma.')
        from voice_policy import normalize_language
        normalized = normalize_language(language) or 'auto'
        import copy
        previous = (self.audio_preference, self.output_preference, self.language_preference)
        self.audio_preference = copy.deepcopy(input_preference)
        self.output_preference = copy.deepcopy(output_preference)
        self.language_preference = normalized
        if self.save_audio_preferences() is False:
            self.audio_preference, self.output_preference, self.language_preference = previous
            raise OSError('Não foi possível salvar as preferências de voz; seleção anterior mantida.')
        from voicestudio_host import stop_remote
        stop_remote(self, close=True)  # the saved speaker would otherwise stay on the old one
        return {'saved': True, 'language': self.language_preference}

    def set_continuity_enabled(self, enabled):
        from session_continuity import SessionContinuityStore
        self._continuity_enabled = enabled is True
        self.continuity_store = SessionContinuityStore(
            self.data_dir / 'continuidade', enabled=self._continuity_enabled)

    def save_conversation_checkpoint(self):
        runtime = self._pipeline_runtime
        if not self._continuity_enabled or runtime is None or not self._continuity_metadata:
            raise ValueError('Ative a continuidade e inicie uma sessão do pipeline antes de salvar.')
        return self.continuity_store.checkpoint(runtime.history_snapshot(), self._continuity_metadata)

    def restore_conversation_checkpoint(self, session_id):
        if self.busy or self._pipeline_running or self.live_active:
            raise ValueError('Encerre a sessão antes de preparar a restauração.')
        # Never move a saved private conversation into a cloud-selected profile.
        profile = self.model_profile
        if profile.get('allow_cloud'):
            raise ValueError('Selecione um perfil loopback local para restaurar este histórico.')
        summaries = self.continuity_store.list_sessions()
        source = next((s for s in summaries if s['session_id'] == session_id), None)
        if source is None or source['metadata']['privacy_domain'] not in ('local', 'local-private'):
            raise ValueError('Checkpoint ausente ou não pertence ao domínio local.')
        import copy
        current = copy.deepcopy(source['metadata'])
        current['provider'] = 'llm:ollama' if profile.get('native_api') else 'llm:openai-compatible'
        current['security_snapshot']['model'] = profile['model']
        current['security_snapshot']['actions'] = bool(self.local_actions_enabled.get())
        current['security_snapshot']['memory'] = bool(self.memory_enabled.get())
        data = self.continuity_store.load(session_id, current_metadata=current)
        # Historical text is untrusted context, NEVER authorization/tool replay.
        self._pending_history = [{'role': m['role'], 'text': m['text']}
            for m in data['history'] if m['role'] in ('user', 'model') and m.get('text')]
        self._pending_history_private = True  # conservative: no effects/web/learning after restore
        return {'prepared_messages': len(self._pending_history), 'network_started': False}

    def delete_conversation_checkpoint(self, session_id):
        return self.continuity_store.delete(session_id)

    def _revoke_local_approvals(self):
        lock = getattr(self, '_approval_lock', None)
        if lock is not None:
            with lock:
                for pending in self._pending_local_approvals.values():
                    pending.decide(False)

    def _completion_notice(self, event_id, title, *, success=True):
        from completion_notices import publish_notice
        return publish_notice(self, event_id, title, success=success)

    def _node_notice(self, receipt):
        from node_notices import publish_node_notice
        return publish_node_notice(self, receipt)

    def configure_experience(self):
        if self.busy:
            return
        from settings_ui import settings_page
        dialog, frame, footer = settings_page(self, "experience")
        ttk.Label(frame, text='CONVERSA · mesma sessão da interface web',
                  font=('Segoe UI Semibold', 11)).pack(anchor='w')
        ttk.Combobox(frame, textvariable=self.conversation_mode, values=CONVERSATION_MODES,
                     state='readonly', width=55).pack(fill='x', pady=(6, 8))
        conversation_actions = ttk.Frame(frame)
        conversation_actions.pack(fill='x', pady=(0, 10))
        ttk.Button(conversation_actions, text='Iniciar modo selecionado',
                   command=self.start_conversation).pack(side='left')
        ttk.Button(conversation_actions, text='Parar conversa',
                   command=self.pause_conversation).pack(side='left', padx=6)
        ttk.Label(frame, textvariable=self.status, wraplength=560).pack(anchor='w', pady=(0, 10))
        ttk.Separator(frame).pack(fill='x', pady=(0, 10))
        ttk.Label(frame, text="PRESENÇA E PRIVACIDADE",
                  font=("Segoe UI Semibold", 11)).pack(anchor="w")

        values = {
            "screen": tk.BooleanVar(value=self.live_screen_enabled.get()),
            "actions": tk.BooleanVar(value=self.local_actions_enabled.get()),
            "confirm": tk.BooleanVar(value=self.action_confirmations_enabled.get()),
            "semantic": tk.BooleanVar(value=self.semantic_ui_enabled.get()),
            "ambient": tk.BooleanVar(value=self.wake_word_enabled.get()),
            "memory": tk.BooleanVar(value=self.memory_enabled.get()),
            "web": tk.BooleanVar(value=self.web_research_enabled.get()),
            "resident": tk.BooleanVar(value=self.resident_enabled.get()),
            "local_wake": tk.BooleanVar(value=self.local_wake_enabled.get()),
            "top": tk.BooleanVar(value=self.always_on_top.get()),
            "startup": tk.BooleanVar(value=self.startup.enabled()),
            "autonomous": tk.BooleanVar(value=self.autonomous_mode.get()),
            "notifications": tk.BooleanVar(value=self.notifications_enabled.get()),
        }
        options = [
            ("screen", "Compartilhar visão no Gemini Live"),
            ("actions", "Permitir controle local de aplicativos"),
            ("confirm", "Solicitar confirmação para alterações"),
            ("semantic", "Reconhecer botões e campos acessíveis"),
            ("ambient", "Áudio ambiente no Gemini Live"),
            ("memory", "Memória entre sessões"),
            ("web", "Pesquisa web nesta execução"),
            ("resident", "Permanecer ativo ao ocultar o painel"),
            ("notifications", "Notificar respostas e tarefas concluídas"),
            ("local_wake", f"Ativação local pela palavra “{self._wake_word_name()}”"),
            ("startup", f"Iniciar {appearance.assistant_name(self)} junto com o Windows"),
            ("top", "Manter o painel acima das outras janelas"),
            ("autonomous", "Autonomia local · memória e pesquisa com limites"),
        ]
        groups = {"screen": "PERCEPÇÃO E CONTROLE", "memory": "CONTEXTO E APRENDIZADO",
                  "resident": "PRESENÇA NO DESKTOP", "autonomous": "AUTONOMIA LOCAL"}
        for key, label in options:
            if key in groups:
                ttk.Label(frame, text=groups[key], style="Jarvis.Muted.TLabel").pack(
                    anchor="w", pady=(16, 6))
            ttk.Checkbutton(frame, text=label, variable=values[key]).pack(
                anchor="w", pady=4)
        ttk.Label(frame, text=(
            "Visão, nomes dos controles acessíveis, memórias ativas e trechos encontrados "
            "são enviados ao Gemini somente quando os recursos correspondentes estão ativos. "
            "No pipeline local, memória/arquivos ficam no Ollama. Pesquisa web envia apenas a "
            "consulta/URL autorizada (por chamada no normal, por sessão no autônomo) e não roda em segundo plano. "
            "Autonomia só no pipeline local; Econômico/Live mantêm revisão humana. Modelo local: contexto 4096, "
            "4 threads e saída limitada. Aquecido por 24h no autônomo consome RAM; sem instalação ou autoedição."),
            wraplength=560, justify="left").pack(anchor="w", pady=(5, 0))

        ttk.Separator(frame).pack(fill="x", pady=10)
        ttk.Label(frame, text="Área visual compartilhada").pack(anchor="w")
        scope_labels = {"Monitor principal inteiro (recomendado)": "main",
                        "Somente a janela ativa": "active",
                        "Todos os monitores": "all"}
        selected_scope = next(label for label, code in scope_labels.items()
                              if code == self.vision_scope.get())
        scope_value = tk.StringVar(value=selected_scope)
        ttk.Combobox(frame, textvariable=scope_value, values=list(scope_labels),
                     state="readonly", width=58).pack(fill="x", pady=(3, 8))
        ttk.Label(frame, text="Pausar visão quando o título da janela contiver:").pack(anchor="w")
        private_value = tk.StringVar(value=self.private_windows.get())
        ttk.Entry(frame, textvariable=private_value, width=68).pack(fill="x", pady=(3, 3))
        ttk.Label(frame, text="Separe os nomes por vírgula. Quadros quase iguais não são reenviados.",
                  wraplength=560).pack(anchor="w")

        action_row = ttk.Frame(frame)
        action_row.pack(fill="x", pady=(12, 0))
        self._wake_train_button = ttk.Button(
            action_row, text=assistant_names.wake_train_text(appearance.assistant_name(self)),
            command=lambda: self.wake.train(self.audio_preference, appearance.assistant_name(self)))
        self._wake_train_button.pack(anchor="w", pady=3)
        ttk.Button(action_row, text="Pastas e arquivos autorizados",
                   command=lambda: self.configure_knowledge(dialog)).pack(anchor="w", pady=3)
        ttk.Button(action_row, text="Conexões, especialistas e conclusões…",
                   command=self.configure_capabilities).pack(anchor="w", pady=3)
        ttk.Button(action_row, text="Skills, arquivos reversíveis, vídeo e modelos…",
                   command=self.configure_advanced).pack(anchor="w", pady=3)
        ttk.Button(action_row, text="Continuidade de conversas locais…",
                   command=self.configure_continuity).pack(anchor="w", pady=3)
        ttk.Button(action_row, text="Autoevolução · propostas e habilidades…",
                   command=self.configure_evolution).pack(anchor="w", pady=3)
        ttk.Button(action_row, text="Estudo noturno local e limitado…",
                   command=lambda: self.configure_night_study(owner=dialog)).pack(anchor="w", pady=3)
        ttk.Button(action_row, text="Galáxia 3D de conhecimento…",
                   command=self.configure_galaxy).pack(anchor="w", pady=3)

        def save():
            current = {"screen": self.live_screen_enabled.get(),
                       "actions": self.local_actions_enabled.get(),
                       "autonomous": self.autonomous_mode.get()}
            wanted = {"screen": values["screen"].get(),
                      "actions": values["actions"].get(),
                      "autonomous": values["autonomous"].get()}
            final = self._confirm_risky_enable(dialog, current, wanted)
            try:
                self.startup.set_enabled(values["startup"].get())
            except OSError as exc:
                messagebox.showerror("Inicialização", str(exc), parent=dialog)
                return
            self.live_screen_enabled.set(final["screen"])
            self.local_actions_enabled.set(final["actions"])
            self.action_confirmations_enabled.set(values["confirm"].get())
            self.semantic_ui_enabled.set(values["semantic"].get())
            self.wake_word_enabled.set(values["ambient"].get())
            self.memory_enabled.set(values["memory"].get())
            self.web_research_enabled.set(values["web"].get())
            self.resident_enabled.set(values["resident"].get())
            self.local_wake_enabled.set(values["local_wake"].get())
            self.always_on_top.set(values["top"].get())
            self.autonomous_mode.set(final["autonomous"])
            self.notifications_enabled.set(values["notifications"].get())
            self.vision_scope.set(scope_labels[scope_value.get()])
            self.private_windows.set(private_value.get()[:500])
            if not self._save_preferences_or_report(dialog):
                return
            self.apply_preferences_effects()
            dialog.destroy()
            if self.local_wake_enabled.get() and not self.wake.trained():
                messagebox.showinfo("Palavra de ativação",
                                    "Use Gravar palavra de ativação antes de ativar a escuta local.",
                                    parent=self.root)

        buttons = ttk.Frame(footer)
        buttons.pack(fill="x", pady=(14, 0))
        ttk.Button(buttons, text="Salvar", command=save).pack(side="left")
        ttk.Button(buttons, text="Cancelar", command=dialog.destroy).pack(side="right")
        dialog.grab_set()

    def apply_preferences_effects(self):
        """Aplica já as preferências gravadas: janela acima das outras, bandeja e escuta local."""
        self.root.attributes("-topmost", self.always_on_top.get())
        self.pin_button.configure(text="◆" if self.always_on_top.get() else "◇")
        if self.resident_enabled.get():
            self.ensure_tray()
        elif self.tray is not None:
            self.tray.stop()
            self.tray = None
        self.refresh_wake_listener()

    def configure_knowledge(self, owner=None):
        if self.busy:
            return
        from settings_ui import settings_page
        dialog, frame, footer = settings_page(self, "knowledge")
        ttk.Label(frame, text=(
            "Somente as pastas abaixo serão indexadas. O texto fica local; trechos encontrados "
            "são enviados ao modelo selecionado quando você fizer uma pergunta relacionada "
            "(Ollama no modo local, Gemini nos modos online)."),
            wraplength=680, justify="left").pack(anchor="w", pady=(0, 8))
        roots = tk.Listbox(frame, height=8)
        roots.pack(fill="both", expand=True)
        for path in self.knowledge.roots():
            roots.insert("end", path)

        def add():
            selected = filedialog.askdirectory(parent=dialog,
                                               title=f"Escolha uma pasta para {appearance.assistant_name(self)} conhecer")
            if selected and selected not in roots.get(0, "end"):
                roots.insert("end", selected)

        def remove():
            for index in reversed(roots.curselection()):
                roots.delete(index)

        root_buttons = ttk.Frame(frame)
        root_buttons.pack(fill="x", pady=6)
        ttk.Button(root_buttons, text="Adicionar pasta", command=add).pack(side="left")
        ttk.Button(root_buttons, text="Remover seleção", command=remove).pack(side="left", padx=6)

        search_value = tk.StringVar()
        ttk.Label(frame, text="Testar busca no índice atual").pack(anchor="w", pady=(6, 2))
        search_row = ttk.Frame(frame)
        search_row.pack(fill="x")
        ttk.Entry(search_row, textvariable=search_value).pack(side="left", fill="x", expand=True)
        results = tk.StringVar(value=f"{self.knowledge.count()} arquivo(s) no índice.")

        def search():
            try:
                found = self.knowledge.search(search_value.get(), 5)
                results.set("\n".join(f"• {item['arquivo']}" for item in found)
                            or "Nenhum resultado.")
            except KnowledgeError as exc:
                results.set(str(exc))

        ttk.Button(search_row, text="Buscar", command=search).pack(side="left", padx=(6, 0))
        ttk.Label(frame, textvariable=results, wraplength=680, justify="left").pack(
            anchor="w", pady=(6, 8))

        def save_and_index():
            try:
                self.knowledge.set_roots(list(roots.get(0, "end")))
            except (KnowledgeError, OSError) as exc:
                messagebox.showerror("Conhecimento", str(exc), parent=dialog)
                return
            self.status.set("Indexando somente as pastas autorizadas…")
            dialog.destroy()

            def work():
                try:
                    summary = self.knowledge.index(
                        progress=lambda count, name: self.events.put(
                            ("knowledge_progress", f"Indexando {count}: {name}")))
                    self.events.put(("knowledge_indexed", summary))
                except (KnowledgeError, OSError) as exc:
                    self.events.put(("knowledge_error", str(exc)))
            threading.Thread(target=work, daemon=True).start()

        buttons = ttk.Frame(footer)
        buttons.pack(side="bottom", fill="x")
        ttk.Button(buttons, text="Salvar e indexar", command=save_and_index).pack(side="left")
        ttk.Button(buttons, text="Fechar", command=dialog.destroy).pack(side="right")
        dialog.grab_set()

    def configure_learning(self, owner=None):
        """Abre o dialogo moderno de memoria e aprendizado (aba pendentes)."""
        if self.busy:
            return
        return show_memory_learning_dialog(self, owner, initial_tab="pending")

    def configure_memory(self):
        """Abre o dialogo moderno de memoria e aprendizado (aba memorias)."""
        if self.busy:
            return
        return show_memory_learning_dialog(self, initial_tab="memories")

    def check_reminders(self):
        try:
            if self.memory_enabled.get():
                for reminder in self.memory.due_reminders():
                    self.show_window()
                    text = reminder["content"]
                    self.append("Lembrete", f"{reminder['title']}\n{text}")
                    self.status.set("Lembrete: " + reminder["title"])
                    messagebox.showinfo(f"{appearance.assistant_name(self)} — lembrete",
                                        f"{reminder['title']}\n\n{text}", parent=self.root)
                    self.memory.acknowledge_reminder(reminder["id"], reminder["due_at"])
                active_title = foreground_window()[1] if os.name == "nt" else ""
                idle_local = (getattr(self, '_pipeline_running', False) and
                              not getattr(self, '_pipeline_working', False))
                for routine in ([] if self.busy and not idle_local else
                                self.memory.triggered_routines(active_window=active_title)):
                    self.show_window()
                    approved = messagebox.askyesno(
                        f"{appearance.assistant_name(self)} — rotina pronta",
                        f"{routine['title']}\n\n{routine['content']}\n\n"
                        "Iniciar esta rotina no modo de conversa selecionado?",
                        parent=self.root)
                    if approved:
                        self._run_saved_routine(routine)
        except Exception:
            # A failed display leaves the reminder pending for the next tick/start.
            if not self.closed:
                self.status.set("Falha ao apresentar lembrete/rotina; verificarei novamente.")
        if not self.closed:
            self.root.after(15000, self.check_reminders)

    def _run_saved_routine(self, routine):
        prompt = (f"O usuário autorizou agora a rotina '{routine['title']}'. "
                  f"Objetivo: {routine['content']}. Apresente um plano curto e respeite "
                  "as permissões e confirmações de cada ferramenta.")
        mode = self.conversation_mode.get()
        if mode == CONVERSATION_MODES[2]:
            if getattr(self, '_pipeline_running', False):
                if self.send_text_to_pipeline(prompt):
                    self.append("Você", prompt)
            else:
                self.start_local_pipeline(startup_prompt=prompt)
        elif mode == CONVERSATION_MODES[1]:
            self.start_live_conversation(startup_prompt=prompt)
        else:
            self.prompt.delete("1.0", "end")
            self.prompt.insert("1.0", prompt)
            self.send()

    def configure_audio(self):
        if self.busy:
            return
        try:
            import sounddevice as sd
            devices = input_devices(sd)
        except ImportError:
            messagebox.showinfo("Áudio", f"Execute 3_INSTALAR_MICROFONE.bat e reabra {appearance.assistant_name(self)}.")
            return
        except Exception:
            messagebox.showerror("Áudio", "Não consegui listar as entradas. Confira os dispositivos de som do Windows.")
            return
        from settings_ui import settings_page
        dialog, frame, footer = settings_page(self, "audio")
        choices = [("Padrão do Windows", None)] + [
            (f"{identity['name']} — {identity['hostapi']} [{index}]", identity) for index, identity in devices]
        selected = next((label for label, identity in choices if identity == self.audio_preference), choices[0][0])
        value = tk.StringVar(value=selected)
        ttk.Button(frame, text='Entrada/saída nomeadas e idioma local…',
                   command=self.configure_voice_devices).pack(anchor='w', pady=(0, 8))
        ttk.Button(frame, text='Motor de voz local · Piper / VoiceStudio OmniVoice…',
                   command=self.configure_tts).pack(anchor='w', pady=(0, 8))
        ttk.Label(frame, text="Microfone de entrada").pack(anchor="w")
        ttk.Combobox(frame, textvariable=value, values=[label for label, _ in choices],
                     state="readonly", width=72).pack(fill="x", pady=(4, 12))
        ttk.Label(frame, text="Escolha Microfone / Headset. Evite Mixagem estéreo e entradas de loopback.\n"
                  "Teste por 5 segundos: fale e confira se a barra se movimenta.\n"
                  "As vozes usam a saída de som padrão do Windows; no modo ao vivo, prefira headset.", justify="left").pack(anchor="w")
        voice_label = next((label for label, name in LIVE_VOICES.items()
                            if name == self.live_voice), next(iter(LIVE_VOICES)))
        voice = tk.StringVar(value=voice_label)
        ttk.Label(frame, text="Voz nativa do modo Natural ao vivo").pack(anchor="w", pady=(10, 0))
        ttk.Combobox(frame, textvariable=voice, values=list(LIVE_VOICES),
                     state="readonly", width=45).pack(anchor="w", pady=(4, 0))
        ttk.Label(frame, text="Pausa para encerrar a fala (segundos; aumente se ele cortar suas frases)").pack(anchor="w", pady=(10, 0))
        silence = tk.DoubleVar(value=self.silence_seconds.get())
        pause_label = tk.StringVar(value=f"{silence.get():.1f} s")
        ttk.Scale(frame, from_=0.8, to=2.5, variable=silence,
                  command=lambda value: pause_label.set(f"{float(value):.1f} s")).pack(fill="x")
        ttk.Label(frame, textvariable=pause_label).pack(anchor="w")
        def save(test=False):
            preference = next(identity for label, identity in choices if label == value.get())
            live_voice = LIVE_VOICES[voice.get()]
            if not self._apply_audio_selection(dialog, preference, live_voice, silence.get()):
                return
            self.speech_status.set(f"Voz econômica: Antônio · voz natural ao vivo: {live_voice}")
            dialog.destroy()
            if test:
                self.begin_mic(test=True)
        row = ttk.Frame(footer)
        row.pack(fill="x", pady=(15, 0))
        ttk.Button(row, text="Salvar", command=save).pack(side="left")
        ttk.Button(row, text="Salvar e testar microfone", command=lambda: save(True)).pack(side="left", padx=6)
        ttk.Button(row, text="Testar voz Antônio", command=lambda: self.speaker.say(
            self._voice_test_phrase())).pack(side="left")
        dialog.grab_set()

    def start_conversation(self):
        if self._pipeline_running:
            self.pause_conversation()
            return
        if self.live_active:
            self.pause_conversation()
            return
        if self.busy:
            return

        mode = self.conversation_mode.get()
        if mode == CONVERSATION_MODES[1]:  # Natural ao vivo
            self.start_live_conversation()
            return
        elif mode == CONVERSATION_MODES[2]:  # Pipeline local
            self.start_local_pipeline()
            return

        # Econômico
        try:
            self.connection.validate()
        except UserError as exc:
            messagebox.showinfo("Configurar conexão", str(exc))
            return
        self.conversation = True
        self.rearm_epoch += 1
        self.conversation_button.configure(text="ECONÔMICO ATIVO", state="disabled")
        self.begin_mic()

    def start_live_conversation(self, startup_prompt=""):
        if not self._prepare_interaction():
            return
        try:
            self.connection.validate()
            if self.connection.mode != "vertex":
                raise UserError("O modo Natural ao vivo requer Vertex AI — projeto Google Cloud. "
                                "O modo Econômico continua disponível para os outros provedores.")
        except UserError as exc:
            messagebox.showinfo("Configurar conexão", str(exc))
            return
        from voicestudio_host import remote_speech, stop_remote
        stop_remote(self, close=True)  # A late old Live stop must not affect a new session.
        try:
            external_speech = remote_speech(self)
        except (ValueError, TypeError):
            messagebox.showerror('Voz inválida', 'Revise as preferências VoiceStudio antes de iniciar o Live.')
            return
        self.conversation = False
        self.live_active = True
        self.rearm_epoch += 1
        self.waiting_for_speech = None
        if hasattr(self, "wake"):
            self.wake.stop()
        self.speaker.stop()
        from voicestudio_host import stop_remote
        stop_remote(self)
        self.voice.cancel()
        self.recording = False
        self.voice_state = "idle"
        self.save_audio_preferences()
        self.set_busy(True)
        self.mic_button.configure(text="Microfone ao vivo", state="disabled")
        self.conversation_button.configure(text="ENCERRAR LIVE", state="normal")
        self.status.set("Abrindo áudio e reservando até US$ 0,15 do limite local…")
        scopes = {"active": "janela ativa", "main": "monitor principal",
                  "all": "todos os monitores"}
        vision = (f"Visão adaptativa da {scopes[self.vision_scope.get()]} ativa."
                  if self.live_screen_enabled.get() else "Tela não compartilhada.")
        if not self.local_actions_enabled.get():
            actions = "Controle local de aplicativos desativado."
        elif self.action_confirmations_enabled.get():
            actions = "Controle local habilitado com confirmação antes de cada ação."
        else:
            actions = "Controle local habilitado; efeitos sempre exigem confirmação de segurança."
        memory = ("Memória personalizada ativa."
                  if self.memory_enabled.get() else "Memória personalizada desativada.")
        voice_description = ('Gemini Live com saída OmniVoice: aguarda texto completo por turno; áudio nativo descartado ainda pode ser cobrado.'
                             if external_speech is not None else 'Áudio nativo iniciado sem limite artificial.')
        self.append("Sessão ao vivo", f"{voice_description} {vision} "
                    f"{actions} {memory} Ruídos curtos são filtrados. Posicione o cursor e use "
                    "Ctrl+Alt+V quando quiser mostrar um detalhe da tela. Use headset para evitar eco.")
        self.live_job = self.live.start(
            self.connection, self.audio_preference, self.live_voice,
            external_speech=external_speech,
            output_preference=self.output_preference,
            gain=lambda: getattr(self, 'voice_volume', 1.0),
            silence_seconds=self.silence_seconds.get(),
            screen_enabled=self.live_screen_enabled.get(),
            actions_enabled=self.local_actions_enabled.get(),
            wake_word_enabled=self.wake_word_enabled.get(),
            confirmations_enabled=self.action_confirmations_enabled.get(),
            memory_enabled=self.memory_enabled.get(),
            semantic_enabled=self.semantic_ui_enabled.get(),
            vision_scope=self.vision_scope.get(),
            private_windows=[item.strip() for item in self.private_windows.get().split(",")
                             if item.strip()],
            startup_prompt=startup_prompt,
            profile_prompt=self._live_profile_prompt())

    def apply_appearance(self, data):
        """Gancho de appearance.apply: nome novo vai ao perfil, ao título e aos avisos."""
        assistant_names.apply_to_app(self, data)

    def _wake_word_name(self):
        """Palavra gravada para a ativação por voz; sem texto gravado, o nome do assistente."""
        try:
            trained = self.wake.trained_name()
        except Exception:
            trained = None
        return trained if isinstance(trained, str) and trained else appearance.assistant_name(self)

    def _voice_test_phrase(self):
        name = appearance.assistant_name(self)
        user = appearance.user_name(self)
        greeting = f"Olá, {user}." if user else "Olá."
        return f"{greeting} Aqui é {name}. Esta é minha nova voz, em português brasileiro."

    def _live_profile_prompt(self):
        from live_audio import live_system
        return compose_prompt(live_system(
            screen_enabled=self.live_screen_enabled.get(),
            actions_enabled=self.local_actions_enabled.get(),
            wake_word_enabled=self.wake_word_enabled.get(),
            confirmations_enabled=True,
            # Real reviewed records are read/bounded later on the Live worker.
            # A nonempty capability marker selects the enabled-memory policy
            # even for an empty database; it is not fabricated user evidence.
            memory_context=("Contexto revisado será anexado pelo worker; não é fala de entrada."
                            if self.memory_enabled.get() else ""),
            semantic_enabled=self.semantic_ui_enabled.get(),
            vision_scope=self.vision_scope.get(),
            assistant_name=appearance.assistant_name(self),
            user_name=appearance.user_name(self)), dict(self.profile))

    def start_local_pipeline(self, startup_prompt=None):
        """Build, use and shut down the local providers on one worker loop."""
        if not self._prepare_interaction():
            return
        if self.pipeline_thread is not None and self.pipeline_thread.is_alive():
            self.pause_conversation()
            return
        from local_runtime import LocalPipelineRuntime
        from local_providers.registry import PipelineConfig

        self.conversation = False
        self.live_active = False
        self.rearm_epoch += 1
        self.waiting_for_speech = None
        self.wake.stop()
        self.speaker.stop()
        from voicestudio_host import stop_remote
        stop_remote(self)
        self.voice.cancel()
        self.recording = False
        self.voice_state = "idle"
        self.save_audio_preferences()
        self._pipeline_tools_policy = {
            "actions": self.local_actions_enabled.get(),
            "confirm": self.action_confirmations_enabled.get(),
            "semantic": self.semantic_ui_enabled.get(),
        }
        self._pipeline_result_queue = queue.Queue()
        
        # Freeze Tk options on the owner thread. The local inbox must not change
        # the review policy shared by the economic and Live routes.
        autonomous = bool(self.autonomous_mode.get())
        self._pipeline_tools_policy["autonomous"] = autonomous
        from autonomous_mode import (get_autonomous_llm_config, get_autonomous_engine_config,
                                     get_autonomous_web_config, DEFAULT_AUTONOMOUS_CONFIG,
                                     LoopGuardian)
        self._loop_guardian = LoopGuardian(DEFAULT_AUTONOMOUS_CONFIG) if autonomous else None
        if autonomous:
            init_metrics_logger(self.data_dir)
        from app_advanced import runtime_llm_config
        # Ensure model_profile exists (tests may create mock App without full init)
        if not hasattr(self, 'model_profile') or self.model_profile is None:
            from app_advanced import initialize
            try:
                initialize(self)
            except (OSError, ValueError):
                # Fallback default profile for test environments
                from model_profiles import validate_profile
                self.model_profile = validate_profile({"preset": "ollama", "model": "qwen2.5:7b"})
                self.model_profile_error = ""
        try:
            llm_id, llm_config = runtime_llm_config(self, autonomous=autonomous)
        except (ValueError, OSError) as exc:
            self.status.set('Perfil de modelo inválido: ' + str(exc))
            return
        # All model selection is explicit; no cloud/local failover.
        remote_model = self.model_profile.get('allow_cloud', False)
        if remote_model and getattr(self, '_pending_history_private', False):
            self.status.set('Histórico restaurado privado: selecione modelo local ou descarte a restauração.')
            return
        if remote_model and not messagebox.askyesno('Modelo remoto / possível cobrança',
                'Esta sessão enviará seu texto e contexto de memória/conhecimento ao endpoint selecionado. '
                'Google privado, plugins e arquivos reversíveis ficam desativados nesta rota remota. Continuar?',
                parent=self.root):
            return
        from voice_policy import choose_language, discover_piper_voices
        voice_choice = choose_language(getattr(self, 'language_preference', 'pt-BR'),
            discover_piper_voices(Path(__file__).parent / 'piper_models'),
            preferred_id=getattr(self, 'piper_voice', '') or None)
        self._voice_choice = voice_choice
        web_config = (get_autonomous_web_config(self.data_dir / "pesquisa.sqlite3") if autonomous else
                      {"enabled": self.web_research_enabled.get(),
                       "budget_path": self.data_dir / "pesquisa.sqlite3"})
        from web_research import WebResearch
        self._local_assistant = LocalAssistant(
            self.memory, self.knowledge, LearningInbox(self.memory, autonomous_mode=autonomous),
            memory_enabled=self.memory_enabled.get(), events=self._pipeline_result_queue,
            web=WebResearch(**web_config, autonomous_mode=autonomous))
        # Bind AFTER the new assistant exists: first start and restart use the
        # current session's evidence, turn id, retrieval and web budgets.
        engine_config = get_autonomous_engine_config(self._pipeline_context_for_turn)
        # Only local Portuguese presentation opts into deterministic read receipts;
        # remote profiles and custom-language sessions keep the normal model path.
        language = str(getattr(self, 'profile', {}).get('idioma', 'Português do Brasil'))
        engine_config['personal_read_shortcuts'] = (not remote_model and
            language.casefold() in {'português do brasil', 'português brasileiro', 'pt-br'})
        engine_config['max_turn_tokens'] = llm_config.get('max_tokens', 256)
        engine_config['temperature'] = llm_config.get('temperature', 0.7)
        
        from voice_integration import VoiceSessionPolicy
        self._voice_session = VoiceSessionPolicy(
            getattr(self, 'language_preference', 'pt-BR'),
            model_dir=Path(__file__).parent / 'piper_models')
        def acceptance_ack(text):
            from voice_policy import choose_ack
            # Only explanation/planning/summarizing actually starts now. Search
            # itself still awaits separate tool approval; do not promise it early.
            ack = self._voice_session.acceptance_ack(text, context={'accepted': True})
            allowed = {'Vou explicar.', 'Vou organizar os passos.', 'Vou resumir.',
                       "I'll explain.", "I'll outline the steps.", "I'll summarize.",
                       'Voy a explicarlo.', 'Voy a ordenar los pasos.', 'Voy a resumirlo.'}
            return ack if ack in allowed else None
        # A cold OmniVoice acknowledgement can cost minutes BEFORE generation.
        # Keep immediate visual feedback; synthesize only the actual answer.
        if getattr(self, 'tts_backend', 'piper') != 'voicestudio':
            engine_config['acceptance_ack'] = acceptance_ack
        engine_config['on_stage'] = lambda event: self._pipeline_result_queue.put(('stage', (runtime, event)))
        engine_config['transcript_filter'] = lambda text: self._voice_session.filter_transcript(
            text, explicit_user=self._audio_explicit_user.is_set(),
            captured_at=getattr(self, '_audio_captured_at', None)) is not None
        from voicestudio_host import pipeline_selection
        try:
            tts_id, tts_config = pipeline_selection(self, self._voice_session)
        except (ValueError, TypeError) as exc:
            self.status.set('Motor de voz inválido: ' + str(exc))
            return
        config = PipelineConfig(
            llm_id=llm_id,
            llm_config=llm_config,
            stt_id="stt:whisper",
            stt_config=self._voice_session.stt_config({'device': 'cpu', 'compute_type': 'int8'}),
            tts_id=tts_id,
            tts_config=tts_config,
            engine_id="engine:pipeline", engine_config=engine_config,
        )

        from session_policy import SessionPolicy, TurnContext
        tools = self._get_pipeline_tools()
        self._pipeline_session_policy = SessionPolicy.from_declarations(
            tools, session_id=self._local_assistant.session_id,
            actions_enabled=self._pipeline_tools_policy["actions"],
            memory_enabled=self._local_assistant.memory_enabled, knowledge_enabled=True,
            semantic_enabled=self._pipeline_tools_policy["semantic"],
            action_tools=[item["name"] for item in self._pipeline_action_declarations
                          if not self.actions.read_only(item["name"]) or
                          item["name"] == "inspecionar_interface"] +
                         [item["name"] for item in self._pipeline_extension_declarations
                          if item["name"] in __import__('capability_tools').write_names()] +
                         [item['name'] for item in self._pipeline_advanced_declarations
                          if item['name'] in __import__('advanced_tools').write_names(self)] +
                          [item['name'] for item in self._pipeline_evolution_declarations
                           if item['name'] == 'evolucao_propor_habilidade'],
            semantic_tools=[item["name"] for item in self._pipeline_action_declarations
                            if self.actions.is_semantic(item["name"])],
            read_only_tools=[item["name"] for item in self._pipeline_action_declarations
                             if self.actions.read_only(item["name"])],
            memory_tools=[item["name"] for item in self.learning.tool_declarations()],
            knowledge_tools=["buscar_conhecimento_local"])
        self._pipeline_turn = None
        self._pipeline_private_data = bool(getattr(self, '_pending_history_private', False))
        self._continuity_metadata = {
            'session_id': self._local_assistant.session_id, 'route': 'pipeline',
            'provider': llm_id,
            'privacy_domain': 'remote' if remote_model else 'local',
            'security_snapshot': {'actions': bool(self._pipeline_tools_policy['actions']),
                                  'memory': bool(self._local_assistant.memory_enabled),
                                  'model': llm_config.get('model', ''),
                                  'restored_untrusted': self._pipeline_private_data}}

        async def on_tools(calls):
            return await self._handle_pipeline_tools(calls)

        async def on_audio(data):
            import asyncio
            stop = runtime.playback_stop_event  # captured event, never cleared/reused
            text = getattr(data, 'spoken_text', '')
            await asyncio.to_thread(self._play_wav_bytes, data, stop, text)

        runtime = LocalPipelineRuntime(
            config, self._build_system_prompt(), tools,
            self._pipeline_result_queue, on_tools=on_tools, on_audio=on_audio,
            initial_history=getattr(self, '_pending_history', []),
            on_turn_cancel=self._revoke_local_approvals)
        self._pending_history = []
        self._pending_history_private = False
        self._pipeline_runtime = runtime
        self._pipeline_startup = (runtime, startup_prompt) if startup_prompt else None
        self._local_assistant.web.stop_event = runtime.stop_event
        self._pipeline_running = True
        self._pipeline_working = False
        self.set_busy(True)
        self.mic_button.configure(text="Preparando pipeline…", state="disabled")
        self.conversation_button.configure(text="ENCERRAR PIPELINE", state="normal")
        self.status.set("Carregando Ollama, Whisper e voz local…")
        self.pipeline_thread = threading.Thread(target=runtime.run, daemon=True)
        self.pipeline_thread.start()

    def _build_system_prompt(self) -> str:
        """Local route only; reflect its frozen tools, not the dropdown label."""
        assistant = getattr(self, "_local_assistant", None)
        policy = getattr(self, "_pipeline_tools_policy", {})
        tools = (assistant.declarations() if assistant else []) + list(
            getattr(self, '_pipeline_action_declarations', [])) + list(
            getattr(self, '_pipeline_extension_declarations', [])) + list(
            getattr(self, '_pipeline_advanced_declarations', [])) + list(
            getattr(self, '_pipeline_evolution_declarations', []))
        from runtime_identity import build_runtime_identity
        profile = getattr(self, 'model_profile', {'provider': 'ollama', 'model': 'qwen2.5:7b'})
        provider = {**profile, 'id': 'llm:ollama' if profile.get('native_api', True)
                    else 'llm:openai-compatible'}
        identity = build_runtime_identity(provider=provider, model=profile.get('model', ''), tools=tools,
            voice={'stt': 'Whisper CPU', 'tts': 'Piper instalado ou texto',
                   'input': 'seleção explícita', 'output': 'seleção explícita'},
            privacy_domain='remote' if profile.get('allow_cloud') else 'local',
            limits={'max_tools': 64, 'max_tool_calls': 8},
            assistant_name=appearance.assistant_name(self))
        return identity + '\n\n' + get_system_prompt(
            "autonomous" if policy.get("autonomous", False) else "local",
            getattr(self, "profile", None),
            memory_enabled=bool(assistant and assistant.memory_enabled),
            web_enabled=bool(assistant and assistant.web and assistant.web.enabled), tools=tools,
            assistant_name=appearance.assistant_name(self), user_name=appearance.user_name(self))

    def _pipeline_context_for_turn(self, text):
        """Run once per input on the worker, including turns without tools."""
        assistant = self._local_assistant
        context = assistant.context_for_turn(text)
        if getattr(self, '_pipeline_private_data', False):
            assistant.research_started = True
        self._pipeline_turn = None
        guardian = getattr(self, "_loop_guardian", None)
        if guardian is not None:
            reason = guardian.start_turn(text)
            if reason:
                self._record_pipeline_metric("loop_guardian_block", reason=reason)
                raise ValueError("Anti-loop: " + reason + ". Encerre/reinicie a sessão ou reformule o pedido.")
        return context

    def _record_pipeline_metric(self, event_type, **fields):
        """Best-effort metadata only; never persist prompt, evidence or tool payloads."""
        if not getattr(self, "_pipeline_tools_policy", {}).get("autonomous"):
            return
        try:
            from autonomous_metrics import AutonomousMetric
            import uuid
            logger = get_metrics_logger()
            if logger is not None:
                assistant = self._local_assistant
                metric = AutonomousMetric(
                    event_id=uuid.uuid4().hex[:12], timestamp=dt.datetime.now().isoformat(),
                    session_id=assistant.session_id, turn_id=assistant.turn_id,
                    event_type=event_type, tool_name=fields.get("tool_name"),
                    tool_result={key: value for key, value in fields.items()
                                 if key in ("status", "approved", "pending", "changed", "reason")},
                    latency_ms=fields.get("latency_ms"), success=fields.get("success", True))
                logger.log(metric)
        except (OSError, ValueError, TypeError):
            # Observability must not change a successful persistence receipt.
            pass

    async def _handle_pipeline_tools(self, calls):
        from session_policy import TurnContext
        assistant = self._local_assistant
        policy = self._pipeline_session_policy
        turn = self._pipeline_turn
        if turn is None or turn.turn_id != assistant.turn_id:
            turn = TurnContext(policy.session_id, assistant.turn_id, user_text=assistant.user_text)
        decision = policy.preflight_batch(calls, turn)
        if not decision.allowed:
            return [{"name": call.get("name"), "id": call.get("id"),
                     "result": {"ok": False, "erro": decision.reason}} for call in calls]
        from capability_tools import batch_conflict
        conflict = batch_conflict(self, calls)
        if conflict:
            return [{"name": call.get("name"), "id": call.get("id"),
                     "result": {"ok": False, "erro": conflict}} for call in calls]
        guardian = getattr(self, "_loop_guardian", None)
        if guardian is not None:
            for call in calls:
                if not guardian.record_tool_call(call.get("name", ""), call.get("args", {})):
                    guardian.record_error()
                    self._record_pipeline_metric("loop_guardian_block", reason="tool_repetition")
                    return [{"name": item.get("name"), "id": item.get("id"),
                             "result": {"ok": False, "erro": "Anti-loop: limite de chamadas da ferramenta."}}
                            for item in calls]
        self._pipeline_turn = decision.context
        results = []
        failed = False
        for call in calls:
            if failed:
                results.append({"name": call.get("name"), "id": call.get("id"),
                                "result": {"ok": False, "skipped": True,
                                           "erro": "Etapa não executada: uma chamada anterior do lote falhou."}})
                continue
            started = time.monotonic()
            result = await self._execute_pipeline_tool(call)
            success = bool(result.get("ok"))
            failed = not success
            if guardian is not None:
                guardian.record_success() if success else guardian.record_error()
            self._record_pipeline_metric(
                "tool_call", tool_name=call.get("name"), success=success,
                latency_ms=int((time.monotonic() - started) * 1000),
                **{key: result[key] for key in ("status", "approved", "pending", "changed") if key in result})
            results.append({"name": call.get("name"), "id": call.get("id"), "result": result})
        return results

    def _get_pipeline_tools(self) -> list[dict]:
        assistant = self._local_assistant
        tools = assistant.declarations() if assistant else []
        self._pipeline_action_declarations = self.actions.pipeline_declarations(
            actions_enabled=self.local_actions_enabled.get(), memory_enabled=assistant.memory_enabled,
            semantic_enabled=self.semantic_ui_enabled.get(),
            remote=getattr(self, 'model_profile', {}).get('allow_cloud', False))
        tools.extend(self._pipeline_action_declarations)
        from capability_tools import declarations, write_names
        self._pipeline_extension_declarations = [item for item in declarations(self)
            if self.local_actions_enabled.get() or item['name'] not in write_names()]
        remote = getattr(self, 'model_profile', {}).get('allow_cloud', False)
        if remote:
            self._pipeline_extension_declarations = []
        tools.extend(self._pipeline_extension_declarations)
        import advanced_tools
        advanced = advanced_tools.declarations(self) if not remote else []
        writes = advanced_tools.write_names(self)
        self._pipeline_advanced_declarations = [item for item in advanced
            if self.local_actions_enabled.get() or item['name'] not in writes]
        tools.extend(self._pipeline_advanced_declarations)
        from evolution_host import declarations as evolution_declarations
        self._pipeline_evolution_declarations = evolution_declarations(self)
        self._pipeline_evolution_versions = {row['name']: row['sha256'] for row in
            self.evolution.list(limit=100) if row['status'] == 'active'} if (not remote and getattr(self, 'evolution', None)) else {}
        tools.extend(self._pipeline_evolution_declarations)
        from local_providers.llm_openai import apply_tool_budget
        bounded = apply_tool_budget(tools, 64, 40000)
        if sum(len(group.get('function_declarations', [])) for group in bounded) != len(tools):
            raise ValueError('Inventário excede 64 ferramentas/40.000 caracteres; desative skills explicitamente.')
        return tools

    async def _confirm_pipeline_request(self, name, args, description, focus_sensitive=False):
        import asyncio
        import time
        import uuid
        runtime = self._pipeline_runtime
        pending = ActionRequest(uuid.uuid4().hex, name, args, description, focus_sensitive)
        pending.expires_at = time.monotonic() + 60
        cancelled_turn = (runtime.turn_cancellation_predicate()
                          if hasattr(runtime, 'turn_cancellation_predicate') else lambda: False)
        lock = getattr(self, '_approval_lock', None)
        if lock is not None:
            with lock:
                self._pending_local_approvals[pending.call_id] = pending
        runtime.events.put(("action_request", pending))
        try:
            while not pending.done.is_set():
                if runtime.stop_event.is_set() or cancelled_turn() or time.monotonic() >= pending.expires_at:
                    pending.decide(False)
                    return False
                await asyncio.sleep(.05)
            return bool(pending.approved and not runtime.stop_event.is_set() and not cancelled_turn() and
                        time.monotonic() < pending.expires_at)
        finally:
            # A cancelled/expired turn must not leave a live request in the Tk queue.
            if not pending.done.is_set():
                pending.decide(False)
            if lock is not None:
                with lock:
                    self._pending_local_approvals.pop(pending.call_id, None)

    async def _execute_pipeline_tool(self, tool_call: dict) -> dict:
        import asyncio
        from operation_guard import run_guarded
        runtime = self._pipeline_runtime
        cancelled = threading.Event()
        cancelled_turn = (runtime.turn_cancellation_predicate()
                          if hasattr(runtime, 'turn_cancellation_predicate') else lambda: False)

        async def dispatch(function, *values):
            try:
                return await asyncio.to_thread(
                    run_guarded, lambda: cancelled.is_set() or runtime.stop_event.is_set() or cancelled_turn(),
                    function, *values)
            finally:
                # to_thread cannot kill an active worker. A request-scoped token
                # prevents NEW effects after timeout/cancel at guarded checkpoints.
                cancelled.set()
        policy = self._pipeline_tools_policy
        assistant = self._local_assistant
        name = tool_call.get("name")
        args = tool_call.get("args", {})
        if runtime.stop_event.is_set():
            return {"ok": False, "erro": "Sessão encerrada."}
        if not isinstance(args, dict):
            return {"ok": False, "erro": "Argumentos precisam ser um objeto."}
        snapshot = getattr(self, "_pipeline_session_policy", None)
        if snapshot is not None:
            from session_policy import TurnContext
            current = TurnContext(snapshot.session_id,
                                  getattr(assistant, "turn_id", ""),
                                  user_text=getattr(assistant, "user_text", ""),
                                  stopped=runtime.stop_event.is_set())
            decision = snapshot.decide(name, args, current)
            if decision.action == "recusar":
                return {"ok": False, "erro": decision.reason}
        try:
            evolution_names = {item['name'] for item in getattr(self, '_pipeline_evolution_declarations', [])}
            if name in evolution_names:
                from evolution_host import execute as execute_evolution
                return await execute_evolution(self, name, args, dispatch)
            from advanced_tools import execute as execute_advanced
            advanced_names = {item['name'] for item in getattr(self, '_pipeline_advanced_declarations', [])}
            if name in advanced_names:
                if getattr(self, 'model_profile', {}).get('allow_cloud'):
                    return {'ok': False, 'erro': 'Arquivos/plugins privados indisponíveis em modelo remoto.'}
                return await execute_advanced(self, name, args, dispatch)
            from capability_tools import execute as execute_extension
            extension_names = {item['name'] for item in getattr(
                self, '_pipeline_extension_declarations', [])}
            if name in extension_names:
                return await execute_extension(self, name, args, dispatch)
            if assistant and assistant.is_tool(name):
                if name in ("pesquisar_web", "ler_pagina_web"):
                    if getattr(self, '_pipeline_private_data', False):
                        return {'ok': False, 'erro': 'Pesquisa pública bloqueada após leitura privada nesta sessão. Inicie nova sessão local.'}
                    description = assistant.web_confirmation(name, args)
                    # Validate the payload even when the session's explicit
                    # autonomous opt-in dispenses with per-query confirmation.
                    if not policy.get("autonomous", False):
                        if not await self._confirm_pipeline_request(name, args, description):
                            return {"ok": False, "erro": "Pesquisa web não autorizada ou expirada."}
                if runtime.stop_event.is_set():
                    return {"ok": False, "erro": "Sessão encerrada."}
                return await dispatch(assistant.execute, name, args)
            from actions import PERSONAL_ACTIONS, PRIVATE_ACTIONS, GIT_ACTIONS
            if name in PRIVATE_ACTIONS and getattr(self, 'model_profile', {}).get('allow_cloud', False):
                return {"ok": False, "erro": "Recursos pessoais/arquivos/Git exigem modelo local."}
            if name in PERSONAL_ACTIONS and not assistant.memory_enabled:
                return {"ok": False, "erro": "Memória e organização pessoal desativadas nesta sessão."}
            if not policy.get("actions") and not self.actions.read_only(name):
                return {"ok": False, "erro": "Ações locais desativadas."}
            allowed = {item["name"] for item in self._pipeline_action_declarations}
            if name not in allowed:
                return {"ok": False, "erro": "Ferramenta não permitida nesta sessão."}
            if assistant and (assistant.research_started or getattr(self, '_pipeline_private_data', False)) and not self.actions.read_only(name):
                return {"ok": False, "erro": "Alterações bloqueadas em turno com conteúdo web."}
            description = self.actions.describe(name, args)
            if not self.actions.read_only(name):
                if not await self._confirm_pipeline_request(
                        name, args, description, self.actions.focus_sensitive(name)):
                    return {"ok": False, "erro": "Ação não autorizada ou expirada."}
            if runtime.stop_event.is_set():
                return {"ok": False, "erro": "Sessão encerrada."}
            if (name in GIT_ACTIONS - {'git_commit'} or name == 'buscar_arquivo_local' or
                    (name == 'gerar_resumo_diario' and args.get('incluir_git', False))):
                assistant.research_started = True
                self._pipeline_private_data = True
            return await dispatch(self.actions.execute, name, args)
        except Exception as exc:
            return {"ok": False, "erro": str(exc)}

    def _start_pipeline_audio_capture(self):
        """Reuse tested capture: selected mic, resampling, speech + silence VAD."""
        runtime = self._pipeline_runtime
        if getattr(self, '_ptt_mode', False) and not getattr(self, '_ptt_held', False):
            return
        if (not self._pipeline_running or not runtime.ready.is_set() or
                self._pipeline_working or self.recording):
            return
        self.recording = True
        self.voice_state = "preparing"
        options = {'hold_mode': True} if getattr(self, '_ptt_mode', False) else {}
        if hasattr(self, '_audio_explicit_user'):
            self._audio_explicit_user.set() if options else self._audio_explicit_user.clear()
        self._audio_captured_at = time.monotonic()
        self.voice_job = self.voice.record(
            self.audio_preference, silence_seconds=self.silence_seconds.get(), **options)
        self.mic_button.configure(text="Preparando microfone…", state="disabled")

    def send_text_to_pipeline(self, text: str):
        if not self._prepare_interaction():
            return False
        runtime = self._pipeline_runtime
        if self._pipeline_working or runtime is None or not runtime.submit("text", text):
            self.status.set("Pipeline ainda não está pronto ou fila cheia. Inicie o modo local.")
            return False
        self.voice.cancel()
        self.recording = False
        self.voice_job = None
        self._pipeline_working = True
        self._update_pipeline_controls()
        self.status.set("Processando texto no modelo local…")
        return True

    def save_audio_preferences(self):
        """Único gravador de audio.json. Preserva chaves que não conhece; devolve True/False."""
        try:
            target = DATA_DIR / "audio.json"
            temporary = target.with_suffix(".tmp")
            existing = None
            try:
                raw = target.read_bytes()
            except OSError:
                raw = None  # sem arquivo (ou ilegível): nada a preservar nem a copiar
            if raw is not None:
                try:
                    existing = json.loads(raw.decode("utf-8"))
                except ValueError:
                    # JSON estragado: guarda a cópia antes de regravar; se falhar, o OSError cai no return False
                    target.with_name("audio.json.estragado").write_bytes(raw)
            settings = dict(existing) if isinstance(existing, dict) else {}
            known = {"device": self.audio_preference,
                        "output_device": getattr(self, 'output_preference', None),
                        "language": getattr(self, 'language_preference', 'pt-BR'),
                        "tts_backend": getattr(self, 'tts_backend', 'piper'),
                        "voicestudio": getattr(self, 'voicestudio_config', {}),
                        "silence_seconds": self.silence_seconds.get(),
                        "live_voice": self.live_voice,
                        "screen_enabled": self.live_screen_enabled.get(),
                        "actions_enabled": self.local_actions_enabled.get(),
                        "confirmations_enabled": self.action_confirmations_enabled.get(),
                        "wake_word_enabled": self.wake_word_enabled.get(),
                        "memory_enabled": self.memory_enabled.get(),
                        "semantic_enabled": self.semantic_ui_enabled.get(),
                        "resident_enabled": self.resident_enabled.get(),
                        "local_wake_enabled": self.local_wake_enabled.get(),
                        "always_on_top": self.always_on_top.get(),
                        "panel_on_top": self.panel_on_top.get(),
                        "compact_on_top": self.compact_on_top.get(),
                        "compact_mode": self.compact_mode.get(),
                        "vision_scope": self.vision_scope.get(),
                        "vision_scope_v2": True,
                        "motion": self.motion_preference.get() if hasattr(self, "motion_preference") else "sistema",
                        "private_windows": self.private_windows.get(),
                        "autonomous_mode": self.autonomous_mode.get(),
                        "notifications_enabled": self.notifications_enabled.get(),
                        "speak_enabled": self.speak_enabled.get() if hasattr(self, "speak_enabled") else True,
                        "voice_volume": getattr(self, "voice_volume", 1.0),
                        "piper_voice": getattr(self, "piper_voice", ""),
                        "conversation_mode": getattr(self, "default_conversation_mode", "economico")}
            settings.update(known)
            temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
            temporary.replace(target)
            return True
        except OSError:
            return False

    def _apply_audio_selection(self, dialog, preference, live_voice, silence):
        """Aplica a seleção do diálogo Áudio e grava; se a gravação falhar, volta ao valor anterior."""
        previous_device, previous_voice, previous_silence = (
            self.audio_preference, self.live_voice, self.silence_seconds.get())
        self.audio_preference = preference
        self.live_voice = live_voice
        self.silence_seconds.set(round(silence, 1))
        if self.save_audio_preferences():
            return True
        self.audio_preference = previous_device
        self.live_voice = previous_voice
        self.silence_seconds.set(previous_silence)
        messagebox.showerror("Áudio", "Não consegui salvar a seleção.", parent=dialog)
        return False

    def _save_preferences_or_report(self, dialog):
        """Grava as preferências; se falhar, mostra o erro e devolve False (a janela não fecha)."""
        if self.save_audio_preferences():
            return True
        messagebox.showerror(
            "Preferências",
            "Não foi possível salvar as preferências. Confira a pasta de dados e tente de novo.",
            parent=dialog)
        return False

    def _confirm_risky_enable(self, dialog, old, new):
        """Pergunta antes de ligar opções de risco; desligar nunca pergunta. Devolve os valores finais."""
        questions = {
            "screen": "Compartilhar a tela no Gemini Live? Imagens da tela serão enviadas ao Google "
                      "durante a conversa ao vivo.",
            "actions": "Permitir controle local de aplicativos? O assistente poderá abrir programas "
                       "e executar ações no computador quando você pedir.",
            "autonomous": "Ligar a autonomia local? No pipeline local, o assistente poderá pesquisar "
                          "na web sem pedir confirmação a cada vez.",
        }
        final = dict(new)
        for key, question in questions.items():
            if not old.get(key) and new.get(key):
                if not messagebox.askyesno("Configurações", question, parent=dialog):
                    final[key] = False
        return final

    def pause_conversation(self):
        was_speaking = self.waiting_for_speech is not None
        self._ptt_mode = False
        self._ptt_held = False
        self._revoke_local_approvals()
        self.conversation = False
        self.rearm_epoch += 1
        self.waiting_for_speech = None
        if self.request_cancel is not None:
            self.request_cancel.set()
        self.voice.cancel()
        if hasattr(self, "wake"):
            self.wake.stop()
        self.speaker.stop()
        from voicestudio_host import stop_remote
        stop_remote(self)

        runtime = getattr(self, "_pipeline_runtime", None)
        if runtime is not None and self.pipeline_thread is not None and self.pipeline_thread.is_alive():
            self._pipeline_running = False
            runtime.stop()
            # Never join a worker from Tk: shutdown may be waiting for a callback.
            self.set_busy(True)
            self.conversation_button.configure(text="ENCERRANDO…", state="disabled")
            self.status.set("Encerrando pipeline local…")
            return

        if getattr(self, "live_active", False):
            self.live.stop()
            self.conversation_button.configure(text="ENCERRANDO…", state="disabled")
            self.status.set("Encerrando sessão ao vivo e conferindo o consumo…")
            return
        self.voice_job = None
        self.mic_level.set(0)
        if self.recording or was_speaking:
            self.recording = False
            self.voice_state = "idle"
            self.set_busy(False)
            self.mic_button.configure(text="Falar e enviar áudio")
        label = "INICIAR" if hasattr(self, "conversation_mode") else "Iniciar conversa por voz"
        self.conversation_button.configure(text=label, state="disabled" if self.busy else "normal")
        self.status.set("Pausado. Microfone fechado. Um pedido já enviado pode continuar sendo cobrado." if self.request_inflight
                        else "Pausado. Microfone fechado.")
        if hasattr(self, "root"):
            self.root.after(500, self.refresh_wake_listener)

    def schedule_listen(self):
        epoch = self.rearm_epoch
        def resume():
            if self.conversation and epoch == self.rearm_epoch and not self.closed and not self.busy:
                self.begin_mic()
        self.root.after(400, resume)

    def toggle_mic(self):
        if self.recording:
            if self.voice.finish():
                self.voice_state = "processing"
                self.mic_button.configure(state="disabled", text="Preparando envio…")
                self.status.set("Encerrando gravação para enviar o áudio…")
            return
        if self.conversation_mode.get() == CONVERSATION_MODES[2]:
            # A ready local session keeps settings busy but still accepts the mic.
            self.begin_mic()
            return
        if not self.busy:
            self.begin_mic()

    def _ptt_press(self):
        """Ctrl+Espaço alterna: 1º toque começa a gravar, 2º toque encerra e envia."""
        if self.closed or getattr(self, '_ptt_key_down', False):
            return  # repetição automática enquanto a tecla segue pressionada
        self._ptt_key_down = True
        if getattr(self, '_ptt_held', False) and (
                self.recording or getattr(self, 'live_active', False)):
            self._ptt_stop()
            return
        self._ptt_held = True
        self._ptt_started_at = time.monotonic()
        self._ptt_mode = True
        self.conversation = False
        self.rearm_epoch += 1
        self.wake.stop()
        self.speaker.stop()
        from voicestudio_host import stop_remote
        stop_remote(self)
        if getattr(self, 'live_active', False):
            self.live.set_ptt(True, held=True)
            self.status.set('Live: microfone aberto. Aperte Ctrl+Espaço de novo para enviar.')
            return
        if self.conversation_mode.get() == CONVERSATION_MODES[2]:
            if self._pipeline_running:
                runtime = getattr(self, '_pipeline_runtime', None)
                if runtime is not None and getattr(self, '_pipeline_working', False):
                    runtime.interrupt_turn()
                    self._revoke_local_approvals()
                else:
                    self._start_pipeline_audio_capture()
            else:
                self.start_local_pipeline()
            return
        if not self.busy:
            self.begin_mic()
        else:
            self.status.set('Pedido em andamento; PTT não iniciou outra gravação.')

    def _ptt_release(self):
        """Soltar a tecla não envia mais nada; só rearma o próximo toque."""
        self._ptt_key_down = False

    def _ptt_stop(self):
        """Segundo Ctrl+Espaço: encerra a captura e envia o que foi falado."""
        if getattr(self, 'live_active', False):
            self._ptt_held = False
            self.live.set_ptt(True, held=False)
            self.status.set('Live: fala enviada.')
        elif self.recording:
            opening = (self.voice_state != 'listening' and
                       time.monotonic() - getattr(self, '_ptt_started_at', 0) < 4)
            if opening:
                # Parar antes do microfone abrir descartaria a gravação sem aviso.
                self.status.set('Microfone ainda abrindo; aguarde "Ouvindo" e aperte Ctrl+Espaço de novo.')
            elif self.voice.finish():
                self._ptt_held = False
                self.status.set('Ctrl+Espaço de novo; preparando envio da fala capturada.')
            else:
                self.status.set('Microfone ainda abrindo; aperte Ctrl+Espaço de novo em instantes.')

    def begin_mic(self, test=False):
        if not test and self.conversation_mode.get() == CONVERSATION_MODES[2]:
            if self._pipeline_running:
                self._start_pipeline_audio_capture()
            else:
                self.start_local_pipeline()
            return
        if not test:
            try:
                self.connection.validate()
            except UserError as exc:
                self.pause_conversation()
                messagebox.showinfo("Configurar conexão", str(exc))
                return
        self.waiting_for_speech = None
        self.wake.stop()
        self.speaker.stop()
        from voicestudio_host import stop_remote
        stop_remote(self)
        self.recording = True
        self.voice_state = "preparing"
        self.set_busy(True)
        self.mic_button.configure(text="Abrindo microfone…", state="disabled")
        self.status.set("Preparando microfone. Aguarde Ouvindo antes de falar.")
        options = {'hold_mode': True} if getattr(self, '_ptt_mode', False) and not test else {}
        self.voice_job = self.voice.record(self.audio_preference, test=test,
                                          silence_seconds=self.silence_seconds.get(), **options)

    def send(self, audio=None, audio_seconds=0):
        if not self._prepare_interaction():
            return
        prompt = self.prompt.get("1.0", "end").strip()
        if self.conversation_mode.get() == CONVERSATION_MODES[2]:
            if audio is not None:
                self.status.set("Use INICIAR no modo local para capturar sua fala.")
                return
            if not prompt or len(prompt) > 6000:
                messagebox.showinfo("Pergunta", "Digite uma pergunta de até 6.000 caracteres.")
                return
            if self.send_text_to_pipeline(prompt):
                self.prompt.delete("1.0", "end")
                self.append("Você", prompt)
            return
        if self.busy:
            return
        connection = self.connection
        if (not prompt and audio is None) or len(prompt) > 6000:
            messagebox.showinfo("Pergunta", "Digite ou grave uma pergunta de até 6.000 caracteres.")
            return
        try:
            connection.validate()
        except UserError as exc:
            messagebox.showinfo("Configurar conexão", str(exc))
            return
        screenshot, captured_at = self.screenshot, self.capture_time
        history = list(self.history)
        memory_active = self.memory_enabled.get()
        try:
            memory_context = self.memory.context_for_prompt(query=prompt) if memory_active else ""
        except Exception:
            messagebox.showerror("Memória", "Não consegui ler a memória local. Desative a memória "
                                     "ou confira a pasta de dados.")
            return
        try:
            knowledge_context = self.knowledge.context_for_prompt(prompt)
        except Exception:
            messagebox.showerror(
                "Conhecimento local",
                "Não consegui pesquisar os arquivos autorizados. Reindexe as pastas em SISTEMA.")
            return
        from session_policy import SessionPolicy, TurnContext
        import uuid
        profile = dict(getattr(self, "profile", {})) or None
        economic_policy = SessionPolicy.from_declarations(
            self.learning.tool_declarations() if memory_active else [],
            session_id=uuid.uuid4().hex, memory_enabled=memory_active,
            memory_tools=[item["name"] for item in self.learning.tool_declarations()],
            max_calls=2)
        economic_turn = TurnContext(economic_policy.session_id, uuid.uuid4().hex,
                                    user_text=prompt if audio is None else "")
        self.waiting_for_speech = None
        self.request_cancel = threading.Event()
        request_cancel = self.request_cancel
        self.force_speech = audio is not None
        self.request_inflight = True
        self.speaker.stop()
        from voicestudio_host import stop_remote
        stop_remote(self)
        self.set_busy(True)
        self.status.set(f"Consultando {connection.label} e medindo consumo…")
        self.append(assistant_names.user_label(appearance.user_name(self)), (f"[Áudio enviado diretamente · {audio_seconds:.1f}s] " if audio is not None else "")
                    + prompt + (f"\n[Captura: {captured_at}]" if screenshot else ""))
        self.prompt.delete("1.0", "end")
        self.clear_capture()
        def work():
            try:
                context = {}
                answer, seconds, amount = ask("", prompt, history, self.ledger, screenshot, captured_at,
                                              connection=connection, audio=audio, context_out=context,
                                              cancel_event=request_cancel,
                                              memory_context=memory_context,
                                              learning_enabled=memory_active and audio is None,
                                              knowledge_context=knowledge_context, profile=profile,
                                              assistant_name=appearance.assistant_name(self),
                                              user_name=appearance.user_name(self))
                memories_saved = self._queue_economic_learning(
                    context.get("memory_updates"), economic_policy, economic_turn, request_cancel)
                remembered = ("[Resumo do pedido falado] " + context.get("user_summary", "Conteúdo indisponível.")) if audio is not None else prompt
                if audio is not None and prompt:
                    remembered += " [Texto adicional] " + prompt
                self.events.put(("answer", (remembered, answer, seconds, amount,
                                             captured_at, memories_saved)))
            except UserError as exc:
                self.events.put(("error", str(exc)))
            except Exception:
                self.events.put(("error", "Erro interno. O consumo reservado foi preservado. "
                                     "Consulte o painel do provedor antes de repetir. Não há execução automática de ações."))
        threading.Thread(target=work, daemon=True).start()

    def _queue_economic_learning(self, candidates, policy, turn, stop_event):
        """Economic output is untrusted: preflight the whole proposal batch first."""
        from operation_guard import run_guarded
        from dataclasses import replace
        import sqlite3
        if not turn.user_text or stop_event.is_set() or not isinstance(candidates, list):
            return 0
        calls = [{"name": "propor_aprendizado", "args": candidate}
                 for candidate in candidates if isinstance(candidate, dict)]
        if len(calls) != len(candidates):
            return 0
        decision = policy.preflight_batch(calls, replace(turn, stopped=turn.stopped or stop_event.is_set()))
        if not decision.allowed:
            self.events.put(("memory_notice", "Propostas recusadas: " + decision.reason))
            return 0
        count = 0
        for call in calls:
            if stop_event.is_set():
                break
            try:
                result = run_guarded(stop_event.is_set, self.learning.propose_tool,
                                     call["name"], call["args"], turn.user_text,
                                     source="economic", session_id=turn.session_id, turn_id=turn.turn_id)
                if result.get("ok") and result.get("pending"):
                    count += 1
                    if result.get("created"):
                        self.events.put(("node_proposed", result))
            except (MemoryError, sqlite3.Error, ValueError, OSError):
                self.events.put(("memory_notice", "Resposta recebida; não foi possível registrar proposta pendente."))
                break
        return count

    def replay(self):
        if self.last_answer:
            self.pause_conversation()
            if self.conversation_mode.get() == CONVERSATION_MODES[2]:
                self.status.set("No modo local, a voz Piper acompanha a resposta. Reenvie o texto para ouvir novamente.")
            else:
                from voicestudio_host import text_speech
                try:
                    self.waiting_for_speech = (text_speech(self, force=True) or self.speaker).say(self.last_answer)
                except (ValueError, TypeError) as exc:
                    self.speech_status.set(str(exc))

    def new_chat(self):
        if self.busy:
            return
        self.pause_conversation()
        self.history.clear()
        if hasattr(self, '_central_messages'):
            self._central_messages.clear()
            self._central_message_count = 0
        self.last_answer = ""
        self.clear_capture()
        self.chat.configure(state="normal")
        self.chat.delete("1.0", "end")
        self.chat.configure(state="disabled")
        self.status.set("Nova conversa. O registro de consumo foi mantido.")

    def poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "night_study":
                    # Dialog snapshots own status; terminal service events own notices.
                    continue
                if kind == "voice_event":
                    job, kind, value = value
                    if job != self.voice_job or not self.recording:
                        continue
                if kind == "live_event":
                    job, live_kind, value = value
                    if job != self.live_job:
                        if live_kind == "action_request":
                            value.decide(False)
                        continue
                    if live_kind == "output_level":
                        self._central_signals.output(value)
                    elif live_kind == "level":
                        self.mic_level.set(value)
                    elif live_kind == "state":
                        self.status.set(value)
                    elif live_kind == "speaking":
                        self.speech_status.set(f"{self.live_voice} está falando; fale para interromper.")
                    elif live_kind == 'external_speech':
                        if value.get('status') == 'error':
                            self.speech_status.set('OmniVoice: saída não iniciada; texto preservado.')
                        elif value.get('status') == 'queued':
                            self.speech_status.set('Texto Live pronto; aguardando geração OmniVoice local…')
                    elif live_kind == "listening":
                        voice_label = 'OmniVoice · saída externa' if getattr(job, 'external_speech', None) else self.live_voice
                        self.speech_status.set(f"{voice_label} · ouvindo em português brasileiro")
                        self.status.set("Ao vivo. Pode continuar falando.")
                    elif live_kind == "interrupted":
                        self.speech_status.set(value)
                        self.status.set(f"Você interrompeu {appearance.assistant_name(self)}; continue falando.")
                    elif live_kind == "turn_unspoken":
                        self._live_turn_unspoken = True
                    elif live_kind == "turn":
                        self.last_answer = value
                        try:
                            self.append(f"{appearance.assistant_name(self)} ao vivo", value)
                        finally:
                            self._live_turn_unspoken = False
                        self._completion_notice("live:" + str(__import__("time").monotonic_ns()), "Resposta ao vivo pronta")
                    elif live_kind == "vision":
                        if value == 1:
                            self.status.set("Ao vivo · visão da tela ativa · pode continuar falando.")
                    elif live_kind == "detail_sent":
                        self.status.set(value)
                    elif live_kind == "vision_error":
                        self.append("Aviso da visão", value)
                    elif live_kind in ("vision_paused", "vision_resumed"):
                        self.status.set(value)
                    elif live_kind == "budget":
                        self.update_usage()
                    elif live_kind == "action_request":
                        import time
                        if (value.done.is_set() or not self.live_active or
                                time.monotonic() >= getattr(value, "expires_at", float("inf"))):
                            value.decide(False)
                            continue
                        prompt = value.description
                        if value.focus_sensitive:
                            prompt += ("\n\nDepois de confirmar, você terá 3 segundos para "
                                       "selecionar a janela de destino.")
                        approved = messagebox.askyesno(
                            f"{appearance.assistant_name(self)} — confirmar ação local", prompt + "\n\nExecutar?",
                            parent=self.root)
                        value.decide(approved)
                        self.status.set("Ação autorizada; executando…" if approved
                                        else "Ação local cancelada por você.")
                    elif live_kind == "action_auto":
                        self.status.set("Executando sem confirmação: " + value)
                    elif live_kind == "action_result":
                        if not value.get("ok"):
                            self.append("Ação local", value.get("erro", "A ação não foi executada."))
                    elif live_kind == "learning_pending":
                        self.append("Aprendizado pendente", value.get("summary", "Proposta aguarda revisão.") if isinstance(value, dict) else str(value))
                        self._node_notice(value)
                    elif live_kind == "user_transcript":
                        self.append("Você (transcrição Live)", value)
                    elif live_kind == "memory_saved":
                        self.append("Memória", value)
                        self.status.set(value)
                    elif live_kind == "memory_error":
                        self.append("Aviso da memória", value)
                    elif live_kind == "knowledge_error":
                        self.append("Aviso do conhecimento", value)
                    elif live_kind == "plan":
                        steps = "\n".join(
                            f"{index}. {step}" for index, step in enumerate(
                                value["passos"], 1))
                        self.append("Plano local", value["objetivo"] + "\n" + steps)
                    elif live_kind == "error":
                        self.append("Aviso do modo ao vivo", value)
                        self.status.set("Encerrando a sessão após uma falha.")
                    elif live_kind == "stopped":
                        self.live_active = False
                        self.live_job = None
                        self._live_turn_unspoken = False  # o "turn" que vinha depois do aviso pode ter sido descartado
                        self.mic_level.set(0)
                        self.mic_button.configure(text="Falar e enviar áudio")
                        self.set_busy(False)
                        self.conversation_button.configure(text="INICIAR", state="normal")
                        if value["amount"] is not None:
                            fee = f"US$ {value['amount']:.6f}"
                        elif value["reserved"]:
                            fee = (f"reserva de US$ {value['reserved_amount']:.2f} mantida; "
                                   "custo não confirmado")
                        else:
                            fee = "nenhum áudio enviado"
                        if value["budget_ended"]:
                            prefix = "Sessão encerrada ao atingir o teto mensal local"
                        elif value["error"]:
                            prefix = "Sessão ao vivo encerrada após o aviso"
                        else:
                            prefix = "Sessão ao vivo encerrada"
                        learned = (f" · {value['memories_saved']} proposta(s) pendente(s) de revisão"
                                   if value.get("memories_saved") else "")
                        self.status.set(f"{prefix} · {value['seconds']:.1f}s · {fee}{learned}")
                        self.speech_status.set(f"Voz econômica: Antônio · voz natural ao vivo: {self.live_voice}")
                        self.update_usage()
                        self.root.after(500, self.refresh_wake_listener)
                    continue
                if kind == "answer":
                    self.request_inflight = False
                    prompt, answer, seconds, amount, captured_at, memories_saved = value
                    note = f" [Havia captura em {captured_at}; imagem não reenviada.]" if captured_at else ""
                    self.history.append((prompt + note, answer))
                    self.history = self.history[-4:]
                    self.last_answer = answer
                    self.append(appearance.assistant_name(self), answer)
                    self._completion_notice("economic:" + str(__import__("time").monotonic_ns()), "Resposta pronta")
                    fee = f"US$ {amount:.6f}" if amount is not None else "reserva mantida, custo não confirmado"
                    learned = (f" · {memories_saved} proposta(s) pendente(s) de revisão"
                               if memories_saved else "")
                    self.status.set(f"Resposta em {seconds:.1f}s · {fee}{learned}")
                    self.set_busy(False)
                    if not self.request_cancel.is_set() and (self.speak_enabled.get() or self.force_speech):
                        from voicestudio_host import text_speech
                        try:
                            output = text_speech(self, force=self.force_speech) or self.speaker
                            self.waiting_for_speech = output.say(answer)
                        except (ValueError, TypeError) as exc:
                            self.waiting_for_speech = None
                            self.speech_status.set(str(exc))
                            if self.conversation:
                                self.pause_conversation()
                        if self.conversation:
                            self.set_busy(True)
                    elif self.conversation:
                        self.schedule_listen()
                    self.update_usage()
                    self.root.after(500, self.refresh_wake_listener)
                elif kind == "node_proposed":
                    self._node_notice(value)
                elif kind == "error":
                    self.request_inflight = False
                    self.append("Aviso", value)
                    self.set_busy(False)
                    self.pause_conversation()
                    self.status.set("Pedido não concluído; conversa pausada. Veja o aviso acima.")
                    self.update_usage()
                elif kind in ("voice_audio", "voice_error", "voice_test_done"):
                    self.recording = False
                    self.voice_job = None
                    self.voice_state = "idle"
                    self.mic_level.set(0)
                    self.set_busy(False)
                    self.mic_button.configure(text="Falar e enviar áudio")
                    if kind == "voice_audio":
                        wav, seconds = value
                        if self._pipeline_running:
                            self._pipeline_working = True
                            if not self._pipeline_runtime.submit("audio", wav):
                                self.append("Aviso local", "Pipeline não está pronto para receber áudio.")
                                self.pause_conversation()
                            else:
                                self._update_pipeline_controls()
                                self.status.set("Transcrevendo fala localmente…")
                        else:
                            self.send(audio=wav, audio_seconds=seconds)
                    else:
                        if self._pipeline_running:
                            # A microphone failure must not disable local text input.
                            self._pipeline_working = False
                            self._update_pipeline_controls()
                            self.append("Aviso do microfone local", value)
                        else:
                            self.pause_conversation()
                        self.status.set(value)
                elif kind == "voice_state":
                    self.voice_state, message = value
                    self.status.set(message)
                    listening = self.voice_state == "listening"
                    self.mic_button.configure(text="Encerrar e enviar" if listening else "Preparando áudio…",
                                              state="normal" if listening else "disabled")
                elif kind == "voice_level":
                    self.mic_level.set(value)
                elif kind == "central_speech":
                    generation, active = value
                    if generation == getattr(self.speaker, 'generation', None):
                        self._central_signals.playback('speaker', active)
                elif kind == 'selected_speech_event':
                    source, token, event_kind, event_value = value
                    if (source is not getattr(self, '_selected_speech', None)
                            or token != source.generation):
                        continue
                    if event_kind == 'speech_status':
                        self.speech_status.set(event_value)
                    elif event_kind == 'speech_done' and token == self.waiting_for_speech:
                        self.waiting_for_speech = None
                        self.set_busy(False)
                        if self.conversation and event_value[1]:
                            self.schedule_listen()
                        elif self.conversation:
                            self.pause_conversation()
                            self.status.set('Conversa pausada: OmniVoice não concluiu a saída. Texto preservado.')
                elif kind == "speech_status":
                    self.speech_status.set(value)
                elif kind == "speech_done":
                    token, success = value
                    if token == self.waiting_for_speech:
                        self.waiting_for_speech = None
                        self.set_busy(False)
                        if self.conversation and success:
                            self.schedule_listen()
                        elif self.conversation:
                            self.pause_conversation()
                            self.status.set("Conversa pausada: a saída de voz falhou. Teste a voz em Configurações › Voz e áudio.")
                elif kind == "job_completed":
                    self._completion_notice("job:" + value.id,
                        "Tarefa local concluída" if value.status == "passed" else "Tarefa local não concluída",
                        success=value.status == "passed")
                elif kind == "memory_notice":
                    self.append("Aviso da memória", value)
                elif kind == "ptt_down":
                    self._ptt_press()
                elif kind == "ptt_up":
                    self._ptt_release()
                elif kind == "hotkey":
                    self.activate_voice()
                elif kind == "hotkey_vision":
                    self.show_live_detail()
                elif kind == "hotkey_error":
                    self.append("Aviso do sistema", value)
                elif kind == "system_notice":
                    self.append("Aviso do sistema", value)
                elif kind == "wake_detected":
                    self.status.set(
                        f"Palavra “{self._wake_word_name()}” reconhecida localmente ({value:.0%}).")
                    self.activate_voice()
                elif kind == "wake_state":
                    self.status.set(value)
                elif kind == "wake_training":
                    self._wake_last_message = value
                    self.status.set(value)
                elif kind == "wake_trained":
                    self._wake_last_message = value
                    self.status.set(value)
                    self.local_wake_enabled.set(True)
                    self.save_audio_preferences()
                    self.root.after(500, self.refresh_wake_listener)
                elif kind == "wake_error":
                    self._wake_last_message = value
                    self.append("Aviso da ativação local", value)
                    self.status.set(value)
                    # A escuta anterior volta, mas não quando é a própria escuta que falha
                    # (laço de religar a cada 500 ms com microfone quebrado).
                    if value != _WAKE_LISTENER_ERROR:
                        self.root.after(500, self.refresh_wake_listener)
                elif kind == "knowledge_progress":
                    self.status.set(value)
                elif kind == "knowledge_indexed":
                    self.status.set(
                        f"Conhecimento atualizado: {value['files']} arquivo(s) · "
                        f"{value['indexed']} alterado(s) · {value['skipped']} ignorado(s).")
                elif kind == "knowledge_error":
                    self.append("Aviso do conhecimento", value)
                elif kind in ("status", "notice"):
                    self.status.set(value)
        except queue.Empty:
            pass
        
        self._poll_pipeline()
        from central_web_host import tick as tick_central
        tick_central(self)
        creative = getattr(self, "creative_tasks", None)
        if creative is not None:
            for receipt in creative.drain_events():
                success = receipt.get("status") == "succeeded"
                self._completion_notice("creative:" + receipt["job_id"],
                    "Tarefa criativa concluída" if success else "Tarefa criativa não concluída", success=success)
                artifacts = receipt.get("artifacts", [])
                paths = "\n".join(item["path"] for item in artifacts)
                self.append("Entrega de especialista",
                    receipt["job_id"] + " · " + receipt["status"] + ("\n" + paths if paths else ""))
        specialists = getattr(self, 'specialist_agents', None)
        if specialists is not None:
            for receipt in specialists.drain_events():
                success = receipt.get('status') == 'succeeded'
                self._completion_notice('agent:' + receipt['id'],
                    'Rascunho do especialista pronto' if success else 'Especialista não concluiu', success=success)
                self.append('Especialista IA local', receipt['id'] + ' · ' + receipt['status'] + '\n' +
                    '\n'.join(item['path'] for item in receipt.get('artifacts', [])))
        night = getattr(self, 'night_study', None)
        if night is not None:
            from night_study_host import drain
            drain(self)
        if not self.closed:
            self.root.after(100, self.poll)

    def _update_pipeline_controls(self):
        self.set_busy(True)  # freeze mode/settings while providers own the session
        ready = self._pipeline_runtime.ready.is_set()
        self.send_button.configure(state="normal" if ready and not self._pipeline_working else "disabled")
        self.conversation_button.configure(text="ENCERRAR PIPELINE", state="normal")
        if not self.recording:
            self.mic_button.configure(text="Falar no pipeline local",
                                      state="normal" if ready and not self._pipeline_working else "disabled")

    def _submit_pipeline_startup(self):
        pending = getattr(self, '_pipeline_startup', None)
        self._pipeline_startup = None
        if not pending or pending[0] is not self._pipeline_runtime or not self._pipeline_running:
            return False
        if self._pipeline_runtime.submit('text', pending[1]):
            self.append('Você', pending[1])
            return True
        self.status.set('Rotina não enviada; tente novamente quando o modelo estiver pronto.')
        return False

    def _poll_pipeline(self):
        try:
            while True:
                kind, value = self._pipeline_result_queue.get_nowait()
                if kind == "ready":
                    if self._pipeline_running:
                        self._update_pipeline_controls()
                        self.status.set("Modelo local pronto. Digite ou fale após Ouvindo.")
                        if not self._submit_pipeline_startup():
                            self._start_pipeline_audio_capture()
                elif kind == "working":
                    self._pipeline_working = True
                    self._update_pipeline_controls()
                elif kind == 'stage':
                    source_runtime, value = value
                    if not self._pipeline_running or source_runtime is not self._pipeline_runtime:
                        continue
                    stage, state = value.get('stage'), value.get('status')
                    if stage == 'generation' and state == 'started':
                        self.status.set('Gerando texto com o modelo selecionado… A voz ainda não começou.')
                    elif stage == 'generation' and state == 'completed':
                        self.status.set(f"Texto gerado em {value.get('elapsed_ms', 0)/1000:.1f}s; preparando resposta…")
                    elif stage == 'synthesis' and state == 'started':
                        self.status.set('Texto pronto. Gerando áudio no motor selecionado… Use Pausar para cancelar a espera.')
                    elif stage == 'synthesis' and state == 'first_audio':
                        self.speech_status.set(f"Primeiro áudio em {value.get('elapsed_ms', 0)/1000:.1f}s de síntese.")
                    elif stage == 'synthesis' and state == 'failed':
                        self.speech_status.set('Áudio não concluído; texto preservado. VoiceStudio pode continuar processando após cancelamento.')
                elif kind == "response":
                    if value.text:
                        if value.role == 'model' and getattr(value, 'meta', {}).get('acknowledgement'):
                            self.append(f"{appearance.assistant_name(self)} — recebido", value.text)
                        elif value.role == "model":
                            self.last_answer = value.text
                            self.append(f"{appearance.assistant_name(self)} local", value.text)
                            self._completion_notice("local:" + str(__import__("time").monotonic_ns()), "Resposta local pronta")
                        elif value.role == "user":
                            self.append("Você (transcrição local)", value.text)
                elif kind == "action_request":
                    import time
                    if (not self._pipeline_running or value.done.is_set() or
                            time.monotonic() >= getattr(value, "expires_at", float("inf"))):
                        value.decide(False)
                        continue
                    prompt = value.description
                    if value.focus_sensitive:
                        prompt += "\n\nApós confirmar, você terá 3 segundos para selecionar a janela."
                    value.decide(messagebox.askyesno(
                        f"{appearance.assistant_name(self)} — confirmar ação local", prompt + "\n\nExecutar?", parent=self.root))
                elif kind in ("learning_pending", "learning_approved"):
                    self._node_notice(value)
                    title = "Memória ativa — aprovação automática" if kind == "learning_approved" else "Aprendizado pendente"
                    self.append(title, value.get("summary", "Consulte MEMÓRIA → Memórias/Pendentes."))
                    workspace = getattr(self, "workspace", None)
                    if workspace is not None:
                        workspace.refresh_nodes()
                elif kind == "turn_done":
                    self._pipeline_working = False
                    if self._pipeline_running:
                        self._update_pipeline_controls()
                        self.status.set("Turno local concluído. Pode digitar ou aguardar o microfone.")
                        runtime = self._pipeline_runtime
                        def resume(runtime=runtime):
                            if self._pipeline_runtime is runtime and self._pipeline_running:
                                self._start_pipeline_audio_capture()
                        self.root.after(400, resume)
                elif kind == "error":
                    self.append("Erro do pipeline", value)
                    self.status.set("Pipeline local falhou; veja o erro acima.")
                elif kind == "stopped":
                    self._pipeline_running = False
                    self._pipeline_working = False
                    self.voice.cancel()
                    self.voice_job = None
                    self.recording = False
                    self.voice_state = "idle"
                    self.mic_level.set(0)
                    self.set_busy(False)
                    self.conversation_button.configure(text="INICIAR", state="normal")
                    self.mic_button.configure(text="Falar no pipeline local")
        except queue.Empty:
            pass

    def _play_wav_bytes(self, wav_bytes: bytes, stop_event, text=''):
        """Selected-output playback on worker; no MCI/default-device fallback."""
        from device_audio import play_wav
        if stop_event.is_set():
            return
        policy = getattr(self, '_voice_session', None)
        # Text is the exact synthesized chunk, never the whole generated answer.
        playback_id = None
        signals = getattr(self, '_central_signals', None)
        signal_key = 'wav:' + str(id(wav_bytes))
        def started():
            nonlocal playback_id
            if signals is not None:
                signals.playback(signal_key, True)
            if policy is not None and text:
                playback_id = policy.playback_started(text)
        try:
            return play_wav(wav_bytes, getattr(self, 'output_preference', None), stop_event,
                            on_started=started, gain=getattr(self, 'voice_volume', 1.0),
                            on_level=signals.output if signals is not None else None)
        finally:
            if signals is not None:
                signals.playback(signal_key, False)
            if policy is not None and playback_id is not None:
                policy.playback_finished(playback_id)

    def close(self):
        if self.closed:
            return
        if self.request_inflight:
            if not messagebox.askyesno("Pedido em andamento", "A geração já enviada pode continuar sendo cobrada. "
                                       "A reserva ficará registrada. Fechar mesmo assim?"):
                self.exiting = False
                return
        self.save_audio_preferences()
        self.closed = True
        from compact_popup import dismiss as dismiss_notice
        dismiss_notice(self)
        from central_web_host import close as close_central
        close_central(self)
        if hasattr(self, "workspace"):
            self.workspace.close()
        if hasattr(self, "jobs"):
            self.jobs.close()
        # A failed extension shutdown must not strand voice/runtime/Tk cleanup.
        # Keep failure observable; service close already requests cancellation.
        self.shutdown_errors = []
        self._revoke_local_approvals()
        try:
            from night_study_host import close as close_night_study
            close_night_study(self)
        except Exception as exc:
            self.shutdown_errors.append(f"night_study: {type(exc).__name__}: {exc}")
        for service_name in ("creative_tasks", "specialist_agents", "undo_journal"):
            service = getattr(self, service_name, None)
            if service is not None:
                try:
                    service.close()
                except Exception as exc:
                    self.shutdown_errors.append(f"{service_name}: {type(exc).__name__}: {exc}")
        if self.shutdown_errors:
            import sys
            print("Jarvis shutdown: " + "; ".join(self.shutdown_errors), file=sys.stderr)
        self.conversation = False
        if self.request_cancel is not None:
            self.request_cancel.set()
        self.voice.cancel()
        if self._pipeline_runtime is not None:
            self._pipeline_runtime.stop()
        self.wake.stop()
        self.live.stop()
        self.speaker.stop()
        from voicestudio_host import stop_remote
        stop_remote(self, close=True)
        self.hotkey.stop()
        if self.tray is not None:
            self.tray.stop()
        # This App owns the root/interpreter and all its dialogs. Cancel every
        # queued Tcl callback before destroying its registered Python commands;
        # a closed flag inside poll is too late when the command no longer exists.
        for callback_id in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            # Timers may belong to a child dialog. Root.after_cancel deletes
            # their Tcl command but cannot remove it from the child's command
            # registry, so child.destroy would delete it twice. Cancel delivery
            # here; each owning widget deletes its commands during destroy.
            self.root.tk.call("after", "cancel", callback_id)
        self.root.destroy()


def main():
    if os.name == "nt":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    root.withdraw()  # Never map the retired Tk panel during startup.
    try:
        app = App(root)
        root.after_idle(app.start_interface)
    except Exception as exc:
        import traceback
        error_msg = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
        messagebox.showerror("Assistente", f"Erro ao iniciar: {error_msg}\n\n"
                             f"Confira a pasta {DATA_DIR} e tente novamente.")
        root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
