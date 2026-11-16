import concurrent.futures
import json
import io
import urllib.error
from unittest.mock import patch
from pathlib import Path
import tempfile
import threading
import unittest
import wave

from core import (AUDIO_INPUT_USD, INPUT_USD, LIVE_AUDIO_INPUT_USD,
                  LIVE_AUDIO_OUTPUT_USD, LIVE_MODEL, LIVE_VIDEO_INPUT_USD,
                  Ledger, UserError, ask,
                  build_payload, cost_usd, live_cost_from_usage, post_json,
                  describe_http_error)


def example_wav(frames=16000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x01\x00" * frames)
    return buffer.getvalue()


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "usage.db"
        self.ledger = Ledger(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_reservation_survives_reopen_and_crash(self):
        self.ledger.reserve(0.04)
        self.assertEqual(Ledger(self.path).summary(), (0.04, 1, 1))

    def test_budget_block_does_not_insert(self):
        self.ledger.reserve(0.99, limit=1)
        with self.assertRaises(UserError):
            self.ledger.reserve(0.02, limit=1)
        self.assertEqual(self.ledger.summary(), (0.99, 1, 1))

    def test_concurrent_apps_cannot_spend_same_budget(self):
        def reserve():
            try:
                self.ledger.reserve(0.4, limit=1)
                return True
            except UserError:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            result = list(pool.map(lambda _: reserve(), range(4)))
        self.assertEqual(sum(result), 2)
        self.assertAlmostEqual(self.ledger.summary()[0], 0.8)

    def test_thinking_is_billed(self):
        identifier = self.ledger.reserve(0.01)
        amount = self.ledger.settle(identifier, {"promptTokenCount": 1000,
            "candidatesTokenCount": 100, "thoughtsTokenCount": 200, "totalTokenCount": 1300}, 1.2)
        self.assertAlmostEqual(amount, cost_usd(1000, 300))
        self.assertEqual(self.ledger.summary()[1], 0)

    def test_unknown_usage_keeps_reserve(self):
        identifier = self.ledger.reserve(0.01)
        for usage in [None, {}, {"promptTokenCount": 10},
                      {"promptTokenCount": 20, "totalTokenCount": 10}]:
            self.assertIsNone(self.ledger.settle(identifier, usage, 1))
        self.assertEqual(self.ledger.summary(), (0.01, 1, 1))

    def test_live_usage_uses_audio_details_and_cumulative_total(self):
        usage = {"promptTokenCount": 1458, "responseTokenCount": 300,
                 "totalTokenCount": 1758,
                 "promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 1000},
                                           {"modality": "VIDEO", "tokenCount": 258},
                                           {"modality": "TEXT", "tokenCount": 200}],
                 "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 300}]}
        amount, incoming, outgoing = live_cost_from_usage(usage)
        expected = (1000 * LIVE_AUDIO_INPUT_USD + 200 * .50
                    + 258 * LIVE_VIDEO_INPUT_USD
                    + 300 * LIVE_AUDIO_OUTPUT_USD) / 1_000_000
        self.assertAlmostEqual(amount, expected)
        self.assertEqual((incoming, outgoing), (1458, 300))

    def test_live_reservation_can_grow_but_never_cross_monthly_limit(self):
        identifier = self.ledger.reserve(.15, limit=1, provider="Vertex AI Live")
        self.assertEqual(self.ledger.grow_reservation(identifier, .60, limit=1), .60)
        self.assertAlmostEqual(self.ledger.summary()[0], .60)
        self.ledger.reserve(.35, limit=1)
        with self.assertRaises(UserError):
            self.ledger.grow_reservation(identifier, .70, limit=1)
        self.assertAlmostEqual(self.ledger.summary()[0], .95)

    def test_live_settlement_preserves_model_and_release_is_safe(self):
        identifier = self.ledger.reserve(.10, provider="Vertex AI Live", model=LIVE_MODEL)
        amount = self.ledger.settle_live(identifier, {
            "prompt_token_count": 100, "response_token_count": 20}, 3.0)
        self.assertIsNotNone(amount)
        self.assertFalse(self.ledger.release(identifier))
        with self.ledger.connect() as db:
            model, provider, state = db.execute(
                "SELECT model,provider,state FROM usage WHERE id=?", (identifier,)).fetchone()
        self.assertEqual((model, provider, state), (LIVE_MODEL, "Vertex AI Live", "confirmed"))
        unused = self.ledger.reserve(.10, provider="Vertex AI Live", model=LIVE_MODEL)
        self.assertTrue(self.ledger.release(unused))

    def test_success_payload_cost_and_no_key_in_disk(self):
        seen = []
        def post(method, payload, key):
            seen.append((method, payload))
            if method == "countTokens":
                return {"totalTokens": 200}
            return {"usageMetadata": {"promptTokenCount": 200, "totalTokenCount": 250},
                    "candidates": [{"content": {"parts": [{"text": "Olá, Lucas!"}]}}]}
        answer, seconds, amount = ask("secret-not-saved", "Oi", [], self.ledger, post=post)
        self.assertEqual(answer, "Olá, Lucas!")
        self.assertGreaterEqual(seconds, 0)
        self.assertAlmostEqual(amount, cost_usd(200, 50))
        self.assertEqual([x[0] for x in seen], ["countTokens", "generateContent"])
        self.assertNotIn(b"secret-not-saved", self.path.read_bytes())
        self.assertNotIn("secret-not-saved", json.dumps(seen))

    def test_network_failure_is_not_retried_or_refunded(self):
        called = []
        def post(method, payload, key):
            called.append(method)
            if method == "countTokens":
                return {"totalTokens": 200}
            raise UserError("timeout")
        with self.assertRaises(UserError):
            ask("secret", "Oi", [], self.ledger, post=post)
        self.assertEqual(called.count("generateContent"), 1)
        self.assertEqual(self.ledger.summary(), (0.01, 1, 1))

    def test_failed_token_count_never_generates(self):
        def post(method, payload, key):
            self.assertEqual(method, "countTokens")
            return {"totalTokens": 20000}
        with self.assertRaises(UserError):
            ask("secret", "Oi", [], self.ledger, post=post)
        self.assertEqual(self.ledger.summary(), (0, 0, 0))

    def test_missing_key_never_calls_network(self):
        def post(*args):
            self.fail("Network should not run")
        with self.assertRaises(UserError):
            ask("", "Oi", [], self.ledger, post=post)

    def test_only_current_image_is_included(self):
        payload = build_payload("O que é isso?", [("Antes", "Resposta")], b"image-bytes", "today")
        encoded = payload["contents"][-1]["parts"][-1]["inlineData"]["data"]
        self.assertTrue(encoded)
        self.assertNotIn("inlineData", json.dumps(payload["contents"][:-1]))
        next_payload = build_payload("E agora?", [("Antes", "Resposta")])
        self.assertNotIn("inlineData", json.dumps(next_payload))
        self.assertIn("Nenhuma captura", json.dumps(next_payload, ensure_ascii=False))

    def test_history_is_bounded_in_complete_pairs(self):
        history = [("Q" * 4000, "A" * 6000)] * 20
        contents = build_payload("Next", history)["contents"]
        self.assertEqual(len(contents), 9)
        self.assertEqual(contents[0]["role"], "user")
        self.assertEqual(contents[1]["role"], "model")
        self.assertEqual(len(contents[0]["parts"][0]["text"]), 1500)

    def test_no_text_response_still_accounts_usage(self):
        def post(method, payload, key):
            if method == "countTokens":
                return {"totalTokens": 200}
            return {"usageMetadata": {"promptTokenCount": 200, "totalTokenCount": 205}, "candidates": []}
        with self.assertRaises(UserError):
            ask("secret", "Oi", [], self.ledger, post=post)
        self.assertEqual(self.ledger.summary()[1], 0)
        self.assertAlmostEqual(self.ledger.summary()[0], cost_usd(200, 5))

    def test_actual_http_error_path_preserves_reason_and_hides_key(self):
        key = "AIza" + "A" * 35
        raw = json.dumps({"error": {"status": "INVALID_ARGUMENT",
            "message": "API key not valid: " + key,
            "details": [{"reason": "API_KEY_INVALID", "metadata": {"key": key}}]}}).encode()
        error = urllib.error.HTTPError("https://example.invalid", 400, "Bad Request", {}, io.BytesIO(raw))
        with patch("urllib.request.urlopen", side_effect=error) as mocked:
            with self.assertRaises(UserError) as raised:
                post_json("countTokens", {"contents": []}, key)
        text = str(raised.exception)
        self.assertIn("API_KEY_INVALID", text)
        self.assertIn("INVALID_ARGUMENT", text)
        self.assertIn("contagem de tokens", text)
        self.assertIn("A geração não foi enviada", text)
        self.assertNotIn(key, text)
        self.assertEqual(mocked.call_count, 1)

    def test_http_non_json_and_malformed_error_are_safe(self):
        for body in ["<html>private-server-response</html>", "null", "[]", '{"error": "bad"}']:
            text = describe_http_error(400, body, "generateContent", "test-key")
            self.assertIn("geração da resposta", text)
            self.assertNotIn("private-server-response", text)

    def test_parameter_error_is_not_misdiagnosed_as_bad_key(self):
        text = describe_http_error(400, json.dumps({"error": {
            "status": "INVALID_ARGUMENT", "message": "Unknown name generationConfig"}}),
            "countTokens", "test-key")
        self.assertIn("Unknown name generationConfig", text)
        self.assertNotIn("Chave não autorizada", text)

    def test_service_account_json_rejected_before_network(self):
        def post(*args):
            self.fail("Credential content must not be sent")
        for key in ['{"type":"service_account"}', "jarvis@test.iam.gserviceaccount.com",
                    "-----BEGIN PRIVATE KEY-----"]:
            with self.assertRaisesRegex(UserError, "conta de serviço"):
                ask(key, "Oi", [], self.ledger, post=post)

    def test_count_request_has_no_generation_settings(self):
        def post(method, payload, key):
            self.assertEqual(method, "countTokens")
            request = payload["generateContentRequest"]
            self.assertNotIn("generationConfig", request)
            self.assertIn("systemInstruction", request)
            self.assertIn("contents", request)
            raise UserError("stop before generation")
        with self.assertRaises(UserError):
            ask("test-key", "Oi", [], self.ledger, post=post)

    def test_audio_payload_is_direct_and_not_added_to_old_history(self):
        audio = example_wav()
        payload = build_payload("", [("Pedido anterior", "Resposta anterior")], audio=audio)
        current = payload["contents"][-1]["parts"]
        self.assertEqual(current[1]["inlineData"]["mimeType"], "audio/wav")
        self.assertGreater(len(current[1]["inlineData"]["data"]), len(audio))
        self.assertNotIn("inlineData", json.dumps(payload["contents"][:-1]))
        schema = payload["generationConfig"]["responseSchema"]
        self.assertEqual(set(schema["required"]), {"answer", "user_summary"})

    def test_learning_payload_includes_local_context_and_structured_updates(self):
        payload = build_payload(
            "Prefiro respostas curtas", [],
            memory_context="[Projeto] Jarvis — versão 0.9",
            learning_enabled=True)
        system = payload["systemInstruction"]["parts"][0]["text"]
        self.assertIn("[Projeto] Jarvis", system)
        schema = payload["generationConfig"]["responseSchema"]
        self.assertEqual(set(schema["required"]), {"answer", "memory_updates"})
        update = schema["properties"]["memory_updates"]
        self.assertEqual(update["maxItems"], 2)
        self.assertIn("evidencia", update["items"]["required"])
        self.assertIn("preferencia", update["items"]["properties"]["tipo"]["enum"])
        self.assertIn("sql_tabela", update["items"]["properties"]["tipo"]["enum"])

    def test_text_answer_returns_learning_candidates_without_extra_request(self):
        calls = []
        def post(method, payload, key):
            calls.append(method)
            if method == "countTokens":
                return {"totalTokens": 200}
            body = {"answer": "Vou me lembrar disso.", "memory_updates": [{
                "tipo": "preferencia", "titulo": "Respostas",
                "conteudo": "Lucas prefere respostas curtas."}]}
            return {"usageMetadata": {"promptTokenCount": 200, "totalTokenCount": 230},
                    "candidates": [{"content": {"parts": [{"text": json.dumps(body)}]}}]}
        context = {}
        answer, _, _ = ask("key", "Prefiro respostas curtas", [], self.ledger,
                           post=post, context_out=context, learning_enabled=True)
        self.assertEqual(answer, "Vou me lembrar disso.")
        self.assertEqual(context["memory_updates"][0]["tipo"], "preferencia")
        self.assertEqual(calls, ["countTokens", "generateContent"])

    def test_invalid_or_oversized_audio_is_rejected_before_network(self):
        for audio in (b"not-wave", example_wav(480001)):
            with self.assertRaises(UserError):
                ask("test-key", "", [], self.ledger, audio=audio,
                    post=lambda *args: self.fail("network must not run"))
        self.assertEqual(self.ledger.summary(), (0, 0, 0))

    def test_audio_answer_and_summary_are_returned_without_local_transcription(self):
        seen = []
        def post(method, payload, key):
            seen.append((method, payload))
            if method == "countTokens":
                return {"totalTokens": 400}
            return {"usageMetadata": {"promptTokenCount": 400,
                    "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 80},
                                             {"modality": "AUDIO", "tokenCount": 320}],
                    "candidatesTokenCount": 50, "totalTokenCount": 450},
                    "candidates": [{"content": {"parts": [{"text": json.dumps({
                        "answer": "Sim, Lucas.", "user_summary": "Lucas perguntou se está funcionando."})}]}}]}
        context = {}
        answer, seconds, amount = ask("key", "", [], self.ledger, screenshot=b"image",
                                      captured_at="now", post=post, audio=example_wav(),
                                      context_out=context)
        expected = (80 * INPUT_USD + 320 * AUDIO_INPUT_USD + 50 * 1.5) / 1_000_000
        self.assertEqual(answer, "Sim, Lucas.")
        self.assertEqual(context["user_summary"], "Lucas perguntou se está funcionando.")
        self.assertAlmostEqual(amount, expected)
        self.assertEqual([method for method, payload in seen], ["countTokens", "generateContent"])
        self.assertNotIn("audio/wav", json.dumps(seen[0][1]))
        self.assertIn("audio/wav", json.dumps(seen[1][1]))
        self.assertIn("image/jpeg", json.dumps(seen[0][1]))
        self.assertIn("image/jpeg", json.dumps(seen[1][1]))

    def test_audio_without_modality_details_uses_conservative_higher_rate(self):
        identifier = self.ledger.reserve(.01)
        amount = self.ledger.settle(identifier, {"promptTokenCount": 100,
            "candidatesTokenCount": 10, "totalTokenCount": 110}, 1, has_audio=True)
        self.assertAlmostEqual(amount, cost_usd(100, 10, 100))

    def test_pause_after_count_prevents_generation_and_reservation(self):
        cancelled = threading.Event()
        calls = []
        def post(method, payload, key):
            calls.append(method)
            cancelled.set()
            return {"totalTokens": 300}
        with self.assertRaisesRegex(UserError, "interrompido"):
            ask("key", "", [], self.ledger, post=post, audio=example_wav(),
                cancel_event=cancelled)
        self.assertEqual(calls, ["countTokens"])
        self.assertEqual(self.ledger.summary(), (0, 0, 0))

    def test_invalid_structured_audio_answer_is_not_retried_but_is_accounted(self):
        calls = []
        def post(method, payload, key):
            calls.append(method)
            if method == "countTokens":
                return {"totalTokens": 100}
            return {"usageMetadata": {"promptTokenCount": 100, "totalTokenCount": 110},
                    "candidates": [{"content": {"parts": [{"text": "not-json"}]}}]}
        with self.assertRaisesRegex(UserError, "resposta de voz válida"):
            ask("key", "", [], self.ledger, post=post, audio=example_wav())
        self.assertEqual(calls, ["countTokens", "generateContent"])
        self.assertEqual(self.ledger.summary()[1], 0)


if __name__ == "__main__":
    unittest.main()
