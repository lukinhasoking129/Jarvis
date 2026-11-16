"""VoiceStudio's native local HTTP API, restricted to an explicit OmniVoice server.

Audited upstream commit f60039917b173b75d34b0e58e800669033a34385:
https://github.com/debpalash/VoiceStudio/blob/f60039917b173b75d34b0e58e800669033a34385/backend/api/routers/openai_compat.py
https://github.com/debpalash/VoiceStudio/blob/f60039917b173b75d34b0e58e800669033a34385/backend/api/routers/engines.py
https://github.com/debpalash/VoiceStudio/blob/f60039917b173b75d34b0e58e800669033a34385/backend/api/routers/profiles.py

No upstream Python, torch, model loader, subprocess or cloud fallback is used.
The documented backend port is 3900, not the proposed 17493. The user must run
and provision a trusted local server and a prepared voice profile themselves.
Warmup checks metadata ONLY: it does not warm model weights. Explicit speech
requests can cause the upstream server to load/download its own model weights.

IMPORTANT: upstream model='omnivoice' resolves the active engine, not an atomic
engine pin. We fail closed on metadata before/after each clip, but cannot attest
engine identity against concurrent switch-and-switch-back or a dishonest server.
Use a dedicated trusted server whose active engine stays OmniVoice. Cancellation
closes/discards the HTTP response; it does NOT promise to stop server inference.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import struct
from pathlib import Path
from typing import AsyncIterator

import httpx

from speech_flow import SentenceChunker, prefetch_one
from .base import BaseTTS, Field, ProviderDecl, register_provider
from .tts_piper import SpokenWav

DEFAULT_BASE_URL = "http://127.0.0.1:3900"
MAX_TEXT_CHARS = 4096
MAX_WAV_BYTES = 16 * 1024 * 1024
MAX_METADATA_BYTES = 256 * 1024
MAX_AUDIO_SECONDS = 120
MIN_SAMPLE_RATE = 8000
MAX_SAMPLE_RATE = 96000
_CONFIG_KEYS = frozenset(("base_url", "profile_id", "language", "timeout_seconds", "num_step", "api_key_env"))
_RESERVED_VOICES = frozenset(("default", "alloy", "ash", "ballad", "cedar", "coral", "echo",
                              "fable", "marin", "nova", "onyx", "sage", "shimmer", "verse"))


class VoiceStudioError(RuntimeError):
    """Safe public error; never includes response bodies, text or credentials."""


class VoiceStudioConfigError(ValueError):
    """Fixed public validation message; never interpolates submitted values."""

    def __init__(self, field: str, message: str):
        self.field = field
        self.public_message = message
        super().__init__(message)


def validate_config(config: dict) -> dict:
    """Pure strict normalization, safe for configuration UI/persistence.

    Accept only ENVIRONMENT VARIABLE NAMES, never literal credentials. This
    helper performs no filesystem, environment, network or model I/O.
    """
    if not isinstance(config, dict) or set(config) - _CONFIG_KEYS:
        raise VoiceStudioConfigError("config", "Configuração de voz inválida: há campos não suportados.")
    base_url = config.get("base_url", DEFAULT_BASE_URL)
    if not isinstance(base_url, str):
        raise VoiceStudioConfigError("base_url", "URL inválida. Use http://127.0.0.1:3900 (ou a porta local configurada), sem /profiles nem outro caminho.")
    match = re.fullmatch(r"http://127\.0\.0\.1(?::([0-9]{1,5}))?/?", base_url)
    if match is None:
        raise VoiceStudioConfigError("base_url", "URL inválida. Use http://127.0.0.1:3900 (ou a porta local configurada), sem /profiles nem outro caminho.")
    port = int(match[1]) if match[1] else 80
    if not 1 <= port <= 65535:
        raise VoiceStudioConfigError("base_url", "A porta do servidor deve estar entre 1 e 65535.")
    base_url = f"http://127.0.0.1:{port}"
    profile_id = config.get("profile_id", "")
    if (not isinstance(profile_id, str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", profile_id) is None
            or profile_id.casefold() in _RESERVED_VOICES):
        raise VoiceStudioConfigError("profile_id", "Informe somente o ID do perfil salvo no VoiceStudio, sem aspas nem URL. Use 1 a 64 letras sem acentos, números, hífen ou sublinhado; não use nomes de vozes genéricas como default ou alloy.")
    language = config.get("language", "Portuguese")
    language_message = "Idioma inválido. Use Portuguese, português, pt-BR ou um código de duas letras, como en ou es."
    if not isinstance(language, str):
        raise VoiceStudioConfigError("language", language_message)
    if language.casefold() in ("portuguese", "português", "pt", "pt-br", "pt-pt"):
        language = "Portuguese"
    elif re.fullmatch(r"[A-Za-z]{2}", language):
        language = language.lower()
    else:
        raise VoiceStudioConfigError("language", language_message)
    timeout = config.get("timeout_seconds", 180)
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not 1 <= timeout <= 600 or not math.isfinite(timeout)):
        raise VoiceStudioConfigError("timeout_seconds", "Informe um tempo limite finito entre 1 e 600 segundos, por exemplo 180.")
    # Installed SpeechRequest accepts 1..128; keep this UI/provider's deliberate
    # quality/latency tuning range bounded to 1..32. Missing means backend default.
    num_step = config.get("num_step", 16)
    if isinstance(num_step, bool) or not isinstance(num_step, int) or not 1 <= num_step <= 32:
        raise VoiceStudioConfigError("num_step", "Informe um número inteiro de etapas de síntese entre 1 e 32, por exemplo 16.")
    env_name = config.get("api_key_env", "")
    if (not isinstance(env_name, str)
            or (env_name and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", env_name) is None)):
        raise VoiceStudioConfigError("api_key_env", "Informe o nome da variável de ambiente, por exemplo VOICESTUDIO_API_KEY, nunca a chave. Se não usa autenticação, deixe vazio.")
    return {"base_url": base_url, "profile_id": profile_id, "language": language,
            "timeout_seconds": float(timeout), "num_step": num_step, "api_key_env": env_name}


def validate_wav(audio: bytes) -> tuple[int, int]:
    """Validate a complete bounded RIFF WAV; return (sample_rate, channels).

    Integer PCM16 only, mono/stereo, 8..96 kHz inclusive, nonempty <=120s.
    RIFF size, every chunk boundary/pad, frame size and PCM byte rate are checked.
    No audio decoder, temporary files, resampling or format fallback is used.
    """
    invalid = "VoiceStudio returned an invalid or unsupported complete PCM16 WAV"
    if (not isinstance(audio, bytes) or not 44 <= len(audio) <= MAX_WAV_BYTES
            or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE"
            or struct.unpack_from("<I", audio, 4)[0] + 8 != len(audio)):
        raise VoiceStudioError(invalid)
    offset, fmt, data_size = 12, None, None
    while offset < len(audio):
        if offset + 8 > len(audio):
            raise VoiceStudioError(invalid)
        chunk_id, size = struct.unpack_from("<4sI", audio, offset)
        start = offset + 8
        end = start + size
        offset = end + (size % 2)
        if offset > len(audio):
            raise VoiceStudioError(invalid)
        if chunk_id == b"fmt ":
            if fmt is not None or not 16 <= size <= 64:
                raise VoiceStudioError(invalid)
            fmt = struct.unpack_from("<HHIIHH", audio, start)
        elif chunk_id == b"data":
            if fmt is None or data_size is not None:
                raise VoiceStudioError(invalid)
            data_size = size
    if fmt is None or data_size is None:
        raise VoiceStudioError(invalid)
    encoding, channels, rate, byte_rate, alignment, bits = fmt
    if (encoding != 1 or channels not in (1, 2) or bits != 16
            or not MIN_SAMPLE_RATE <= rate <= MAX_SAMPLE_RATE
            or alignment != channels * 2 or byte_rate != rate * alignment
            or data_size <= 0 or data_size % alignment
            or data_size > MAX_AUDIO_SECONDS * byte_rate):
        raise VoiceStudioError(invalid)
    return rate, channels


@register_provider(ProviderDecl(
    id="tts:voicestudio", kind="tts", label="VoiceStudio · OmniVoice (local)",
    hint="Servidor local confiável já iniciado; perfil preparado e engine OmniVoice obrigatórios.",
    requires=["httpx"],
    needs=[
        Field("base_url", "URL local", default=DEFAULT_BASE_URL,
              hint="Somente http://127.0.0.1:porta; padrão documentado 3900."),
        Field("profile_id", "ID do perfil de voz", default="", required=True,
              hint="ID exato de perfil preparado no VoiceStudio, não nome/apelido."),
        Field("language", "Idioma", default="Portuguese"),
        Field("timeout_seconds", "Tempo limite (s)", "float", default=180, min_val=1, max_val=600),
        Field("num_step", "Etapas de síntese (menos = mais rápido)", "int", default=16, min_val=1, max_val=32,
              hint="Em CPU, experimente 8: menos etapas pode reduzir qualidade; não há garantia de velocidade."),
        Field("api_key_env", "Variável de ambiente da API key", default="",
              hint="Opcional: nome da variável, nunca o segredo. Resolvida apenas na requisição."),
    ],
    caps={"streaming": True, "streaming_mode": "sentence_wav", "audio_format": "wav",
          "sample_rate": 24000, "cloud": False, "local_http": True,
          "engine": "omnivoice", "metadata_only_warmup": True},
    factory="local_providers.tts_voicestudio:create_voicestudio_tts",
))
class VoiceStudioTTS(BaseTTS):
    def __init__(self, config: dict):
        super().__init__(validate_config(config))
        # Immutable operational snapshot: changing self.config cannot redirect HTTP.
        self._base_url = self.config["base_url"]
        self._profile_id = self.config["profile_id"]
        self._language = "pt" if self.config["language"] == "Portuguese" else self.config["language"]
        self._timeout = self.config["timeout_seconds"]
        self._num_step = self.config["num_step"]
        self._api_key_env = self.config["api_key_env"]
        self._warmed = False
        self._closed = False
        self._operation_lock = asyncio.Lock()

    def _new_client(self) -> httpx.AsyncClient:
        # No persistent client/credential, proxy, redirect, DNS name or server start.
        return httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout,
                                 trust_env=False, follow_redirects=False,
                                 limits=httpx.Limits(max_connections=1, max_keepalive_connections=0))

    def _headers(self) -> dict[str, str]:
        headers = {"Accept-Encoding": "identity"}
        if self._api_key_env:
            secret = os.environ.get(self._api_key_env, "")
            # Visible ASCII tokens only: no header injection; do not echo the value.
            if not secret or len(secret) > 4096 or any(not 33 <= ord(c) <= 126 for c in secret):
                raise VoiceStudioError("VoiceStudio API key environment variable is missing or invalid")
            headers["Authorization"] = "Bearer " + secret
        return headers

    async def _request(self, client: httpx.AsyncClient, method: str, path: str,
                       *, payload: dict | None = None, audio: bool = False) -> bytes:
        limit = MAX_WAV_BYTES if audio else MAX_METADATA_BYTES
        # Runtime request-level gate as defense in depth, including test transports.
        url = client.base_url.join(path)
        if (url.scheme != "http" or url.host != "127.0.0.1"
                or url.port != httpx.URL(self._base_url).port):
            raise VoiceStudioError("VoiceStudio refused a nonlocal HTTP request")
        async with client.stream(method, url, json=payload, headers=self._headers(),
                                 follow_redirects=False) as response:
            if 300 <= response.status_code < 400:
                raise VoiceStudioError("VoiceStudio redirects are forbidden")
            if response.status_code in (401, 403):
                raise VoiceStudioError("VoiceStudio authentication/permission denied; check API key environment reference")
            if response.status_code == 404:
                raise VoiceStudioError("VoiceStudio endpoint/profile not found; check server API and profile_id")
            if response.status_code != 200:
                raise VoiceStudioError(f"VoiceStudio HTTP request failed (status {response.status_code})")
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            accepted = {"audio/wav", "audio/x-wav", "audio/wave"} if audio else {"application/json"}
            if content_type not in accepted:
                raise VoiceStudioError("VoiceStudio returned an unexpected content type")
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise VoiceStudioError("VoiceStudio compressed responses are unsupported")
            length = response.headers.get("content-length")
            if length is not None and (not length.isascii() or not length.isdigit()
                                       or len(length) > 10 or int(length) > limit):
                raise VoiceStudioError("VoiceStudio response size exceeds bounds or is invalid")
            body = bytearray()
            async for chunk in response.aiter_raw(chunk_size=65536):
                if len(body) + len(chunk) > limit:
                    raise VoiceStudioError("VoiceStudio response size exceeds bounds")
                body.extend(chunk)
            if length is not None and len(body) != int(length):
                raise VoiceStudioError("VoiceStudio returned a truncated response")
            return bytes(body)

    async def _metadata(self, client: httpx.AsyncClient, path: str) -> dict:
        raw = await self._request(client, "GET", path)
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            raise VoiceStudioError("VoiceStudio returned invalid JSON metadata") from None
        if not isinstance(data, dict):
            raise VoiceStudioError("VoiceStudio returned invalid metadata shape")
        return data

    async def _check_engine(self, client: httpx.AsyncClient) -> None:
        data = await self._metadata(client, "/engines/tts")
        rows = data.get("backends")
        matches = [row for row in rows if isinstance(row, dict) and row.get("id") == "omnivoice"] if isinstance(rows, list) else []
        if (data.get("active") != "omnivoice" or len(matches) != 1
                or matches[0].get("available") is not True
                or matches[0].get("routing_status") == "unavailable"
                or (matches[0].get("license_required") is True
                    and matches[0].get("license_accepted") is not True)):
            raise VoiceStudioError("VoiceStudio requires a verified available active omnivoice engine; no fallback")

    async def _check_profile(self, client: httpx.AsyncClient) -> None:
        data = await self._metadata(client, "/profiles/" + self._profile_id)
        if data.get("id") != self._profile_id:
            raise VoiceStudioError("VoiceStudio profile identity could not be verified")
        # /v1/audio/speech ignores 'default'/OpenAI aliases and uses prepared
        # reference paths; unprepared design profiles otherwise become a default.
        reference = data.get("locked_audio_path") if data.get("is_locked") else None
        reference = reference or data.get("ref_audio_path")
        if not isinstance(reference, str) or not reference.strip():
            raise VoiceStudioError("VoiceStudio profile requires prepared reference audio; create/lock it manually")
        if "engine" in data and data["engine"] != "omnivoice":
            raise VoiceStudioError("VoiceStudio profile declares a non-omnivoice engine")
        recipe = data.get("design_recipe")
        if recipe:
            try:
                recipe = json.loads(recipe) if isinstance(recipe, str) else recipe
            except (ValueError, RecursionError):
                raise VoiceStudioError("VoiceStudio profile engine metadata is uncertain") from None
            if not isinstance(recipe, dict) or recipe.get("engine") != "omnivoice":
                raise VoiceStudioError("VoiceStudio profile engine metadata is uncertain or non-omnivoice")

    async def _run(self, text: str | None = None) -> SpokenWav | None:
        async with self._operation_lock:
            if self._closed:
                raise VoiceStudioError("VoiceStudio provider is shut down")
            try:
                # Total operation budget, not an unbounded per-read-only timeout.
                async with asyncio.timeout(self._timeout):
                    async with self._new_client() as client:
                        await self._check_profile(client)
                        await self._check_engine(client)
                        if text is None:
                            return None
                        raw = await self._request(client, "POST", "/v1/audio/speech", audio=True,
                                                  payload={"model": "omnivoice", "input": text,
                                                           "voice": self._profile_id,
                                                           "response_format": "wav", "language": self._language,
                                                           "num_step": self._num_step})
                        rate, channels = validate_wav(raw)
                        # Discard a clip if the server's selected engine changed.
                        await self._check_engine(client)
                        self._caps.update(sample_rate=rate, channels=channels)
                        return SpokenWav(raw, text)
            except (httpx.TimeoutException, TimeoutError):
                raise VoiceStudioError("VoiceStudio local HTTP operation timed out; server inference may continue") from None
            except httpx.HTTPError:
                raise VoiceStudioError("VoiceStudio local HTTP transport failed; check manually started server") from None

    async def _warmup_impl(self) -> None:
        await self._run()  # Metadata GET only, never /health, profile/audio or POST.

    async def _synthesize_bytes(self, text: str) -> SpokenWav:
        if (not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS
                or any(ord(c) < 32 and c not in "\n\r\t" for c in text)):
            raise ValueError("VoiceStudio speech text must be nonempty, <=4096 characters and free of control characters")
        return await self._run(text)

    async def speak(self, text: str, output_path: Path) -> None:
        audio = await self._synthesize_bytes(text)
        # No file is touched until the full WAV and postflight engine are valid.
        Path(output_path).write_bytes(audio)

    async def _sentence_audio(self, text_iter: AsyncIterator[str]) -> AsyncIterator[bytes]:
        chunker = SentenceChunker()
        try:
            async for text in text_iter:
                if not isinstance(text, str):
                    raise ValueError("VoiceStudio text stream must yield strings")
                for sentence in chunker.feed(text):
                    yield await self._synthesize_bytes(sentence)
            for sentence in chunker.feed("", final=True):
                yield await self._synthesize_bytes(sentence)
        finally:
            close = getattr(text_iter, "aclose", None)
            if close is not None:
                await close()

    async def stream(self, text_iter: AsyncIterator[str]) -> AsyncIterator[bytes]:
        """Complete sentence WAVs with exact submitted text; prefetch ONE only.

        Not PCM/token streaming. Early consumers must aclose() the iterator.
        Cleanup cancels pending HTTP and closes source/response/client. Server
        inference may continue independently after response cancellation.
        """
        audio = prefetch_one(self._sentence_audio(text_iter))
        try:
            async for wav in audio:
                yield wav
        finally:
            await audio.aclose()

    async def shutdown(self) -> None:
        # HTTP clients belong to operations, not the provider. In-flight work
        # is closed by its caller's cancellation; shutdown prevents new work.
        self._closed = True
        async with self._operation_lock:
            self._warmed = False


def create_voicestudio_tts(config: dict) -> VoiceStudioTTS:
    return VoiceStudioTTS(config)
