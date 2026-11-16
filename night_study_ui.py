"""Human-only controls for the host-owned, local night study service.

The dialog contains no model, indexing, scheduler, network or worker logic.
Snapshots are plain host data; every mutation is an explicit button callback on
Tk's owner thread. Closing the window never stops or otherwise owns the service.
"""
from __future__ import annotations

import re
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from night_study import StudyConfig, parse_web_topics


# Fonte única da verdade: padrões e limites vêm do StudyConfig (antes eram cópias que já
# divergiam: janela 02–04h/30 min/4 propostas aqui versus 02–05h/45 min/12 no motor).
_FIELDS = ("enabled", "start", "end", "max_minutes", "max_documents", "max_pending", "max_db_mb")
_WEB_FIELDS = ("web_enabled", "web_topics")
DEFAULT_CONFIG = {key: getattr(StudyConfig(), key) for key in _FIELDS + _WEB_FIELDS}
NUMERIC_BOUNDS = {key: StudyConfig._LIMITS[key] for key in _FIELDS[3:]}
POLL_MS = 1000
_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d\Z")


def _plain_text(value, limit=2000):
    """Render only bounded plain data, never exception or object reprs."""
    return value[:limit] if isinstance(value, str) else ""


def _result(value):
    """Accept exactly the host's (bool, message) two-value result contract."""
    if isinstance(value, tuple) and len(value) == 2 and type(value[0]) is bool:
        return value[0], _plain_text(value[1])
    return False, "O host retornou uma resposta inválida; nenhuma alteração foi presumida."


_SESSION_STATUS = {"completed": "concluída", "cancelled": "interrompida", "failed": "falhou"}


def _session_line(session):
    """Uma linha com a última sessão persistida (sobrevive a reiniciar o Jarvis)."""
    if not isinstance(session, dict) or session.get("status") not in _SESSION_STATUS:
        return ""
    counts = [f"{session[key]} {label}" for key, label in (
        ("documents", "documentos"), ("proposals", "propostas"), ("skipped", "ignorados"))
        if type(session.get(key)) is int]
    return "Última sessão: " + " · ".join([_SESSION_STATUS[session["status"]], *counts])


def validate_night_study_config(values):
    """Return a new seven-field config, or raise ValueError before host I/O."""
    if not isinstance(values, dict) or set(values) != set(DEFAULT_CONFIG):
        raise ValueError("Configuração incompleta ou com campos desconhecidos.")
    config = {"enabled": values["enabled"] is True}
    for key in ("start", "end"):
        value = values[key]
        if not isinstance(value, str) or not _TIME.fullmatch(value):
            raise ValueError(f"{key}: use um horário válido no formato HH:MM (00:00–23:59).")
        config[key] = value
    if config["start"] == config["end"]:
        raise ValueError("Início e fim devem ser diferentes; uma janela de 24 horas não é permitida.")
    for key, (minimum, maximum) in NUMERIC_BOUNDS.items():
        value = values[key]
        if isinstance(value, str):
            if not re.fullmatch(r"[0-9]+", value):
                raise ValueError(f"{key}: informe um número inteiro entre {minimum} e {maximum}.")
            value = int(value)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{key}: informe um número inteiro entre {minimum} e {maximum}.")
        config[key] = value
    config["web_enabled"] = values["web_enabled"] is True
    try:
        topics = parse_web_topics(values["web_topics"])
    except ValueError as exc:
        raise ValueError(f"Tópicos da web: {exc}") from None
    if config["web_enabled"] and not topics:
        raise ValueError("Estudo na web ligado: informe ao menos um tópico ou URL HTTPS.")
    config["web_topics"] = "\n".join(topics)
    return config


