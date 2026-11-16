"""Hermetic native VoiceStudio HTTP contract tests; no server/model installation."""
from __future__ import annotations

import asyncio
import importlib
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave

import httpx

from local_providers.base import BaseTTS, get_provider_decl
from local_providers import tts_voicestudio as vs


def wav(rate=24000, channels=1, frames=240):
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x01\x00" * frames * channels)
    return out.getvalue()


class Body(httpx.AsyncByteStream):
    def __init__(self, data=b"", *, block=False):
        self.data = data
        self.block = block
        self.started = asyncio.Event()
        self.closed = False
        self.cancelled = False

    async def __aiter__(self):
        self.started.set()
        try:
            if self.block:
                await asyncio.Future()
            for index in range(0, len(self.data), 8192):
                yield self.data[index:index + 8192]
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    async def aclose(self):
        self.closed = True


def response(data=None, *, status=200, headers=None, body=None):
    is_json = not isinstance(data, bytes)
    data = json.dumps(data).encode() if is_json else data
    headers = {"content-type": "application/json" if is_json else "audio/wav", **(headers or {})}
    return httpx.Response(status, headers=headers, stream=body or Body(data))


class Server:
    def __init__(self):
        self.requests = []
        self.bodies = []
        self.clients = []
        self.profile = {"id": "voice_123", "ref_audio_path": "profiles/ref.wav", "is_locked": False}
        self.engine = {"active": "omnivoice", "backends": [{"id": "omnivoice", "available": True}]}
        self.audio = wav()
        self.override = None
        self.engine_after = None
        self.posted = False

    async def handle(self, request):
        self.requests.append(request)
        if self.override:
            result = self.override(request)
            if result is not None:
                if isinstance(result, Exception):
                    raise result
                self.bodies.append(result.stream)
                return result
        if request.url.path == "/profiles/voice_123":
            result = response(self.profile)
        elif request.url.path == "/engines/tts":
            result = response(self.engine_after if self.posted and self.engine_after is not None else self.engine)
        elif request.url.path == "/v1/audio/speech":
            self.posted = True
            result = response(self.audio)
        else:
            raise AssertionError("Unexpected HTTP route")
        self.bodies.append(result.stream)
        return result

    def attach(self, provider):
        def new_client():
            client = httpx.AsyncClient(base_url=provider._base_url, trust_env=False,
                                       follow_redirects=False, transport=httpx.MockTransport(self.handle))
            self.clients.append(client)
            return client
        provider._new_client = new_client
        return provider

    def provider(self, **config):
        return self.attach(vs.VoiceStudioTTS({"profile_id": "voice_123", **config}))


