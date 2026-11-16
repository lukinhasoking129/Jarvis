"""Workspace Tk por composição; não cria App, sessão, modelo ou transporte.

Integração: ``workspace = CinematicWorkspace(app, interior, app.body, header)``.
O body e todos os seus widgets permanecem no parent original. O App deve delegar
seus controles de modo para set_mode/toggle_central e chamar close no shutdown.
Há uma única cadeia after própria. animate() só desenha/drena a fila e devolve o
intervalo sugerido; chamá-la não cria outra cadeia. Todos os métodos públicos
são da thread Tk. Os workers só leem os serviços e publicam dados numa Queue.

Callback opcional ``app.cinematic_node_details(record)``: leitura thread-safe,
SEM Tk, recebe cópia do registro com ``_node_type`` (memoria/proposta) e retorna
texto, dict com source/evidence/history, ou lista de até 20 revisões de history_for.
Ausência de histórico é explicitada.
A edição/aprovação/esquecimento usa exclusivamente os diálogos existentes.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Mapping

from memory import KIND_LABELS, KINDS
from desktop_theme import BG, PANEL, SURFACE, CYAN, AMBER, FG, MUTED, BORDER
from galaxy_core import GalaxyCore
PAGE_SIZE = 150
MAX_RECORDS = 10000


def _text(value, limit=4000):
    return str(value if value is not None else "")[:limit]


@dataclass(frozen=True)
class MemoryNode:
    key: str
    node_type: str
    record: dict

    @property
    def kind(self):
        return self.record.get("kind", "desconhecido")

    @property
    def source(self):
        return self.record.get("source") or "não informada"

    @property
    def title(self):
        return self.record.get("title") or "Sem título"


@dataclass(frozen=True)
class DerivedEdge:
    """Somente associação registro→grupo; nunca uma relação semântica inferida."""
    node_key: str
    group_key: str
    basis: str
    value: str


@dataclass(frozen=True)
class GraphPage:
    nodes: tuple
    groups: tuple
    edges: tuple
    page: int
    pages: int
    total: int


def make_nodes(records, proposals=()):
    """Snapshot de dados simples e limitado; pode ser construído no worker."""
    nodes = []
    fields = ("kind", "title", "content", "source", "evidence", "status",
              "created_at", "updated_at", "reviewed_at", "trigger_text",
              "due_at", "schedule_time", "watch_app")
    for node_type, rows, maximum in (("memoria", records, MAX_RECORDS),
                                      ("proposta", proposals, 100)):
        for index, row in enumerate(rows):
            if index >= maximum:
                break
            record = {field: _text(row.get(field), 4000 if field == "content" else
                                  500 if field == "evidence" else 200)
                      for field in fields}
            record["id"] = row.get("id", index)
            key = f"{node_type}:{record['id']}"
            nodes.append(MemoryNode(key, node_type, record))
    return tuple(nodes)


def graph_page(nodes, query="", kind="", source="", page=0, group_by="kind"):
    """Filtra antes de paginar; no máximo 150 registros e 150 arestas/página.

    ``groups`` são pares (chave, valor literal). Até SQL relações existentes são
    mostradas como registros, não reinterpretadas como arestas entre conceitos.
    """
    if group_by not in ("kind", "source"):
        raise ValueError("Agrupamento deve ser kind ou source.")
    wanted = query.strip().casefold()
    filtered = [node for node in nodes
                if (not kind or node.kind == kind)
                and (not source or node.source == source)
                and (not wanted or wanted in " ".join((node.title, node.kind,
                     node.source, node.record.get("content", ""),
                     node.record.get("evidence", ""))).casefold())]
    pages = max(1, math.ceil(len(filtered) / PAGE_SIZE))
    page = max(0, min(int(page), pages - 1))
    visible = tuple(filtered[page * PAGE_SIZE:(page + 1) * PAGE_SIZE])
    groups = OrderedDict()
    edges = []
    for node in visible:
        value = node.kind if group_by == "kind" else node.source
        key = f"grupo:{group_by}:{value}"
        groups[key] = value
        edges.append(DerivedEdge(node.key, key, group_by, value))
    return GraphPage(visible, tuple(groups.items()), tuple(edges), page, pages, len(filtered))


class CinematicWorkspace:
    """Layout central/painel/compacto em UMA root, preservando o chat existente."""

    def __init__(self, app, interior, body, header=None):
        self.app, self.root = app, app.root
        self.interior, self.body, self.header = interior, body, header
        if body.master is not interior or (header is not None and header.master is not interior):
            raise ValueError("body/header devem manter interior como parent Tk.")
        self._ui_thread = threading.get_ident()
        self._closed = False
        self._cleanup_done = False
        self._traces = []
        self._events = queue.Queue()
        self._reader = None
        self._detail_reader = None
        self._detail_key = None
        self._refresh_again = False
        self._after_id = None
        self._escape_id = None
        self._nodes = ()
        self._extra_details = OrderedDict()
        self._selected_key = None
        self.page_index = 0
        self.current_page = graph_page(())
        self.mode = "painel"
        self._panel_geometry = self.root.geometry()
        self._panel_borderless = bool(self.root.overrideredirect())
        self._body_pack = dict(body.pack_info()) if body.winfo_manager() == "pack" else {}
        self._body_propagate = body.pack_propagate()
        self._body_width = body.cget("width")
        self._native_fullscreen = False
        self._dirty = True
        self._last_size = None
        self._phase = 0.0
        self._last_frame = 0.0
        self._core = None
        self._graph_signature = None
        self._node_items = {}
        self._idle_buttons = []
        self._last_busy = None
        reduced = getattr(app, "reduced_motion", None)
        self.reduced_motion = reduced if isinstance(reduced, tk.BooleanVar) else tk.BooleanVar(
            master=self.root, value=False)
        self.search = tk.StringVar(master=self.root)
        self.kind_filter = tk.StringVar(master=self.root, value="Todos os tipos")
        self.source_filter = tk.StringVar(master=self.root, value="Todas as origens")
        self.group_filter = tk.StringVar(master=self.root, value="Tipo")
        self.page_label = tk.StringVar(master=self.root, value="Nenhum registro carregado")
        self.read_status = tk.StringVar(master=self.root, value="Leitura local sob demanda")
        self._make_controls()
        self._make_central()
        self._escape_id = self.root.bind("<Escape>", self._escape, add="+")
        self._apply_panel_pack()
        self.refresh_nodes()
        self._tick()

    def _assert_ui_thread(self):
        if threading.get_ident() != self._ui_thread:
            raise RuntimeError("CinematicWorkspace só aceita chamadas na thread Tk.")

    def _button(self, parent, text, command, idle=False, **kwargs):
        button = tk.Button(parent, text=text, command=command, bg=SURFACE, fg=FG,
                           activebackground="#213c50", activeforeground=CYAN,
                           relief="flat", bd=0, padx=9, pady=6,
                           font=("Segoe UI", 9), **kwargs)
        if idle:
            self._idle_buttons.append(button)
        return button

    def _make_controls(self):
        # Uma faixa própria evita sobrepor a marca e os controles do header antigo.
        self.controls = tk.Frame(self.interior, bg=BG, height=36)
        options = {"after": self.header} if self.header is not None else {"before": self.body}
        self.controls.pack(fill="x", **options)
        self.mode_buttons = {}
        for mode, text in (("central", "◉ CENTRAL"), ("painel", "PAINEL"),
                           ("compacto", "COMPACTO")):
            button = self._button(self.controls, text,
                                  lambda value=mode: self._mode_action(value))
            button.pack(side="left", fill="x", expand=True, padx=1, pady=1)
            self.mode_buttons[mode] = button
        self._update_mode_controls()

    def _mode_action(self, mode):
        """Human mode selection opens the same web surface in the requested layout."""
        launch = getattr(self.app, 'configure_web_mode', None)
        if callable(launch):
            return launch(mode)
        # Lightweight embeddings/tests without a web host retain the native fallback.
        return self.set_mode(mode)

    def _make_central(self):
        self.central = tk.Frame(self.interior, bg=BG, padx=14, pady=8)
        self.central.columnconfigure(0, weight=1)
        # O observatório absorve altura; filtros e evidências nunca são cortados.
        # O body/chat permanece no mesmo parent e fora desta composição.
        self.central.rowconfigure(1, weight=1, minsize=72)
        heading = tk.Frame(self.central, bg=BG)
        heading.grid(row=0, column=0, sticky="ew")
        title = tk.Frame(heading, bg=BG)
        title.pack(side="left")
        self.central_title = tk.Label(title, text="G A L Á X I A  V I V A", fg=FG, bg=BG,
                                      font=("Segoe UI Semibold", 14))
        self.central_title.pack(anchor="w")
        tk.Label(title, text="MODELO CENTRAL  /  NÓS DE MEMÓRIA COM EVIDÊNCIA", fg=MUTED, bg=BG,
                 font=("Consolas", 8)).pack(anchor="w")
        tk.Checkbutton(heading, text="Reduzir movimento", variable=self.reduced_motion,
                       bg=BG, fg=MUTED, selectcolor=PANEL, activebackground=BG,
                       activeforeground=FG, font=("Segoe UI", 9),
                       command=self._mark_dirty).pack(side="right")
        nav = tk.Frame(self.central, bg=BG)
        nav.grid(row=2, column=0, sticky="ew", pady=(6, 7))
        for label, method in (("Perfil", "configure_personality"),
                              ("Analisar", "open_analysis"), ("Tarefas", "open_jobs"),
                              ("iPhone", "configure_phone")):
            button = self._button(nav, label, lambda name=method: self._invoke(name), idle=True)
            button.pack(side="left", fill="x", expand=True, padx=(0, 4))
            if not callable(getattr(self.app, method, None)):
                button.configure(state="disabled")
                button._workspace_missing_callback = True
        filters = tk.Frame(self.central, bg=BG)
        filters.grid(row=3, column=0, sticky="ew")
        tk.Label(filters, text="EXPLORAR MEMÓRIA  /  BUSCAR",  fg=MUTED, bg=BG,
                 font=("Segoe UI", 8)).grid(row=0, column=0, sticky="w")
        self.search_entry = tk.Entry(filters, textvariable=self.search, bg=PANEL, fg=FG,
                                     insertbackground=CYAN, relief="flat", font=("Segoe UI", 10))
        self.search_entry.grid(row=1, column=0, sticky="ew", ipady=3, padx=(0, 6))
        self.kind_box = ttk.Combobox(filters, textvariable=self.kind_filter,
                                    values=("Todos os tipos", *KINDS), state="readonly", width=17,
                                     style="Jarvis.TCombobox")
        self.kind_box.grid(row=1, column=1, sticky="ew", padx=(0, 6))
        self.source_box = ttk.Combobox(filters, textvariable=self.source_filter,
                                      values=("Todas as origens",), state="readonly", width=18,
                                       style="Jarvis.TCombobox")
        self.source_box.grid(row=1, column=2, sticky="ew")
        filters.columnconfigure(0, weight=3)
        filters.columnconfigure(1, weight=1)
        filters.columnconfigure(2, weight=1)
        for variable in (self.search, self.kind_filter, self.source_filter):
            self._traces.append((variable, variable.trace_add("write", self._filter_changed)))
        strip = tk.Frame(self.central, bg=BG)
        strip.grid(row=4, column=0, sticky="ew", pady=(5, 0))
        tk.Label(strip, text="AGRUPAR POR", fg=MUTED, bg=BG,
                 font=("Segoe UI", 8)).pack(side="left")
        group = ttk.Combobox(strip, textvariable=self.group_filter, values=("Tipo", "Origem"),
                             width=8, state="readonly", style="Jarvis.TCombobox")
        group.pack(side="left", padx=6)
        self._traces.append((self.group_filter, self.group_filter.trace_add("write", self._filter_changed)))
        self._button(strip, "Atualizar", self.refresh_nodes).pack(side="right")
        tk.Label(strip, textvariable=self.read_status, fg=MUTED, bg=BG,
                 font=("Segoe UI", 8)).pack(side="right", padx=8)
        self.canvas = tk.Canvas(self.central, bg=BG, width=520, height=370,
                                highlightthickness=0, bd=0)
        self.canvas.grid(row=1, column=0, sticky="nsew", pady=(5, 0))
        self._core = GalaxyCore(self.canvas)
        self._drag_origin = None
        self._drag_moved = False
        self.canvas.bind("<Configure>", self._mark_dirty)
        self.canvas.bind("<ButtonPress-1>", self._galaxy_press)
        self.canvas.bind("<B1-Motion>", self._galaxy_drag)
        self.canvas.bind("<ButtonRelease-1>", self._galaxy_release)
        self.canvas.bind("<MouseWheel>", self._galaxy_wheel)
        self.canvas.bind("<Button-4>", lambda event: self._galaxy_wheel(event, 1))
        self.canvas.bind("<Button-5>", lambda event: self._galaxy_wheel(event, -1))
        self.canvas.bind("<Left>", lambda _event: self._select_relative(-1))
        self.canvas.bind("<Right>", lambda _event: self._select_relative(1))
        self.canvas.configure(takefocus=True, highlightcolor=CYAN)
        pager = tk.Frame(self.central, bg=BG)
        pager.grid(row=5, column=0, sticky="ew", pady=(3, 2))
        self.prev_button = self._button(pager, "‹ Anterior", lambda: self._change_page(-1))
        self.prev_button.pack(side="left")
        self.next_button = self._button(pager, "Próxima ›", lambda: self._change_page(1))
        self.next_button.pack(side="right")
        tk.Label(pager, textvariable=self.page_label, fg=MUTED, bg=BG,
                 font=("Segoe UI", 8)).pack(side="left", expand=True)
        tk.Label(self.central,
                 text="Arraste: orbitar · Roda: zoom · Clique / ← →: nós · Âmbar: proposta · Linhas: grupo literal.",
                 anchor="w", fg=MUTED, bg=BG, font=("Segoe UI", 8), wraplength=750).grid(
                     row=6, column=0, sticky="ew")
        detail_shell = tk.Frame(self.central, bg=PANEL)
        detail_shell.grid(row=7, column=0, sticky="ew", pady=(4, 0))
        self.detail = tk.Text(detail_shell, height=3, wrap="word", state="disabled", bg=PANEL,
                              fg=FG, relief="flat", padx=10, pady=6, font=("Segoe UI", 9))
        scrollbar = ttk.Scrollbar(detail_shell, command=self.detail.yview,
                                  style="Jarvis.Vertical.TScrollbar")
        self.detail.configure(yscrollcommand=scrollbar.set)
        self.detail.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        actions = tk.Frame(self.central, bg=BG)
        actions.grid(row=8, column=0, sticky="ew", pady=(4, 0))
        self._button(actions, "Editar / esquecer…", lambda: self._invoke("configure_memory"),
                     idle=True).pack(side="left", padx=(0, 6))
        self._button(actions, "Aprovar / revisar…", lambda: self._invoke("configure_learning"),
                     idle=True).pack(side="left")
        tk.Label(actions, text="Alterações somente nos diálogos de revisão.", fg=MUTED,
                 bg=BG, font=("Segoe UI", 8)).pack(side="right")
        self._write_detail("Selecione um nó para ler conteúdo, origem, evidência e histórico disponível.\n"
                           "A leitura continua disponível durante a conversa; alterações ficam bloqueadas.")
        self._rebuild_page()

    def _busy(self):
        return any(bool(getattr(self.app, name, False)) for name in
                   ("busy", "recording", "live_active", "request_inflight"))

    def _invoke(self, name):
        self._assert_ui_thread()
        if self._closed or getattr(self.app, "closed", False) or self._busy():
            return
        callback = getattr(self.app, name, None)
        if callable(callback):
            callback()

    def _sync_busy(self):
        busy = self._busy()
        if busy == self._last_busy:
            return
        self._last_busy = busy
        for button in self._idle_buttons:
            button.configure(state="disabled" if busy or getattr(
                button, "_workspace_missing_callback", False) else "normal")

    def _update_mode_controls(self):
        for name, button in self.mode_buttons.items():
            button.configure(fg=CYAN if name == self.mode else MUTED,
                             bg="#1a303d" if name == self.mode else PANEL)
        compact_var = getattr(self.app, "compact_mode", None)
        if isinstance(compact_var, tk.Variable):
            compact_var.set(self.mode == "compacto")
        compact_button = getattr(self.app, "compact_button", None)
        if compact_button is not None:
            compact_button.configure(text="▣" if self.mode == "compacto" else "◫")

    def _apply_panel_pack(self):
        self.central.pack_forget()
        self.body.pack_forget()
        self.body.configure(width=self._body_width)
        self.body.pack_propagate(self._body_propagate)
        self.body.pack(side="right", fill="both", expand=True)

    def _leave_fullscreen(self):
        # Tk/Windows não aceita fullscreen junto de overrideredirect em toda versão.
        if self._native_fullscreen:
            try:
                self.root.attributes("-fullscreen", False)
            except tk.TclError:
                pass
        self._native_fullscreen = False
        self.root.overrideredirect(self._panel_borderless)
        self.root.geometry(self._panel_geometry)

    def set_mode(self, mode):
        self._assert_ui_thread()
        if mode not in ("central", "painel", "compacto"):
            raise ValueError("Modo deve ser central, painel ou compacto.")
        if self._closed or getattr(self.app, "closed", False):
            return
        if mode == self.mode:
            return
        old_mode = self.mode
        if old_mode == "painel":
            self._panel_geometry = self.root.geometry()
            self._panel_borderless = bool(self.root.overrideredirect())
        if old_mode == "central":
            self._leave_fullscreen()
        self.mode = mode
        self.body.pack_forget()
        self.central.pack_forget()
        if mode == "central":
            chat_width = max(320, min(468, int(self.root.winfo_screenwidth() * .39)))
            self.body.configure(width=chat_width)
            self.body.pack_propagate(False)
            self.body.pack(side="right", fill="y", expand=False)
            self.central.pack(side="left", fill="both", expand=True, before=self.body)
            # Janela retirada não deve ser mapeada nem ganhar fullscreen nativo:
            # Tk/Win32 pode reter dimensões antigas ao alternar enquanto withdrawn.
            if self.root.state() == "withdrawn":
                self.root.overrideredirect(True)
                self.root.geometry(f"{self.root.winfo_screenwidth()}x{self.root.winfo_screenheight()}+0+0")
            else:
                try:
                    self.root.overrideredirect(False)
                    self.root.attributes("-fullscreen", True)
                    self._native_fullscreen = True
                except tk.TclError:
                    self.root.overrideredirect(True)
                    self.root.geometry(f"{self.root.winfo_screenwidth()}x{self.root.winfo_screenheight()}+0+0")
        elif mode == "painel":
            self._apply_panel_pack()
            self.root.overrideredirect(self._panel_borderless)
            self.root.geometry(self._panel_geometry)
        else:
            self.body.pack_propagate(self._body_propagate)
            # A requisição inclui a faixa de modos na escala Tk atual e os
            # insets dos ancestors. 38px fixos cortavam botões de 41/50px.
            self.root.update_idletasks()
            height = max(88, self.root.winfo_reqheight())
            width = max(420, min(520, self.root.winfo_width()))
            self.root.geometry(f"{width}x{height}+{max(0, self.root.winfo_x())}+{max(0, self.root.winfo_y())}")
        self._update_mode_controls()
        self._dirty = True
        # Faz o primeiro desenho já na transição, sem agendar outra cadeia.
        self.animate()

    def toggle_central(self):
        self.set_mode("painel" if self.mode == "central" else "central")

    def _escape(self, _event=None):
        if self.mode == "central":
            self.set_mode("painel")
            return "break"
        return None

    def _filter_changed(self, *_args):
        self.page_index = 0
        if hasattr(self, "canvas"):
            self._rebuild_page()

    def _mark_dirty(self, *_args):
        self._dirty = True

    def _rebuild_page(self):
        kind = self.kind_filter.get()
        source = self.source_filter.get()
        self.current_page = graph_page(self._nodes, self.search.get(),
                                       "" if kind == "Todos os tipos" else kind,
                                       "" if source == "Todas as origens" else source,
                                       self.page_index,
                                       "kind" if self.group_filter.get() == "Tipo" else "source")
        self.page_index = self.current_page.page
        page = self.current_page
        self.page_label.set(f"{page.total} registros  ·  página {page.page + 1}/{page.pages}  ·  até {PAGE_SIZE}/página")
        self.prev_button.configure(state="normal" if page.page else "disabled")
        self.next_button.configure(state="normal" if page.page + 1 < page.pages else "disabled")
        visible_keys = {node.key for node in page.nodes}
        if self._selected_key not in visible_keys:
            self._selected_key = None
            self._write_detail("Selecione um nó. Arestas mostram apenas agrupamento literal por tipo ou origem.\n"
                               "Memórias ativas e propostas pendentes não são a mesma coisa.")
        self._dirty = True

    def _change_page(self, delta):
        self.page_index += delta
        self._rebuild_page()

    def refresh_nodes(self):
        """Leitura assíncrona; chamadas concorrentes são coalescidas em uma releitura."""
        self._assert_ui_thread()
        if self._closed or getattr(self.app, "closed", False):
            return
        if self._reader is not None:
            self._refresh_again = True
            return
        self.read_status.set("Lendo memória local…")
        memory = getattr(self.app, "memory", None)
        learning = getattr(self.app, "learning", None)
        events = self._events

        def read_snapshot():
            try:
                records = memory.records() if memory is not None else []
                pending = learning.pending() if learning is not None else []
                truncated = len(records) > MAX_RECORDS
                events.put(("snapshot", make_nodes(records, pending), truncated, None))
            except Exception:
                # Não exibir exceções potencialmente contendo caminhos/dados privados.
                events.put(("snapshot", (), False, "Não foi possível ler a memória local."))

        self._reader = threading.Thread(target=read_snapshot, name="jarvis-memory-view", daemon=True)
        self._reader.start()

    def _drain_events(self):
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                break
            if event[0] == "snapshot":
                _, nodes, truncated, error = event
                self._reader = None
                if error:
                    self.read_status.set(error)
                else:
                    self._nodes = nodes
                    self._extra_details.clear()
                    sources = sorted({node.source for node in nodes})
                    self.source_box.configure(values=("Todas as origens", *sources))
                    self.read_status.set(f"Snapshot limitado a {MAX_RECORDS} memórias" if truncated else
                                         "Snapshot local • Atualizar para reler")
                    self._rebuild_page()
                    selected = self._selected_node()
                    if selected is not None:
                        self._show_node(selected)
                if self._refresh_again:
                    self._refresh_again = False
                    self.refresh_nodes()
            elif event[0] == "detail":
                _, key, extra = event
                self._detail_reader = None
                self._detail_key = None
                self._extra_details[key] = extra
                while len(self._extra_details) > 200:
                    self._extra_details.popitem(last=False)
                selected = self._selected_node()
                if selected is not None:
                    self._show_node(selected)

    def _selected_node(self):
        return next((node for node in self.current_page.nodes if node.key == self._selected_key), None)

    def _request_details(self, node):
        callback = getattr(self.app, "cinematic_detail_reader", None)
        if not callable(callback):
            callback = getattr(self.app, "cinematic_node_details", None)
        if not callable(callback) or node.key in self._extra_details or self._detail_reader is not None:
            return
        record = dict(node.record, _node_type=node.node_type)
        events, key = self._events, node.key
        self._detail_key = key

        def read_details():
            try:
                extra = callback(record)
                if isinstance(extra, Mapping):
                    extra = {name: _text(extra.get(name), 12000) for name in ("source", "evidence", "history")}
                elif isinstance(extra, (list, tuple)):
                    revisions, evidence = [], []
                    for revision in extra[:20]:
                        if not isinstance(revision, Mapping):
                            continue
                        citation = _text(revision.get("evidence"), 500)
                        if citation:
                            evidence.append(citation)
                        revisions.append(
                            f"Revisado: {_text(revision.get('reviewed_at'), 40)} · "
                            f"origem: {_text(revision.get('source'), 200)}\n"
                            f"Antes: {_text(revision.get('previous_content'), 4000) or '(novo registro)'}\n"
                            f"Depois: {_text(revision.get('new_content'), 4000)}\n"
                            f"Evidência literal: {citation or '(não disponibilizada)'}")
                    extra = {"evidence": "\n\n".join(evidence)[:12000],
                             "history": "\n\n".join(revisions)[:12000] or
                             "Nenhuma revisão aprovada disponível para este registro."}
                else:
                    extra = _text(extra, 16000)
            except Exception:
                extra = "Detalhes adicionais indisponíveis nesta leitura."
            events.put(("detail", key, extra))

        self._detail_reader = threading.Thread(target=read_details, name="jarvis-memory-detail", daemon=True)
        self._detail_reader.start()

    def _write_detail(self, text):
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", text)
        self.detail.configure(state="disabled")

    def _show_node(self, node):
        self._selected_key = node.key
        row = node.record
        extra = self._extra_details.get(node.key)
        source = node.source
        evidence = row.get("evidence") or "Nenhuma evidência literal disponibilizada neste registro."
        history = "Histórico de revisões não disponibilizado por este serviço."
        if isinstance(extra, dict):
            source = extra.get("source") or source
            evidence = extra.get("evidence") or evidence
            history = extra.get("history") or history
        elif extra:
            history = extra
        status = "PROPOSTA PENDENTE — ainda não é memória ativa" if node.node_type == "proposta" else "MEMÓRIA ATIVA"
        text = (f"{status}  ·  #{row['id']}  ·  {KIND_LABELS.get(node.kind, node.kind)}\n"
                f"{node.title}\n{row.get('content', '')}\n\nORIGEM: {source}\n"
                f"EVIDÊNCIA:\n{evidence}\n\nHISTÓRICO:\n"
                f"Criado: {row.get('created_at') or 'não informado'}\n"
                f"Atualizado: {row.get('updated_at') or 'não informado'}\n{history}")
        self._write_detail(text)
        self._request_details(node)
        self._dirty = True

    def _canvas_click(self, event):
        self.canvas.focus_set()
        items = self.canvas.find_overlapping(event.x - 5, event.y - 5, event.x + 5, event.y + 5)
        for item in reversed(items):
            key = self._node_items.get(item)
            if key:
                node = next((node for node in self.current_page.nodes if node.key == key), None)
                if node is not None:
                    self._show_node(node)
                return

    def _select_relative(self, delta):
        """Keyboard access to every record, including dense 150-node pages."""
        nodes = self.current_page.nodes
        if nodes:
            current = next((i for i, node in enumerate(nodes) if node.key == self._selected_key), -1)
            self._show_node(nodes[(current + delta) % len(nodes)])
        return "break"

    def _galaxy_press(self, event):
        self.canvas.focus_set()
        self._drag_origin = (event.x, event.y)
        self._drag_moved = False

    def _galaxy_drag(self, event):
        if self._drag_origin is None:
            return
        x, y = self._drag_origin
        dx, dy = event.x - x, event.y - y
        if not self._drag_moved and abs(dx) + abs(dy) < 4:
            return
        self._drag_moved = True
        self._drag_origin = (event.x, event.y)
        self._core.orbit(dx, dy)

    def _galaxy_release(self, event):
        if not self._drag_moved:
            self._canvas_click(event)
        self._drag_origin = None
        self._drag_moved = False

    def _galaxy_wheel(self, event, direction=None):
        if direction is None:
            delta = getattr(event, "delta", 0)
            if not delta:
                return "break"
            direction = 1 if delta > 0 else -1
        self._core.zoom(1.12 if direction > 0 else 1 / 1.12)
        return "break"

    def _draw_graph(self):
        # The actual Central now renders records as galaxy nodules, not a
        # decorative globe plus an unrelated perimeter graph. No browser,
        # localhost server, CDN or second conversation is required.
        width = max(1, self.canvas.winfo_width())
        height = max(1, self.canvas.winfo_height())
        self._last_size = (width, height)
        self._core.resize(width, height)
        page = self.current_page
        signature = (width, height, page, self._selected_key, self.group_filter.get())
        if signature != self._graph_signature:
            self._graph_signature = signature
            self._core.set_graph(page.nodes, page.edges, self._selected_key)
        self._node_items = self._core.node_items
        self._dirty = False

    def _visible(self):
        return (self.mode == "central" and self.root.state() not in ("withdrawn", "iconic")
                and bool(self.canvas.winfo_viewable()))

    def animate(self):
        """Executa um frame na thread Tk; NÃO agenda after. Retorna ms ≥ 50."""
        self._assert_ui_thread()
        if self._closed or getattr(self.app, "closed", False):
            return 1000
        self._drain_events()
        self._sync_busy()
        if not self._visible():
            return 1000
        now = time.monotonic()
        reduced = bool(self.reduced_motion.get())
        active = self._busy()
        # Visible presence stays fluid even without a running local pipeline.
        # This is a 20Hz scheduling cap, not a guaranteed frame-rate benchmark.
        interval = 1000 if reduced else 50
        # Calls from the shell cannot bypass the shared idle/active frame cap.
        # Filters/resize are coalesced into the next allowed frame as well.
        if now - self._last_frame < interval / 1000:
            return interval
        if self._dirty:
            self._draw_graph()
        elapsed = now - self._last_frame
        self._last_frame = now
        state = "AO VIVO" if getattr(self.app, "live_active", False) else "OUVINDO" if getattr(
            self.app, "recording", False) else "PROCESSANDO" if active else "PRONTO"
        self._core.render(elapsed, active=active, state=state, reduced=reduced)
        self._phase = self._core.phase
        return interval

    def _tick(self):
        self._after_id = None
        if self._closed or getattr(self.app, "closed", False):
            return
        try:
            interval = self.animate()
            self._after_id = self.root.after(interval, self._tick)
        except tk.TclError:
            self._closed = True

    def close(self):
        """Cancela sua única cadeia e bindings, sem tocar sessões/modelos/serviços."""
        self._assert_ui_thread()
        if self._cleanup_done:
            return
        self._cleanup_done = True
        self._closed = True
        # Tcl trace commands retain bound methods. Remove them before destroying
        # widgets and release every owned TkVar on its Tk owner, not a worker GC.
        for variable, token in self._traces:
            try:
                variable.trace_remove("write", token)
            except tk.TclError:
                pass
        self._traces.clear()
        for name in ("search", "kind_filter", "source_filter", "group_filter",
                     "page_label", "read_status"):
            setattr(self, name, None)
        self.reduced_motion = None
        self._extra_details.clear()
        try:
            if self._after_id is not None:
                self.root.after_cancel(self._after_id)
                self._after_id = None
            if self._escape_id is not None:
                self.root.unbind("<Escape>", self._escape_id)
                self._escape_id = None
            if self.mode == "central":
                self._leave_fullscreen()
            self.body.pack_forget()
            self.body.configure(width=self._body_width)
            self.body.pack_propagate(self._body_propagate)
            self.central.destroy()
            self.controls.destroy()
            if self._body_pack:
                self.body.pack(**self._body_pack)
            else:
                self.body.pack(fill="both", expand=True)
        except tk.TclError:
            pass


def install_workspace(app, interior, body, header=None):
    """Atalho; retenha a instância para delegar modos e chamar close()."""
    return CinematicWorkspace(app, interior, body, header)
