"""Delegação HUMANA aos especialistas locais (rascunhos do Ollama; nunca executa nada).

Este diálogo é um ponto de entrada de UI, não uma ferramenta do modelo. O clique em
"Enviar" é a confirmação explícita exigida por SpecialistAgents.submit(approved=True):
a tarefa vai somente ao Ollama local em 127.0.0.1. Os resultados são rascunhos
não confiáveis; nada é aplicado, executado ou memorizado automaticamente.
"""
from __future__ import annotations

from pathlib import Path
import queue
import appearance
import re
import threading
import tkinter as tk
from tkinter import ttk, messagebox

MAX_TASK = 4000
MAX_DRAFT_BYTES = 64 * 1024
_ID = re.compile(r"[a-f0-9]{32}")
_STATUS = {"queued": "na fila", "running": "rodando", "succeeded": "pronto",
           "failed": "falhou", "cancelled": "cancelado", "timeout": "tempo esgotado"}
_TERMINAL = {"succeeded", "failed", "cancelled", "timeout"}
# capability -> (rótulo, dica do que colar no campo de tarefa)
ROLES = {
    "text_review": ("Revisar texto", "Cole o texto a revisar (clareza, erros, tom)."),
    "code_review": ("Revisar código", "Cole o código. Aponta bugs, riscos e melhorias; não executa nada."),
    "explain_error": ("Explicar erro", "Cole a mensagem de erro/traceback/log."),
    "summarize": ("Resumir texto", "Cole o texto a resumir."),
    "translate": ("Traduzir texto", "Escreva o idioma de destino e cole o texto (padrão: português do Brasil)."),
    "scene_plan": ("Planejar cena 3D (Blender)", "Descreva a cena; gera JSON para o creative_delegate."),
    "video_plan": ("Planejar corte de vídeo (FFmpeg)", "Descreva o corte e cite caminhos ABSOLUTOS literais dos arquivos."),
}


def _local_model(app):
    """Nome do modelo do perfil do Jarvis quando ele é Ollama nativo local; senão None."""
    profile = getattr(app, "model_profile", None)
    if (isinstance(profile, dict) and profile.get("preset") == "ollama"
            and not profile.get("allow_cloud") and isinstance(profile.get("model"), str)):
        return profile["model"]
    return None


def read_draft(service, job):
    """Lê draft.txt do job com limites estritos; devolve texto simples."""
    if job.get("status") != "succeeded":
        return (job.get("error") or "Sem rascunho: " + _STATUS.get(job.get("status"), str(job.get("status"))))
    for item in job.get("artifacts", []):
        path = Path(str(item.get("path", "")))
        if path.name != "draft.txt" or not _ID.fullmatch(path.parent.name):
            continue
        try:
            if path.parent.parent.resolve() != Path(service.data_dir).resolve():
                continue
            if path.is_symlink() or not 0 < path.stat().st_size <= MAX_DRAFT_BYTES:
                continue
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return "O rascunho não está mais disponível em disco."


