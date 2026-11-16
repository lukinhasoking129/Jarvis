"""Human review of bounded, data-only text skills; no model or worker lives here."""
from __future__ import annotations

import json
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText


MAX_GOAL_CHARS = 4000
MAX_JSON_CHARS = 65536
CAPABILITIES = (
    "Somente transformações de texto declarativas: template, replace, uppercase, "
    "lowercase, strip, prefix e suffix. Não executa Python arbitrário, não modifica "
    "o programa, não treina pesos nem instala pacotes. Não é uma capacidade universal."
)


def _json_object(text):
    """Parse bounded JSON data, rejecting duplicate keys and non-JSON constants."""
    if not text.strip():
        raise ValueError("Cole uma proposta JSON antes de validar.")
    if len(text) > MAX_JSON_CHARS:
        raise ValueError("A proposta excede o limite de 65536 caracteres.")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("O JSON contém chaves duplicadas.")
            result[key] = value
        return result

    def constant(_value):
        raise ValueError("O JSON contém um valor não permitido.")

    try:
        value = json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("JSON inválido; confira a estrutura da proposta.") from exc
    if not isinstance(value, dict):
        raise ValueError("A proposta precisa ser um objeto JSON, não uma lista ou texto.")
    return value


def _tests_ok(record):
    passed, total = record.get("tests_passed"), record.get("test_count")
    return type(passed) is int and type(total) is int and total > 0 and passed == total


