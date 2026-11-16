"""Ollama protocol regressions; fake HTTP only, no server or model required."""
import asyncio
import json
import random
import unittest
from unittest.mock import Mock, patch

import httpx

from local_providers.base import Msg
from local_providers.llm_openai import (
    ExplicitOpenAICompatibleLLM, OllamaConfig, OllamaLLM, OpenAICompatibleLLM,
    create_explicit_openai_compatible, strip_reasoning,
)


class LocalLLMPayloadTests(unittest.TestCase):
    def setUp(self):
        self.llm = OllamaLLM({"model": "test"})

    def payload(self, messages):
        return self.llm._build_payload(messages, None, temperature=0, max_tokens=10, stream=False)

    def test_provider_metadata_matches_compatible_resource_defaults(self):
        defaults = OllamaConfig()
        fields = {field.key: field.default for field in OllamaLLM.decl.needs}
        expected = {"native_api": False, "keep_alive": "2m", "num_ctx": 4096,
                    "num_gpu": 0, "num_thread": 4, "max_tokens": 256}
        for key, value in expected.items():
            with self.subTest(key=key):
                self.assertEqual(getattr(defaults, key), value)
                self.assertEqual(fields[key], value)
        payload = self.llm._build_payload([Msg(role="user", text="Hi")], None,
                                          temperature=0, max_tokens=None, stream=False)
        self.assertEqual(payload["max_tokens"], 256)
        self.assertEqual(payload["options"], {"num_ctx": 4096, "num_gpu": 0, "num_thread": 4})
        self.assertEqual(payload["keep_alive"], "2m")

    def test_tool_ids_are_preserved_and_results_match_by_name(self):
        payload = self.payload([
            Msg(role="user", text="Verifique"),
            Msg(role="model", tool_calls=[
                {"id": "server-1", "name": "inspect", "args": {"x": 1}},
                {"id": "server-2", "name": "inspect", "args": {"x": 2}},
            ]),
            Msg(role="tool", tool_results=[
                {"name": "inspect", "result": {"ok": True}},
                {"name": "inspect", "result": {"ok": False}},
            ]),
        ])
        self.assertEqual([m["tool_call_id"] for m in payload["messages"][2:]],
                         ["server-1", "server-2"])

    def test_result_ids_can_be_returned_in_reverse_order(self):
        payload = self.payload([
            Msg(role="model", tool_calls=[
                {"id": "a", "name": "inspect", "args": {}},
                {"id": "b", "name": "inspect", "args": {}},
            ]),
            Msg(role="tool", tool_results=[
                {"id": "b", "name": "inspect", "result": {}},
                {"id": "a", "name": "inspect", "result": {}},
            ]),
        ])
        self.assertEqual([m["tool_call_id"] for m in payload["messages"][1:]], ["b", "a"])

    def test_missing_tool_ids_are_generated_consistently(self):
        payload = self.payload([
            Msg(role="model", tool_calls=[{"name": "inspect", "args": {}}]),
            Msg(role="tool", tool_results=[{"name": "inspect", "result": {}}]),
        ])
        self.assertEqual(payload["messages"][0]["tool_calls"][0]["id"],
                         payload["messages"][1]["tool_call_id"])

    def test_orphan_tool_result_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "sem chamada correspondente"):
            self.payload([Msg(role="tool", tool_results=[{"name": "missing", "result": {}}])])

    def test_null_content_is_safe_for_tool_only_responses(self):
        self.assertEqual(strip_reasoning(None), "")

    def test_native_api_requires_loopback_but_compatibility_remote_remains_allowed(self):
        for url in ("http://localhost:11434", "http://127.0.0.1:11434", "http://[::1]:11434"):
            self.assertTrue(OllamaLLM({"native_api": True, "base_url": url}).cfg.native_api)
        for url in ("https://example.com", "http://localhost.evil", "http://192.168.1.1:11434",
                    "ftp://127.0.0.1:11434"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "loopback"):
                OllamaLLM({"native_api": True, "base_url": url})
        self.assertEqual(OllamaLLM({"base_url": "https://example.com"}).cfg.base_url,
                         "https://example.com")

    def test_http_client_does_not_trust_proxy_environment(self):
        client = Mock()
        with patch("local_providers.llm_openai.httpx.AsyncClient", return_value=client) as factory:
            self.assertIs(OllamaLLM({}).client, client)
        self.assertFalse(factory.call_args.kwargs["trust_env"])


class LocalLLMHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_metrics_are_numeric_only_and_report_context_saturation(self):
        def response(request):
            return httpx.Response(200, json={'message': {'content': 'Resposta'},
                'prompt_eval_count': 4096, 'eval_count': 3, 'load_duration': 22,
                'prompt_eval_duration': 'not-a-metric', 'eval_duration': -1})
        async with httpx.AsyncClient(base_url='http://localhost:11434',
                                    transport=httpx.MockTransport(response)) as client:
            llm = OllamaLLM({'native_api': True})
            llm._client = client
            result = await llm.chat([Msg(role='user', text='synthetic')])
        self.assertEqual(result.meta, {'prompt_eval_count': 4096, 'eval_count': 3,
                                      'load_duration': 22, 'configured_context_tokens': 4096,
                                      'context_saturated': True})

    async def test_read_timeout_is_actionable_without_retry_or_fallback(self):
        requests = []
        def timeout(request):
            requests.append(request)
            raise httpx.ReadTimeout('synthetic', request=request)
        async with httpx.AsyncClient(base_url='http://localhost:11434',
                                    transport=httpx.MockTransport(timeout)) as client:
            llm = OllamaLLM({'native_api': True})
            llm._client = client
            with self.assertRaisesRegex(TimeoutError, 'não houve fallback nem retry'):
                await llm.chat([Msg(role='user', text='synthetic')])
        self.assertEqual(len(requests), 1)

    async def test_chat_retains_tool_ids_from_http_response(self):
        def handler(request):
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], "test")
            return httpx.Response(200, json={"choices": [{"message": {
                "content": None, "tool_calls": [{"id": "real-id", "type": "function",
                    "function": {"name": "inspect", "arguments": '{"value": 7}'}}]}}]})
        llm = OllamaLLM({"model": "test"})
        llm._client = httpx.AsyncClient(base_url="http://localhost:11434",
                                       transport=httpx.MockTransport(handler))
        try:
            result = await llm.chat([Msg(role="user", text="Verifique")])
            self.assertEqual(result.text, "")
            self.assertEqual(result.tool_calls,
                             [{"id": "real-id", "name": "inspect", "args": {"value": 7}}])
        finally:
            await llm.shutdown()

    async def test_missing_model_warmup_is_visible(self):
        llm = OllamaLLM({"model": "missing"})
        llm._client = httpx.AsyncClient(base_url="http://localhost:11434",
            transport=httpx.MockTransport(lambda request: httpx.Response(
                404, json={"error": "model missing"})))
        try:
            with self.assertRaises(httpx.HTTPStatusError):
                await llm.warmup()
            self.assertFalse(llm._warmed)
        finally:
            await llm.shutdown()


