"""
Local LLM provider — Ollama and OpenAI-compatible (LM Studio, LocalAI, Jan).
Based on Mark-LVI core/llm_client.py with Jarvis adaptations.
"""
from __future__ import annotations
import asyncio
from contextlib import aclosing
import ipaddress
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from reasoning_filter import ReasoningFilter, strip_reasoning
from .base import (
    ProviderDecl,
    Field,
    BaseLLM,
    Msg,
    register_provider,
    DEFAULT_CAPS,
    convert_tools_for_provider,
)
from .registry import discover_providers


def _openai_messages(messages: list[Msg]) -> list[dict]:
    """Serialize complete tool conversations without dropping call identity."""
    outgoing, pending_calls = [], []
    for message in messages:
        if message.role in ("system", "user"):
            content = message.text or ""
            if message.role == "user" and message.images:
                content = ([{"type": "text", "text": content}] if content else []) + [
                    {"type": "image_url", "image_url": {
                        "url": f"data:image/png;base64,{_b64(image)}"}}
                    for image in message.images]
            outgoing.append({"role": message.role, "content": content})
        elif message.role == "model":
            assistant = {"role": "assistant", "content": strip_reasoning(message.text)}
            if message.tool_calls:
                calls, pending_calls, used_ids = [], [], set()
                for index, call in enumerate(message.tool_calls):
                    call_id = call.get("id") or f"call_{len(outgoing)}_{index}"
                    if call_id in used_ids:
                        raise ValueError("IDs de ferramentas duplicados no histórico.")
                    used_ids.add(call_id)
                    calls.append({"id": call_id, "type": "function", "function": {
                        "name": call["name"], "arguments": json.dumps(call.get("args", {}), ensure_ascii=False)}})
                    pending_calls.append((call["name"], call_id))
                assistant["tool_calls"] = calls
            outgoing.append(assistant)
        elif message.role == "tool":
            for result in message.tool_results or []:
                call_id = result.get("id")
                match = next((i for i, (name, ident) in enumerate(pending_calls)
                              if (ident == call_id if call_id else name == result.get("name"))), None)
                if match is None:
                    raise ValueError("Resultado de ferramenta sem chamada correspondente.")
                _, call_id = pending_calls.pop(match)
                outgoing.append({"role": "tool", "tool_call_id": call_id,
                                 "content": json.dumps(result.get("result", {}), ensure_ascii=False)})
    return outgoing


async def _stream_openai_text(
    client: httpx.AsyncClient, path: str, payload: dict,
) -> AsyncIterator[str]:
    """Filter a whole SSE response, not individual (possibly split-tag) deltas.

    Emit exact visible deltas; sentence buffering belongs to the TTS consumer.
    Previously the partial last sentence was discarded on every network delta.
    No flush occurs on exceptions/cancellation or generator close.
    """
    filtered = ReasoningFilter()
    async with client.stream("POST", path, json=payload) as resp:
        resp.raise_for_status()
        async for line in resp.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].lstrip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            if chunk.get("error"):
                raise RuntimeError("OpenAI-compatible streaming request failed")
            choices = chunk.get("choices") or []
            if not choices:
                continue  # E.g. an OpenAI usage-only chunk.
            delta = choices[0].get("delta") or {}
            # Never concatenate delta.reasoning_content/reasoning/thinking.
            text = filtered.feed(delta.get("content"))
            if text:
                yield text
        text = filtered.finish()
        if text:
            yield text


# ──────────────────────────────────────────────────────────────
# Tool budget — limit tools for local models
# ──────────────────────────────────────────────────────────────
DEFAULT_TOOL_BUDGET = 32          # max function declarations
DEFAULT_TOOL_CHARS = 20_000       # max combined JSON schema chars


def apply_tool_budget(
    tools: list[dict],
    max_tools: int = DEFAULT_TOOL_BUDGET,
    max_chars: int = DEFAULT_TOOL_CHARS,
) -> list[dict]:
    """Trim tool list to fit within budget."""
    if not tools:
        return []

    # Flatten function_declarations if in Gemini format
    flat_tools = []
    for t in tools:
        if "function_declarations" in t:
            flat_tools.extend(t["function_declarations"])
        elif t.get("type") == "function" and "function" in t:
            flat_tools.append(t["function"])
        else:
            flat_tools.append(t)

    # Preserve caller priority: critical tools are deliberately placed first.

    # Apply budget
    selected = []
    total_chars = 0
    for tool in flat_tools[:max_tools]:
        tool_json = json.dumps(tool, ensure_ascii=False)
        if total_chars + len(tool_json) > max_chars:
            break
        selected.append(tool)
        total_chars += len(tool_json)

    # Return in Gemini format
    return [{"function_declarations": selected}] if selected else []


