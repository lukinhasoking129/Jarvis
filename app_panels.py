"""Human-operated dialogs. They do not expose a shell or jobs to the model."""
from __future__ import annotations

import json
from pathlib import Path
import queue
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
import appearance
import assistant_names


def _window(app, title, size="820x600"):
    """Shared visual chrome only; every action/confirmation remains in its dialog."""
    from desktop_theme import BG, PANEL, CYAN, FG, BORDER, install_theme, style_tree
    dialog = tk.Toplevel(app.root)
    dialog.title(title)
    if app.root.winfo_viewable():
        dialog.transient(app.root)
    width, height = (int(value) for value in size.split("x"))
    dialog.geometry(f"{min(width, dialog.winfo_screenwidth() - 60)}x"
                    f"{min(height, dialog.winfo_screenheight() - 80)}")
    dialog.minsize(640, 420)
    dialog.configure(bg=BG)
    install_theme(dialog)
    header = tk.Frame(dialog, bg=BG, padx=22, pady=16)
    header.pack(fill="x")
    tk.Label(header, text="J /", bg=BG, fg=CYAN, font=("Segoe UI", 19, "bold")).pack(side="left")
    heading = tk.Label(header, text=title, bg=BG, fg=FG, font=("Segoe UI", 12, "bold"),
                       anchor="w", justify="left", wraplength=700)
    heading.pack(side="left", fill="x", expand=True, padx=(14, 0))
    footer = dialog._jarvis_footer = ttk.Frame(dialog, padding=(20, 12))
    footer.pack(side="bottom", fill="x")
    tk.Frame(dialog, bg=BORDER, height=1).pack(side="bottom", fill="x")
    viewport = tk.Frame(dialog, bg=PANEL)
    viewport.pack(fill="both", expand=True, padx=16, pady=(0, 8))
    canvas = tk.Canvas(viewport, bg=PANEL, highlightthickness=0, bd=0)
    scrollbar = ttk.Scrollbar(viewport, orient="vertical", command=canvas.yview,
                              style="Jarvis.Vertical.TScrollbar")
    scrollbar.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    canvas.configure(yscrollcommand=scrollbar.set)
    frame = ttk.Frame(canvas, padding=14)
    item = canvas.create_window(0, 0, anchor="nw", window=frame)
    state = {"after": None, "closed": False, "footer_width": None}
    timers = set()

    def schedule(delay, callback):
        if state["closed"]:
            return None
        holder = []
        def run():
            timers.discard(holder[0])
            if not state["closed"]:
                callback()
        identifier = dialog.after(delay, run)
        holder.append(identifier)
        timers.add(identifier)
        return identifier
    dialog._jarvis_after = schedule

    def region(_event=None):
        if not state["closed"]:
            canvas.configure(scrollregion=canvas.bbox("all"))

    def resize(event):
        canvas.itemconfigure(item, width=event.width)
        heading.configure(wraplength=max(180, event.width - 70))
        for child in frame.winfo_children():
            if isinstance(child, (ttk.Label, tk.Label)):
                child.configure(wraplength=max(180, event.width - 32))
        region()

    def flow(_event=None):
        width = max(180, footer.winfo_width() - 40)
        if width == state["footer_width"]:
            return
        state["footer_width"] = width
        # Action rows keep their callbacks and order; only geometry changes.
        for parent in (footer, *footer.winfo_children()):
            buttons = [child for child in parent.winfo_children() if isinstance(child, ttk.Button)]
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

    def finish():
        state["after"] = None
        if not state["closed"]:
            style_tree(frame)
            style_tree(footer)
            state["footer_width"] = None
            flow()
            region()

    def cleanup(event):
        if event.widget is dialog:
            state["closed"] = True
            for identifier in tuple(timers):
                dialog.after_cancel(identifier)
            timers.clear()
            if state["after"] is not None:
                dialog.after_cancel(state["after"])
                state["after"] = None

    def wheel(event):
        if not isinstance(event.widget, (tk.Text, tk.Listbox, ttk.Treeview, ttk.Combobox)):
            if viewport.winfo_rooty() <= event.y_root <= viewport.winfo_rooty() + viewport.winfo_height():
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
                return "break"

    frame.bind("<Configure>", region, add="+")
    canvas.bind("<Configure>", resize, add="+")
    footer.bind("<Configure>", flow, add="+")
    dialog.bind("<MouseWheel>", wheel, add="+")
    dialog.bind("<Escape>", lambda event: dialog.destroy(), add="+")
    dialog.bind("<Destroy>", cleanup, add="+")
    state["after"] = dialog.after_idle(finish)
    return dialog, frame