class NativeOllamaTests(unittest.IsolatedAsyncioTestCase):
    def client_for(self, llm, handler):
        llm._client = httpx.AsyncClient(base_url="http://localhost:11434",
                                       transport=httpx.MockTransport(handler))
        return llm

    async def test_native_chat_resource_payload_and_unique_missing_ids(self):
        paths = []

        def handler(request):
            paths.append(request.url.path)
            payload = json.loads(request.content)
            if request.url.path == "/api/generate":
                self.assertEqual(payload, {"model": "test", "keep_alive": 0})
                return httpx.Response(200, json={})
            self.assertEqual(request.url.path, "/api/chat")
            self.assertEqual(payload["keep_alive"], "2m")
            self.assertEqual(payload["options"], {"num_ctx": 4096, "num_gpu": 0,
                "num_thread": 4, "temperature": 0.2, "top_p": 0.9, "num_predict": 768})
            self.assertFalse(payload["stream"])
            self.assertNotIn("max_tokens", payload)
            self.assertEqual(payload["tools"][0]["function"]["name"], "inspect")
            return httpx.Response(200, json={"message": {"role": "assistant", "content": None,
                "tool_calls": [{"function": {"name": "inspect", "arguments": {"value": 7}}},
                               {"function": {"name": "inspect", "arguments": '{"value": 8}'}}]}})

        llm = self.client_for(OllamaLLM({"model": "test", "native_api": True,
                                        "top_p": 0.9, "max_tokens": 768}), handler)
        try:
            result = await llm.chat([Msg(role="user", text="Verifique")],
                [{"function_declarations": [{"name": "inspect"}]}], temperature=0.2)
            self.assertEqual(result.text, "")
            self.assertEqual([c["args"] for c in result.tool_calls], [{"value": 7}, {"value": 8}])
            self.assertEqual(len({c["id"] for c in result.tool_calls}), 2)
        finally:
            await llm.shutdown()
        self.assertEqual(paths, ["/api/chat", "/api/generate"])

    async def test_explicit_autonomous_config_keeps_native_24h_without_changing_defaults(self):
        from autonomous_mode import get_autonomous_llm_config
        config = get_autonomous_llm_config(model="test")
        self.assertTrue(config["native_api"])
        self.assertEqual(config["keep_alive"], "24h")
        paths = []

        def handler(request):
            paths.append(request.url.path)
            payload = json.loads(request.content)
            if request.url.path == "/api/generate":
                self.assertEqual(payload, {"model": "test", "keep_alive": 0})
                return httpx.Response(200, json={})
            self.assertEqual(request.url.path, "/api/chat")
            self.assertEqual(payload["keep_alive"], "24h")
            self.assertEqual(payload["options"], {
                "num_ctx": config["num_ctx"], "num_thread": 4, "num_gpu": 0,
                "num_predict": 256, "temperature": 0.25, "top_p": config["top_p"]})
            self.assertNotIn("max_tokens", payload)
            return httpx.Response(200, json={"message": {"content": "autônomo"}})

        llm = self.client_for(OllamaLLM(config), handler)
        try:
            self.assertEqual(await llm.complete([Msg(role="user", text="Hi")], temperature=0.25),
                             "autônomo")
        finally:
            await llm.shutdown()
        self.assertEqual(paths, ["/api/chat", "/api/generate"])
        self.assertFalse(OllamaLLM({}).cfg.native_api)
        self.assertEqual(OllamaLLM({}).cfg.keep_alive, "2m")

    async def test_native_message_tool_conversion_matches_ids_and_preserves_names(self):
        llm = OllamaLLM({"native_api": True})
        payload = llm._build_payload([
            Msg(role="system", text="Sistema"), Msg(role="user", text="Imagem", images=[b"raw"]),
            Msg(role="model", tool_calls=[
                {"id": "a", "name": "inspect", "args": {"x": 1}},
                {"id": "b", "name": "inspect", "args": {"x": 2}}]),
            Msg(role="tool", tool_results=[
                {"id": "b", "name": "inspect", "result": "second"},
                {"id": "a", "name": "inspect", "result": "first"}]),
        ], None, temperature=0, max_tokens=13, stream=False)
        self.assertEqual(payload["messages"][1],
                         {"role": "user", "content": "Imagem", "images": ["cmF3"]})
        self.assertEqual(payload["messages"][2]["tool_calls"][0]["function"]["arguments"], {"x": 1})
        self.assertEqual(payload["messages"][2]["tool_calls"][0]["id"], "a")
        self.assertEqual([m["tool_name"] for m in payload["messages"][3:]], ["inspect", "inspect"])
        self.assertEqual([json.loads(m["content"]) for m in payload["messages"][3:]], ["second", "first"])
        self.assertEqual(payload["options"]["num_predict"], 13)

    async def test_warmup_uses_native_config_and_shutdown_failure_is_best_effort(self):
        requests = []

        def handler(request):
            requests.append((request.url.path, json.loads(request.content)))
            if request.url.path == "/api/generate":
                raise httpx.ConnectError("offline", request=request)
            return httpx.Response(200, json={"message": {"content": "Hello"}})

        llm = self.client_for(OllamaLLM({"native_api": True, "num_ctx": 2048,
            "num_thread": 2, "keep_alive": "30s", "model": "test"}), handler)
        await llm.warmup()
        self.assertTrue(llm._warmed)
        self.assertEqual(requests[0][0], "/api/chat")
        self.assertEqual(requests[0][1]["options"]["num_predict"], 5)
        self.assertEqual(requests[0][1]["options"]["num_thread"], 2)
        self.assertEqual(requests[0][1]["options"]["num_ctx"], 2048)
        self.assertEqual(requests[0][1]["keep_alive"], "30s")
        client = llm._client
        await llm.shutdown()
        await llm.shutdown()
        self.assertTrue(client.is_closed)
        self.assertIsNone(llm._client)
        self.assertEqual([path for path, _ in requests], ["/api/chat", "/api/generate"])

    async def test_compatibility_stays_default_and_never_unloads(self):
        paths = []

        def handler(request):
            paths.append(request.url.path)
            payload = json.loads(request.content)
            self.assertEqual(payload["options"], {"num_ctx": 4096, "num_gpu": 0, "num_thread": 4})
            self.assertEqual(payload["keep_alive"], "2m")
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        llm = self.client_for(OllamaLLM({}), handler)
        self.assertFalse(llm.cfg.native_api)
        self.assertEqual(await llm.complete([Msg(role="user", text="Hi")]), "ok")
        await llm.shutdown()
        self.assertEqual(paths, ["/v1/chat/completions"])

    async def test_native_stream_uses_ndjson(self):
        def handler(request):
            if request.url.path == "/api/generate":
                return httpx.Response(200, json={})
            self.assertEqual(request.url.path, "/api/chat")
            self.assertTrue(json.loads(request.content)["stream"])
            return httpx.Response(200, text='{"message":{"content":"Olá"}}\n{"message":{"content":"mundo"},"done":true}\n')

        llm = self.client_for(OllamaLLM({"native_api": True}), handler)
        try:
            stream = await llm.complete([Msg(role="user", text="Hi")], stream=True)
            self.assertEqual([chunk async for chunk in stream], ["Olá", "mundo"])
        finally:
            await llm.shutdown()