class ConfigTests(unittest.TestCase):
    def test_defaults_factory_registration_and_no_io(self):
        with patch.dict(os.environ, {"VOICE_KEY": "secret"}), patch.object(vs.httpx, "AsyncClient", side_effect=AssertionError("I/O")), patch.object(vs.os.environ, "get", side_effect=AssertionError("ENV I/O")):
            config = vs.validate_config({"profile_id": "voice_123", "api_key_env": "VOICE_KEY"})
            provider = vs.create_voicestudio_tts(config)
        self.assertIsInstance(provider, BaseTTS)
        self.assertEqual(config, {"base_url": "http://127.0.0.1:3900", "profile_id": "voice_123", "language": "Portuguese", "timeout_seconds": 180.0, "num_step": 16, "api_key_env": "VOICE_KEY"})
        self.assertNotIn("secret", repr(provider.__dict__))
        decl = get_provider_decl("tts:voicestudio")
        self.assertEqual(decl.factory, "local_providers.tts_voicestudio:create_voicestudio_tts")
        self.assertTrue(next(f for f in decl.needs if f.key == "profile_id").required)
        self.assertFalse(provider.get_caps()["cloud"])

    def test_normalization_idempotent(self):
        for language in ("pt", "PT-BR", "Portuguese", "português", "pt-PT", "EN"):
            config = vs.validate_config({"profile_id": "Ab0_-", "base_url": "http://127.0.0.1:17493/", "language": language})
            self.assertEqual(config, vs.validate_config(config))
            self.assertEqual(config["language"], "en" if language == "EN" else "Portuguese")
        self.assertEqual(vs.validate_config({"profile_id": "abc", "base_url": "http://127.0.0.1"})["base_url"], "http://127.0.0.1:80")

    def test_cloud_dns_credential_url_and_path_deny(self):
        invalid = ["https://127.0.0.1:3900", "http://localhost:3900", "http://[::1]:3900", "http://127.1:3900", "http://127.0.0.2:3900", "http://2130706433:3900", "http://127.0.0.1.evil:3900", "http://user:secret@127.0.0.1:3900", "http://127.0.0.1:3900/v1", "http://127.0.0.1:3900/?key=secret", "http://127.0.0.1:3900/#fragment", "http://127.0.0.1:0", "http://127.0.0.1:65536", "http://example.com", " http://127.0.0.1:3900", "HTTP://127.0.0.1:3900", None]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                vs.validate_config({"profile_id": "abc", "base_url": value})

    def test_strict_fields(self):
        invalid = [{}, {"profile_id": "default"}, {"profile_id": "Alloy"}, {"profile_id": "../abc"}, {"profile_id": "á"}, {"profile_id": "a" * 65}, {"profile_id": 1}, {"profile_id": "abc", "api_key": "secret"}, {"profile_id": "abc", "engine": "edge"}, {"profile_id": "abc", "api_key_env": "Bearer secret"}, {"profile_id": "abc", "api_key_env": "KEY\nX"}, {"profile_id": "abc", "language": "auto"}, {"profile_id": "abc", "language": None}]
        invalid += [{"profile_id": "abc", "timeout_seconds": value} for value in (True, "180", 0, 601, 10 ** 1000, float("nan"), float("inf"), None)]
        for config in invalid:
            with self.subTest(config=config), self.assertRaises(ValueError):
                vs.validate_config(config)

    def test_num_step_defaults_boundaries_and_strict_integer_errors_without_io(self):
        with patch.object(vs.httpx, "AsyncClient", side_effect=AssertionError("HTTP")):
            self.assertEqual(vs.validate_config({"profile_id": "abc"})["num_step"], 16)
            for value in (1, 8, 16, 32):
                config = vs.validate_config({"profile_id": "abc", "num_step": value})
                self.assertEqual(config["num_step"], value)
                self.assertIs(type(config["num_step"]), int)
                self.assertEqual(config, vs.validate_config(config))
            for value in (True, False, None, "8", 8.0, 8.5, 0, -1, 33, 128, 10 ** 1000,
                          float("nan"), float("inf"), "private-token"):
                with self.subTest(value=value), self.assertRaises(vs.VoiceStudioConfigError) as caught:
                    vs.validate_config({"profile_id": "abc", "num_step": value})
                self.assertEqual(caught.exception.field, "num_step")
                self.assertIn("1 e 32", caught.exception.public_message)
                self.assertNotIn("private", caught.exception.public_message)
        field = next(f for f in get_provider_decl("tts:voicestudio").needs if f.key == "num_step")
        self.assertEqual((field.default, field.min_val, field.max_val), (16, 1, 32))

    def test_real_client_disables_environment_and_redirects(self):
        provider = vs.VoiceStudioTTS({"profile_id": "abc"})
        real_client = httpx.AsyncClient
        with patch.object(vs.httpx, "AsyncClient", wraps=real_client) as create:
            client = provider._new_client()
        self.assertFalse(create.call_args.kwargs["trust_env"])
        self.assertFalse(client.follow_redirects)
        self.assertEqual(create.call_args.kwargs["limits"].max_connections, 1)
        asyncio.run(client.aclose())

    def test_import_has_no_model_or_network_io(self):
        with patch.object(vs.httpx, "AsyncClient", side_effect=AssertionError("HTTP")), patch.object(vs.os.environ, "get", side_effect=AssertionError("ENV")):
            importlib.reload(vs)