def personality_dialog(app):
    if app.busy:
        return
    from personality import DEFAULT_PROFILE
    dialog, frame = _window(app, "Personalidade • regras de segurança não são editáveis")
    ttk.Label(frame, text="Personaliza os três modos na próxima sessão/turno. Não concede permissões, "
              "não altera modelos nem treina pesos. Nunca inclua credenciais.", wraplength=760).pack(fill="x")
    fields = {}
    profile = dict(app.profile)
    for key in ("nome", "idioma", "tom", "detalhe", "diretrizes", "finalidade"):
        ttk.Label(frame, text=key.capitalize()).pack(anchor="w", pady=(6, 1))
        widget = tk.Text(frame, height=3 if key in ("diretrizes", "finalidade") else 1,
                         wrap="word", font=("Segoe UI", 10))
        widget.insert("1.0", str(profile.get(key, DEFAULT_PROFILE.get(key, ""))))
        widget.pack(fill="x")
        fields[key] = widget

    def save(reset=False):
        try:
            previous_name = (app.profile or {}).get("nome")
            if reset:
                if not messagebox.askyesno("Restaurar", "Restaurar o perfil padrão?", parent=dialog):
                    return
                app.profile = app.profile_store.reset()
            else:
                candidate = {key: widget.get("1.0", "end").strip() for key, widget in fields.items()}
                app.profile = app.profile_store.save(candidate)
            # Nome do perfil virou nome do assistente (sem laço: o perfil já está salvo).
            assistant_names.follow_profile_name(app, previous_name)
            app.status.set("Perfil salvo. Permissões de execução permanecem inalteradas.")
            dialog.destroy()
        except (ValueError, OSError) as exc:
            messagebox.showerror("Perfil não salvo", str(exc), parent=dialog)

    buttons = ttk.Frame(dialog._jarvis_footer)
    buttons.pack(fill="x", pady=12)
    ttk.Button(buttons, text="Salvar", command=save).pack(side="left")
    ttk.Button(buttons, text="Restaurar padrão", command=lambda: save(True)).pack(side="left", padx=8)
    ttk.Button(buttons, text="Cancelar", command=dialog.destroy).pack(side="right")


def phone_dialog(app):
    from phone_link import detect_phone_link, open_phone_link
    dialog, frame = _window(app, "iPhone • Vincular ao Celular", "760x580")
    text = ScrolledText(frame, wrap="word", height=19)
    text.pack(fill="both", expand=True)
    text.insert("end", "O pareamento, permissões, notificações, ligações e mensagens são operados no "
                f"Vincular ao Celular do Windows. {appearance.assistant_name(app)} não lê mensagens nem usa uma API privada.\n\n"
                "Windows 10 (maio/2019+) ou 11, Bluetooth LE e iOS 16+ são os requisitos oficiais. "
                "A disponibilidade real de cada recurso precisa ser testada com seu iPhone. "
                "Notificações podem expor códigos de autenticação. Não pareie um PC compartilhado.\n\n")
    text.configure(state="disabled")
    replies = queue.Queue()

    def check():
        threading.Thread(target=lambda: replies.put(detect_phone_link()), daemon=True).start()

    def poll():
        if not dialog.winfo_exists():
            return
        try:
            value = replies.get_nowait()
            text.configure(state="normal")
            text.insert("end", json.dumps(value, ensure_ascii=False, indent=2) + "\n")
            text.configure(state="disabled")
        except queue.Empty:
            pass
        dialog._jarvis_after(200, poll)

    def launch():
        try:
            if not open_phone_link():
                raise RuntimeError("Não foi possível abrir o Vincular ao Celular. Abra-o pelo menu Iniciar.")
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror("Vincular ao Celular", str(exc), parent=dialog)

    ttk.Button(dialog._jarvis_footer, text="Detectar requisitos (sem parear)", command=check).pack(side="left", pady=10)
    ttk.Button(dialog._jarvis_footer, text="Abrir Vincular ao Celular", command=launch).pack(side="left", padx=8)
    ttk.Button(dialog._jarvis_footer, text="Fechar", command=dialog.destroy).pack(side="right")
    poll()


