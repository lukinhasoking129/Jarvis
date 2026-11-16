import json
import datetime as dt
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from actions import ActionError, LocalActions
from memory import MemoryStore
from knowledge import KnowledgeBase


class LocalActionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.log = Path(self.temp.name) / "acoes.jsonl"
        self.actions = LocalActions(self.log, platform_name="nt")

    def tearDown(self):
        self.temp.cleanup()

    def test_only_public_https_urls_are_allowed(self):
        self.assertEqual(self.actions.validate(
            "abrir_site", {"url": "https://example.com/path"})["host"], "example.com")
        for url in ("http://example.com", "https://localhost/test",
                    "https://127.0.0.1/test", "https://user:pass@example.com"):
            with self.assertRaises(ActionError):
                self.actions.validate("abrir_site", {"url": url})

    def test_unknown_apps_shortcuts_and_secret_text_are_rejected(self):
        with self.assertRaises(ActionError):
            self.actions.validate("abrir_aplicativo", {"nome": "powershell"})
        with self.assertRaises(ActionError):
            self.actions.validate("usar_atalho", {"nome": "alt_f4"})
        with self.assertRaises(ActionError):
            self.actions.validate("usar_atalho", {"nome": "enter"})
        with self.assertRaises(ActionError):
            self.actions.validate("digitar_texto", {"texto": "api_key=segredo"})
        with self.assertRaises(ActionError):
            self.actions.validate("abrir_aplicativo", {"nome": r"C:\Apps\opera.exe"})

    def test_typed_text_is_not_written_to_audit_log(self):
        secret_free_text = "Olá, este texto fica apenas na janela escolhida."
        with patch("actions.time.sleep"), patch.object(self.actions, "_type_unicode") as typer:
            result = self.actions.execute("digitar_texto", {"texto": secret_free_text})
        self.assertTrue(result["ok"])
        typer.assert_called_once_with(secret_free_text)
        raw = self.log.read_text(encoding="utf-8")
        self.assertNotIn(secret_free_text, raw)
        record = json.loads(raw)
        self.assertEqual(record["resumo"]["caracteres"], len(secret_free_text))

    def test_unicode_typing_uses_focused_control_fallback_when_sendinput_is_blocked(self):
        class User32:
            @staticmethod
            def SendInput(count, events, size):
                return 0

        with patch.object(__import__("ctypes"), "windll",
                          SimpleNamespace(user32=User32()), create=True), \
             patch.object(LocalActions, "_post_unicode_to_focused_control",
                          return_value=True) as fallback:
            LocalActions._type_unicode("teste123")
        fallback.assert_called_once_with("teste123")

    def test_any_start_menu_application_can_be_opened_by_friendly_name(self):
        root = Path(self.temp.name) / "Start Menu" / "Programs" / "Opera GX"
        root.mkdir(parents=True)
        shortcut = root / "Opera GX Browser.lnk"
        shortcut.write_bytes(b"shortcut-test")

        with patch.object(self.actions, "_start_menu_roots", return_value=[root.parent]), \
             patch("actions.os.startfile", create=True) as startfile:
            self.actions._open_app("Opera GX")
        startfile.assert_called_once_with(str(shortcut))

    def test_general_application_interactions_are_strictly_validated(self):
        click = self.actions.validate(
            "clicar_tela", {"x": 500, "y": 250, "botao": "esquerdo", "cliques": 2})
        self.assertEqual(click, {"x": 500, "y": 250,
                                 "botao": "esquerdo", "cliques": 2})
        self.assertEqual(self.actions.validate(
            "pressionar_tecla", {"tecla": "enter"})["tecla"], "enter")
        with self.assertRaises(ActionError):
            self.actions.validate("clicar_tela", {"x": 1001, "y": 0})
        with self.assertRaises(ActionError):
            self.actions.validate("pressionar_tecla", {"tecla": "delete"})

    def test_semantic_controls_block_sensitive_targets_and_audit_no_text(self):
        self.assertEqual(self.actions.validate(
            "acionar_controle", {"nome": "Executar instrução", "tipo": "botao"})["tipo"],
            "botao")
        with self.assertRaises(ActionError):
            self.actions.validate("acionar_controle", {"nome": "Confirmar compra"})
        with self.assertRaises(ActionError):
            self.actions.validate("preencher_campo", {
                "campo": "Senha", "texto": "qualquer"})
        with patch("actions.time.sleep"), patch.object(
                self.actions, "_fill_control") as fill:
            result = self.actions.execute("preencher_campo", {
                "campo": "Editor SQL", "texto": "select 1 from dual"})
        self.assertTrue(result["ok"])
        fill.assert_called_once()
        self.assertNotIn("select 1", self.log.read_text(encoding="utf-8"))

    def test_all_declared_actions_are_known(self):
        names = {item["name"] for item in self.actions.declarations()}
        self.assertEqual(names, {
            # Originais
            "abrir_aplicativo", "abrir_pasta", "abrir_site",
            "abrir_arquivo_autorizado", "ajustar_volume", "digitar_texto", "usar_atalho",
            "focar_janela", "clicar_tela", "rolar_tela", "pressionar_tecla",
            "inspecionar_interface", "acionar_controle", "preencher_campo",
            # Agenda e Lembretes
            "criar_lembrete_local", "listar_lembretes", "remover_lembrete",
            # Todo List
            "adicionar_tarefa", "listar_tarefas", "concluir_tarefa", "remover_tarefa",
            # Rotinas
            "criar_rotina_local", "listar_rotinas", "remover_rotina",
            # Busca Arquivos
            "buscar_arquivo_local",
            # Código
            # Documentação e Git
            "git_status", "git_commit", "git_log", "git_diff",
            # Resumo e Ideias
            "adicionar_ideia", "listar_ideias",
            # Resumo Diário
            "gerar_resumo_diario",
        })

    def test_authorized_script_is_resolved_and_opened_in_vscode(self):
        script = Path(self.temp.name) / "corrige_marca.sql"
        script.write_text("select 1 from dual;", encoding="utf-8")
        actions = LocalActions(self.log, platform_name="nt",
                               file_resolver=lambda name: script)
        with patch.object(actions, "_find_vscode", return_value="Code.exe"), \
             patch("actions.subprocess.Popen") as popen:
            result = actions.execute("abrir_arquivo_autorizado", {
                "nome": "corrige_marca.sql", "editor": "vscode"})
        self.assertTrue(result["ok"])
        self.assertIn("Solicitação", result["resultado"])
        popen.assert_called_once_with(
            ["Code.exe", "--reuse-window", str(script)], shell=False, close_fds=True)

    def test_authorized_script_rejects_absolute_or_parent_paths(self):
        for name in (r"C:\segredo.sql", "../segredo.sql"):
            with self.assertRaises(ActionError):
                self.actions.validate("abrir_arquivo_autorizado", {"nome": name})

    def test_opera_navigation_is_one_atomic_action(self):
        with patch.object(self.actions, "_focus_window") as focus, \
             patch.object(self.actions, "_send_key_combination") as shortcut, \
             patch.object(self.actions, "_type_unicode") as typer, \
             patch.object(self.actions, "_press_key") as press, \
             patch("actions.time.sleep"):
            result = self.actions.execute("abrir_site", {
                "url": "https://example.com/docs", "navegador": "opera"})
        self.assertTrue(result["ok"])
        focus.assert_called_once_with("Opera")
        shortcut.assert_called_once()
        typer.assert_called_once_with("https://example.com/docs")
        press.assert_called_once_with("enter")

    def reminder_actions(self):
        folder = Path(self.temp.name)
        self.memory = MemoryStore(folder / "memory.sqlite3")
        self.knowledge = KnowledgeBase(folder / "knowledge.sqlite3", folder / "knowledge.json")
        return LocalActions(self.log, platform_name="nt", memory=self.memory, knowledge=self.knowledge)

    def test_reminder_create_list_recur_and_remove_use_real_storage(self):
        actions = self.reminder_actions()
        due = (dt.datetime.now() + dt.timedelta(days=1)).replace(second=0, microsecond=0)
        saved = actions.execute("criar_lembrete_local", {"descricao": "Alongar",
            "quando": due.isoformat(), "recorrente": True, "recorrencia_tipo": "semanal"})
        self.assertTrue(saved["ok"], saved)
        self.assertIn(str(saved["id"]), saved["resultado"])
        self.assertEqual(saved["recurrence"], "semanal")
        self.assertEqual(len(self.memory.pop_due_reminders(due)), 1)
        self.assertIn("Alongar", actions.execute("listar_lembretes", {"apenas_ativos": False})["resultado"])
        persisted = MemoryStore(self.memory.path).get(saved["id"])
        self.assertEqual(persisted["due_at"], (due + dt.timedelta(days=7)).isoformat(timespec="minutes"))
        removed = actions.execute("remover_lembrete", {"id": str(saved["id"])})
        self.assertTrue(removed["ok"], removed)
        self.assertIsNone(self.memory.get(saved["id"]))
        self.assertFalse(actions.execute("remover_lembrete", {"id": str(saved["id"])})["ok"])

    def test_remove_reminder_cannot_delete_other_memory_kind(self):
        actions = self.reminder_actions()
        preference = self.memory.upsert("preferencia", "Estilo", "Respostas curtas.")
        result = actions.execute("remover_lembrete", {"id": str(preference["id"])})
        self.assertFalse(result["ok"])
        self.assertIsNotNone(self.memory.get(preference["id"]))
        for identifier in ("-1", "0", "1 OR 1=1", True, {}, "9" * 100):
            with self.subTest(identifier=identifier), self.assertRaises(ActionError):
                actions.validate("remover_lembrete", {"id": identifier})

    def test_invalid_reminder_payloads_return_errors_without_writes(self):
        actions = self.reminder_actions()
        valid = {"descricao": "Aviso", "quando": (dt.datetime.now() + dt.timedelta(days=1)).isoformat()}
        for change in ({"descricao": None}, {"descricao": "senha=nao-guarde"},
                       {"quando": "data inválida"}, {"quando": None},
                       {"recorrente": "false"}, {"recorrencia_tipo": "anual"}):
            with self.subTest(change=change):
                result = actions.execute("criar_lembrete_local", {**valid, **change})
                self.assertFalse(result["ok"], result)
                self.assertEqual(self.memory.records(), [])

    def test_file_search_action_enforces_extension_filter_through_real_index(self):
        actions = self.reminder_actions()
        docs = Path(self.temp.name) / "docs"
        docs.mkdir()
        (docs / "cliente.py").write_text("cliente contrato", encoding="utf-8")
        (docs / "cliente.sql").write_text("cliente contrato", encoding="utf-8")
        (docs / "outro.sql").write_text("inventario", encoding="utf-8")
        self.knowledge.set_roots([str(docs)])
        self.knowledge.index()
        result = actions.execute("buscar_arquivo_local", {"consulta": "cliente contrato", "extensoes": ["sql"]})
        self.assertTrue(result["ok"], result)
        self.assertEqual([r["arquivo"] for r in result["resultado"]], ["cliente.sql"])
        for invalid in ({"extensoes": "sql"}, {"extensoes": [None]},
                        {"consulta": None}, {"limite": True}, {"limite": 0}):
            with self.subTest(invalid=invalid):
                result = actions.execute("buscar_arquivo_local", {"consulta": "cliente", **invalid})
                self.assertFalse(result["ok"], result)


if __name__ == "__main__":
    unittest.main()
