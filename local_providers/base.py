"""
Provider contracts for LLM/STT/TTS/Engine abstraction.
Based on Mark-LVI providers/base.py with Jarvis adaptations.
"""
from __future__ import annotations
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable, Literal, Protocol
from pathlib import Path


# ──────────────────────────────────────────────────────────────
# Capability flags — describe what a provider instance supports
# ──────────────────────────────────────────────────────────────
DEFAULT_CAPS: dict[str, Any] = {
    "vision": False,              # can accept images
    "tools": False,               # supports function calling
    "tool_format": "gemini",      # "gemini" | "openai" | "anthropic"
    "max_tools": 8,               # max function declarations per turn
    "audio_out": False,           # native audio output (Live API)
    "barge_in": False,            # can interrupt while speaking
    "non_blocking": False,        # can stream partial results
    "resumption": False,          # session resumption via handle
    "streaming": False,           # token-level streaming
    "reasoning": False,           # reasoning/thinking models
    "max_context": 128_000,       # context window
}


# ──────────────────────────────────────────────────────────────
# UI configuration fields — auto-generates settings UI
# ──────────────────────────────────────────────────────────────
@dataclass(slots=True)
class Field:
    """Declarative UI field for provider configuration."""
    key: str
    label: str
    type: Literal["str", "int", "float", "bool", "select", "password", "path"] = "str"
    default: Any = None
    options: list[str] | None = None           # for select
    min_val: float | None = None               # for int/float
    max_val: float | None = None
    placeholder: str | None = None
    hint: str | None = None
    required: bool = False
    secret: bool = False                       # mask in UI, don't log


# ──────────────────────────────────────────────────────────────
# Message shape matching Live API / OpenAI format
# ──────────────────────────────────────────────────────────────
@dataclass(slots=True)
class Msg:
    """Normalized message matching Gemini Live API shape."""
    role: Literal["user", "model", "system", "tool"]
    text: str | None = None
    tool_calls: list[dict] | None = None       # [{"name": ..., "args": {...}}]
    tool_results: list[dict] | None = None     # [{"name": ..., "result": {...}}]
    images: list[bytes] | None = None          # raw image bytes
    audio: bytes | None = None                 # raw audio bytes
    meta: dict = field(default_factory=dict)   # timing, token counts, etc.


# ──────────────────────────────────────────────────────────────
# Provider declaration — metadata for registry / UI
# ──────────────────────────────────────────────────────────────
@dataclass(slots=True)
class ProviderDecl:
    """Metadata for a provider implementation."""
    id: str                    # unique key, e.g. "llm:ollama"
    kind: Literal["llm", "stt", "tts", "engine"]
    label: str                 # human name: "Ollama (local)"
    hint: str                  # one-line description for UI
    requires: list[str] = field(default_factory=list)   # python packages
    install: str | None = None                        # pip install hint
    needs: list[Field] = field(default_factory=list)  # config fields
    caps: dict = field(default_factory=dict)          # overrides DEFAULT_CAPS
    factory: str = ""           # "module:function" to instantiate


