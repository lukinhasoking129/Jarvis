"""Revisão local de memórias: sem modelo, treino de pesos ou mudanças no tema global.

Contrato público: show_memory_learning_dialog(app, owner=None, *, initial_tab='memories').
O chamador mantém seu bloqueio busy. Somente a thread dona de Tk toca widgets;
workers fazem I/O e devolvem resultados pela fila, consultada com owner.after.
"""
from __future__ import annotations

import datetime as dt
import queue
import threading
import tkinter as tk
from tkinter import font as tkfont, messagebox, ttk

import appearance
from memory import KINDS, KIND_LABELS, MemoryError, MemoryStore, _normalize


TABS = ("memories", "pending", "history")
HISTORY_LIMIT = 200
MEMORY_PAGE_SIZE = 50
# Shared desktop palette, with a private namespace and no global theme reset.
from desktop_theme import BG, PANEL, CYAN, FG, MUTED, BORDER

COLORS = {"bg": PANEL, "fg": FG, "muted": MUTED,
          "accent": CYAN, "input": BG, "error": "#ffaaaa"}
CONSOLIDATION_UNAVAILABLE = (
    "Consolidação desativada: o consolidator usa campos de histórico incompatíveis "
    "com este banco; não é seguro executá-lo aqui.")
STATUS_LABELS = {"active": "Ativa", "done": "Concluída", "pending": "Pendente",
                 "approved": "Aprovada", "rejected": "Rejeitada"}


def load_snapshot(memory, learning, *, memory_offset=0, memory_query=""):
    """Read actual APIs plus bounded terminal history (no global history API exists).

    A failed section fails the refresh; it must never become a fake empty list.
    Separate read transactions are not a simultaneous database snapshot.
    """
    page = memory.records_page(offset=memory_offset, limit=MEMORY_PAGE_SIZE, query=memory_query)
    pending = learning.pending()
    # Replacement previews must not depend on whether the old fact is on this
    # page. This is bounded by the existing pending inbox, not the fact library.
    replacements = {}
    with memory.connect() as db:
        for proposal in pending:
            row = db.execute("SELECT * FROM memories WHERE status='active' AND kind=? "
                             "AND normalized_title=?", (proposal["kind"], _normalize(proposal["title"]))).fetchone()
            if row is not None:
                replacements[proposal["id"]] = dict(row)
    with memory.connect() as db:
        history = [dict(row) for row in db.execute("""
            SELECT p.*, r.memory_id, r.previous_content, r.previous_source,
                   r.new_content, r.reviewed_at AS revision_at
            FROM learning_proposals p
            LEFT JOIN learning_revisions r ON r.proposal_id=p.id
            WHERE p.status <> 'pending'
            ORDER BY p.id DESC LIMIT ?
        """, (HISTORY_LIMIT,)).fetchall()]
    return {"memories": page["items"], "pending": pending, "history": history,
            "memory_page": page, "memory_query": memory_query, "replacements": replacements}


def validate_editor_values(kind, title, content, trigger="", due="", schedule="", watch_app=""):
    """Use exactly the domain validation used by MemoryStore, before any write."""
    title, content, trigger, due, schedule, watch_app = MemoryStore._validated(
        kind, title, content, trigger if kind == "rotina" else "",
        due if kind == "lembrete" else None, schedule, watch_app)
    return dict(kind=kind, title=title, content=content, trigger_text=trigger,
                due_at=due, schedule_time=schedule, watch_app=watch_app)


def save_memory(memory, values, identifier=None):
    if identifier is None:
        result = memory.upsert(**values, source="manual")
        identifier = result.get("id") if isinstance(result, dict) else None
        if type(identifier) is not int:
            raise MemoryError("O banco não confirmou a criação da memória.")
    else:
        result = memory.update(identifier, **values)
        if type(result) is not int or result != identifier:
            raise MemoryError("O banco não confirmou a edição da memória.")
    return identifier


def review_proposal(learning, identifier, approve):
    result = learning.review(identifier, approve)
    if not isinstance(result, dict) or result.get("ok") is not True or result.get("approved") is not approve:
        raise MemoryError("A revisão não foi confirmada pelo serviço de aprendizado.")
    return result


def forget_memory(memory, identifier):
    if memory.forget_by_id(identifier) is not True:
        raise MemoryError("Memória não encontrada; nenhuma exclusão foi confirmada.")
    return identifier


def load_metrics():
    """Read the already-initialized logger, never create one or guess its directory."""
    from autonomous_metrics import generate_daily_summary, get_metrics_logger
    logger = get_metrics_logger()
    if logger is None:
        raise MemoryError("Métricas indisponíveis: logger não inicializado nesta execução.")
    return generate_daily_summary(logger.log_dir, dt.date.today().isoformat())


def source_label(source):
    if source == "manual":
        return "inserção/edição manual"
    if source.startswith("auto_"):
        return "autoaprovação do serviço"
    if source.startswith("reviewed_"):
        return "aprovação humana"
    return "outra origem (código preservado abaixo)"