def show_specialists(app):
    from app_panels import _window
    from dialog_focus import activate_child
    existing = getattr(app, "_specialists_dialog", None)
    if existing is not None and existing.winfo_exists():
        activate_child(existing, app.root)
        return existing
    service = getattr(app, "specialist_agents", None)
    if service is None:
        messagebox.showerror("Especialistas", "O serviço de especialistas não está disponível.")
        return None
    dialog, frame = _window(app, "Especialistas locais · rascunhos sob sua revisão", "900x860")
    app._specialists_dialog = dialog
    footer = dialog._jarvis_footer
    results = queue.Queue()
    state = {"signature": None, "shown": None, "probing": False, "queue_text": ""}
    role_by_label = {label: cap for cap, (label, _hint) in ROLES.items()}

    def release(event):
        if event.widget is dialog and getattr(app, "_specialists_dialog", None) is dialog:
            app._specialists_dialog = None
    dialog.bind("<Destroy>", release, add="+")

    ttk.Label(frame, text="ESPECIALISTAS LOCAIS · RASCUNHOS", style="Jarvis.Title.TLabel").pack(anchor="w")
    ttk.Label(frame, text=(
        "Cada especialista é um papel do MESMO modelo Ollama local. A tarefa vai somente ao "
        "Ollama em 127.0.0.1; nada vai à nuvem. O resultado é um rascunho: nada é executado, "
        "aplicado nem memorizado automaticamente. Clicar em Enviar é a sua confirmação."),
        wraplength=820, justify="left").pack(fill="x", pady=(6, 8))

    # ---- nova tarefa ----
    row = ttk.Frame(frame)
    row.pack(fill="x", pady=(0, 4))
    ttk.Label(row, text="Especialista").pack(side="left")
    role_var = tk.StringVar(master=dialog, value=ROLES["text_review"][0])
    role_box = ttk.Combobox(row, textvariable=role_var, state="readonly", width=34,
                            values=[label for label, _hint in ROLES.values()])
    role_box.pack(side="left", padx=8)
    hint = ttk.Label(row, text=ROLES["text_review"][1], wraplength=480, justify="left")
    hint.pack(side="left", padx=4)

    def on_role(_event=None):
        hint.configure(text=ROLES[role_by_label[role_var.get()]][1])
    role_box.bind("<<ComboboxSelected>>", on_role)

    task_text = tk.Text(frame, height=8, wrap="word")
    task_text.pack(fill="x", pady=4)
    counter = ttk.Label(frame, text=f"0/{MAX_TASK}")
    counter.pack(anchor="e")

    def on_task(_event=None):
        counter.configure(text=f"{len(task_text.get('1.0', 'end-1c'))}/{MAX_TASK}")
    task_text.bind("<KeyRelease>", on_task)

    model_label = ttk.Label(frame, text="", wraplength=820, justify="left")
    model_label.pack(fill="x", pady=2)
    gpu_var = tk.BooleanVar(master=dialog, value=bool(service.use_gpu))

    def on_gpu():
        try:
            service.set_gpu(bool(gpu_var.get()))
        except ValueError:
            pass
    ttk.Checkbutton(frame, text="Usar a GPU quando disponível (padrão: só CPU, mais lento)",
                    variable=gpu_var, command=on_gpu).pack(anchor="w")

    def sync_model():
        name = _local_model(app)
        if name:
            try:
                service.set_model(name)
            except ValueError:
                pass
        model_label.configure(text=f"Modelo: {service.model}" + (
            f" (perfil de {appearance.assistant_name(app)})" if name == service.model else " (padrão do módulo)"))

    status_line = ttk.Label(frame, text="", wraplength=820, justify="left")
    status_line.pack(fill="x", pady=4)

    def send():
        task = task_text.get("1.0", "end-1c").strip()
        if not 1 <= len(task) <= MAX_TASK:
            messagebox.showerror("Tarefa inválida", f"Escreva de 1 a {MAX_TASK} caracteres.", parent=dialog)
            return
        sync_model()
        receipt = service.submit(role_by_label[role_var.get()], task, approved=True)
        if receipt.get("status") == "rejected":
            messagebox.showerror("Tarefa não enviada", str(receipt.get("error", "Recusada.")), parent=dialog)
            return
        status_line.configure(text="Enviado ao Ollama local. Acompanhe a fila abaixo.")
        state["shown"] = receipt["id"]
        state["signature"] = None
        refresh()

    def verify():
        if state["probing"]:
            return
        sync_model()
        state["probing"] = True
        status_line.configure(text="Verificando o Ollama local…")

        def work():
            try:
                results.put(("probe", service.probe(approved=True)))
            except Exception as exc:  # nunca derruba a UI
                results.put(("probe", {"status": "ollama_unreachable", "error": f"{type(exc).__name__}: {exc}"}))
        threading.Thread(target=work, daemon=True, name="jarvis-specialist-probe").start()

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=4)
    send_button = ttk.Button(buttons, text="Enviar ao Ollama local", command=send)
    send_button.pack(side="left")
    ttk.Button(buttons, text="Verificar Ollama", command=verify).pack(side="left", padx=8)

    # ---- fila e resultados ----
    ttk.Separator(frame).pack(fill="x", pady=8)
    ttk.Label(frame, text="Fila e entregas", style="Jarvis.Title.TLabel").pack(anchor="w")
    tree = ttk.Treeview(frame, columns=("role", "status"), show="headings", height=6, selectmode="browse")
    tree.heading("role", text="Especialista")
    tree.heading("status", text="Situação")
    tree.column("role", width=360)
    tree.column("status", width=160)
    tree.pack(fill="x", pady=4)
    output = tk.Text(frame, height=12, wrap="word", state="disabled")
    output.pack(fill="both", expand=True, pady=4)

    def selected_id():
        picked = tree.selection()
        return picked[0] if picked and _ID.fullmatch(picked[0]) else None

    def show(identifier):
        job = service.query(identifier)
        text = read_draft(service, job)
        output.configure(state="normal")
        output.delete("1.0", "end")
        output.insert("1.0", text)
        output.configure(state="disabled")
        state["shown"] = (identifier, job.get("status"))

    def on_select(_event=None):
        identifier = selected_id()
        if identifier:
            show(identifier)
    tree.bind("<<TreeviewSelect>>", on_select)

    def cancel():
        identifier = selected_id()
        if identifier:
            service.cancel(identifier, approved=True)  # clique humano = confirmação
            refresh()

    def copy():
        text = output.get("1.0", "end-1c")
        if text.strip():
            dialog.clipboard_clear()
            dialog.clipboard_append(text)
            status_line.configure(text="Rascunho copiado para a área de transferência.")

    actions = ttk.Frame(frame)
    actions.pack(fill="x", pady=4)
    ttk.Button(actions, text="Cancelar selecionado", command=cancel).pack(side="left")
    ttk.Button(actions, text="Copiar rascunho", command=copy).pack(side="left", padx=8)

    def refresh():
        data = service.status()
        jobs = list(reversed(data.get("jobs", [])))
        signature = tuple((job["id"], job["status"]) for job in jobs)
        if signature != state["signature"]:
            state["signature"] = signature
            keep = selected_id()
            tree.delete(*tree.get_children())
            for job in jobs:
                label = ROLES.get(job.get("capability"), (job.get("capability", "?"), ""))[0]
                tree.insert("", "end", iid=job["id"], values=(label, _STATUS.get(job["status"], job["status"])))
            target = keep
            wanted = state["shown"][0] if isinstance(state["shown"], tuple) else state["shown"]
            if target is None and wanted in {job["id"] for job in jobs}:
                target = wanted
            if target and tree.exists(target):
                tree.selection_set(target)
        # Mostra o rascunho assim que o job selecionado muda de situação (ex.: rodando → pronto).
        identifier = selected_id()
        if identifier:
            job = next((item for item in jobs if item["id"] == identifier), None)
            if job is not None and state["shown"] != (identifier, job["status"]):
                show(identifier)
        queue_text = (f"Rodando: {data['active'][:8]}… · " if data.get("active") else "") + \
            f"Na fila: {data.get('pending', 0)}/{data.get('max_pending', 2)}"
        if not state["probing"] and status_line.cget("text") in ("", state["queue_text"]):
            status_line.configure(text=queue_text)
        state["queue_text"] = queue_text

    def poll():
        if not dialog.winfo_exists():
            return
        try:
            while True:
                kind, value = results.get_nowait()
                if kind == "probe":
                    state["probing"] = False
                    verdict = value.get("status")
                    model = value.get("model", service.model)
                    status_line.configure(text={
                        "available": f"Ollama acessível e modelo {model} instalado.",
                        "model_missing": f"Ollama acessível, mas o modelo {model} NÃO está instalado "
                                         f"(instale por conta própria: ollama pull {model}).",
                        "ollama_unreachable": "Ollama não respondeu em 127.0.0.1:11434. Inicie o Ollama.",
                    }.get(verdict, str(value.get("error", "Verificação inconclusiva."))))
        except queue.Empty:
            pass
        refresh()
        dialog._jarvis_after(600, poll)

    sync_model()
    ttk.Button(footer, text="Fechar", command=dialog.destroy).pack(side="right")
    refresh()
    dialog._jarvis_after(600, poll)
    activate_child(dialog, app.root)
    return dialog