def _project_manifest(root):
    from input_manifest import build_manifest
    # Only explicit first-party source/test folders, never recursive dependencies,
    # reference repositories, credentials, databases, user profiles or models.
    paths = []
    for pattern in ("*.py", "tests/*.py", "local_providers/*.py"):
        paths.extend(path.relative_to(root).as_posix() for path in root.glob(pattern) if path.is_file())
    # Layout unit tests import this side-effect-free measurement helper. Keep
    # the snapshot self-contained without granting all tools/ model validators.
    helper = root / "tools" / "validate_cinematic.py"
    if helper.is_file():
        paths.append("tools/validate_cinematic.py")
    return build_manifest(root, sorted(set(paths)))


def jobs_dialog(app):
    dialog, frame = _window(app, "Tarefas headless • não é um sandbox", "920x610")
    ttk.Label(frame, text="Uma tarefa por vez; até quatro em espera. Job Object limita CPU/RAM e encerra a árvore. "
              "Código aprovado ainda pode acessar arquivos e rede com sua conta. Não há agentes Codex/Claude "
              "nem comandos livres. Conversar cancela as tarefas antes da inferência.", wraplength=860).pack(fill="x")
    tree = ttk.Treeview(frame, columns=("name", "status", "seconds"), show="headings", height=8)
    for key, label in (("name", "Receita"), ("status", "Estado"), ("seconds", "Segundos")):
        tree.heading(key, text=label)
    tree.pack(fill="x", pady=10)
    details = ScrolledText(frame, height=12, wrap="word")
    details.pack(fill="both", expand=True)

    def launch(kind):
        if app.busy:
            messagebox.showinfo("Sessão ativa", "Pause a conversa antes de iniciar uma tarefa.", parent=dialog)
            return
        from job_supervisor import JobRecipe
        try:
            root = Path(__file__).resolve().parent
            manifest = _project_manifest(root)
            names = "\n".join(entry.relative_path for entry in manifest.entries)
            if not messagebox.askyesno("Aprovar código de confiança", "Executar esta receita sobre uma cópia dos "
                    f"{len(manifest.entries)} arquivos de código de {appearance.assistant_name(app)}?\n\nSHA-256: {manifest.sha256}\n"
                    "Não execute se o projeto contiver código de terceiros não revisado. Nenhum pacote será instalado.\n\n"
                    + names[:2600], parent=dialog):
                return
            if kind == "tests":
                args = ("-m", "unittest", "discover", "-s", "tests", "-v")
                timeout, title = 300, f"Testes de {appearance.assistant_name(app)}"
            else:
                # Fixed recipe. compileall compiles; it does not import the source.
                args = ("-m", "compileall", "-q", ".")
                timeout, title = 600, "Compilar fontes Python"
            recipe = JobRecipe(title, str(Path(sys.executable).resolve()), args, root,
                               timeout_seconds=timeout, memory_mb=2048, cpu_percent=25)
            app.jobs.submit(recipe, trusted=True, manifest=manifest)
        except (ValueError, OSError, RuntimeError) as exc:
            messagebox.showerror("Tarefa não iniciada", str(exc), parent=dialog)

    def show(_event=None):
        selected = tree.selection()
        if not selected:
            return
        result = app.jobs.get(selected[0])
        details.configure(state="normal")
        details.delete("1.0", "end")
        details.insert("end", str(result))
        log = getattr(result, "log_path", None)
        if log and Path(log).is_file():
            details.insert("end", "\n\n" + Path(log).read_bytes()[:1_000_000].decode("utf-8", "replace"))
        details.configure(state="disabled")

    def cancel():
        for identifier in tree.selection():
            app.jobs.cancel(identifier)

    def poll():
        if not dialog.winfo_exists() or app.closed:
            return
        selected = tree.selection()
        for item in tree.get_children():
            tree.delete(item)
        for result in app.jobs.list_jobs():
            tree.insert("", "end", iid=result.id, values=(result.name, result.status, f"{result.seconds:.1f}"))
        for item in selected:
            if tree.exists(item):
                tree.selection_add(item)
        dialog._jarvis_after(500, poll)

    row = ttk.Frame(dialog._jarvis_footer)
    row.pack(fill="x", pady=10)
    ttk.Button(row, text=f"Testes de {appearance.assistant_name(app)}", command=lambda: launch("tests")).pack(side="left")
    ttk.Button(row, text="Compilar fontes", command=lambda: launch("compile")).pack(side="left", padx=8)
    ttk.Button(row, text="Cancelar selecionada", command=cancel).pack(side="left")
    ttk.Button(row, text="Fechar", command=dialog.destroy).pack(side="right")
    tree.bind("<<TreeviewSelect>>", show)
    poll()


