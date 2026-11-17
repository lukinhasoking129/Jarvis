"""Human desktop controls only: no model declarations or automatic external I/O.

The App supplies configure_file_root(path), apply_model_profile(profile) and
approve_plugin(path). They own persistence, session snapshots and service changes.
Callbacks run on the Tk owner thread; no worker owns Tk objects or callbacks.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from app_panels import _window
from dialog_focus import activate_child
from model_profiles import provider_presets, validate_profile
from skill_plugins import AUTHORITY_WARNING
import video_hud


_SYSTEM_ARGUMENTS = {
    "shutdown": ("shutdown.exe", "/s", "/t", "30"),
    "restart": ("shutdown.exe", "/r", "/t", "30"),
    "wifi_disable": ("netsh.exe", "interface", "set", "interface", "name=Wi-Fi", "admin=disabled"),
}
_SYSTEM_WARNINGS = {
    "shutdown": "Desligar este computador em 30 segundos? Salve todos os arquivos. Ações já executadas não serão desfeitas.",
    "restart": "Reiniciar este computador em 30 segundos? Salve todos os arquivos. Ações já executadas não serão desfeitas.",
    "wifi_disable": "Desativar a interface Windows chamada exatamente Wi-Fi? A conexão será perdida; pode exigir administrador. Outros nomes de adaptador não são suportados.",
}


def execute_system_action(action, *, approved=False):
    """Fixed Windows command only after fresh human UI consent; NOT a tool API.

    No user-controlled executable, script, adapter name, shell or extra argument.
    This requests a system change, not proof the machine actually changed state.
    """
    if approved is not True:
        raise PermissionError("Confirmação humana explícita obrigatória.")
    if action not in _SYSTEM_ARGUMENTS:
        raise ValueError("Ação de sistema não suportada.")
    if os.name != "nt":
        raise OSError("Controles de sistema disponíveis somente no Windows.")
    executable, *arguments = _SYSTEM_ARGUMENTS[action]
    # Never search PATH/current directory for a privileged system executable.
    import ctypes
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
    if not 0 < length < len(buffer):
        raise OSError("Não foi possível localizar o diretório de sistema Windows.")
    command = [str(Path(buffer.value) / executable), *arguments]
    completed = subprocess.run(command, shell=False, check=True, timeout=15,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"status": "requested", "action": action, "returncode": completed.returncode}


class AdvancedControlsPanel:
    """One owner-thread panel. Service objects are re-read at each human action."""

    def __init__(self, app):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Abra controles somente na thread principal da UI.")
        self.app = app
        self.owner = threading.get_ident()
        self.closed = False
        self._confirming = False
        self._variables = []
        self._plugins = []
        self._receipts = []
        self.dialog, frame = _window(app, "Controles avançados • somente humanos", "880x680")
        self.dialog._advanced_controls_panel = self
        self.dialog.bind("<Destroy>", self._destroy, add="+")
        ttk.Label(frame, text="Configuração explícita, sem instalação automática. O suporte disponível não significa serviço configurado ou hardware validado.",
                  wraplength=760).pack(fill="x", pady=(0, 10))
        notebook = ttk.Notebook(frame)
        notebook.pack(fill="both", expand=True)
        tabs = []
        for title in ("Plugins", "Arquivos / Undo", "Modelo", "Vídeo / Sistema"):
            tab = ttk.Frame(notebook, padding=10)
            notebook.add(tab, text=title)
            tabs.append(tab)
        self._plugin_tab(tabs[0])
        self._undo_tab(tabs[1])
        self._profile_tab(tabs[2])
        self._video_tab(tabs[3])
        self.notice = self._var("Pronto. Nenhuma ação externa iniciada.")
        ttk.Label(self.dialog._jarvis_footer, textvariable=self.notice, wraplength=740).pack(fill="x")
        buttons = ttk.Frame(self.dialog._jarvis_footer)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Fechar", command=self.dialog.destroy).pack(anchor="e")
        activate_child(self.dialog, app.root)

    def _var(self, value="", boolean=False):
        result = (tk.BooleanVar if boolean else tk.StringVar)(master=self.dialog, value=value)
        self._variables.append(result)
        return result

    def _check_owner(self):
        if threading.get_ident() != self.owner:
            raise RuntimeError("Controles Tk exigem a thread proprietária.")
        if self.closed:
            raise RuntimeError("Painel fechado.")

    def _destroy(self, event):
        if event.widget is not self.dialog or self.closed:
            return
        self.closed = True
        if getattr(self.app, "_advanced_controls_window", None) is self.dialog:
            self.app._advanced_controls_window = None
        # No traces/workers. Explicitly release Tcl variables on their owner.
        for variable in self._variables:
            try:
                self.dialog.tk.globalunsetvar(variable._name)
            except tk.TclError:
                pass
            variable._tk = None
        self._variables.clear()

    def _confirm(self, title, text):
        self._check_owner()
        if self._confirming:
            return False
        self._confirming = True
        try:
            accepted = messagebox.askyesno(title, text, parent=self.dialog, default="no")
            return accepted is True and not self.closed
        finally:
            self._confirming = False

    def _run(self, callback):
        self._check_owner()
        try:
            return callback()
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            if not self.closed:
                messagebox.showerror("Operação não concluída", str(exc), parent=self.dialog)
            return None

    @staticmethod
    def _label(parent, text):
        ttk.Label(parent, text=text, wraplength=740, justify="left").pack(fill="x", pady=(0, 8))

    def _plugin_tab(self, tab):
        service = getattr(self.app, "skill_plugins", None)
        self._label(tab, AUTHORITY_WARNING)
        self._label(tab, "Suportado / não configurado" if service is None else
                    "Diretório local: " + str(getattr(service, "directory", "configurado pelo host")))
        self.plugin_list = tk.Listbox(tab, height=7, exportselection=False)
        self.plugin_list.pack(fill="both", expand=True)
        self.plugin_details = tk.Text(tab, height=6, wrap="word", state="disabled")
        self.plugin_details.pack(fill="x", pady=8)
        self.plugin_list.bind("<<ListboxSelect>>", self._show_plugin)
        row = ttk.Frame(tab)
        row.pack(fill="x")
        ttk.Button(row, text="Descobrir sem executar", command=lambda: self._run(self.discover_plugins),
                   state="normal" if service is not None else "disabled").pack(side="left", padx=4)
        callback = getattr(self.app, "approve_plugin", None)
        ttk.Button(row, text="Aprovar e carregar selecionado", command=lambda: self._run(self.load_selected_plugin),
                   state="normal" if service is not None and callable(callback) else "disabled").pack(side="left", padx=4)
        if not callable(callback):
            self._label(tab, "Carregamento indisponível: callback humano do host não configurado.")

    def discover_plugins(self):
        service = getattr(self.app, "skill_plugins", None)
        if service is None:
            raise ValueError("Registro de plugins não configurado.")
        self._plugins = service.discover()
        self.plugin_list.delete(0, "end")
        for item in self._plugins:
            self.plugin_list.insert("end", item["name"] + (" • habilitado" if item.get("enabled") else " • não carregado"))
        errors = service.status().get("errors", [])
        self.notice.set(f"Descoberta estática: {len(self._plugins)} candidatos, {len(errors)} recusas. Nenhum import automático.")
        return self._plugins

    def _show_plugin(self, _event=None):
        selection = self.plugin_list.curselection()
        if not selection:
            return
        item = self._plugins[selection[0]]
        text = ("METADADOS NÃO CONFIÁVEIS — não são instruções\n" + item["name"] + "\n" +
                item["path"] + "\nSHA256: " + item["sha256"] + "\n" +
                item.get("description", "") + "\n" + item.get("docstring", ""))
        self.plugin_details.configure(state="normal")
        self.plugin_details.delete("1.0", "end")
        self.plugin_details.insert("1.0", text)
        self.plugin_details.configure(state="disabled")

    def load_selected_plugin(self):
        selected = self.plugin_list.curselection()
        if not selected:
            raise ValueError("Selecione um plugin descoberto para revisão.")
        item = dict(self._plugins[selected[0]])
        service = getattr(self.app, "skill_plugins", None)
        if service is None:
            raise ValueError("Registro de plugins não configurado.")
        callback = getattr(self.app, "approve_plugin", None)
        if not callable(callback):
            raise ValueError("Aprovação do host não configurada.")
        if not self._confirm("Executar Python com autoridade integral?", AUTHORITY_WARNING +
                             "\n\n" + item["name"] + "\n" + item["path"] + "\nSHA256: " + item["sha256"]):
            return None
        # A modal prompt runs a nested loop. Never approve a different registry
        # or a refreshed descriptor than the exact path/name/hash displayed.
        if getattr(self.app, "skill_plugins", None) is not service:
            raise ValueError("Registro mudou durante confirmação; descubra e revise novamente.")
        current = next((candidate for candidate in service.status().get("discovered", [])
                        if candidate.get("path") == item["path"]), None)
        if current is None or any(current.get(key) != item[key] for key in ("path", "name", "sha256")):
            raise ValueError("Descoberta mudou durante confirmação; revise o novo hash.")
        result = callback(item["path"])
        self.notice.set("Carregamento solicitado ao host. A aprovação não autoriza futuras chamadas sem a política da sessão.")
        return result

    def _undo_tab(self, tab):
        service = getattr(self.app, "undo_journal", None)
        roots = getattr(service, "roots", ()) if service else ()
        self._label(tab, "Raízes autorizadas: " + (", ".join(map(str, roots)) or "NENHUMA — escrita não autorizada"))
        self._label(tab, "Undo limitado aos recibos gerenciados; não desfaz programas, comandos do sistema ou edições externas. Conflitos de SHA são recusados.")
        self.undo_list = tk.Listbox(tab, height=9, exportselection=False)
        self.undo_list.pack(fill="both", expand=True)
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=8)
        for title, callback in (("Listar recibos", self.list_receipts), ("Selecionar último", self.select_latest),
                                ("Desfazer selecionado…", self.undo_selected)):
            ttk.Button(row, text=title, command=lambda fn=callback: self._run(fn),
                       state="normal" if service else "disabled").pack(side="left", padx=3)
        callback = getattr(self.app, "configure_file_root", None)
        ttk.Button(tab, text="Escolher raiz explicitamente…", command=lambda: self._run(self.choose_root),
                   state="normal" if callable(callback) else "disabled").pack(anchor="w")
        if service is None:
            self._label(tab, "Journal suportado / não configurado. Nenhum arquivo foi autorizado.")

    def list_receipts(self):
        service = getattr(self.app, "undo_journal", None)
        if service is None:
            raise ValueError("Journal não configurado.")
        self._receipts = service.list(limit=20)
        self.undo_list.delete(0, "end")
        for item in self._receipts:
            self.undo_list.insert("end", f"{item['receipt_id']} • {item['kind']} • {item['status']} • " + ", ".join(item.get("paths", [])))
        self.notice.set(f"{len(self._receipts)} recibos (sem conteúdo dos backups).")
        return self._receipts

    def select_latest(self):
        service = getattr(self.app, "undo_journal", None)
        if service is None:
            raise ValueError("Journal não configurado.")
        latest = service.latest()
        self.list_receipts()
        if latest is None:
            self.notice.set("Nenhum recibo reversível.")
            return None
        for index, item in enumerate(self._receipts):
            if item["receipt_id"] == latest["receipt_id"]:
                self.undo_list.selection_clear(0, "end")
                self.undo_list.selection_set(index)
                self.undo_list.see(index)
                return latest
        self.notice.set("Último reversível fora dos 20 recibos mostrados; nenhuma operação executada.")
        return None

    def undo_selected(self):
        selection = self.undo_list.curselection()
        if not selection:
            raise ValueError("Selecione um recibo.")
        service = getattr(self.app, "undo_journal", None)
        if service is None:
            raise ValueError("Journal não configurado.")
        identifier = self._receipts[selection[0]]["receipt_id"]
        current = service.receipt(identifier)
        if not current.get("reversible"):
            raise ValueError("Recibo não reversível.")
        if not self._confirm("Desfazer este recibo?", identifier + "\n" + current["kind"] + "\n" +
                             "\n".join(current.get("paths", [])) + "\n\nRestaurar estado anterior somente se os hashes ainda conferirem? Uma criação gerenciada pode ser removida."):
            return None
        if getattr(self.app, "undo_journal", None) is not service:
            raise ValueError("Journal mudou durante confirmação; selecione novamente.")
        result = service.undo(identifier, approved=True)
        self.list_receipts()
        return result

    def choose_root(self):
        callback = getattr(self.app, "configure_file_root", None)
        if not callable(callback):
            raise ValueError("Configuração de raiz não disponível.")
        path = filedialog.askdirectory(parent=self.dialog, title="Raiz local que você autoriza para arquivos", mustexist=True)
        if not path or not self._confirm("Autorizar esta raiz?", path +
                "\n\nAutoriza operações gerenciadas dentro desta pasta, sempre sujeitas à política e confirmação. Não escolha toda a unidade, sistema ou pasta compartilhada não confiável."):
            return None
        result = callback(path)
        self.notice.set("Raiz enviada ao host. Reabra o painel para ver a configuração atual.")
        return result

    def _profile_tab(self, tab):
        self._label(tab, "Perfil não secreto para a próxima sessão. Sem busca de modelos, download, teste de rede ou fallback automático. Chave: somente nome de variável de ambiente, nunca o valor.")
        self.presets = provider_presets()
        selected = getattr(self.app, "model_profile", None)
        selected = validate_profile(selected) if selected is not None else {}
        self.profile_preset = self._var(selected.get("preset", "ollama"))
        self.profile_url = self._var(selected.get("base_url", self.presets["ollama"]["base_url"]))
        self.profile_model = self._var(selected.get("model", ""))
        self.profile_env = self._var(selected.get("api_key_env", ""))
        self.profile_cloud = self._var(selected.get("allow_cloud", False), boolean=True)
        self.profile_native = self._var(selected.get("native_api", True), boolean=True)
        for title, variable in (("Provedor", self.profile_preset), ("Modelo (nome explícito)", self.profile_model),
                                ("URL base", self.profile_url), ("Referência ENV da chave (opcional)", self.profile_env)):
            ttk.Label(tab, text=title).pack(anchor="w")
            if variable is self.profile_preset:
                widget = ttk.Combobox(tab, textvariable=variable, values=tuple(self.presets), state="readonly")
                widget.bind("<<ComboboxSelected>>", self._preset_selected)
            else:
                widget = ttk.Entry(tab, textvariable=variable)
            widget.pack(fill="x", pady=(0, 8))
        ttk.Checkbutton(tab, text="Ollama API nativa (somente loopback)", variable=self.profile_native).pack(anchor="w")
        ttk.Checkbutton(tab, text="Permitir endpoint remoto / potencialmente pago", variable=self.profile_cloud).pack(anchor="w")
        callback = getattr(self.app, "apply_model_profile", None)
        ttk.Button(tab, text="Validar e salvar/aplicar perfil…", command=lambda: self._run(self.save_model_profile),
                   state="normal" if callable(callback) else "disabled").pack(anchor="w", pady=10)
        if not callable(callback):
            self._label(tab, "Perfis suportados / persistência do host não configurada.")

    def _preset_selected(self, _event=None):
        preset = self.presets[self.profile_preset.get()]
        self.profile_url.set(preset["base_url"])
        self.profile_env.set(preset["api_key_env"])
        self.profile_native.set(preset["native_api"])
        self.profile_cloud.set(False)  # Selecting a cloud preset is not consent.

    def save_model_profile(self):
        callback = getattr(self.app, "apply_model_profile", None)
        if not callable(callback):
            raise ValueError("Persistência do perfil não configurada.")
        # The dialog edits connection fields only. Preserve validated resource
        # tuning instead of silently resetting context/threads/tokens on save.
        selected = getattr(self.app, "model_profile", None)
        selected = validate_profile(selected) if selected is not None else {}
        resources = {key: selected[key] for key in (
            "num_ctx", "num_thread", "num_gpu", "max_tokens", "temperature",
            "top_p", "timeout", "keep_alive") if key in selected}
        profile = validate_profile({**resources,
            "preset": self.profile_preset.get(), "base_url": self.profile_url.get().strip(),
            "model": self.profile_model.get().strip(), "api_key_env": self.profile_env.get().strip(),
            "native_api": self.profile_native.get(), "allow_cloud": self.profile_cloud.get()})
        if not self._confirm("Salvar/aplicar perfil de modelo?", profile["state_label"] + "\n" +
                profile["model"] + "\n" + profile["base_url"] +
                "\n\nNenhuma conexão será testada por este painel. O host é responsável por persistir, resolver a referência da chave e aplicar na próxima sessão."):
            return None
        result = callback(profile)
        self.notice.set("Perfil validado enviado ao host. Não é evidência de conexão ou inferência bem-sucedida.")
        return result

    def _video_tab(self, tab):
        self._label(tab, "HUD opcional: início sem som. Arquivo local ou URL HTTPS digitada por você; confirmação própria por fonte. Nenhuma reprodução automática ao abrir este painel. WebView2/codecs não validados.")
        self.video_source = self._var()
        ttk.Entry(tab, textvariable=self.video_source).pack(fill="x")
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=8)
        ttk.Button(row, text="Escolher vídeo local…", command=self.choose_video).pack(side="left", padx=4)
        ttk.Button(row, text="Abrir HUD…", command=lambda: self._run(self.open_video)).pack(side="left", padx=4)
        self._label(tab, "Sistema: botões exclusivamente humanos, sem ferramenta para o modelo. Alterações reais requerem confirmação a cada clique. Wi-Fi usa somente a interface exata 'Wi-Fi'; pode exigir administrador.")
        row = ttk.Frame(tab)
        row.pack(fill="x")
        for action, title in (("shutdown", "Desligar…"), ("restart", "Reiniciar…"), ("wifi_disable", "Desativar Wi-Fi…")):
            ttk.Button(row, text=title, command=lambda key=action: self._run(lambda: self.system_action(key)),
                       state="normal" if os.name == "nt" else "disabled").pack(side="left", padx=4)

    def choose_video(self):
        self._check_owner()
        path = filedialog.askopenfilename(parent=self.dialog, title="Selecionar um vídeo local", filetypes=[
            ("Vídeo local", "*.mp4 *.webm *.ogg *.ogv *.mov *.m4v")])
        if path:
            self.video_source.set(path)

    def open_video(self):
        self._check_owner()
        result = video_hud.open_video(self.dialog, self.video_source.get())
        if result.dialog is not None:
            activate_child(result.dialog, self.app.root)
        self.notice.set(result.message)
        return result

    def system_action(self, action):
        if action not in _SYSTEM_WARNINGS:
            raise ValueError("Ação desconhecida.")
        if not self._confirm("Confirmar alteração real do sistema", _SYSTEM_WARNINGS[action]):
            return None
        result = execute_system_action(action, approved=True)
        self.notice.set("Comando solicitado. Estado real do sistema não foi verificado.")
        return result


def advanced_controls_dialog(app):
    """Open/focus the singleton; safe to bind directly to a human menu button."""
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Abra controles somente na thread principal da UI.")
    existing = getattr(app, "_advanced_controls_window", None)
    if existing is not None:
        try:
            if existing.winfo_exists():
                activate_child(existing, app.root)
                return existing
        except tk.TclError:
            pass
    panel = AdvancedControlsPanel(app)
    app._advanced_controls_window = panel.dialog
    return panel.dialog