def _flag(value, default=False):
    if value is None:
        return default
    return bool(value.get() if hasattr(value, "get") else value)


def _style(root):
    """Only styles namespaced to this module; never theme_use or generic styles."""
    style = ttk.Style(root)
    style.configure("JarvisMemory.TButton", font=("Segoe UI", 9), padding=(7, 3),
                    background=PANEL, foreground=FG, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER)
    style.map("JarvisMemory.TButton", background=[("active", BORDER)],
              foreground=[("disabled", MUTED), ("active", CYAN)])
    for name in ("TEntry", "TCombobox"):
        style.configure(f"JarvisMemory.{name}", font=("Segoe UI", 9),
                        fieldbackground=BG, background=PANEL, foreground=FG,
                        insertcolor=FG, bordercolor=BORDER, arrowcolor=CYAN)
        style.map(f"JarvisMemory.{name}", fieldbackground=[("readonly", BG), ("disabled", PANEL)],
                  foreground=[("disabled", MUTED), ("readonly", FG)])
    style.configure("JarvisMemory.TNotebook", background=PANEL, borderwidth=0, tabmargins=(0, 6, 0, 0))
    style.configure("JarvisMemory.TNotebook.Tab", font=("Segoe UI", 9), padding=(8, 4),
                    background=BG, foreground=MUTED)
    style.map("JarvisMemory.TNotebook.Tab", background=[("selected", PANEL), ("active", BORDER)],
              foreground=[("selected", CYAN), ("active", FG)])
    style.configure("JarvisMemory.TPanedwindow", background=PANEL)
    style.configure("JarvisMemory.Vertical.TScrollbar", background=BORDER, troughcolor=BG, arrowcolor=MUTED)
    style.configure("JarvisMemory.Horizontal.TScrollbar", background=BORDER, troughcolor=BG, arrowcolor=MUTED)
    linespace = tkfont.Font(root=root, family="Segoe UI", size=9).metrics("linespace")
    style.configure("JarvisMemory.Treeview", font=("Segoe UI", 9), rowheight=linespace + 6,
                    background=BG, fieldbackground=BG, foreground=FG, bordercolor=BORDER)
    style.map("JarvisMemory.Treeview", background=[("selected", BORDER)], foreground=[("selected", CYAN)])
    style.configure("JarvisMemory.Treeview.Heading", font=("Segoe UI", 9, "bold"),
                    background=PANEL, foreground=MUTED, bordercolor=BORDER)
    style.map("JarvisMemory.Treeview.Heading", background=[("active", BORDER)], foreground=[("active", FG)])


def _frame(parent, **kwargs):
    return tk.Frame(parent, bg=COLORS["bg"], **kwargs)


def _label(parent, **kwargs):
    return tk.Label(parent, bg=COLORS["bg"], fg=COLORS["muted"],
                    font=("Segoe UI", 9), anchor="w", justify="left", **kwargs)


def _button(parent, text, command):
    return ttk.Button(parent, text=text, command=command, style="JarvisMemory.TButton")


def _text(parent, **kwargs):
    return tk.Text(parent, wrap="word", bg=COLORS["input"], fg=COLORS["fg"],
                   insertbackground=COLORS["fg"], font=("Segoe UI", 9),
                   relief="flat", padx=6, pady=4, **kwargs)