# ──────────────────────────────────────────────────────────────
# Vision detector — test if model can see images
# ──────────────────────────────────────────────────────────────
_VISION_TEST_PROMPT = "What color is this 1x1 pixel? Reply with just the color name."
_VISION_TEST_IMAGE = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,  # PNG header
    0x00, 0x00, 0x00, 0x0D, 0x49, 0x48, 0x44, 0x52,  # IHDR
    0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01,  # 1x1
    0x08, 0x02, 0x00, 0x00, 0x00, 0x90, 0x77, 0x53, 0xDE,
    0x00, 0x00, 0x00, 0x0C, 0x49, 0x44, 0x41, 0x54,  # IDAT
    0x08, 0xD7, 0x63, 0xF8, 0x0F, 0x00, 0x01, 0x01, 0x00, 0x05, 0x00, 0x1A, 0x0C, 0x02, 0xB5,
    0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4E, 0x44, 0xAE, 0x42, 0x60, 0x82])  # red pixel


async def detect_vision(client: httpx.AsyncClient, base_url: str, model: str, api_key: str | None) -> bool:
    """Test if model supports vision by sending a 1x1 pixel."""
    try:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        # Use OpenAI vision format
        payload = {
            "model": model,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": _VISION_TEST_PROMPT},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + _b64(_VISION_TEST_IMAGE)}}
                ]
            }],
            "max_tokens": 10,
        }
        resp = await client.post(f"{base_url}/chat/completions", json=payload, headers=headers, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            text = data.get("choices", [{}])[0].get("message", {}).get("content", "").lower()
            return "red" in text or "vermelho" in text
    except Exception:
        pass
    return False


def _b64(data: bytes) -> str:
    import base64
    return base64.b64encode(data).decode()


# ──────────────────────────────────────────────────────────────
# OpenAI-compatible LLM provider
# ──────────────────────────────────────────────────────────────
@dataclass(slots=True)
class OllamaConfig:
    base_url: str = "http://localhost:11434"
    model: str = "qwen2.5:7b"
    api_key: str | None = None
    keep_alive: str = "2m"           # Native API: release the model after two idle minutes.
    num_gpu: int = 0                # CPU-only by default (Intel UHD is not CUDA)
    num_ctx: int = 4096
    num_thread: int = 4
    native_api: bool = False        # Opt in explicitly; retain OpenAI-compatible callers.
    max_tokens: int = 256
    temperature: float = 0.6
    top_p: float = 0.8
    timeout: float = 300.0


@register_provider(ProviderDecl(
    id="llm:ollama",
    kind="llm",
    label="Ollama (local)",
    hint="Local LLM via Ollama. Supports qwen3, deepseek-r1, llama3, etc.",
    requires=["httpx"],
    install="pip install httpx",
    needs=[
        Field("base_url", "Ollama URL", "str", default="http://localhost:11434", hint="Ollama API endpoint"),
        Field("model", "Model", "str", default="qwen2.5:7b", hint="Model name (e.g., qwen2.5:7b, qwen3:4b, deepseek-r1:7b, llama3.1:8b)"),
        Field("api_key", "API Key", "password", default="", hint="Optional (for authenticated endpoints)"),
        Field("keep_alive", "Keep Alive", "str", default="2m", hint="Native API: 0 = unload, -1 = keep indefinitely, 2m = release after two minutes"),
        Field("num_gpu", "GPU Layers", "int", default=0, min_val=0, max_val=999, hint="0 = CPU-only"),
        Field("num_ctx", "Context Window", "int", default=4096, min_val=2048, max_val=131072),
        Field("num_thread", "CPU Threads", "int", default=4, min_val=1, max_val=128),
        Field("native_api", "Native Ollama API", "bool", default=False,
              hint="Use /api/chat to enforce resource options; /v1 compatibility may ignore them"),
        Field("max_tokens", "Max Tokens", "int", default=256, min_val=1, max_val=32768),
        Field("temperature", "Temperature", "float", default=0.6, min_val=0, max_val=2),
        Field("top_p", "Top P", "float", default=0.8, min_val=0, max_val=1),
    ],
    caps={
        "tools": True,
        "tool_format": "openai",
        "max_tools": 64,
        "vision": False,  # auto-detected at runtime
        "streaming": True,
        "reasoning": True,  # qwen3, deepseek-r1 have reasoning
        "max_context": 131072,  # Model max, actual limited by num_ctx
    },
    factory="local_providers.llm_openai:create_ollama",
))
class OllamaLLM(BaseLLM):
    """Ollama / OpenAI-compatible local LLM."""

    def __init__(self, config: dict):
        super().__init__(config)
        self.cfg = OllamaConfig(**config)
        if self.cfg.native_api:
            url = httpx.URL(self.cfg.base_url)
            try:
                loopback = ipaddress.ip_address(url.host).is_loopback
            except ValueError:
                loopback = url.host.lower() == "localhost"
            if url.scheme not in ("http", "https") or not loopback:
                raise ValueError("native_api requer URL HTTP(S) de loopback (localhost, 127.0.0.1 ou ::1).")
        self._caps["max_context"] = self.cfg.num_ctx
        self._client: httpx.AsyncClient | None = None
        self._vision_checked = False
        self._has_vision = False

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.cfg.base_url.rstrip("/"),
                timeout=self.cfg.timeout,
                trust_env=False,  # Never route local prompts through environment proxies.
                headers={"Authorization": f"Bearer {self.cfg.api_key}"} if self.cfg.api_key else {},
            )
        return self._client

    async def _warmup_impl(self) -> None:
        """Prime KV cache with a dummy request."""
        # A successful registration is not proof that the server/model is usable.
        # Fail visibly on a refused connection or missing model.
        await self.complete([Msg(role="user", text="Hello")],
                            max_tokens=5, temperature=0)
        # Vision probing is opt-in; text/voice sessions must not send test images.
        self._caps["vision"] = False

    async def shutdown(self) -> None:
        client, self._client = self._client, None
        self._warmed = False
        if client is not None:
            try:
                if self.cfg.native_api:
                    # Best effort unload only our selected model, never kill the
                    # server or implicitly download a model during shutdown.
                    try:
                        await client.post("/api/generate", json={"model": self.cfg.model,
                            "keep_alive": 0}, timeout=5)
                    except (httpx.HTTPError, OSError):
                        pass
            finally:
                await client.aclose()

    def _build_payload(
        self,
        messages: list[Msg],
        tools: list[dict] | None,
        *,
        temperature: float,
        max_tokens: int | None,
        stream: bool,
    ) -> dict:
        """Build compatibility payload; /v1 may IGNORE Ollama resource options.

        native_api=True converts this to /api/chat, where options are supported.
        """
        openai_msgs = _openai_messages(messages)

        payload = {
            "model": self.cfg.model,
            "messages": openai_msgs,
            "temperature": temperature,
            "top_p": self.cfg.top_p,
            "stream": stream,
            "keep_alive": self.cfg.keep_alive,
            "options": {
                "num_ctx": self.cfg.num_ctx,
                "num_gpu": self.cfg.num_gpu,
                "num_thread": self.cfg.num_thread,
            }
        }

        payload["max_tokens"] = max_tokens if max_tokens is not None else self.cfg.max_tokens

        # Apply tool budget for local models
        if tools:
            budget_tools = apply_tool_budget(tools, self._caps.get("max_tools", 64), 40000)
            if budget_tools:
                payload["tools"] = convert_tools_for_provider(budget_tools, "openai")
                payload["tool_choice"] = "auto"

        return self._native_payload(payload) if self.cfg.native_api else payload

    @staticmethod
    def _native_payload(payload: dict) -> dict:
        """Convert OpenAI messages/tools to Ollama's native /api/chat shape.

        Ollama native tools format: array of {"type": "function", "function": {...}}
        Keep IDs locally (and on outgoing calls) to disambiguate repeated names.
        """
        messages = []
        call_names = {}
        for message in payload["messages"]:
            native = {"role": message["role"], "content": message.get("content") or ""}
            if isinstance(native["content"], list):
                native["content"] = "\n".join(part.get("text", "") for part in message["content"]
                                              if part.get("type") == "text")
                native["images"] = [part["image_url"]["url"].split(",", 1)[-1]
                                    for part in message["content"] if part.get("type") == "image_url"]
            if message.get("tool_calls"):
                native["tool_calls"] = []
                for call in message["tool_calls"]:
                    function = call["function"]
                    args = function.get("arguments") or {}
                    args = json.loads(args) if isinstance(args, str) else args
                    native["tool_calls"].append({"id": call["id"], "type": "function",
                        "function": {"name": function["name"], "arguments": args}})
                    call_names[call["id"]] = function["name"]
            if message["role"] == "tool":
                native["tool_name"] = call_names[message["tool_call_id"]]
            messages.append(native)
        native_payload = {"model": payload["model"], "messages": messages,
            "stream": payload["stream"], "keep_alive": payload["keep_alive"],
            "options": {**payload["options"], "temperature": payload["temperature"],
                        "top_p": payload["top_p"], "num_predict": payload["max_tokens"]}}
        if payload.get("tools"):
            # Convert OpenAI tool format to Ollama native format
            ollama_tools = []
            for tool in payload["tools"]:
                if tool.get("type") == "function" and "function" in tool:
                    fn = tool["function"]
                    ollama_tools.append({
                        "type": "function",
                        "function": {
                            "name": fn.get("name"),
                            "description": fn.get("description", ""),
                            "parameters": fn.get("parameters", {"type": "object", "properties": {}})
                        }
                    })
                elif "function_declarations" in tool:
                    # Gemini format
                    for fn in tool["function_declarations"]:
                        ollama_tools.append({
                            "type": "function",
                            "function": {
                                "name": fn.get("name"),
                                "description": fn.get("description", ""),
                                "parameters": fn.get("parameters", {"type": "object", "properties": {}})
                            }
                        })
            if ollama_tools:
                native_payload["tools"] = ollama_tools
        return native_payload

    @staticmethod
    def _decode_message(message: dict) -> Msg:
        result = Msg(role="model", text=strip_reasoning(message.get("content")))
        calls, used_ids = [], set()
        for call in message.get("tool_calls") or []:
            function = call["function"]
            args = function.get("arguments", {})
            args = json.loads(args) if isinstance(args, str) else args
            if not isinstance(args, dict):
                raise ValueError("Argumentos de ferramenta devem ser um objeto JSON")
            call_id = call.get("id")
            if not call_id or call_id in used_ids:
                call_id = "call_" + uuid.uuid4().hex
            used_ids.add(call_id)
            calls.append({"id": call_id, "name": function["name"], "args": args})
        result.tool_calls = calls or None
        return result

    async def complete(
        self,
        messages: list[Msg],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        stream: bool = False,
    ) -> str | AsyncIterator[str]:
        payload = self._build_payload(messages, tools, temperature=temperature, max_tokens=max_tokens, stream=stream)

        if stream:
            return self._stream_complete(payload)
        else:
            path = "/api/chat" if self.cfg.native_api else "/v1/chat/completions"
            resp = await self.client.post(path, json=payload)
            resp.raise_for_status()
            data = resp.json()
            message = data["message"] if self.cfg.native_api else data["choices"][0]["message"]
            return strip_reasoning(message.get("content"))

    async def _stream_complete(self, payload: dict) -> AsyncIterator[str]:
        if not self.cfg.native_api:
            async with aclosing(_stream_openai_text(self.client, "/v1/chat/completions", payload)) as stream:
                async for text in stream:
                    yield text
            return
        filtered = ReasoningFilter()
        async with self.client.stream("POST", "/api/chat", json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise RuntimeError(chunk["error"])
                # thinking/reasoning fields are intentionally never public text.
                text = filtered.feed(chunk.get("message", {}).get("content"))
                if text:
                    yield text
            text = filtered.finish()
            if text:
                yield text

    async def chat(
        self,
        messages: list[Msg],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> Msg:
        payload = self._build_payload(messages, tools, temperature=temperature, max_tokens=max_tokens, stream=False)
        path = "/api/chat" if self.cfg.native_api else "/v1/chat/completions"
        try:
            resp = await self.client.post(path, json=payload)
        except httpx.ReadTimeout as exc:
            # Do not retry, drop safety instructions/tools, restart the server or
            # switch providers after an ambiguous timeout. Server compute may persist.
            raise TimeoutError(
                "Ollama não respondeu dentro do prazo. Nenhuma ferramenta desta resposta "
                "foi executada; etapas anteriores podem ter sido concluídas. O servidor "
                "pode continuar processando. Verifique a carga local e o tamanho do "
                "contexto/inventário antes de tentar novamente; não houve fallback nem retry."
            ) from exc
        resp.raise_for_status()
        data = resp.json()
        message = data["message"] if self.cfg.native_api else data["choices"][0]["message"]
        result = self._decode_message(message)
        if self.cfg.native_api:
            # Numeric-only observability: no prompts, private data or invented token estimates.
            result.meta.update({key: data[key] for key in (
                "prompt_eval_count", "eval_count", "load_duration", "prompt_eval_duration", "eval_duration")
                if type(data.get(key)) is int and data[key] >= 0})
            result.meta["configured_context_tokens"] = self.cfg.num_ctx
            prompt_count = result.meta.get("prompt_eval_count")
            if prompt_count is not None:
                result.meta["context_saturated"] = prompt_count >= self.cfg.num_ctx
        return result


def _validate_compatible_url(config: dict) -> str:
    """Require explicit cloud consent, safe transport, and host-resolved keys."""
    raw = config.get("base_url", "http://localhost:1234/v1")
    try:
        url = httpx.URL(raw)
    except (httpx.InvalidURL, TypeError):
        raise ValueError("URL do provider incompatível ou inválida.") from None
    if (url.scheme not in ("http", "https") or not url.host or url.userinfo
            or "?" in str(raw) or "#" in str(raw)):
        raise ValueError("URL requer HTTP(S), sem credenciais, query ou fragmento.")
    if config.get("native_api", False) is not False:
        raise ValueError("native_api é exclusivo do provider Ollama.")
    if config.get("trust_env", False) is not False or config.get("follow_redirects", False) is not False:
        raise ValueError("Proxies de ambiente e redirecionamentos não são permitidos.")
    try:
        local = ipaddress.ip_address(url.host).is_loopback
    except ValueError:
        local = url.host.lower() == "localhost"
    if not local:
        if config.get("allow_cloud") is not True:
            raise ValueError("Endpoint remoto requer opt-in explícito allow_cloud=True.")
        if url.scheme != "https":
            raise ValueError("Endpoint cloud requer HTTPS.")
        if not isinstance(config.get("api_key"), str) or not config["api_key"].strip():
            raise ValueError("O perfil cloud requer uma chave da API resolvida explicitamente.")
    return str(url).rstrip("/")


# ──────────────────────────────────────────────────────────────
# LM Studio / LocalAI / Jan provider (OpenAI-compatible, port 1234)
# ──────────────────────────────────────────────────────────────
@register_provider(ProviderDecl(
    id="llm:lmstudio",
    kind="llm",
    label="LM Studio / LocalAI / Jan",
    hint="OpenAI-compatible local server (default port 1234).",
    requires=["httpx"],
    install="pip install httpx",
    needs=[
        Field("base_url", "Server URL", "str", default="http://localhost:1234/v1", hint="OpenAI-compatible endpoint"),
        Field("model", "Model", "str", default="", hint="Model identifier (leave empty for auto)"),
        Field("api_key", "API Key", "password", default="lm-studio", hint="Usually 'lm-studio' or empty"),
        Field("temperature", "Temperature", "float", default=0.7, min_val=0, max_val=2),
        Field("top_p", "Top P", "float", default=0.9, min_val=0, max_val=1),
        Field("max_tokens", "Max Tokens", "int", default=8192, min_val=1, max_val=131072),
    ],
    caps={
        "tools": True,
        "tool_format": "openai",
        "max_tools": 64,
        "vision": False,
        "streaming": True,
        "reasoning": False,
        "max_context": 32768,
    },
    factory="local_providers.llm_openai:create_openai_compatible",
))
class OpenAICompatibleLLM(BaseLLM):
    """Generic OpenAI-compatible local server (LM Studio, LocalAI, Jan)."""

    def __init__(self, config: dict):
        super().__init__(config)
        self.base_url = _validate_compatible_url(config)
        self.model = config.get("model", "")
        self.api_key = config.get("api_key", "lm-studio")
        if not isinstance(self.api_key, str):
            raise ValueError("A chave da API deve ser resolvida pelo host antes de criar o provider.")
        if any(char in self.api_key for char in ("\r", "\n")):
            raise ValueError("Chave da API inválida.")
        if config.get("allow_cloud") and not self.api_key.strip():
            raise ValueError("O perfil cloud requer uma chave da API resolvida explicitamente.")
        self.temperature = config.get("temperature", 0.7)
        self.top_p = config.get("top_p", 0.9)
        self.max_tokens = config.get("max_tokens", 8192)
        self.timeout = float(config.get("timeout", 120.0))
        if not 0 < self.timeout <= 3600:
            raise ValueError("Timeout deve estar entre 0 e 3600 segundos.")
        self._client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
                trust_env=False,
                follow_redirects=False,
                headers={"Authorization": f"Bearer {self.api_key}"} if self.api_key else {},
            )
        return self._client

    async def _warmup_impl(self) -> None:
        # Only the host may explicitly warm a chosen profile; no startup probes
        # or fallback endpoints are selected here. Failures remain visible.
        await self.complete([Msg(role="user", text="Hi")], max_tokens=5)

    async def shutdown(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
        self._warmed = False

    def _build_payload(self, messages: list[Msg], tools: list[dict] | None, *,
                       temperature: float, max_tokens: int | None, stream: bool) -> dict:
        payload = {"model": self.model, "messages": _openai_messages(messages),
                   "temperature": temperature, "top_p": self.top_p, "stream": stream,
                   "max_tokens": self.max_tokens if max_tokens is None else max_tokens}
        if tools:
            budget_tools = apply_tool_budget(tools, 64, 40000)
            if budget_tools:
                payload["tools"] = convert_tools_for_provider(budget_tools, "openai")
                payload["tool_choice"] = "auto"
        return payload

    async def complete(
        self,
        messages: list[Msg],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        stream: bool = False,
    ) -> str | AsyncIterator[str]:
        payload = self._build_payload(messages, tools, temperature=temperature,
                                      max_tokens=max_tokens, stream=stream)

        if stream:
            return self._stream_complete(payload)
        else:
            resp = await self.client.post("/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()
            return strip_reasoning(data["choices"][0]["message"].get("content", ""))

    async def _stream_complete(self, payload: dict) -> AsyncIterator[str]:
        async with aclosing(_stream_openai_text(self.client, "/chat/completions", payload)) as stream:
            async for text in stream:
                yield text

    async def chat(
        self,
        messages: list[Msg],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> Msg:
        payload = self._build_payload(messages, tools, temperature=temperature,
                                      max_tokens=max_tokens, stream=False)
        resp = await self.client.post("/chat/completions", json=payload)
        resp.raise_for_status()
        return OllamaLLM._decode_message(resp.json()["choices"][0]["message"])


@register_provider(ProviderDecl(
    id="llm:openai-compatible", kind="llm", label="OpenAI-compatible (explicit profile)",
    hint="Local loopback server or explicitly approved HTTPS cloud endpoint; no fallback.",
    requires=["httpx"], install="pip install httpx",
    needs=[
        Field("base_url", "API Base URL", "str", default="http://localhost:1234/v1"),
        Field("model", "Model", "str", default=""),
        Field("api_key", "API Key", "password", default="", secret=True),
        Field("allow_cloud", "Allow this cloud endpoint", "bool", default=False),
        Field("native_api", "Native API (Ollama only)", "bool", default=False),
        Field("trust_env", "Environment proxy (disabled)", "bool", default=False),
        Field("follow_redirects", "Redirects (disabled)", "bool", default=False),
        Field("max_tokens", "Max Tokens", "int", default=8192, min_val=1, max_val=131072),
        Field("temperature", "Temperature", "float", default=0.7, min_val=0, max_val=2),
        Field("top_p", "Top P", "float", default=0.9, min_val=0, max_val=1),
        Field("timeout", "Timeout (seconds)", "float", default=120.0, min_val=1, max_val=3600),
    ],
    caps={"tools": True, "tool_format": "openai", "max_tools": 64,
          "streaming": True, "vision": False, "reasoning": True, "max_context": 32768},
    factory="local_providers.llm_openai:create_explicit_openai_compatible",
))
class ExplicitOpenAICompatibleLLM(OpenAICompatibleLLM):
    """Registered explicit-profile route; legacy lmstudio remains an alias."""

    def __init__(self, config: dict):
        super().__init__({"api_key": "", **config})


# ──────────────────────────────────────────────────────────────
# Factory functions for registry
# ──────────────────────────────────────────────────────────────
def create_ollama(config: dict) -> OllamaLLM:
    return OllamaLLM(config)


def create_openai_compatible(config: dict) -> OpenAICompatibleLLM:
    return OpenAICompatibleLLM(config)


def create_explicit_openai_compatible(config: dict) -> ExplicitOpenAICompatibleLLM:
    return ExplicitOpenAICompatibleLLM(config)
