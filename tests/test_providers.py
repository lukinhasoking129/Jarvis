import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core import Ledger, UserError, ask, build_payload
from providers import Connection


class ProviderTests(unittest.TestCase):
    def test_vertex_global_project_endpoint(self):
        connection = Connection(project="jarvis-test-123")
        self.assertEqual(connection.base_url, "https://aiplatform.googleapis.com/v1/projects/"
            "jarvis-test-123/locations/global/publishers/google/models/gemini-3.1-flash-lite")

    def test_express_has_no_project_or_location(self):
        connection = Connection(mode="vertex_express", api_key="test-key")
        self.assertEqual(connection.base_url,
            "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-3.1-flash-lite")

    def test_gemini_uses_original_endpoint(self):
        connection = Connection(mode="gemini", api_key="test-key")
        self.assertIn("generativelanguage.googleapis.com", connection.base_url)

    def test_invalid_project_rejected_before_credentials(self):
        for project in ["", "My Project", "../other-project", "good-project/locations/global", "https://evil.test"]:
            with self.assertRaises(UserError):
                Connection(project=project).validate()

    def test_missing_json_never_starts_auth(self):
        with self.assertRaisesRegex(UserError, "Selecione o arquivo JSON"):
            Connection(project="jarvis-test", auth_mode="service_account",
                       credentials_path="/no-such-folder/missing.json").validate()

    def test_correct_count_schema_for_each_backend(self):
        payload = build_payload("O que está escrito?", [], b"image", "today")
        for mode in ("vertex", "vertex_express"):
            counted = Connection(mode=mode).count_payload(payload)
            self.assertEqual(set(counted), {"contents", "systemInstruction"})
            self.assertIn("inlineData", json.dumps(counted))
            self.assertNotIn("generationConfig", counted)
        counted = Connection(mode="gemini").count_payload(payload)
        self.assertIn("generateContentRequest", counted)

    def test_oauth_headers_and_refresh_are_used(self):
        class Credentials:
            token = "secret-access-token"
            def before_request(self, request, method, url, headers):
                self.call = method, url
                headers["authorization"] = "Bearer " + self.token
        credentials = Credentials()
        connection = Connection(project="jarvis-test", credentials=credentials)
        with patch("providers.post_json", return_value={"totalTokens": 9}) as post:
            response = connection.post("countTokens", {"contents": []})
        self.assertEqual(response["totalTokens"], 9)
        args, kwargs = post.call_args
        self.assertEqual(args[2], "secret-access-token")  # usado também pelo filtro de erro
        self.assertEqual(kwargs["headers"], {"authorization": "Bearer secret-access-token"})
        self.assertNotIn("x-goog-api-key", kwargs["headers"])
        self.assertEqual(credentials.call[0], "POST")

    def test_express_uses_api_key_header_and_no_oauth(self):
        connection = Connection(mode="vertex_express", api_key="express-secret")
        with patch("providers.post_json", return_value={}) as post:
            connection.post("countTokens", {"contents": []})
        self.assertEqual(post.call_args.kwargs["headers"], {"x-goog-api-key": "express-secret"})

    def test_refresh_error_stops_request_without_secret_disclosure(self):
        class Credentials:
            token = "private-token"
            def before_request(self, *args):
                raise ValueError("private-token")
        connection = Connection(project="jarvis-test", credentials=Credentials())
        with patch("providers.post_json") as post:
            with self.assertRaises(UserError) as raised:
                connection.post("generateContent", {})
        post.assert_not_called()
        self.assertNotIn("private-token", str(raised.exception))

    def test_ask_vertex_routes_both_calls_and_records_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory) / "consumo.db")
            connection = Connection(project="jarvis-test")
            def post(method, payload, key):
                if method == "countTokens":
                    self.assertNotIn("generateContentRequest", payload)
                    return {"totalTokens": 100}
                return {"usageMetadata": {"promptTokenCount": 100, "totalTokenCount": 130},
                        "candidates": [{"content": {"parts": [{"text": "Olá"}]}}]}
            connection.post = post
            answer, _, _ = ask("", "Oi", [], ledger, connection=connection)
            self.assertEqual(answer, "Olá")
            with ledger.connect() as db:
                self.assertEqual(db.execute("SELECT provider FROM usage").fetchone()[0], "Vertex AI")

    def test_old_ledger_migrates_without_resetting_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old.db"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE usage (id TEXT PRIMARY KEY, month TEXT, created TEXT, model TEXT, "
                           "state TEXT, amount REAL, input_tokens INTEGER, output_tokens INTEGER, seconds REAL)")
                db.execute("INSERT INTO usage VALUES ('old',strftime('%Y-%m','now','localtime'),'today',"
                           "'gemini-3.1-flash-lite','reserved',3.999,0,0,0)")
            db.close()  # sqlite3's context manager commits but does not close.
            ledger = Ledger(path)
            self.assertAlmostEqual(ledger.summary()[0], 3.999)
            with self.assertRaises(UserError):
                ledger.reserve(0.01, provider="Vertex AI")
            with ledger.connect() as db:
                self.assertEqual(db.execute("SELECT provider FROM usage").fetchone()[0], "Gemini API")


if __name__ == "__main__":
    unittest.main()