class WavTests(unittest.TestCase):
    def test_supported_boundaries(self):
        for rate in (8000, 22050, 24000, 48000, 96000):
            for channels in (1, 2):
                self.assertEqual(vs.validate_wav(wav(rate, channels)), (rate, channels))
        self.assertEqual(vs.validate_wav(wav(8000, frames=8000 * 120)), (8000, 1))

    def test_wrong_formats_and_headers(self):
        original = wav()
        bad = [b"", b"ID3fake", original[:-1], original + b"x", b"RF64" + original[4:], wav(7999), wav(96001), wav(channels=3), wav(frames=0), wav(8000, frames=8000 * 120 + 1)]
        for offset, code, value in ((20, "H", 3), (34, "H", 8), (28, "I", 1), (32, "H", 1), (40, "I", 479)):
            item = bytearray(original)
            struct.pack_into("<" + code, item, offset, value)
            bad.append(bytes(item))
        bad.append(b"x" * (vs.MAX_WAV_BYTES + 1))
        for audio in bad:
            with self.subTest(size=len(audio)), self.assertRaises(vs.VoiceStudioError):
                vs.validate_wav(audio)

    def test_chunk_boundaries_duplicate_and_padding(self):
        original = wav()
        def riff(chunks):
            body = b"WAVE" + chunks
            return b"RIFF" + struct.pack("<I", len(body)) + body
        fmt, data = original[12:36], original[36:]
        self.assertEqual(vs.validate_wav(riff(b"JUNK\x01\x00\x00\x00x\0" + fmt + data)), (24000, 1))
        for chunks in (fmt + fmt + data, fmt + data + data, data + fmt, fmt, data, fmt + data + b"x", b"JUNK\xff\xff\xff\xff" + fmt + data, fmt + data + b"JUNK\x01\x00\x00\x00x"):
            with self.assertRaises(vs.VoiceStudioError):
                vs.validate_wav(riff(chunks))