def analysis_dialog(app):
    dialog, frame = _window(app, "Análise estática autorizada • nunca executar o alvo", "920x700")
    ttk.Label(frame, text="Código/documentos, HTML/CSS, PE e HAR/especificações. Somente arquivos explícitos; "
              "sem descompilar algoritmos proprietários, contornar proteção, executar binários ou capturar tráfego. "
              "50 MB/500 arquivos no máximo. Inferências são separadas das evidências.", wraplength=860).pack(fill="x")
    kind = tk.StringVar(value="code")
    ttk.Combobox(frame, textvariable=kind, values=("code", "document", "interface", "binary", "protocol"),
                 state="readonly").pack(anchor="w", pady=8)
    objective = ttk.Entry(frame)
    objective.insert(0, "Descrever estrutura, dependências, entradas e limitações com evidências.")
    objective.pack(fill="x")
    allow_json = tk.BooleanVar(value=False)
    ttk.Checkbutton(frame, text="Autorizar explicitamente leitura de JSON/HAR selecionados (nunca credenciais)",
                    variable=allow_json).pack(anchor="w", pady=8)
    url_row = ttk.Frame(frame)
    url_row.pack(fill="x", pady=(0, 8))
    url_value = ttk.Entry(url_row)
    url_value.pack(side="left", fill="x", expand=True)
    url_value.insert(0, "https://")
    web_replies = queue.Queue()
    web_stop = threading.Event()
    dialog.bind("<Destroy>", lambda event: web_stop.set() if event.widget is dialog else None, add="+")

    def inspect_url():
        from web_research import WebResearch, WebResearchError, validate_url
        from memory import _contains_secret
        try:
            url = validate_url(url_value.get().strip())
            if _contains_secret(url):
                raise ValueError("A URL parece conter credenciais ou segredos.")
            if not messagebox.askyesno("Autorizar leitura pública", "Enviar somente esta URL ao servidor remoto?\n\n"
                    + url + "\n\nUsa HTTPS público, sem cookies/JavaScript. Não envia seus arquivos. "
                    "O relatório é um trecho de texto, não reprodução do site nem captura visual.", parent=dialog):
                return
            if state.get("web") is None:
                state["web"] = WebResearch(enabled=True, stop_event=web_stop,
                    budget_path=Path(app.data_dir) / "pesquisa.sqlite3")
            if state.get("web_busy"):
                return
            state["web_busy"] = True
            web = state["web"]
            def work():
                try:
                    web.reset_turn()
                    web_replies.put(web.read_authorized_page(url, authorized=True))
                except Exception as exc:
                    web_replies.put({"ok": False, "erro": type(exc).__name__ + ": falha na leitura pública."})
                finally:
                    web_replies.put(None)
            threading.Thread(target=work, daemon=True).start()
        except (ValueError, OSError, WebResearchError) as exc:
            messagebox.showerror("URL recusada", str(exc), parent=dialog)

    ttk.Button(url_row, text="Ler URL pública (confirmar)", command=inspect_url).pack(side="left", padx=6)
    output = ScrolledText(frame, wrap="word", height=20)
    output.pack(fill="both", expand=True)
    state = {"job": None, "shown": False}

    def note(value):
        output.delete("1.0", "end")
        output.insert("end", value)

    def select():
        if app.busy:
            messagebox.showinfo("Sessão ativa", "Pause a conversa para analisar sem disputar recursos.", parent=dialog)
            return
        files = filedialog.askopenfilenames(parent=dialog, title="Selecione apenas arquivos que você está autorizado a analisar")
        if not files:
            return
        from input_manifest import build_manifest
        from job_supervisor import JobRecipe
        import os
        try:
            # Keep the selected lexical path: resolving here would hide a link
            # before the manifest can reject it and its reparse ancestors.
            selected = [Path(os.path.abspath(file)) for file in files]
            root = Path(os.path.commonpath([str(path.parent) for path in selected]))
            paths = [path.relative_to(root).as_posix() for path in selected]
            manifest = build_manifest(root, paths, allow_json=allow_json.get())
            if not messagebox.askyesno("Autorizar análise estática", "Confirmo que posso analisar estes arquivos. "
                    "Somente leitura estática, sem rodar seu conteúdo.\n\n" + "\n".join(paths)[:2800]
                    + f"\n\nManifesto SHA-256: {manifest.sha256}", parent=dialog):
                return
            request = {"kind": kind.get(), "root": ".", "paths": paths,
                       "objective": objective.get(), "allow_json": allow_json.get()}
            folder = Path(app.data_dir) / "analysis_requests"
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", suffix=".json", prefix="request-", dir=folder,
                                              encoding="utf-8", delete=False) as stream:
                json.dump(request, stream, ensure_ascii=False)
                request_path = stream.name
            recipe = JobRecipe("Análise estática", str(Path(sys.executable).resolve()),
                               ("-I", str(Path(__file__).with_name("analysis_workbench.py")), "--request", request_path,
                                "--output", "result.json"), root, timeout_seconds=60, memory_mb=512, cpu_percent=25)
            state.update(job=app.jobs.submit(recipe, trusted=True, manifest=manifest), shown=False)
            note("Análise enfileirada. Limite 60 s / 512 MB. A conversa tem prioridade e cancela a tarefa.")
        except (ValueError, OSError, RuntimeError) as exc:
            messagebox.showerror("Análise recusada", str(exc), parent=dialog)

    def poll():
        if not dialog.winfo_exists() or app.closed:
            web_stop.set()
            return
        try:
            while True:
                value = web_replies.get_nowait()
                if value is None:
                    state["web_busy"] = False
                else:
                    note(json.dumps(value, ensure_ascii=False, indent=2))
        except queue.Empty:
            pass
        if state["job"] and not state["shown"]:
            result = app.jobs.get(state["job"])
            if result is None:
                state["shown"] = True
                note("O relatório já não está no histórico de 20 tarefas.")
            elif result.status not in ("queued", "pending", "running"):
                state["shown"] = True
                path = Path(result.snapshot_dir) / "result.json" if result.snapshot_dir else None
                if path is not None and path.is_file() and path.stat().st_size <= 20_000_000:
                    note(path.read_bytes().decode("utf-8", "replace"))
                else:
                    note(f"Estado: {result.status}\n{result.error}\nNenhum relatório válido foi produzido.")
        dialog._jarvis_after(500, poll)

    row = ttk.Frame(dialog._jarvis_footer)
    row.pack(fill="x", pady=10)
    ttk.Button(row, text="Selecionar arquivos e analisar", command=select).pack(side="left")
    ttk.Button(row, text="Cancelar", command=lambda: app.jobs.cancel(state["job"]) if state["job"] else None).pack(side="left", padx=8)
    ttk.Button(row, text="Fechar", command=dialog.destroy).pack(side="right")
    poll()
