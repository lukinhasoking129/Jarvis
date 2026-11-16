from pathlib import Path
import tempfile
import unittest

from knowledge import KnowledgeBase, KnowledgeError


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.docs = self.base / "docs"
        self.docs.mkdir()
        self.store = KnowledgeBase(self.base / "knowledge.db",
                                   self.base / "knowledge.json")

    def tearDown(self):
        self.temp.cleanup()

    def test_only_authorized_supported_non_sensitive_files_are_indexed(self):
        (self.docs / "modelo.sql").write_text(
            "CREATE TABLE PC_MOVIMENTO_ITEM (ID NUMBER, SEQ_ITEM NUMBER);",
            encoding="utf-8")
        (self.docs / "credentials.txt").write_text("password=segredo", encoding="utf-8")
        (self.docs / "imagem.png").write_bytes(b"not indexed")
        self.store.set_roots([str(self.docs)])
        summary = self.store.index()
        self.assertEqual(summary["files"], 1)
        found = self.store.search("PC_MOVIMENTO_ITEM", 5)
        self.assertEqual(found[0]["arquivo"], "modelo.sql")
        self.assertIn("SEQ_ITEM", found[0]["trecho"])

    def test_index_is_incremental_and_removed_files_leave_results(self):
        path = self.docs / "notas.md"
        path.write_text("Projeto Jarvis usa memória técnica.", encoding="utf-8")
        self.store.set_roots([str(self.docs)])
        self.assertEqual(self.store.index()["indexed"], 1)
        self.assertEqual(self.store.index()["unchanged"], 1)
        path.unlink()
        self.store.index()
        self.assertEqual(self.store.search("Jarvis"), [])

    def test_long_plsql_prompt_prioritizes_sql_identifiers(self):
        (self.docs / "autorizacao.sql").write_text(
            "CREATE TABLE PC_MOVIMENTO_ITEM_DET (ID_AUTORIZACAO NUMBER, DES_MARCA VARCHAR2(100));",
            encoding="utf-8")
        self.store.set_roots([str(self.docs)])
        self.store.index()
        prompt = ("Pedido atual: o processo de compras cria itens sem marca. " * 20
                  + "pkg_autorizacao_v4.prc_insere_item_af e PC_MOVIMENTO_ITEM_DET")
        self.assertGreater(len(prompt), 300)
        context = self.store.context_for_prompt(prompt)
        self.assertIn("autorizacao.sql", context)
        self.assertIn("DES_MARCA", context)

    def test_drive_root_and_empty_query_are_rejected(self):
        with self.assertRaises(KnowledgeError):
            self.store.set_roots([str(Path(self.base.anchor))])
        with self.assertRaises(KnowledgeError):
            self.store.search("")

    def test_resolves_only_unique_indexed_code_inside_authorized_root(self):
        script = self.docs / "corrige_marca.sql"
        script.write_text("select marca from item;", encoding="utf-8")
        self.store.set_roots([str(self.docs)])
        self.store.index()
        self.assertEqual(self.store.resolve_code_file("corrige_marca.sql"),
                         script.resolve())
        with self.assertRaises(KnowledgeError):
            self.store.resolve_code_file("../corrige_marca.sql")
        script.unlink()
        with self.assertRaises(KnowledgeError):
            self.store.resolve_code_file("corrige_marca.sql")

    def test_revoked_folder_and_new_sensitive_content_are_removed(self):
        first = self.docs / "modelo.sql"
        first.write_text("CREATE TABLE CLIENTE (ID NUMBER);", encoding="utf-8")
        second_root = self.base / "other"
        second_root.mkdir()
        second = second_root / "pedido.sql"
        second.write_text("CREATE TABLE PEDIDO (ID NUMBER);", encoding="utf-8")
        self.store.set_roots([str(self.docs), str(second_root)])
        self.store.index()
        self.assertEqual(self.store.count(), 2)

        first.write_text("password=agora-sensivel", encoding="utf-8")
        self.store.set_roots([str(self.docs)])
        self.assertEqual(self.store.count(), 1)
        self.store.index()
        self.assertEqual(self.store.count(), 0)
        self.assertEqual(self.store.search("PEDIDO"), [])
        self.store.set_roots([])
        self.assertEqual(self.store.count(), 0)

    def add_documents(self, documents):
        with self.store.connect() as db:
            db.executemany("""INSERT INTO documents
                (path,display_path,name,suffix,size_bytes,modified_ns,text,indexed_at)
                VALUES (?,?,?,?,?,?,?,?)""", [
                    (name, name, name, Path(name).suffix, len(text), 1, text, "2026-11-13")
                    for name, text in documents])

    def test_best_match_after_first_hundred_is_ranked_before_limiting_both_search_apis(self):
        self.add_documents([(f"common{i}.sql", "cliente") for i in range(140)] + [
            ("contrato.sql", "cliente contrato renovacao")])
        for results in (self.store.search("cliente contrato renovacao", 1),
                        self.store.buscar_arquivos("cliente contrato renovacao", ["sql"], 1)):
            self.assertEqual([row["arquivo"] for row in results], ["contrato.sql"])

    def test_matching_terms_after_the_fourth_and_accents_are_searchable(self):
        self.add_documents([("anotacoes.md", "Autorização pendente para revisão.")])
        for query in ("autorizacao", "AUTORIZAÇÃO", "alpha beta gamma delta autorizacao"):
            with self.subTest(query=query):
                self.assertEqual(self.store.search(query)[0]["arquivo"], "anotacoes.md")

    def test_extension_filter_requires_both_matching_text_and_requested_extension(self):
        self.add_documents([("script.py", "cliente contrato"),
                            ("contrato.sql", "cliente contrato"),
                            ("outro.sql", "inventario"),
                            ("notas.md", "cliente contrato")])
        results = self.store.buscar_arquivos("cliente contrato", [" SQL "], 20)
        self.assertEqual([row["arquivo"] for row in results], ["contrato.sql"])
        results = self.store.buscar_arquivos("cliente contrato", [".SQL", "md"], 20)
        self.assertEqual({row["arquivo"] for row in results}, {"contrato.sql", "notas.md"})
        self.assertEqual(len(self.store.buscar_arquivos("cliente contrato", [], 20)), 3)

    def test_unsupported_or_invalid_extensions_never_broaden_the_search(self):
        self.add_documents([("notas.md", "cliente contrato")])
        self.assertEqual(self.store.buscar_arquivos("cliente", ["exe"], 20), [])
        for extensions in ("md", None, [None], [""]):
            with self.subTest(extensions=extensions), self.assertRaises(KnowledgeError):
                self.store.buscar_arquivos("cliente", extensions, 20)


if __name__ == "__main__":
    unittest.main()