class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_warmup_only_metadata_get_and_client_closed(self):
        server = Server()
        provider = server.provider()
        await provider.warmup()
        await provider.warmup()
        self.assertEqual([(r.method, r.url.path) for r in server.requests], [("GET", "/profiles/voice_123"), ("GET", "/engines/tts")])
        self.assertTrue(provider._warmed)
        self.assertTrue(all(c.is_closed for c in server.clients))
        self.assertTrue(all(b.closed for b in server.bodies))

    async def test_exact_native_request_spoken_text_and_speak(self):
        server = Server()
        provider = server.provider()
        text = "  Olá, mundo!\nCom acentuação.  "
        audio = await provider._synthesize_bytes(text)
        self.assertEqual(audio, server.audio)
        self.assertEqual(audio.spoken_text, text)
        post = next(r for r in server.requests if r.method == "POST")
        self.assertEqual(json.loads(post.content), {"model": "omnivoice", "input": text, "voice": "voice_123", "response_format": "wav", "language": "pt", "num_step": 16})
        self.assertEqual([r.url.path for r in server.requests], ["/profiles/voice_123", "/engines/tts", "/v1/audio/speech", "/engines/tts"])
        self.assertTrue(all(r.url.host == "127.0.0.1" for r in server.requests))
        self.assertEqual(provider.get_caps()["sample_rate"], 24000)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "speech.wav"
            await provider.speak("Olá", path)
            self.assertEqual(path.read_bytes(), server.audio)
        self.assertTrue(all(c.is_closed for c in server.clients))

    async def test_explicit_num_step_post_and_immutable_operational_snapshot(self):
        for num_step in (1, 8, 32):
            with self.subTest(num_step=num_step):
                server = Server()
                config = {"profile_id": "voice_123", "num_step": num_step}
                provider = server.attach(vs.VoiceStudioTTS(config))
                config["num_step"] = 16
                provider.config.update(num_step=16, profile_id="other", base_url="https://cloud.example")
                await provider._synthesize_bytes("Olá")
                post = next(r for r in server.requests if r.method == "POST")
                self.assertEqual(json.loads(post.content), {
                    "model": "omnivoice", "input": "Olá", "voice": "voice_123",
                    "response_format": "wav", "language": "pt", "num_step": num_step,
                })
                self.assertEqual(post.url.host, "127.0.0.1")
                self.assertTrue(all(c.is_closed for c in server.clients))

    async def test_engine_missing_wrong_unavailable_and_changed(self):
        variants = [{}, {"active": "edge", "backends": [{"id": "omnivoice", "available": True}]}, {"active": "omnivoice", "backends": []}, {"active": "omnivoice", "backends": [{"id": "omnivoice", "available": 1}]}, {"active": "omnivoice", "backends": [{"id": "omnivoice", "available": False}]}, {"active": "omnivoice", "backends": [{"id": "omnivoice", "available": True, "license_required": True, "license_accepted": False}]}, {"active": "omnivoice", "backends": [{"id": "omnivoice", "available": True}] * 2}]
        for engine in variants:
            with self.subTest(engine=engine):
                server = Server()
                server.engine = engine
                with self.assertRaises(vs.VoiceStudioError):
                    await server.provider()._synthesize_bytes("Olá")
                self.assertFalse(server.posted)
                self.assertTrue(all(c.is_closed for c in server.clients))
        server = Server()
        server.engine_after = {"active": "edge"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "speech.wav"
            with self.assertRaises(vs.VoiceStudioError):
                await server.provider().speak("Olá", path)
            self.assertFalse(path.exists())
        self.assertTrue(server.posted)

    async def test_profile_identity_reference_and_recipe_fail_closed(self):
        profiles = [{}, {"id": "other", "ref_audio_path": "a"}, {"id": "voice_123", "kind": "design"}, {"id": "voice_123", "ref_audio_path": "a", "engine": "edge"}, {"id": "voice_123", "ref_audio_path": "a", "design_recipe": "{bad"}, {"id": "voice_123", "ref_audio_path": "a", "design_recipe": {"engine": "edge"}}, {"id": "voice_123", "ref_audio_path": "a", "design_recipe": {"text": "uncertain"}}]
        for profile in profiles:
            with self.subTest(profile=profile):
                server = Server()
                server.profile = profile
                provider = server.provider()
                with self.assertRaises(vs.VoiceStudioError):
                    await provider.warmup()
                self.assertFalse(provider._warmed)
                self.assertFalse(server.posted)
        server = Server()
        server.profile = {"id": "voice_123", "is_locked": True, "locked_audio_path": "a", "design_recipe": '{"engine":"omnivoice"}'}
        await server.provider().warmup()

    async def test_runtime_env_auth_not_persisted_and_redacted(self):
        server = Server()
        with patch.dict(os.environ, {}, clear=True):
            provider = server.provider(api_key_env="VOICE_KEY")
            with self.assertRaises(vs.VoiceStudioError):
                await provider.warmup()
            self.assertFalse(server.requests)
            os.environ["VOICE_KEY"] = "super-secret-ONE"
            await provider._synthesize_bytes("private speech")
            self.assertEqual(server.requests[-1].headers["Authorization"], "Bearer super-secret-ONE")
            os.environ["VOICE_KEY"] = "super-secret-TWO"
            server.override = lambda r: response(b"super-secret-TWO private speech", status=401)
            with self.assertRaises(vs.VoiceStudioError) as caught:
                await provider._synthesize_bytes("private speech")
            self.assertNotIn("super-secret", str(caught.exception))
            self.assertNotIn("private speech", str(caught.exception))
            self.assertEqual(server.requests[-1].headers["Authorization"], "Bearer super-secret-TWO")
            self.assertNotIn("super-secret", repr(provider.__dict__))
            os.environ["VOICE_KEY"] = "bad\nheader"
            count = len(server.requests)
            with self.assertRaises(vs.VoiceStudioError):
                await provider._synthesize_bytes("text")
            self.assertEqual(len(server.requests), count)

    async def test_redirect_status_and_transport_errors_are_safe(self):
        for status in (301, 302, 307, 308, 401, 403, 404, 422, 500):
            with self.subTest(status=status):
                server = Server()
                server.override = lambda r: response(b"private server body secret", status=status, headers={"Location": "https://cloud.example/secret"})
                with self.assertRaises(vs.VoiceStudioError) as caught:
                    await server.provider().warmup()
                self.assertNotIn("secret", str(caught.exception))
                self.assertEqual(len(server.requests), 1)
                self.assertTrue(all(b.closed for b in server.bodies))
                self.assertTrue(all(c.is_closed for c in server.clients))
        for error in (httpx.ConnectError("secret"), httpx.ReadTimeout("secret"), httpx.RemoteProtocolError("secret")):
            server = Server()
            server.override = lambda r: error
            with self.assertRaises(vs.VoiceStudioError) as caught:
                await server.provider().warmup()
            self.assertNotIn("secret", str(caught.exception))
            self.assertTrue(all(c.is_closed for c in server.clients))

    async def test_metadata_content_type_json_and_size_bounds(self):
        variants = [response(b"not json", headers={"content-type": "application/json"}), response([]), response(b"<html>", headers={"content-type": "text/html"}), response({}, headers={"content-encoding": "gzip"}), response({}, headers={"content-length": str(vs.MAX_METADATA_BYTES + 1)}), response({}, headers={"content-length": "-1"}), response({}, headers={"content-length": "999"}), response(b"x" * (vs.MAX_METADATA_BYTES + 1), headers={"content-type": "application/json"})]
        for result in variants:
            with self.subTest(headers=result.headers):
                server = Server()
                server.override = lambda r: result
                with self.assertRaises(vs.VoiceStudioError):
                    await server.provider().warmup()
                self.assertTrue(all(b.closed for b in server.bodies))
                self.assertFalse(server.posted)

    async def test_wav_http_bounds_and_output_untouched_on_error(self):
        variants = [response(b"notwav"), response(wav(), headers={"content-type": "audio/mpeg"}), response(wav(), headers={"content-length": str(vs.MAX_WAV_BYTES + 1)}), response(wav(), headers={"content-length": "9999"}), response(b"x" * (vs.MAX_WAV_BYTES + 1))]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "speech.wav"
            path.write_bytes(b"existing")
            for result in variants:
                server = Server()
                server.override = lambda r: result if r.method == "POST" else None
                with self.assertRaises(vs.VoiceStudioError):
                    await server.provider().speak("Olá", path)
                self.assertEqual(path.read_bytes(), b"existing")
                self.assertTrue(all(c.is_closed for c in server.clients))
                self.assertTrue(all(b.closed for b in server.bodies))

    async def test_text_validation_before_any_http(self):
        server = Server()
        provider = server.provider()
        for value in ("", "   ", "x" * 4097, "a\0b", 1, None):
            with self.assertRaises(ValueError):
                await provider._synthesize_bytes(value)
        self.assertFalse(server.clients)
        await provider._synthesize_bytes("x" * 4096)

    async def test_runtime_gate_rejects_cloud_even_with_injected_client(self):
        provider = vs.VoiceStudioTTS({"profile_id": "voice_123"})
        requests = []
        async with httpx.AsyncClient(base_url="https://cloud.example", transport=httpx.MockTransport(lambda r: requests.append(r))) as client:
            with self.assertRaises(vs.VoiceStudioError):
                await provider._request(client, "GET", "/engines/tts")
        self.assertFalse(requests)

    async def test_cancellation_drops_body_and_closes_client(self):
        server = Server()
        body = Body(wav(), block=True)
        server.override = lambda r: response(wav(), body=body) if r.method == "POST" else None
        provider = server.provider()
        task = asyncio.create_task(provider._synthesize_bytes("Olá"))
        await asyncio.wait_for(body.started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(body.cancelled)
        self.assertTrue(body.closed)
        self.assertTrue(all(c.is_closed for c in server.clients))
        self.assertEqual(len([r for r in server.requests if r.url.path == "/engines/tts"]), 1)
        await provider.shutdown()

    async def test_total_timeout_closes_stream(self):
        server = Server()
        body = Body(block=True)
        server.override = lambda r: response({}, body=body)
        provider = server.provider()
        provider._timeout = 0.02  # Test a short total budget without sleeping.
        with self.assertRaisesRegex(vs.VoiceStudioError, "timed out"):
            await provider.warmup()
        self.assertTrue(body.closed)
        self.assertTrue(all(c.is_closed for c in server.clients))

    async def test_stream_sentence_wavs_text_and_source_cleanup(self):
        server = Server()
        closed = False
        async def text():
            nonlocal closed
            try:
                yield "Olá, "
                yield "mundo! Segunda frase. "
                yield "Final sem ponto"
            finally:
                closed = True
        chunks = [chunk async for chunk in server.provider().stream(text())]
        self.assertEqual([c.spoken_text for c in chunks], ["Olá, mundo!", "Segunda frase.", "Final sem ponto"])
        self.assertTrue(all(bytes(c) == server.audio for c in chunks))
        self.assertTrue(closed)
        self.assertTrue(all(c.is_closed for c in server.clients))

    async def test_stream_prefetch_one_early_close_cancels_next_http(self):
        server = Server()
        body = Body(block=True)
        posts = 0
        def override(request):
            nonlocal posts
            if request.method == "POST":
                posts += 1
                if posts > 1:
                    return response(wav(), body=body)
            return None
        server.override = override
        closed = False
        async def text():
            nonlocal closed
            try:
                yield "Primeira frase. Segunda frase. Terceira frase. "
            finally:
                closed = True
        stream = server.provider().stream(text())
        first = await anext(stream)
        self.assertEqual(first.spoken_text, "Primeira frase.")
        await asyncio.wait_for(body.started.wait(), 2)
        self.assertEqual(posts, 2)  # No third synthesis while first is consumed.
        await stream.aclose()
        self.assertTrue(body.closed)
        self.assertTrue(body.cancelled)
        self.assertTrue(closed)
        self.assertTrue(all(c.is_closed for c in server.clients))

    async def test_stream_bad_source_and_consumer_cancel_cleanup(self):
        server = Server()
        closed = False
        async def text():
            nonlocal closed
            try:
                yield 123
            finally:
                closed = True
        with self.assertRaises(ValueError):
            await anext(server.provider().stream(text()))
        self.assertTrue(closed)
        body = Body(block=True)
        server.override = lambda r: response({}, body=body)
        closed = False
        async def text2():
            nonlocal closed
            try:
                yield "Olá mundo. "
            finally:
                closed = True
        stream = server.provider().stream(text2())
        task = asyncio.create_task(anext(stream))
        await asyncio.wait_for(body.started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await stream.aclose()
        self.assertTrue(closed)
        self.assertTrue(body.closed)
        self.assertTrue(all(c.is_closed for c in server.clients))

    async def test_shutdown_prevents_new_http(self):
        server = Server()
        provider = server.provider()
        await provider.shutdown()
        for call in (provider.warmup, lambda: provider._synthesize_bytes("Olá")):
            with self.assertRaises(vs.VoiceStudioError):
                await call()
        self.assertFalse(server.clients)


if __name__ == "__main__":
    unittest.main()