class _ControlledStream(httpx.AsyncByteStream):
    """Pause after one event to verify cancellation and resource cleanup."""
    def __init__(self, native):
        self.native = native
        self.waiting = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = False

    async def __aiter__(self):
        chunks = ["visible ", "<thi", "nk>NEVER_PUBLIC"]
        for text in chunks:
            value = {"message": {"content": text}} if self.native else {
                "choices": [{"delta": {"content": text}}]}
            data = json.dumps(value)
            yield (data + "\n" if self.native else "data: " + data + "\n\n").encode()
        self.waiting.set()
        await self.release.wait()

    async def aclose(self):
        self.closed = True


class ReasoningHTTPTests(unittest.IsolatedAsyncioTestCase):
    def providers(self):
        return (OllamaLLM({}), OllamaLLM({"native_api": True}), OpenAICompatibleLLM({}),
                ExplicitOpenAICompatibleLLM({}))

    def attach(self, llm, handler):
        llm._client = httpx.AsyncClient(base_url="http://localhost", transport=httpx.MockTransport(handler))
        return llm

    def stream_body(self, chunks, native=False):
        lines = []
        for text in chunks:
            metadata = {"reasoning_content": "METADATA_SECRET", "reasoning": "METADATA_SECRET",
                        "thinking": "METADATA_SECRET"}
            value = {"message": {"content": text, **metadata}} if native else {
                "choices": [{"delta": {"content": text, **metadata}}]}
            data = json.dumps(value, ensure_ascii=False)
            lines.append(data + "\n" if native else "data: " + data + "\n\n")
        if not native:
            lines.append('data: {"choices": [], "usage": {}}\n\ndata: [DONE]\n\n')
        return "".join(lines)

    async def test_all_completion_and_chat_paths_filter_before_returning_msg(self):
        for source, expected in (("<think>SECRET</think>Olá 🌟\n\nParágrafo\n", "Olá 🌟\n\nParágrafo\n"),
                                 ("<thinking>ONLY_SECRET</thinking>", ""),
                                 ("<analysis>UNCLOSED_SECRET", ""), (None, "")):
            for llm in self.providers():
                native = isinstance(llm, OllamaLLM) and llm.cfg.native_api

                def handler(request):
                    message = {"content": source, "reasoning_content": "METADATA_SECRET",
                               "thinking": "METADATA_SECRET", "reasoning": "METADATA_SECRET"}
                    return httpx.Response(200, json={"message": message} if native else {
                        "choices": [{"message": message}]})

                self.attach(llm, handler)
                try:
                    with self.subTest(provider=type(llm).__name__, native=native, source=source):
                        self.assertEqual(await llm.complete([Msg(role="user", text="Hi")]), expected)
                        self.assertEqual((await llm.chat([Msg(role="user", text="Hi")])).text, expected)
                finally:
                    await llm.shutdown()

    async def test_all_stream_paths_split_tags_unicode_and_no_sentence_loss(self):
        chunks = [None, "<", "thi", "nk>", "NEVER_PUBLIC", "</th", "ink>",
                  "Olá", " 🌟!", "\n\n", "Sem ponto final", "<analysis>", "TAIL_SECRET"]
        for llm in self.providers():
            native = isinstance(llm, OllamaLLM) and llm.cfg.native_api
            self.attach(llm, lambda request: httpx.Response(200, text=self.stream_body(chunks, native)))
            try:
                stream = await llm.complete([Msg(role="user", text="Hi")], stream=True)
                output = [text async for text in stream]
                self.assertEqual("".join(output), "Olá 🌟!\n\nSem ponto final")
                self.assertTrue(all("SECRET" not in text and "NEVER_PUBLIC" not in text for text in output))
            finally:
                await llm.shutdown()

    async def test_200_random_http_chunkings_match_one_shot(self):
        rng = random.Random(2026)
        source = "<think>NEVER_PUBLIC</think>Olá 🌟!\n\n答案 <analysis>SECRET</analysis>Fim"
        expected = "Olá 🌟!\n\n答案 Fim"
        for llm in self.providers():
            native = isinstance(llm, OllamaLLM) and llm.cfg.native_api
            chunks = []
            self.attach(llm, lambda request: httpx.Response(200, text=self.stream_body(chunks, native)))
            try:
                for trial in range(200):
                    chunks.clear()
                    offset = 0
                    while offset < len(source):
                        size = rng.randint(1, 9)
                        chunks.append(source[offset:offset + size])
                        offset += size
                    stream = await llm.complete([Msg(role="user", text="Hi")], stream=True)
                    with self.subTest(provider=type(llm).__name__, native=native, trial=trial):
                        self.assertEqual("".join([text async for text in stream]), expected)
            finally:
                await llm.shutdown()

    async def test_think_only_stream_never_emits_and_filters_reset_each_response(self):
        for llm in self.providers():
            native = isinstance(llm, OllamaLLM) and llm.cfg.native_api
            chunks = ["<think>", "SECRET"]
            self.attach(llm, lambda request: httpx.Response(200, text=self.stream_body(chunks, native)))
            try:
                for next_chunks, expected in ((chunks[:], ""), (["New response"], "New response")):
                    chunks[:] = next_chunks
                    stream = await llm.complete([Msg(role="user", text="Hi")], stream=True)
                    self.assertEqual("".join([text async for text in stream]), expected)
            finally:
                await llm.shutdown()

    async def test_hidden_stream_cancellation_propagates_and_closes_http(self):
        for llm in self.providers():
            native = isinstance(llm, OllamaLLM) and llm.cfg.native_api
            body = _ControlledStream(native)
            self.attach(llm, lambda request: httpx.Response(200, json={})
                        if request.url.path == "/api/generate" else httpx.Response(200, stream=body))
            try:
                stream = await llm.complete([Msg(role="user", text="Hi")], stream=True)
                self.assertEqual(await anext(stream), "visible ")
                task = asyncio.create_task(anext(stream))
                await asyncio.wait_for(body.waiting.wait(), timeout=2)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(body.closed)
                await stream.aclose()
            finally:
                await llm.shutdown()

    async def test_early_consumer_close_closes_http(self):
        for llm in self.providers():
            native = isinstance(llm, OllamaLLM) and llm.cfg.native_api
            body = _ControlledStream(native)
            self.attach(llm, lambda request: httpx.Response(200, json={})
                        if request.url.path == "/api/generate" else httpx.Response(200, stream=body))
            try:
                stream = await llm.complete([Msg(role="user", text="Hi")], stream=True)
                self.assertEqual(await anext(stream), "visible ")
                await stream.aclose()
                self.assertTrue(body.closed)
            finally:
                await llm.shutdown()

    async def test_reasoning_filter_does_not_change_tool_ids_or_arguments(self):
        for native in (False, True):
            message = {"content": "<think>PRIVATE</think>public", "reasoning_content": "METADATA_SECRET",
                       "tool_calls": [{"id": "server-id", "function": {
                           "name": "inspect", "arguments": '{"x": 7}'}}]}
            llm = self.attach(OllamaLLM({"native_api": native}), lambda request: httpx.Response(
                200, json={"message": message} if native else {"choices": [{"message": message}]}))
            try:
                result = await llm.chat([Msg(role="user", text="Hi")])
                self.assertEqual(result.text, "public")
                self.assertEqual(result.tool_calls, [{"id": "server-id", "name": "inspect", "args": {"x": 7}}])
            finally:
                await llm.shutdown()


class ExplicitCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    def test_new_registration_and_lmstudio_alias_are_independent(self):
        self.assertEqual(ExplicitOpenAICompatibleLLM.decl.id, "llm:openai-compatible")
        self.assertEqual(OpenAICompatibleLLM.decl.id, "llm:lmstudio")
        llm = create_explicit_openai_compatible({"base_url": "http://127.0.0.1:8080/v1"})
        self.assertEqual(llm.api_key, "")
        self.assertTrue(llm.get_caps()["tools"])
        self.assertFalse(OllamaConfig().native_api)
        self.assertEqual(OllamaConfig().keep_alive, "2m")
        self.assertEqual(OllamaConfig().num_ctx, 4096)

    def test_cloud_requires_explicit_consent_https_and_resolved_nonempty_key(self):
        valid = {"base_url": "https://api.example.com/v1", "allow_cloud": True, "api_key": "test-key"}
        self.assertEqual(ExplicitOpenAICompatibleLLM(valid).base_url, valid["base_url"])
        invalid = (
            {"base_url": "https://api.example.com/v1", "api_key": "key"},
            {**valid, "allow_cloud": "true"}, {**valid, "base_url": "http://api.example.com/v1"},
            {**valid, "api_key": ""}, {**valid, "api_key": {"env": "MY_API_KEY"}},
            {**valid, "api_key": "secret\r\nInjected: true"},
            {**valid, "base_url": "https://name:secret@api.example.com/v1"},
            {**valid, "base_url": "https://api.example.com/v1?api_key=secret"},
            {**valid, "base_url": "https://api.example.com/v1#secret"},
            {**valid, "base_url": "file:///tmp/api"}, {**valid, "native_api": True},
            {**valid, "trust_env": True}, {**valid, "follow_redirects": True},
        )
        with patch("local_providers.llm_openai.httpx.AsyncClient") as client:
            for config in invalid:
                with self.subTest(config={k: v for k, v in config.items() if k != "api_key"}):
                    with self.assertRaises(ValueError) as error:
                        ExplicitOpenAICompatibleLLM(config)
                    self.assertNotIn("secret", str(error.exception))
            client.assert_not_called()

    def test_constructing_local_or_cloud_profiles_performs_no_request(self):
        with patch("local_providers.llm_openai.httpx.AsyncClient") as client:
            ExplicitOpenAICompatibleLLM({})
            ExplicitOpenAICompatibleLLM({"base_url": "https://example.com/v1", "allow_cloud": True,
                                        "api_key": "key", "timeout": 300, "native_api": False,
                                        "trust_env": False, "follow_redirects": False})
            client.assert_not_called()

    def test_transport_disables_proxy_redirects_and_keeps_key_header_only(self):
        llm = ExplicitOpenAICompatibleLLM({"base_url": "https://example.com/v1", "allow_cloud": True,
                                         "api_key": "MY_SECRET", "timeout": 300})
        with patch("local_providers.llm_openai.httpx.AsyncClient", return_value=Mock()) as client:
            llm.client
        kwargs = client.call_args.kwargs
        self.assertFalse(kwargs["trust_env"])
        self.assertFalse(kwargs["follow_redirects"])
        self.assertEqual(kwargs["timeout"], 300)
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer MY_SECRET"})
        self.assertNotIn("MY_SECRET", kwargs["base_url"])

    async def test_tool_roundtrip_and_cloud_key_stays_header_only(self):
        payloads = []
        def handler(request):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer FAKE_KEY")
            payload = json.loads(request.content)
            self.assertNotIn("FAKE_KEY", request.content.decode())
            self.assertEqual(payload["max_tokens"], 77)
            payloads.append(payload)
            message = {"content": "<think>PRIVATE</think>visible", "reasoning_content": "METADATA_SECRET",
                       "tool_calls": [
                           {"id": "a", "function": {"name": "inspect", "arguments": '{"x": 1}'}},
                           {"id": "b", "function": {"name": "inspect", "arguments": '{"x": 2}'}}]}
            return httpx.Response(200, json={"choices": [{"message": message}]})
        llm = ExplicitOpenAICompatibleLLM({"base_url": "https://example.com/v1", "allow_cloud": True,
                                         "api_key": "FAKE_KEY", "max_tokens": 77})
        llm._client = httpx.AsyncClient(base_url=llm.base_url,
                                       headers={"Authorization": "Bearer FAKE_KEY"},
                                       transport=httpx.MockTransport(handler))
        try:
            user = Msg(role="user", text="Hi")
            first = await llm.chat([user], [{"function_declarations": [{"name": "inspect"}]}])
            self.assertEqual(first.text, "visible")
            self.assertEqual([call["id"] for call in first.tool_calls], ["a", "b"])
            await llm.chat([user, first, Msg(role="tool", tool_results=[
                {"id": "b", "name": "inspect", "result": {"ok": 2}},
                {"id": "a", "name": "inspect", "result": {"ok": 1}}])])
            self.assertEqual([m["tool_call_id"] for m in payloads[-1]["messages"][2:]], ["b", "a"])
            self.assertEqual(payloads[-1]["messages"][1]["tool_calls"][0]["id"], "a")
        finally:
            await llm.shutdown()

    async def test_redirect_and_http_error_do_not_fallback(self):
        for status in (302, 401, 429, 500):
            paths = []
            def handler(request):
                paths.append(str(request.url))
                return httpx.Response(status, headers={"Location": "https://elsewhere.example/v1"})
            llm = ExplicitOpenAICompatibleLLM({"base_url": "https://example.com/v1", "allow_cloud": True,
                                             "api_key": "FAKE_KEY"})
            llm._client = httpx.AsyncClient(base_url=llm.base_url, transport=httpx.MockTransport(handler))
            try:
                with self.assertRaises(httpx.HTTPStatusError):
                    await llm.chat([Msg(role="user", text="Hi")])
                self.assertEqual(paths, ["https://example.com/v1/chat/completions"])
            finally:
                await llm.shutdown()


if __name__ == "__main__":
    unittest.main()