# ──────────────────────────────────────────────────────────────
# Runtime protocols — what each provider kind must implement
# ──────────────────────────────────────────────────────────────
class LLMProvider(Protocol):
    """Local/remote LLM with optional tools, vision, streaming."""

    async def complete(
        self,
        messages: list[Msg],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        stream: bool = False,
    ) -> str | AsyncIterator[str]:
        """Single-turn completion. Returns text or async iterator of chunks."""
        ...

    async def chat(
        self,
        messages: list[Msg],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> Msg:
        """Multi-turn chat. Returns model Msg (may include tool_calls)."""
        ...

    def get_caps(self) -> dict:
        """Return capability dict (merged with DEFAULT_CAPS)."""
        ...

    async def warmup(self) -> None:
        """Prime KV cache, load model, etc. Called once at startup."""
        ...

    async def shutdown(self) -> None:
        """Cleanup resources."""
        ...


class STTProvider(Protocol):
    """Speech-to-text: file or streaming."""

    async def transcribe(self, audio_path: Path) -> str:
        """Transcribe a complete audio file."""
        ...

    async def stream(self, audio_iter: AsyncIterator[bytes]) -> AsyncIterator[str]:
        """Streaming transcription. Yields partial -> final text."""
        ...

    def get_caps(self) -> dict:
        """Return capability dict."""
        ...

    async def warmup(self) -> None:
        ...

    async def shutdown(self) -> None:
        ...


class TTSProvider(Protocol):
    """Text-to-speech: synthesize to file or stream audio chunks."""

    async def speak(self, text: str, output_path: Path) -> None:
        """Synthesize full text to file."""
        ...

    async def stream(self, text_iter: AsyncIterator[str]) -> AsyncIterator[bytes]:
        """Stream audio chunks as text arrives (sentence-boundary)."""
        ...

    def get_caps(self) -> dict:
        """Return capability dict (sample_rate, voice options, etc.)."""
        ...

    async def warmup(self) -> None:
        ...

    async def shutdown(self) -> None:
        ...


class EngineProvider(Protocol):
    """Full STT→LLM→TTS pipeline mimicking Live API interface."""

    async def start_session(
        self,
        system_prompt: str,
        tools: list[dict],
        *,
        voice: str | None = None,
        vision: bool = False,
    ) -> "EngineSession":
        """Begin a conversational session."""
        ...

    def get_caps(self) -> dict:
        """Return capability dict."""
        ...

    async def warmup(self) -> None:
        ...

    async def shutdown(self) -> None:
        ...


@dataclass(slots=True)
class EngineSession:
    """Active engine session — mirrors Live API session."""
    session_id: str
    send_text: Callable[[str], Awaitable[None]]
    send_audio: Callable[[bytes], Awaitable[None]]
    send_image: Callable[[bytes], Awaitable[None]]
    on_response: Callable[[Msg], Awaitable[None]] | None  # model replies / user transcripts
    on_tool_call: Callable[[list[dict]], Awaitable[list[dict]]] | None  # execute tools
    on_interrupt: Callable[[], Awaitable[None]]
    on_close: Callable[[], Awaitable[None]]  # lifecycle closure; callers must preserve it
    on_audio: Callable[[bytes], Awaitable[None]] | None = None  # synthesized audio chunks


# ──────────────────────────────────────────────────────────────
# Base classes for easier implementation
# ──────────────────────────────────────────────────────────────
class BaseProvider(ABC):
    """Common base for all providers."""
    decl: ProviderDecl
    _warmed: bool = False

    def __init__(self, config: dict):
        self.config = config
        self._caps = {**DEFAULT_CAPS, **self.decl.caps}

    def get_caps(self) -> dict:
        return self._caps

    async def warmup(self) -> None:
        if not self._warmed:
            await self._warmup_impl()
            self._warmed = True

    @abstractmethod
    async def _warmup_impl(self) -> None:
        ...

    async def shutdown(self) -> None:
        ...


class BaseLLM(BaseProvider, LLMProvider):
    """Base LLM provider with common tool handling."""

    async def complete(
        self,
        messages: list[Msg],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        stream: bool = False,
    ) -> str | AsyncIterator[str]:
        raise NotImplementedError

    async def chat(
        self,
        messages: list[Msg],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> Msg:
        raise NotImplementedError


class BaseSTT(BaseProvider, STTProvider):
    async def transcribe(self, audio_path: Path) -> str:
        raise NotImplementedError

    async def stream(self, audio_iter: AsyncIterator[bytes]) -> AsyncIterator[str]:
        raise NotImplementedError


class BaseTTS(BaseProvider, TTSProvider):
    async def speak(self, text: str, output_path: Path) -> None:
        raise NotImplementedError

    async def stream(self, text_iter: AsyncIterator[str]) -> AsyncIterator[bytes]:
        raise NotImplementedError


class BaseEngine(BaseProvider, EngineProvider):
    async def start_session(
        self,
        system_prompt: str,
        tools: list[dict],
        *,
        voice: str | None = None,
        vision: bool = False,
    ) -> EngineSession:
        raise NotImplementedError


# ──────────────────────────────────────────────────────────────
# Helper: convert Jarvis tool declarations to provider format
# ──────────────────────────────────────────────────────────────
def convert_tools_for_provider(
    jarvis_tools: list[dict],
    target_format: Literal["gemini", "openai", "anthropic"] = "gemini"
) -> list[dict]:
    """Convert Jarvis tool declarations to provider-specific format."""
    if target_format == "gemini":
        # Already in Gemini format (function_declarations)
        return jarvis_tools
    elif target_format == "openai":
        # Convert to OpenAI function calling format
        converted = []
        for t in jarvis_tools:
            if "function_declarations" in t:
                for fn in t["function_declarations"]:
                    converted.append({
                        "type": "function",
                        "function": {
                            "name": fn["name"],
                            "description": fn.get("description", ""),
                            "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
                        }
                    })
        return converted
    elif target_format == "anthropic":
        # Convert to Anthropic tool format
        converted = []
        for t in jarvis_tools:
            if "function_declarations" in t:
                for fn in t["function_declarations"]:
                    converted.append({
                        "name": fn["name"],
                        "description": fn.get("description", ""),
                        "input_schema": fn.get("parameters", {"type": "object", "properties": {}}),
                    })
        return converted
    return jarvis_tools


# ──────────────────────────────────────────────────────────────
# Factory registration decorator
# ──────────────────────────────────────────────────────────────
_PROVIDER_REGISTRY: dict[str, ProviderDecl] = {}


def register_provider(decl: ProviderDecl) -> Callable[[type], type]:
    """Decorator to register a provider class with its declaration."""
    def wrapper(cls: type) -> type:
        _PROVIDER_REGISTRY[decl.id] = decl
        cls.decl = decl
        return cls
    return wrapper


def get_registered_providers() -> dict[str, ProviderDecl]:
    """Return all registered provider declarations."""
    return dict(_PROVIDER_REGISTRY)


def get_provider_decl(provider_id: str) -> ProviderDecl | None:
    """Get declaration by provider ID."""
    return _PROVIDER_REGISTRY.get(provider_id)