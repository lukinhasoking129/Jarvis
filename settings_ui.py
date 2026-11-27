"""Original desktop settings shell; existing App methods own every backend operation.

Adapters call ``settings_page(app, section)`` and build their unchanged form in the
returned content frame, with final actions in the pinned footer. Navigation invokes
those adapters lazily; the shell never enumerates hardware, providers or user files.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from desktop_theme import BG, PANEL, CYAN, FG, MUTED, BORDER, install_theme, style_tree
import appearance


SECTIONS = {
    "connection": ("Conexões e contas", "Nuvem e autenticação", "configure_connection",
                   "Escolha sua conexão", "Credenciais e projeto, sob seu controle."),
    "providers": ("Conversa e modelo", "Inteligência local", "configure_providers",
                  "Inteligência, do seu jeito", "Confira as opções locais e a disponibilidade de cada rota."),
    "audio": ("Voz e áudio", "Entrada e voz", "configure_audio",
              "Uma conversa mais natural", "Ajuste a entrada, a voz e o tempo entre as suas frases."),
    "experience": ("Permissões e sistema", "Presença e privacidade", "configure_experience",
                   "Seu espaço. Suas regras.", "Controle presença, permissões e o que o Jarvis pode perceber."),
    "knowledge": ("Memória e conhecimento", "Arquivos autorizados", "configure_knowledge",
                  "Contexto com permissão", "Somente as pastas que você autorizar entram no índice local."),
}
_ALIASES = {"system": "experience", "sistema": "experience", "conexão": "connection",
            "provedores": "providers", "áudio": "audio", "conhecimento": "knowledge"}


def _section(value):
    value = _ALIASES.get(value, value)
    if value not in SECTIONS:
        raise ValueError(f"Seção de configurações inválida: {value!r}")
    return value


def window_title(app):
    return f"Configurações (recuperação) · {appearance.assistant_name(app)}"


class SettingsWindow:
    """One owner-thread Tk shell. No workers, global bindings, traces or timers."""

    def __init__(self, app):
        self.app = app
        self.section = None
        self.closed = False
        self._after_ids = set()
        self._layout_id = None
        self._style_id = None
        self._compact = None
        self._footer_width = None
        self._previous_grab = app.root.grab_current()
        self.dialog = tk.Toplevel(app.root)
        self.dialog.title(window_title(app))
        self.dialog.configure(bg=BG)
        screen_w, screen_h = self.dialog.winfo_screenwidth(), self.dialog.winfo_screenheight()
        width, height = min(1000, screen_w - 60), min(680, screen_h - 80)
        self.dialog.geometry(f"{max(640, width)}x{max(420, height)}")
        self.dialog.minsize(640, min(420, max(300, screen_h - 80)))
        if app.root.winfo_viewable():
            self.dialog.transient(app.root)
        self.dialog.protocol("WM_DELETE_WINDOW", self.close)
        self.dialog.bind("<Destroy>", self._destroyed, add="+")
        self.dialog.bind("<Escape>", lambda event: self.close(), add="+")
        self.dialog.bind("<MouseWheel>", self._wheel, add="+")
        install_theme(self.dialog)
        self._build()
        self.dialog.bind("<Configure>", self._schedule_layout, add="+")
        self._schedule_layout()

    def _build(self):
        self.dialog.columnconfigure(0, weight=1)
        self.dialog.rowconfigure(1, weight=1)
        header = tk.Frame(self.dialog, bg=BG, padx=24, pady=18)
        header.grid(row=0, column=0, sticky="ew")
        tk.Label(header, text="J /", bg=BG, fg=CYAN, font=("Segoe UI", 19, "bold")).pack(side="left")
        tk.Label(header, text="  CONFIGURAÇÕES", bg=BG, fg=FG,
                 font=("Segoe UI", 11, "bold")).pack(side="left")
        tk.Label(header, text="JANELA DE RECUPERAÇÃO", bg=BG, fg=MUTED,
                 font=("Segoe UI", 8)).pack(side="right")
        self.workspace = tk.Frame(self.dialog, bg=BG)
        self.workspace.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        self.workspace.columnconfigure(1, weight=1)
        self.workspace.rowconfigure(0, weight=1)
        self.navigation = tk.Frame(self.workspace, bg=BG)
        self.navigation.grid(row=0, column=0, sticky="ns", padx=(0, 16))
        self.nav_buttons = {}
        for key, (label, detail, *_rest) in SECTIONS.items():
            button = tk.Button(self.navigation, text=f"{label}\n{detail}", anchor="w", justify="left",
                               bg=BG, fg=MUTED, activebackground=PANEL, activeforeground=CYAN,
                               relief="flat", bd=0, highlightthickness=1, highlightbackground=BG,
                               highlightcolor=CYAN, font=("Segoe UI", 10), padx=14, pady=12,
                               cursor="hand2", takefocus=True, command=lambda name=key: self.navigate(name))
            button.pack(fill="x", pady=(0, 5))
            self.nav_buttons[key] = button
        self.surface = tk.Frame(self.workspace, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        self.surface.grid(row=0, column=1, sticky="nsew")
        self.surface.columnconfigure(0, weight=1)
        self.surface.rowconfigure(1, weight=1)
        self.page_header = tk.Frame(self.surface, bg=PANEL, padx=24, pady=18)
        self.page_header.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.eyebrow = tk.Label(self.page_header, text="", bg=PANEL, fg=CYAN, anchor="w",
                                font=("Segoe UI", 8, "bold"))
        self.eyebrow.pack(fill="x")
        self.title = tk.Label(self.page_header, text="", bg=PANEL, fg=FG, anchor="w", justify="left",
                             font=("Segoe UI", 19, "bold"))
        self.title.pack(fill="x", pady=(7, 5))
        self.subtitle = tk.Label(self.page_header, text="", bg=PANEL, fg=MUTED, anchor="w", justify="left",
                                font=("Segoe UI", 10))
        self.subtitle.pack(fill="x")
        self.canvas = tk.Canvas(self.surface, bg=PANEL, highlightthickness=0, bd=0)
        self.canvas.grid(row=1, column=0, sticky="nsew", padx=(20, 0))
        self.scrollbar = ttk.Scrollbar(self.surface, orient="vertical", command=self.canvas.yview,
                                       style="Jarvis.Vertical.TScrollbar")
        self.scrollbar.grid(row=1, column=1, sticky="ns", padx=(0, 5))
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.content = ttk.Frame(self.canvas, padding=(4, 0, 18, 20))
        self._content_id = self.canvas.create_window(0, 0, window=self.content, anchor="nw")
        self.content.bind("<Configure>", self._content_changed, add="+")
        self.canvas.bind("<Configure>", self._canvas_changed, add="+")
        self.footer = ttk.Frame(self.surface, padding=(24, 14))
        self.footer.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.footer.bind("<Configure>", self._schedule_layout, add="+")
        self.separator = tk.Frame(self.surface, height=1, bg=BORDER)
        self.separator.grid(row=2, column=0, columnspan=2, sticky="new")

    def page(self, section, title=None, subtitle=None):
        section = _section(section)
        # Destroy old fields only when an adapter has actually reached page creation.
        # Failed optional imports / device discovery leave the old form intact.
        for area in (self.content, self.footer):
            for child in area.winfo_children():
                child.destroy()
        self.section = section
        label, _detail, _method, default_title, default_subtitle = SECTIONS[section]
        self.eyebrow.configure(text=f"RECUPERAÇÃO  /  {label.upper()}")
        self.title.configure(text=title or default_title)
        self.subtitle.configure(text=subtitle or default_subtitle)
        self.canvas.yview_moveto(0)
        self._footer_width = None
        self._update_navigation()
        if self._style_id is not None:
            self._cancel(self._style_id)
        self._style_id = self._idle(self._finish_page)
        self.dialog.deiconify()
        self.dialog.lift()
        return self.dialog, self.content, self.footer

    def navigate(self, section):
        section = _section(section)
        if self.closed or getattr(self.app, "busy", False):
            return False
        if section == self.section:
            return True
        if self.section is not None and not messagebox.askyesno(
                "Trocar de seção?", "Alterações que ainda não foram salvas serão descartadas. Continuar?",
                parent=self.dialog):
            return False
        getattr(self.app, SECTIONS[section][2])()
        return self.section == section

    def _finish_page(self):
        self._style_id = None
        if self.closed:
            return
        style_tree(self.content)
        style_tree(self.footer)
        self.content.columnconfigure(0, weight=1)
        self._footer_width = None
        self._layout()
        self._content_changed()

    def _idle(self, callback):
        holder = []
        def run():
            self._after_ids.discard(holder[0])
            if not self.closed:
                callback()
        identifier = self.dialog.after_idle(run)
        holder.append(identifier)
        self._after_ids.add(identifier)
        return identifier

    def _cancel(self, identifier):
        self._after_ids.discard(identifier)
        try:
            self.dialog.after_cancel(identifier)
        except tk.TclError:
            pass

    def _schedule_layout(self, event=None):
        if not self.closed and self._layout_id is None:
            self._layout_id = self._idle(self._layout)

    def _layout(self):
        self._layout_id = None
        if self.closed:
            return
        compact = self.dialog.winfo_width() < 760
        if compact != self._compact:
            self._compact = compact
            if compact:
                self.workspace.rowconfigure(0, weight=0)
                self.workspace.rowconfigure(1, weight=1)
                self.workspace.columnconfigure(0, weight=1)
                self.workspace.columnconfigure(1, weight=0)
                self.navigation.grid_configure(row=0, column=0, columnspan=2, sticky="ew", padx=0, pady=(0, 10))
                self.surface.grid_configure(row=1, column=0, columnspan=2)
            else:
                self.workspace.rowconfigure(0, weight=1)
                self.workspace.rowconfigure(1, weight=0)
                self.workspace.columnconfigure(0, weight=0)
                self.workspace.columnconfigure(1, weight=1)
                self.navigation.grid_configure(row=0, column=0, columnspan=1, sticky="ns", padx=(0, 16), pady=0)
                self.surface.grid_configure(row=0, column=1, columnspan=1)
            self._update_navigation()
        # Compacto: os nomes longos (iguais aos da web) quebram em duas linhas em vez de ficarem cortados.
        wrap = max(60, self.workspace.winfo_width() // len(self.nav_buttons) - 24) if self._compact else 0
        for button in self.nav_buttons.values():
            if str(button.cget("wraplength")) != str(wrap):
                button.configure(wraplength=wrap)
        width = max(180, self.surface.winfo_width() - 52)
        self.title.configure(wraplength=width)
        self.subtitle.configure(wraplength=width)
        self._wrap_labels(self.content, max(160, self.canvas.winfo_width() - 30))
        footer_width = max(180, self.footer.winfo_width() - 48)
        if footer_width != self._footer_width:
            self._footer_width = footer_width
            self._flow_footer(self.footer, footer_width)

    def _update_navigation(self):
        for key, button in self.nav_buttons.items():
            label, detail, *_rest = SECTIONS[key]
            button.pack_forget()
            if self._compact:
                button.configure(text=label, font=("Segoe UI", 9), padx=8, pady=10, anchor="center")
                button.pack(side="left", fill="x", expand=True, padx=1)
            else:
                button.configure(text=f"{label}\n{detail}", font=("Segoe UI", 10), padx=14, pady=12, anchor="w")
                button.pack(fill="x", pady=(0, 5))
            selected = key == self.section
            button.configure(bg=PANEL if selected else BG, fg=CYAN if selected else MUTED,
                             highlightbackground=BORDER if selected else BG)

    def _wrap_labels(self, parent, width):
        for child in parent.winfo_children():
            if isinstance(child, (ttk.Label, tk.Label)):
                child.configure(wraplength=width)
            if isinstance(child, (ttk.Frame, tk.Frame)):
                self._wrap_labels(child, width)

    def _flow_footer(self, parent, width):
        children = parent.winfo_children()
        buttons = [child for child in children if isinstance(child, (ttk.Button, tk.Button))]
        if buttons:
            for button in buttons:
                button.pack_forget()
                button.grid_forget()
            row, column, used = 0, 0, 0
            for button in buttons:
                needed = button.winfo_reqwidth() + 8
                if column and used + needed > width:
                    row, column, used = row + 1, 0, 0
                button.pack_forget()
                button.grid_forget()
                button.grid(row=row, column=column, sticky="w", padx=(0, 8), pady=4)
                used += needed
                column += 1
        for child in children:
            if isinstance(child, (ttk.Frame, tk.Frame)):
                self._flow_footer(child, width)

    def _content_changed(self, event=None):
        if not self.closed:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _canvas_changed(self, event):
        self.canvas.itemconfigure(self._content_id, width=event.width)
        self._content_changed()
        self._schedule_layout()

    def _wheel(self, event):
        if self.closed or isinstance(event.widget, (tk.Text, tk.Listbox, ttk.Treeview, ttk.Combobox)):
            return
        if self.canvas.winfo_rootx() <= event.x_root <= self.canvas.winfo_rootx() + self.canvas.winfo_width():
            if self.canvas.winfo_rooty() <= event.y_root <= self.canvas.winfo_rooty() + self.canvas.winfo_height():
                self.canvas.yview_scroll(-int(event.delta / 120) if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1), "units")
                return "break"

    def _destroyed(self, event):
        if event.widget is self.dialog:
            self._cleanup()

    def _cleanup(self):
        if self.closed:
            return
        self.closed = True
        for identifier in tuple(self._after_ids):
            self._cancel(identifier)
        self._layout_id = self._style_id = None
        if getattr(self.app, "_settings_window", None) is self:
            self.app._settings_window = None
        try:
            if self._previous_grab is not None and self._previous_grab.winfo_exists():
                self._previous_grab.grab_set()
        except tk.TclError:
            pass

    def close(self):
        if not self.closed:
            self._cleanup()
            self.dialog.destroy()


def settings_page(app, section, title=None, subtitle=None):
    """Return a real dialog, scrollable form frame and pinned action frame."""
    section = _section(section)
    host = getattr(app, "_settings_window", None)
    if host is None or host.closed:
        host = app._settings_window = SettingsWindow(app)
    return host.page(section, title, subtitle)


def open_settings(app, section="connection"):
    """Open a section through the existing, lazy App adapter, without backend I/O."""
    section = _section(section)
    if getattr(app, "busy", False):
        return None
    host = getattr(app, "_settings_window", None)
    if host is not None and not host.closed:
        host.dialog.lift()
        host.navigate(section)
    else:
        getattr(app, SECTIONS[section][2])()
    return getattr(app, "_settings_window", None)