class EvolutionDialog:
    """Short-lived owner-thread view; activation authority remains in the App."""

    def __init__(self, app):
        from app_panels import _window
        from dialog_focus import activate_child

        self.app = app
        self.closed = False
        self.busy = False
        self.selected = None
        self.records = {}
        self.dialog, frame = _window(app, "Skills seguras (texto) · propostas sob revisão humana", "820x680")
        app._evolution_dialog = self.dialog
        self.dialog._evolution_controller = self
        ttk.Label(frame, text=CAPABILITIES, justify="left", wraplength=740).pack(fill="x", pady=(0, 10))
        self.tabs = ttk.Notebook(frame)
        self.tabs.pack(fill="both", expand=True)
        request = ttk.Frame(self.tabs, padding=8)
        review = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(request, text="Pedido e JSON")
        self.tabs.add(review, text="Revisão")
        self.review_tab = review

        ttk.Label(request, text="O que você quer acrescentar? (sem credenciais)").pack(anchor="w")
        self.goal = ScrolledText(request, height=4, wrap="word", font=("Segoe UI", 10))
        self.goal.pack(fill="x", pady=(4, 6))
        ttk.Button(request, text="Preparar pedido", command=self.prepare).pack(anchor="w")
        ttk.Label(request, text="Prepara o editor da conversa; você confere e envia normalmente pelo "
                  "modo local ou Gemini escolhido. Este painel não chama um modelo nem a rede. "
                  "Com ações locais desligadas o modelo não consegue salvar a proposta: ele responde só com "
                  "o JSON; cole-o abaixo e clique em Validar.",
                  wraplength=660, justify="left").pack(fill="x", pady=(6, 12))
        ttk.Label(request, text="Proposta JSON opcional · somente dados").pack(anchor="w")
        self.spec = ScrolledText(request, height=7, wrap="word", font=("Consolas", 10))
        self.spec.pack(fill="both", expand=True, pady=(4, 6))
        ttk.Button(request, text="Validar proposta", command=self.propose).pack(anchor="w")
        ttk.Label(request, text="Validar cria uma proposta com testes limitados; não ativa nada. "
                  "Testes aprovados não provam segurança ou capacidade geral.", wraplength=660,
                  justify="left").pack(fill="x", pady=(6, 0))

        ttk.Label(review, text="Últimas 50 propostas · selecione para conferir o conteúdo exato").pack(anchor="w")
        listing = ttk.Frame(review)
        listing.pack(fill="x", pady=(4, 8))
        self.tree = ttk.Treeview(listing, columns=("name", "status", "tests"), show="headings", height=5)
        for key, title, width in (("name", "Nome", 240), ("status", "Estado", 110), ("tests", "Testes", 85)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=60, stretch=key == "name")
        scroll = ttk.Scrollbar(listing, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select, add="+")
        self.details = ScrolledText(review, height=12, wrap="word", font=("Consolas", 10), state="disabled")
        self.details.pack(fill="both", expand=True)
        self.notice = ttk.Label(frame, text="", wraplength=740, justify="left")
        self.notice.pack(fill="x", pady=(8, 0))
        self.buttons = {}
        for key, label, command in (
            ("refresh", "Atualizar", self.refresh),
            ("activate", "Aprovar e ativar", lambda: self.review(True)),
            ("reject", "Rejeitar", lambda: self.review(False)),
            ("rollback", "Reverter ativa", self.rollback),
            ("purge", "Limpar inativas", self.purge),
            ("close", "Fechar", self.dialog.destroy),
        ):
            button = ttk.Button(self.dialog._jarvis_footer, text=label, command=command)
            button.pack(side="left", padx=(0, 8))
            self.buttons[key] = button
        self.dialog.bind("<Destroy>", self._destroyed, add="+")
        activate_child(self.dialog, app.root)
        self.refresh()

    def _destroyed(self, event):
        if event.widget is not self.dialog:
            return
        self.closed = True
        self.selected = None
        self.records.clear()
        self.buttons.clear()
        if getattr(self.app, "_evolution_dialog", None) is self.dialog:
            self.app._evolution_dialog = None
        self.dialog._evolution_controller = None
        # No polling/worker/Tk variables. Shared _window cancels its own layout timers.

    def _error(self, message):
        if not self.closed:
            messagebox.showerror("Evolução", message, parent=self.dialog)

    def _goal(self):
        goal = self.goal.get("1.0", "end-1c").strip()
        if not goal or len(goal) > MAX_GOAL_CHARS:
            raise ValueError("Descreva o pedido em 1 a 4000 caracteres.")
        return goal

    def _receipt(self, result):
        if isinstance(result, tuple) and len(result) == 2 and type(result[0]) is bool:
            ok, text = result
            message = text[:2000] if isinstance(text, str) else "Operação sem mensagem."
            if not ok:
                self._error(message)
            self.notice.configure(text=message)
        elif isinstance(result, dict):
            self.notice.configure(text=json.dumps(result, ensure_ascii=False, indent=2)[:4000])
            if result.get("ok") is False or result.get("success") is False:
                self._error("O host recusou a operação. Confira o recibo e atualize a lista.")
        else:
            self.notice.configure(text="Operação retornou sem recibo detalhado; confira o editor ou atualize a lista.")

    def _sync(self):
        if self.closed:
            return
        record = self.selected or {}
        pending = record.get("status") == "pending"
        active = record.get("status") == "active"
        for key, enabled in (("activate", pending and _tests_ok(record)),
                             ("reject", pending), ("rollback", active)):
            self.buttons[key].configure(state="normal" if enabled and not self.busy else "disabled")

    def _details(self, record):
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        if record:
            display = {key: record.get(key) for key in ("id", "name", "goal", "sha256", "status",
                                                       "tests_passed", "test_count", "test_results", "created_at", "previous_id", "spec")}
            self.details.insert("1.0", json.dumps(display, ensure_ascii=False, indent=2))
        self.details.configure(state="disabled")

    def refresh(self, preferred=None):
        if self.closed or self.busy:
            return
        selected_id = preferred or (self.selected or {}).get("id")
        self.selected = None
        self.records.clear()
        self.tree.delete(*self.tree.get_children())
        self._details(None)
        try:
            rows = self.app.evolution.list(limit=50)
            for index, record in enumerate(rows[:50]):
                row = str(index)
                self.records[row] = record["id"]
                tests = f"{record.get('tests_passed', 0)} / {record.get('test_count', 0)}"
                self.tree.insert("", "end", iid=row, values=(record.get("name", ""), record.get("status", ""), tests))
                if record["id"] == selected_id:
                    self.tree.selection_set(row)
            if self.tree.selection():
                self.select()
        except Exception:
            self._error("Não foi possível listar as propostas. Nenhuma alteração foi feita por este painel.")
        self._sync()

    def select(self, _event=None):
        if self.closed or self.busy:
            return
        self.selected = None
        selection = self.tree.selection()
        try:
            if selection and selection[0] in self.records:
                # Capture the hash shown to the human, not a fresh hash after confirmation.
                record = self.app.evolution.get(self.records[selection[0]])
                if record:
                    self.selected = dict(record)
            self._details(self.selected)
        except Exception:
            self._details(None)
            self._error("Não foi possível ler a proposta selecionada.")
        self._sync()

    def purge(self):
        if self.closed or self.busy:
            return
        self.busy = True
        try:
            removable = sum(1 for row in self.app.evolution.list(limit=100)
                            if row.get("status") in ("rejected", "rejected_tests", "retired"))
            if not removable:
                self.notice.configure(text="Nada para limpar: não há versões rejeitadas, reprovadas ou aposentadas.")
            elif messagebox.askyesno(
                    "Limpar versões inativas",
                    f"Apagar definitivamente até {removable} versão(ões) rejeitada(s), reprovada(s) nos testes "
                    "ou aposentada(s)?\n\nPendentes, ativas e versões guardadas para reversão são mantidas.",
                    parent=self.dialog):
                from evolution_host import purge
                result = purge(self.app)
                self.notice.configure(text=f"{result.get('deleted', 0)} versão(ões) removida(s).")
        except ValueError as exc:
            self._error(str(exc)[:2000])
        except Exception:
            self._error("Não foi possível limpar as versões inativas.")
        finally:
            self.busy = False
            self.refresh()

    def prepare(self):
        if self.closed or self.busy:
            return
        try:
            goal = self._goal()
            if not 8 <= len(goal) <= 1000:
                raise ValueError("Para preparar a conversa, descreva a habilidade em 8 a 1000 caracteres.")
            self.busy = True
            self._receipt(self.app.prepare_evolution_request(goal))
        except ValueError as exc:
            self._error(str(exc))
        except Exception:
            self._error("Não foi possível preparar o pedido. Nenhum modelo foi chamado por este painel.")
        finally:
            self.busy = False

    def propose(self):
        if self.closed or self.busy:
            return
        try:
            goal = self._goal()
            spec = _json_object(self.spec.get("1.0", "end-1c"))
            self.busy = True
            result = self.app.evolution.propose(goal, spec)
            self._receipt(result)
            self.busy = False
            self.refresh(result.get("id") if isinstance(result, dict) else None)
            self.tabs.select(self.review_tab)
        except ValueError as exc:
            self._error(str(exc)[:2000])
        except Exception:
            self._error("Não foi possível validar a proposta. A ativação não foi solicitada.")
        finally:
            self.busy = False
            self._sync()

    def review(self, activate):
        if self.closed or self.busy or not self.selected:
            return
        record = dict(self.selected)
        if record.get("status") != "pending" or (activate and not _tests_ok(record)):
            return
        self.busy = True
        try:
            action = "Aprovar e ativar" if activate else "Rejeitar"
            summary = (f"{action} a proposta {record.get('name', '')}?\n\n"
                       f"Objetivo: {str(record.get('goal', ''))[:1000]}\n"
                       f"SHA-256: {record.get('sha256', '')}\n\n{CAPABILITIES}\n\n"
                       "Testes limitados aprovados não são prova de segurança ou capacidade geral. "
                       "O host ainda verifica se a sessão está ociosa e se o hash confere.")
            if messagebox.askyesno("Revisão humana", summary, parent=self.dialog):
                self._receipt(self.app.review_evolution(record["id"], activate=activate,
                                                       expected_hash=record["sha256"]))
        except ValueError as exc:
            self._error(str(exc)[:2000])
        except Exception:
            self._error("A revisão não foi confirmada. Atualize e confira o estado antes de tentar novamente.")
        finally:
            self.busy = False
            self.refresh(record.get("id"))

    def rollback(self):
        if self.closed or self.busy or not self.selected or self.selected.get("status") != "active":
            return
        record = dict(self.selected)
        self.busy = True
        try:
            if messagebox.askyesno("Reverter habilidade ativa",
                                  f"Reverter a versão ativa {record.get('name', '')}?\n"
                                  f"SHA-256: {record.get('sha256', '')}\n"
                                  "O histórico é preservado; confira o recibo do host. "
                                  "Isso não desfaz efeitos externos já ocorridos.", parent=self.dialog):
                self._receipt(self.app.rollback_evolution(record["id"], expected_hash=record["sha256"]))
        except ValueError as exc:
            self._error(str(exc)[:2000])
        except Exception:
            self._error("A reversão não foi confirmada. Atualize e confira o estado.")
        finally:
            self.busy = False
            self.refresh(record.get("id"))


def open_evolution(app):
    """Open or focus the one human-review window owned by this App."""
    from dialog_focus import activate_child
    dialog = getattr(app, "_evolution_dialog", None)
    if dialog is not None:
        try:
            if dialog.winfo_exists():
                activate_child(dialog, app.root)
                return dialog
        except tk.TclError:
            pass
    return EvolutionDialog(app).dialog