class NightStudyDialog:
    """One short-lived Tk view; the App and its service outlive this object."""

    def __init__(self, app, owner=None):
        self.app = app
        self.closed = False
        self.busy = False
        self._config_loaded = False
        self._running = False
        from app_panels import _window
        self.dialog, frame = _window(app, "Estudo noturno · local e sob revisão humana", "880x840")
        app._night_study_dialog = self.dialog
        self.dialog._night_study_controller = self
        footer = self.dialog._jarvis_footer
        self.vars = {
            "enabled": tk.BooleanVar(master=self.dialog, value=False),
            "web_enabled": tk.BooleanVar(master=self.dialog, value=False),
            "start": tk.StringVar(master=self.dialog, value=DEFAULT_CONFIG["start"]),
            "end": tk.StringVar(master=self.dialog, value=DEFAULT_CONFIG["end"]),
        }
        for key, value in DEFAULT_CONFIG.items():
            if key not in self.vars and key != "web_topics":
                self.vars[key] = tk.StringVar(master=self.dialog, value=str(value))
        self.buttons = {}
        self.spinboxes = {}

        ttk.Label(frame, text="ESTUDO LOCAL · DESATIVADO POR PADRÃO",
                  style="Jarvis.Title.TLabel").pack(anchor="w")
        ttk.Label(frame, text=(
            "Fontes: o índice local da KnowledgeBase já autorizado por você e, SÓ se você ligar "
            "a opção da internet abaixo, páginas HTTPS dos tópicos/URLs que você listar. "
            "O modelo é sempre local; não há nuvem, ferramentas, ações nem leitura de outros dados. "
            "O estudo apenas propõe aprendizados: toda proposta fica pendente de revisão humana; "
            "nada é aprovado automaticamente. Ao terminar, o modelo local é descarregado."),
            wraplength=760, justify="left").pack(fill="x", pady=(8, 12))
        ttk.Checkbutton(frame, text="Habilitar agendamento local (opt-in)",
                        variable=self.vars["enabled"]).pack(anchor="w", pady=(0, 10))

        schedule = ttk.Frame(frame)
        schedule.pack(fill="x", pady=4)
        for column, (key, label) in enumerate((("start", "Início (HH:MM)"),
                                               ("end", "Fim (HH:MM)"))):
            ttk.Label(schedule, text=label).grid(row=0, column=column * 2, sticky="w", padx=(0, 6))
            ttk.Spinbox(schedule, from_=0, to=23, increment=1, wrap=True, width=6,
                        textvariable=self.vars[key], format="%02.0f").grid(
                            row=0, column=column * 2 + 1, sticky="w", padx=(0, 22))
        ttk.Label(schedule, text="A janela pode cruzar a meia-noite; início e fim iguais são proibidos.",
                  wraplength=460, justify="left").grid(row=1, column=0, columnspan=4,
                                                       sticky="w", pady=(5, 8))

        limits = ttk.LabelFrame(frame, text="Limites por execução", padding=10)
        limits.pack(fill="x", pady=8)
        labels = {
            "max_minutes": "Duração máxima (minutos)",
            "max_documents": "Documentos máximos",
            "max_pending": "Máx. de propostas aguardando revisão",
            "max_db_mb": "Crescimento máximo do banco (MB)",
        }
        for row, key in enumerate(NUMERIC_BOUNDS):
            minimum, maximum = NUMERIC_BOUNDS[key]
            ttk.Label(limits, text=labels[key]).grid(row=row, column=0, sticky="w", pady=3)
            spinbox = ttk.Spinbox(limits, from_=minimum, to=maximum, width=8,
                                  textvariable=self.vars[key])
            spinbox.grid(row=row, column=1, sticky="w", padx=(12, 8), pady=3)
            self.spinboxes[key] = spinbox
            ttk.Label(limits, text=f"{minimum}–{maximum}").grid(row=row, column=2,
                                                                 sticky="w", pady=3)
        limits.columnconfigure(0, weight=1)

        web = ttk.LabelFrame(frame, text="Estudar também na internet (opt-in)", padding=10)
        web.pack(fill="x", pady=8)
        ttk.Checkbutton(web, text="Permitir leitura de páginas da web neste estudo",
                        variable=self.vars["web_enabled"]).pack(anchor="w")
        ttk.Label(web, text=("Uma linha por tópico de busca (ex.: novidades do Ollama) ou URL https:// "
                             "direta. Até 6 linhas; 1 página por tópico, só HTTPS público, com limite "
                             "de 24 requisições por dia. Textos baixados são tratados como não confiáveis."),
                  wraplength=740, justify="left").pack(anchor="w", pady=(4, 4))
        self.topics_text = tk.Text(web, height=5, width=80, wrap="word")
        self.topics_text.pack(fill="x")

        self.status = ttk.Label(frame, text="", wraplength=760, justify="left")
        self.status.pack(fill="x", pady=(12, 4))
        self.latest = ttk.Label(frame, text="", wraplength=760, justify="left")
        self.latest.pack(fill="x", pady=4)
        self.notice = ttk.Label(frame, text="", wraplength=760, justify="left")
        self.notice.pack(fill="x", pady=8)

        for key, label, command in (
            ("save", "Salvar", self.save),
            ("start", "Estudar agora", self.study_now),
            ("stop", "Parar", self.stop),
            ("review", "Revisar propostas", self.review),
        ):
            self.buttons[key] = ttk.Button(footer, text=label, command=command)
            self.buttons[key].pack(side="left", padx=(0, 8))
        ttk.Button(footer, text="Fechar", command=self.dialog.destroy).pack(side="right")
        self.dialog.bind("<Destroy>", self._destroyed, add="+")
        from dialog_focus import activate_child
        focus_root = owner if owner is not None else app.root
        activate_child(self.dialog, focus_root)
        self.refresh()

    def _destroyed(self, event):
        if event.widget is not self.dialog:
            return
        self.closed = True
        # _window cancels all owned after callbacks. Deliberately no stop call.
        if getattr(self.app, "_night_study_dialog", None) is self.dialog:
            self.app._night_study_dialog = None
        if getattr(self.dialog, "_night_study_controller", None) is self:
            self.dialog._night_study_controller = None
        self.vars.clear()
        self.spinboxes.clear()
        self.buttons.clear()

    def _snapshot(self):
        raw = self.app.night_study_snapshot()
        if not isinstance(raw, dict):
            raise ValueError("snapshot inválido")
        config = raw.get("config")
        status = raw.get("status")
        latest = raw.get("latest")
        return (
            dict(config) if isinstance(config, dict) else {},
            dict(status) if isinstance(status, dict) else {},
            dict(latest) if isinstance(latest, dict) else {},
        )

    def refresh(self):
        """Synchronously obtain plain data, then render on this same Tk thread."""
        if self.closed:
            return
        try:
            config, status, latest = self._snapshot()
            if not self._config_loaded:
                merged = dict(DEFAULT_CONFIG)
                # Ignore unknown/malformed host fields; defaults stay safe.
                if type(config.get("enabled")) is bool:
                    merged["enabled"] = config["enabled"]
                if type(config.get("web_enabled")) is bool:
                    merged["web_enabled"] = config["web_enabled"]
                if isinstance(config.get("web_topics"), str):
                    merged["web_topics"] = config["web_topics"]
                for key in ("start", "end"):
                    value = config.get(key)
                    if isinstance(value, str):
                        merged[key] = value
                for key, (minimum, maximum) in NUMERIC_BOUNDS.items():
                    value = config.get(key)
                    if type(value) is int and minimum <= value <= maximum:
                        merged[key] = value
                for key, variable in self.vars.items():
                    variable.set(merged[key])
                self.topics_text.delete("1.0", "end")
                self.topics_text.insert("1.0", merged["web_topics"])
                self._config_loaded = True
            self._running = status.get("running") is True
            state = "Em execução" if self._running else "Parado"
            message = _plain_text(status.get("message"), 800)
            self.status.configure(text=f"Status: {state}" + (f"\n{message}" if message else ""))
            summary = _plain_text(latest.get("summary"), 1600)
            line = _session_line(latest.get("session"))
            self.latest.configure(text=(line + "\n" if line else "") + "Último resumo:\n"
                                  + (summary or "Nenhum estudo concluído."))
        except Exception:
            self.status.configure(text="Status indisponível; nenhuma operação foi iniciada.")
            self.latest.configure(text="Último resumo indisponível.")
        finally:
            self.busy = False
            if not self.closed:
                self._sync_controls()
                self.dialog._jarvis_after(POLL_MS, self.refresh)

    def _sync_controls(self):
        for key in ("save", "start", "stop"):
            disabled = self.busy or (key == "start" and self._running)
            self.buttons[key].configure(state="disabled" if disabled else "normal")

    def _values(self):
        values = {key: variable.get() for key, variable in self.vars.items()}
        values["web_topics"] = self.topics_text.get("1.0", "end-1c")
        return values

    def _set_notice(self, text):
        if not self.closed:
            self.notice.configure(text=_plain_text(text, 1200))

    def _failure(self, title, message):
        if not self.closed:
            messagebox.showerror(title, message or "O host não concluiu a operação.",
                                 parent=self.dialog)

    def save(self):
        if self.closed or self.busy:
            return False
        try:
            config = validate_night_study_config(self._values())
        except ValueError as exc:
            self._failure("Configuração inválida", str(exc))
            return False
        self.busy = True
        self._sync_controls()
        try:
            ok, message = _result(self.app.apply_night_study_config(dict(config)))
            if not ok:
                # Never destroy, reset edits, or report success on host failure.
                self._failure("Configuração não salva", message)
                return False
            self._set_notice(message or "Configuração salva; nenhum estudo foi iniciado.")
            return True
        except Exception:
            self._failure("Configuração não salva",
                          "O host não concluiu a operação. O diálogo e seus valores foram mantidos.")
            return False
        finally:
            self.busy = False
            if not self.closed:
                self._sync_controls()

    def _operation(self, callback, title, *, reject_running=False):
        if self.closed or self.busy or (reject_running and self._running):
            return False
        self.busy = True
        self._sync_controls()
        try:
            ok, message = _result(callback())
            if not ok:
                self._failure(title, message)
                return False
            self._set_notice(message)
            self.refresh()
            return True
        except Exception:
            self._failure(title, "O host não concluiu a operação; nenhum sucesso foi presumido.")
            return False
        finally:
            self.busy = False
            if not self.closed:
                self._sync_controls()

    def study_now(self):
        # Intentionally no implicit save/apply: the exact saved host config runs.
        return self._operation(lambda: self.app.start_night_study(manual=True),
                               "Estudo não iniciado", reject_running=True)

    def stop(self):
        return self._operation(self.app.stop_night_study, "Parada não concluída")

    def review(self):
        if self.closed or self.busy:
            return None
        return self.app.configure_learning(owner=self.dialog)


def show_night_study_dialog(app, owner=None):
    """Open/focus one dialog on the main thread; return its real Tk Toplevel."""
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Estudo noturno só pode ser configurado na thread principal da UI.")
    from dialog_focus import activate_child
    existing = getattr(app, "_night_study_dialog", None)
    if existing is not None and existing.winfo_exists():
        activate_child(existing, owner if owner is not None else app.root)
        return existing
    return NightStudyDialog(app, owner).dialog