class MemoryLearningDialog:
    def __init__(self, app, owner=None, *, initial_tab="memories"):
        if initial_tab not in TABS:
            raise ValueError(f"initial_tab deve ser um de {TABS!r}")
        self.app, self.memory, self.learning = app, app.memory, app.learning
        self.owner = owner if owner is not None else app.root
        self.initial_tab = initial_tab
        self.dialog = None
        self.editor = None
        self._closed = False
        self._busy = False
        self._worker = None
        self._callbacks = None
        self._search_traces = []
        self._after_id = None
        self._memory_query_after = None
        self._memory_refresh_pending = False
        self.memory_offset = 0
        self.memory_page = {"offset": 0, "total": 0, "active_total": 0,
                            "has_previous": False, "has_next": False}
        self._loaded_memory_query = ""
        self.replacements = {}
        self._results = queue.Queue()
        self._previous_grab = None
        self.items = {tab: [] for tab in TABS}
        self.trees, self.details, self.searches, self.tabs = {}, {}, {}, {}
        self.counts, self.action_buttons = {}, {}
        self._controls = []

    @property
    def current_tab(self):
        if self.dialog is None:
            return self.initial_tab
        selected = self.notebook.select()
        return next((name for name, frame in self.tabs.items() if str(frame) == selected), self.initial_tab)

    def show(self):
        if self._closed:
            raise RuntimeError("Este diálogo já foi fechado; crie uma nova instância.")
        if self.dialog is not None:
            self.dialog.lift()
            return self
        self._previous_grab = self.owner.grab_current()
        self.dialog = tk.Toplevel(self.owner)
        self.dialog.title(f"Memória e aprendizado — {appearance.assistant_name(self.app)}")
        self.dialog.geometry("920x650")
        self.dialog.minsize(800, 560)
        if self.owner.winfo_viewable():
            self.dialog.transient(self.owner)
        self.dialog.configure(bg=COLORS["bg"])
        self.dialog.protocol("WM_DELETE_WINDOW", self.close)
        self.dialog.bind("<Destroy>", self._on_destroy, add="+")
        self.dialog.bind("<Escape>", lambda event: self.close())
        _style(self.dialog)
        self._build()
        self.select_tab(self.initial_tab)
        self.dialog.grab_set()
        self.refresh()
        return self

    def _build(self):
        self.body = _frame(self.dialog, padx=10, pady=8)
        self.body.pack(fill="both", expand=True)
        self.body.columnconfigure(0, weight=1)
        self.body.rowconfigure(2, weight=1)
        title = _label(self.body, text="MEMÓRIA E APRENDIZADO")
        title.configure(fg=COLORS["accent"], font=("Segoe UI", 11, "bold"))
        title.grid(row=0, column=0, sticky="ew")
        self.explanation = _label(self.body, text=self._mode_text(), wraplength=760)
        self.explanation.grid(row=1, column=0, sticky="ew", pady=(3, 6))
        self.notebook = ttk.Notebook(self.body, style="JarvisMemory.TNotebook")
        self.notebook.grid(row=2, column=0, sticky="nsew")
        for name, text in zip(TABS, ("Memórias ativas", "Pendentes", "Histórico")):
            tab = self.tabs[name] = _frame(self.notebook, padx=6, pady=6)
            self.notebook.add(tab, text=text)
            self._build_tab(name, tab)
        footer = _frame(self.body)
        footer.grid(row=3, column=0, sticky="ew", pady=(6, 0))
        self.refresh_button = _button(footer, "Atualizar", self.refresh)
        self.refresh_button.pack(side="left")
        self.metrics_button = _button(footer, "Métricas (logs)", self._show_metrics)
        self.metrics_button.pack(side="left", padx=5)
        self.consolidation_button = _button(footer, "Consolidar (indisponível)", lambda: None)
        self.consolidation_button.state(["disabled"])
        self.consolidation_button.pack(side="left")
        self.close_button = _button(footer, "Fechar", self.close)
        self.close_button.pack(side="right")
        self._controls.extend((self.refresh_button, self.metrics_button))
        self.unavailable = _label(self.body, text=CONSOLIDATION_UNAVAILABLE, wraplength=760)
        self.unavailable.grid(row=4, column=0, sticky="ew", pady=(5, 0))
        self.status = tk.StringVar(master=self.dialog, value="Carregando dados locais…")
        self.status_label = _label(self.body, textvariable=self.status, wraplength=760)
        self.status_label.grid(row=5, column=0, sticky="ew", pady=(4, 0))
        self.body.bind("<Configure>", self._resize, add="+")

    def _mode_text(self):
        automatic = _flag(getattr(self.learning, "autonomous_mode", False))
        mode = ("Autônomo no serviço desta tela: preferências, projetos, aprendizados e SQL podem ser "
                "autoaprovados após validação; lembretes e rotinas continuam pendentes."
                if automatic else "Normal no serviço desta tela: propostas ficam pendentes até aprovação humana.")
        requested = getattr(self.app, "autonomous_mode", None)
        if requested is not None:
            mode += " A opção Autônomo da interface aplica-se à rota local; Live/econômico mantêm revisão humana."
            if _flag(requested) != automatic:
                mode += " A opção local difere deste serviço de revisão, não do estado das memórias."
        enabled = _flag(getattr(self.app, "memory_enabled", None), True)
        return ("Aprender aqui é salvar contexto local, não treinar pesos nem garantir acerto. " + mode +
                (" Uso da memória desativado; editar/revisar aqui não o reativa." if not enabled else ""))

    def _build_tab(self, name, tab):
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)
        toolbar = _frame(tab)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        toolbar.columnconfigure(1, weight=1)
        _label(toolbar, text="Buscar:").grid(row=0, column=0, padx=(0, 5))
        query = self.searches[name] = tk.StringVar(master=self.dialog)
        entry = ttk.Entry(toolbar, textvariable=query, width=12, style="JarvisMemory.TEntry")
        entry.grid(row=0, column=1, sticky="ew")
        trace_id = query.trace_add("write", lambda *args, tab_name=name: self._search_changed(tab_name))
        self._search_traces.append((query, trace_id))
        self.counts[name] = _label(toolbar, text="Não carregado")
        self.counts[name].grid(row=0, column=2, padx=(8, 0))
        paned = ttk.PanedWindow(tab, orient="vertical", style="JarvisMemory.TPanedwindow")
        paned.grid(row=1, column=0, sticky="nsew")
        listing = _frame(paned)
        listing.columnconfigure(0, weight=1)
        listing.rowconfigure(0, weight=1)
        columns = (("kind", "title", "created_at", "updated_at", "source") if name == "memories"
                   else ("kind", "title", "state", "source"))
        tree = self.trees[name] = ttk.Treeview(listing, columns=columns, show="headings",
                                               height=4, selectmode="browse", style="JarvisMemory.Treeview")
        headings = (("Tipo", "Título", "Criado (local)", "Atualizado (local)", "Origem") if name == "memories"
                    else ("Tipo", "Título", "Estado", "Origem / data"))
        widths = (130, 230, 150, 150, 130) if name == "memories" else (145, 280, 95, 170)
        for key, text, width in zip(columns, headings, widths):
            tree.heading(key, text=text)
            tree.column(key, width=width, minwidth=65, stretch=key == "title")
        tree.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(listing, orient="vertical", style="JarvisMemory.Vertical.TScrollbar", command=tree.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(listing, orient="horizontal", style="JarvisMemory.Horizontal.TScrollbar", command=tree.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.bind("<<TreeviewSelect>>", lambda event, tab_name=name: self._show_detail(tab_name))
        paned.add(listing, weight=1)
        detail_frame = _frame(paned)
        detail_frame.columnconfigure(0, weight=1)
        detail_frame.rowconfigure(0, weight=1)
        detail = self.details[name] = _text(detail_frame, height=4, width=20, state="disabled")
        detail.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(detail_frame, orient="vertical", style="JarvisMemory.Vertical.TScrollbar", command=detail.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        detail.configure(yscrollcommand=scroll.set)
        paned.add(detail_frame, weight=1)
        actions = _frame(tab)
        actions.grid(row=2, column=0, sticky="ew", pady=(5, 0))
        if name == "memories":
            commands = (("add", "Adicionar", self._add_manual_memory),
                        ("edit", "Editar", self._edit_memory), ("forget", "Esquecer (1 clique)", self._forget_memory))
        elif name == "pending":
            commands = (("approve", "Aprovar e ativar…", lambda: self._review_pending(True)),
                        ("reject", "Rejeitar…", lambda: self._review_pending(False)))
        else:
            commands = ()
            _label(actions, text="Até 200 revisões retidas; edições manuais não geram revisão. Esquecer remove cópias relacionadas.",
                   wraplength=720).pack(fill="x")
        for key, caption, command in commands:
            button = self.action_buttons[key] = _button(actions, caption, command)
            button.pack(side="left", padx=(0, 6))
            self._controls.append(button)
        if name == "memories":
            self.next_page_button = _button(actions, "Próxima →", lambda: self._change_memory_page(1))
            self.next_page_button.pack(side="right")
            self.previous_page_button = _button(actions, "← Anterior", lambda: self._change_memory_page(-1))
            self.previous_page_button.pack(side="right", padx=4)
            self._controls.extend((self.previous_page_button, self.next_page_button))
            _label(tab, text="Todas as ativas, por páginas; busca no banco inteiro. Esquecer é imediato, sem desfazer. "
                   "Exclusão lógica: não apaga disco/WAL/backups nem cópias enviadas.", wraplength=720).grid(
                       row=3, column=0, sticky="ew", pady=(4, 0))

    def _search_changed(self, name):
        if self._closed:
            return
        if name != "memories":
            self._render(name)
            return
        self.memory_offset = 0
        if self._memory_query_after is not None:
            self.owner.after_cancel(self._memory_query_after)
        # Debounce on the Tk owner. Only plain query/offset values cross to I/O.
        self._memory_query_after = self.owner.after(180, self._refresh_memory_search)

    def _refresh_memory_search(self):
        if self._memory_query_after is not None:
            self.owner.after_cancel(self._memory_query_after)
        self._memory_query_after = None
        if self._closed:
            return
        if self._busy:
            self._memory_refresh_pending = True
            return
        self._memory_refresh_pending = False
        self.refresh()

    def _change_memory_page(self, direction):
        if self._busy or self._closed:
            return False
        flag = "has_next" if direction > 0 else "has_previous"
        if not self.memory_page[flag]:
            return False
        self.memory_offset = max(0, self.memory_page["offset"] + direction * MEMORY_PAGE_SIZE)
        return self.refresh()

    def _resize(self, event):
        width = max(100, event.width - 20)
        for widget in (self.explanation, self.unavailable, self.status_label):
            widget.configure(wraplength=width)

    def select_tab(self, name):
        if name not in TABS:
            raise ValueError(f"Aba inválida: {name}")
        self.notebook.select(self.tabs[name])

    def _set_status(self, text, *, error=False):
        self.status.set(text)
        self.status_label.configure(fg=COLORS["error"] if error else COLORS["muted"])

    def _update_controls(self):
        for button in self._controls:
            button.state(["disabled"] if self._busy else ["!disabled"])
        if not self._busy:
            for key, tab in (("edit", "memories"), ("forget", "memories"),
                             ("approve", "pending"), ("reject", "pending")):
                self.action_buttons[key].state(["!disabled"] if self.trees[tab].selection() else ["disabled"])
        for button, flag in ((self.previous_page_button, "has_previous"), (self.next_page_button, "has_next")):
            button.state(["!disabled"] if not self._busy and self.memory_page[flag] else ["disabled"])
        if self.editor is not None:
            self.editor.save_button.state(["disabled"] if self._busy else ["!disabled"])

    def _submit(self, label, work, done, on_error=None):
        if self._closed or self._busy:
            return False
        self._busy = True
        self._set_status(label)
        self._update_controls()
        # Scheduled by Tk's owner before starting a worker. Workers NEVER call Tk.
        self._after_id = self.owner.after(25, self._poll_results)
        results = self._results
        # GUI callbacks stay with the owner. A late worker must not keep an editor,
        # its StringVars or a controller alive through its result queue.
        self._callbacks = (done, on_error)

        def run():
            try:
                result = work()
            except Exception as exc:
                # A traceback would retain the work frame and potentially GUI locals.
                results.put((False, str(exc)))
            else:
                results.put((True, result))
        self._worker = threading.Thread(target=run, name="memory-ui-io", daemon=True)
        self._worker.start()
        return True

    def _poll_results(self):
        self._after_id = None
        if self._closed:
            return
        try:
            success, value = self._results.get_nowait()
        except queue.Empty:
            if self._busy:
                self._after_id = self.owner.after(25, self._poll_results)
            return
        done, on_error = self._callbacks
        self._callbacks = None
        self._busy = False
        self._update_controls()
        try:
            if success:
                done(value)
            else:
                if on_error is not None:
                    on_error(str(value))
                self._error(str(value))
        except Exception as exc:
            self._error(f"Falha ao atualizar a interface: {exc}")
        if self._memory_refresh_pending and not self._busy and not self._closed:
            self._refresh_memory_search()

    def _error(self, text):
        self._set_status(text + " Dados exibidos podem estar desatualizados.", error=True)
        messagebox.showerror("Memória e aprendizado", text, parent=self.editor.window if self.editor else self.dialog)

    def refresh(self, *, notice=""):
        if self._closed or self._busy:
            return False
        if self._memory_query_after is not None:
            self.owner.after_cancel(self._memory_query_after)
            self._memory_query_after = None
        self._memory_refresh_pending = False
        memory, learning = self.memory, self.learning
        offset, query = self.memory_offset, self.searches["memories"].get().strip()

        def loaded(snapshot):
            self.items = {name: snapshot[name] for name in TABS}
            self.memory_page = snapshot["memory_page"]
            self.memory_offset = self.memory_page["offset"]
            self.replacements = snapshot["replacements"]
            self._loaded_memory_query = snapshot["memory_query"]
            if self.searches["memories"].get().strip() != query:
                self.memory_offset = 0
                self._memory_refresh_pending = True
            self.explanation.configure(text=self._mode_text())
            for name in TABS:
                self._render(name)
            self._set_status(notice or "Dados locais atualizados. Selecione um item para ver conteúdo, origem e evidência.")
        def read():
            try:
                return load_snapshot(memory, learning, memory_offset=offset, memory_query=query)
            except Exception as exc:
                if notice:
                    # A confirmed write must not be mistaken for a failed write if reloading fails.
                    raise MemoryError(f"{notice} Falha ao reler os dados: {exc}") from exc
                raise
        return self._submit("Lendo banco local…", read, loaded)

    def _render(self, name):
        if self._closed:
            return
        tree = self.trees[name]
        selection = tree.selection()
        selected = selection[0] if selection else None
        query = self.searches[name].get().strip().casefold()
        # Active rows were filtered against the whole DB by the worker, not just
        # this page. Other tabs keep their existing bounded in-memory filters.
        rows = self.items[name] if name == "memories" else [item for item in self.items[name] if not query or query in " ".join(
            str(value) for value in item.values() if value is not None).casefold() or
            query in KIND_LABELS.get(item["kind"], item["kind"]).casefold()]
        for key in tree.get_children():
            tree.delete(key)
        for item in rows:
            values = (KIND_LABELS.get(item["kind"], item["kind"]), item["title"])
            if name == "memories":
                values += (item.get("created_at", ""), item.get("updated_at", ""), item.get("source", ""))
            else:
                values += (STATUS_LABELS.get(item["status"], item["status"]),
                           item.get("reviewed_at") if name == "history" else item.get("source", ""))
            tree.insert("", "end", iid=str(item["id"]), values=values)
        if name == "memories":
            page = self.memory_page
            first = page["offset"] + 1 if rows else 0
            self.counts[name].configure(text=f"{first}–{page['offset'] + len(rows)} / {page['total']} · {page['active_total']} ativas")
        else:
            self.counts[name].configure(text=f"{len(rows)} / {len(self.items[name])}")
        if selected and tree.exists(selected):
            tree.selection_set(selected)
        self._show_detail(name)

    def _selected(self, name):
        selection = self.trees[name].selection()
        return next((row for row in self.items[name] if selection and str(row["id"]) == selection[0]), None)

    def _show_detail(self, name):
        item = self._selected(name)
        if item is None:
            text = ("Nenhuma proposta pendente. Uma sugestão só aparece se o serviço a registrar com evidência literal do usuário."
                    if name == "pending" and not self.items[name] else "Selecione um item. A lista pode estar filtrada.")
        else:
            state = STATUS_LABELS.get(item["status"], item["status"])
            text = f"{item['title']}\nEstado: {state} | Tipo: {KIND_LABELS.get(item['kind'], item['kind'])}\n"
            source = item.get("source", "")
            text += f"Origem: {source or 'não registrada'}"
            if name == "memories":
                text += f" ({source_label(source)})"
            text += f"\n\nCONTEÚDO\n{item['content']}\n"
            for key, caption in (("created_at", "Criado"), ("updated_at", "Atualizado"),
                                 ("reviewed_at", "Revisado"), ("session_id", "Sessão"),
                                 ("turn_id", "Turno"), ("trigger_text", "Gatilho"),
                                 ("due_at", "Data do lembrete"), ("schedule_time", "Horário"),
                                 ("watch_app", "Aplicativo")):
                if item.get(key):
                    text += f"{caption}: {item[key]}\n"
            if name != "memories":
                text += f"\nEVIDÊNCIA LITERAL REGISTRADA\n{item.get('evidence') or 'não disponível'}\n"
                if name == "pending":
                    existing = self.replacements.get(item["id"])
                    if existing:
                        text += f"\nAPROVAR SUBSTITUI A MEMÓRIA ATUAL\n{existing['content']}\n"
                else:
                    text += ("\nO histórico não registra o tipo de aprovador; 'aprovada' não prova revisão humana. "
                             "Esse estado é da revisão, não garante que este conteúdo ainda é a memória ativa.\n")
                    if item.get("previous_content"):
                        text += f"Conteúdo anterior: {item['previous_content']}\nOrigem anterior: {item.get('previous_source') or 'não registrada'}\n"
            else:
                revisions = [row for row in self.items["history"] if row.get("memory_id") == item["id"]]
                if revisions:
                    text += "\nREVISÕES RETIDAS (não comprovam o conteúdo após edição manual)\n"
                    for revision in revisions[:5]:
                        text += (f"{revision.get('reviewed_at')} | origem da proposta: {revision['source']} | "
                                 f"sessão: {revision.get('session_id') or '—'} | turno: {revision.get('turn_id') or '—'}\n"
                                 f"Conteúdo aprovado: {revision.get('new_content')}\nEvidência: {revision['evidence']}\n\n")
                else:
                    text += "\nSem evidência de revisão retida para esta memória. Inserção manual não gera citação.\n"
        detail = self.details[name]
        detail.configure(state="normal")
        detail.delete("1.0", "end")
        detail.insert("1.0", text)
        detail.configure(state="disabled")
        self._update_controls()

    def _mutation_done(self, notice):
        status = getattr(self.app, "status", None)
        if status is not None:
            status.set(notice)
        refresh_nodes = getattr(self.app, "_refresh_memory_nodes", None)
        # Persistence already succeeded. A graph refresh failure must not invite retrying the write.
        try:
            if callable(refresh_nodes):
                refresh_nodes()
        except Exception as exc:
            notice += f" Falha ao atualizar grafo: {exc}"
        self.refresh(notice=notice)

    def _review_pending(self, approve):
        item = self._selected("pending")
        if item is None or self._busy:
            return False
        text = (f"Aprovar e ativar '{item['title']}'?\n\n{item['content']}\n\n"
                "Mesmo tipo e título substituem a memória existente. Isso não treina o modelo."
                if approve else f"Rejeitar a proposta '{item['title']}'?\nNenhuma memória ativa será criada ou alterada.")
        if not messagebox.askyesno("Confirmar revisão", text, parent=self.dialog):
            return False
        learning = self.learning
        return self._submit("Salvando revisão…", lambda: review_proposal(learning, item["id"], approve),
                            lambda result: self._mutation_done("Proposta aprovada e memória ativada." if approve else "Proposta rejeitada."))

    def _forget_memory(self):
        item = self._selected("memories")
        if item is None or self._busy:
            return False
        # User explicitly chose one-click deletion. The always-visible caption
        # explains immediate logical removal; review/save confirmations stay intact.
        memory = self.memory
        return self._submit("Esquecendo memória…", lambda: forget_memory(memory, item["id"]),
                            lambda result: self._mutation_done("Memória e cópias de aprendizado relacionadas removidas do banco local."))

    def _add_manual_memory(self):
        return self._open_memory_editor(None)

    def _edit_memory(self):
        item = self._selected("memories")
        return self._open_memory_editor(item) if item else None

    def _open_memory_editor(self, record):
        if self._busy or self._closed:
            return None
        if self.editor is not None:
            self.editor.window.lift()
        else:
            self.editor = MemoryEditor(self, record)
        return self.editor

    def _show_metrics(self):
        def loaded(summary):
            text = (f"Logs locais de {summary['date']}\nEventos: {summary['total_events']}\n"
                    f"Autoaprovações registradas: {summary['learning']['auto_approved']}\n"
                    f"Buscas web registradas: {summary['web_search']['total']}\n"
                    f"Bloqueios de loop: {summary['loop_guardian']['blocks']}\n"
                    f"Cache hits: {summary['cache']['hits']}\nFerramentas: {summary['tool_calls']['total']}\n\n"
                    "Resumo da API de até 1000 eventos legíveis; arquivos/linhas ilegíveis podem ser ignorados. "
                    "Contagens não medem qualidade, treino de pesos nem completude da auditoria.")
            self._set_status("Métricas de logs lidas; não são uma medida de qualidade do aprendizado.")
            messagebox.showinfo("Métricas de logs", text, parent=self.dialog)
        return self._submit("Lendo métricas locais…", load_metrics, loaded)

    def _on_destroy(self, event):
        if event.widget is self.dialog:
            self._cleanup()

    def _cleanup(self):
        if self._closed:
            return
        self._closed = True
        self._callbacks = None
        self._memory_refresh_pending = False
        if self._memory_query_after is not None:
            try:
                self.owner.after_cancel(self._memory_query_after)
            except tk.TclError:
                pass
            self._memory_query_after = None
        # Destroying widgets does not delete StringVar.trace_add registrations.
        # Remove their Tcl commands on the owner, breaking query -> callback -> self.
        for variable, trace_id in self._search_traces:
            variable.trace_remove("write", trace_id)
        self._search_traces.clear()
        self.searches.clear()
        if hasattr(self, "status"):
            self.status = None  # Run owned Variable finalizers now, not in a later I/O GC.
        if self._after_id is not None:
            try:
                self.owner.after_cancel(self._after_id)
            except tk.TclError:
                pass  # Owner may already be destroyed; no surviving callback can run.
            self._after_id = None
        if getattr(self.app, "_memory_learning_dialog", None) is self:
            self.app._memory_learning_dialog = None
        if self._previous_grab is not None:
            try:
                if self._previous_grab.winfo_exists():
                    self._previous_grab.grab_set()
            except tk.TclError:
                pass
        # A database operation already in flight may finish; closing is not rollback.
        # Its worker retains only a queue sink and never touches Tk.

    def close(self):
        self._cleanup()
        if self.dialog is not None:
            try:
                self.dialog.destroy()
            except tk.TclError:
                pass


class MemoryEditor:
    def __init__(self, controller, record):
        self.controller, self.record = controller, record
        self._closed = False
        self.window = tk.Toplevel(controller.dialog)
        self.window.title("Editar memória" if record else "Adicionar memória manual")
        self.window.geometry("680x540")
        self.window.minsize(520, 460)
        self.window.configure(bg=COLORS["bg"])
        self.window.transient(controller.dialog)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda event: self.close())
        self.window.bind("<Destroy>", self._on_destroy, add="+")
        body = _frame(self.window, padx=10, pady=10)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(3, weight=1)
        data = record or {}
        self.kind = tk.StringVar(master=self.window, value=data.get("kind", "preferencia"))
        self.title = tk.StringVar(master=self.window, value=data.get("title", ""))
        self.trigger = tk.StringVar(master=self.window, value=data.get("trigger_text", ""))
        self.due = tk.StringVar(master=self.window, value=data.get("due_at") or "")
        self.schedule = tk.StringVar(master=self.window, value=data.get("schedule_time", ""))
        self.watch_app = tk.StringVar(master=self.window, value=data.get("watch_app", ""))
        self.error = tk.StringVar(master=self.window)
        _label(body, text="Tipo").grid(row=0, column=0, sticky="w")
        self.kind_combo = ttk.Combobox(body, textvariable=self.kind, values=KINDS, state="readonly",
                                        style="JarvisMemory.TCombobox", width=12)
        self.kind_combo.grid(row=0, column=1, sticky="ew", pady=3)
        self.kind_combo.bind("<<ComboboxSelected>>", self._conditional)
        _label(body, text="Título (até 120)").grid(row=1, column=0, sticky="w", padx=(0, 8))
        self.title_entry = ttk.Entry(body, textvariable=self.title, width=12, style="JarvisMemory.TEntry")
        self.title_entry.grid(row=1, column=1, sticky="ew", pady=3)
        _label(body, text="Conteúdo (até 1000; SQL até 4000)").grid(row=2, column=0, columnspan=2, sticky="w", pady=(5, 2))
        content_frame = _frame(body)
        content_frame.grid(row=3, column=0, columnspan=2, sticky="nsew")
        content_frame.rowconfigure(0, weight=1)
        content_frame.columnconfigure(0, weight=1)
        self.content = _text(content_frame, height=3, width=12)
        self.content.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(content_frame, orient="vertical", style="JarvisMemory.Vertical.TScrollbar", command=self.content.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.content.configure(yscrollcommand=scroll.set)
        self.content.insert("1.0", data.get("content", ""))
        self.special_entries = {}
        for row, (key, caption, variable) in enumerate((
                ("trigger", "Gatilho (rotina)", self.trigger), ("due", "Data (lembrete)", self.due),
                ("schedule", "Hora (rotina)", self.schedule), ("watch_app", "App (rotina)", self.watch_app)), 4):
            _label(body, text=caption).grid(row=row, column=0, sticky="w", padx=(0, 8))
            entry = self.special_entries[key] = ttk.Entry(body, textvariable=variable, width=12, style="JarvisMemory.TEntry")
            entry.grid(row=row, column=1, sticky="ew", pady=3)
        help_label = _label(body, text="Data opcional: AAAA-MM-DDTHH:MM; hora: HH:MM. Rotina exige gatilho. "
                            "Salvar é manual; tipo/título iguais substituem. Não executa a rotina agora. "
                             "Após Salvar, fechar/cancelar não desfaz gravação iniciada.", wraplength=630)
        help_label.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(5, 3))
        self.error_label = _label(body, textvariable=self.error, wraplength=630)
        self.error_label.configure(fg=COLORS["error"])
        self.error_label.grid(row=9, column=0, columnspan=2, sticky="ew")
        buttons = _frame(body)
        buttons.grid(row=10, column=0, columnspan=2, sticky="ew", pady=(5, 0))
        self.save_button = _button(buttons, "Salvar", self.save)
        self.save_button.pack(side="left")
        self.cancel_button = _button(buttons, "Cancelar", self.close)
        self.cancel_button.pack(side="right")
        body.bind("<Configure>", lambda event: (help_label.configure(wraplength=max(100, event.width - 20)),
                                               self.error_label.configure(wraplength=max(100, event.width - 20))))
        self._conditional()
        self.window.grab_set()
        self.title_entry.focus_set()

    def _conditional(self, event=None):
        routine, reminder = self.kind.get() == "rotina", self.kind.get() == "lembrete"
        for key, entry in self.special_entries.items():
            entry.state(["!disabled"] if (reminder if key == "due" else routine) else ["disabled"])

    def save(self):
        if self.controller._busy:
            return False
        try:
            values = validate_editor_values(self.kind.get(), self.title.get(), self.content.get("1.0", "end-1c"),
                                            self.trigger.get(), self.due.get(), self.schedule.get(), self.watch_app.get())
        except MemoryError as exc:
            self.error.set(str(exc))
            return False
        if self.record is None and not messagebox.askyesno("Salvar memória manual",
                f"Salvar '{values['title']}' como memória ativa?\nMesmo tipo e título substituem um registro existente.", parent=self.window):
            return False
        self.error.set("")
        memory = self.controller.memory
        identifier = self.record["id"] if self.record else None

        def saved(result):
            self.close()
            self.controller._mutation_done("Memória manual salva no banco local.")
        return self.controller._submit("Salvando memória manual…", lambda: save_memory(memory, values, identifier),
                                       saved, on_error=self._set_error)

    def _set_error(self, text):
        if not self._closed:
            self.error.set(text)

    def _on_destroy(self, event):
        if event.widget is self.window:
            self._closed = True
            # No owned Tcl Variable survives the editor. Pending callbacks use
            # _set_error (closed-aware), never a bound StringVar.set.
            for name in ("kind", "title", "trigger", "due", "schedule", "watch_app", "error"):
                setattr(self, name, None)
            if self.controller.editor is self:
                self.controller.editor = None
                if not self.controller._closed:
                    self.controller.dialog.grab_set()

    def close(self):
        if not self._closed:
            self.window.destroy()


def show_memory_learning_dialog(app, owner=None, *, initial_tab="memories"):
    """Open/reuse one dialog per App; caller owns its busy policy and Tk thread."""
    if initial_tab not in TABS:
        raise ValueError(f"initial_tab deve ser um de {TABS!r}")
    existing = getattr(app, "_memory_learning_dialog", None)
    if existing is not None and not existing._closed:
        existing.select_tab(initial_tab)
        existing.dialog.lift()
        return existing
    controller = MemoryLearningDialog(app, owner, initial_tab=initial_tab)
    controller.show()
    app._memory_learning_dialog = controller
    return controller
