"""Providers package - Local LLM/STT/TTS/Engine abstraction."""
from __future__ import annotations

# Re-export base contracts
from .base import (
    DEFAULT_CAPS,
    Msg,
    Field,
    ProviderDecl,
    BaseProvider,
    LLMProvider,
    STTProvider,
    TTSProvider,
    EngineProvider,
    register_provider,
    convert_tools_for_provider,
)

# Re-export registry
from .registry import (
    discover_providers,
    build_llm,
    build_stt,
    build_tts,
    build_engine,
    PipelineConfig,
    defaults,
    validate_config,
)

__all__ = [
    "DEFAULT_CAPS",
    "Msg",
    "Field",
    "ProviderDecl",
    "BaseProvider",
    "LLMProvider",
    "STTProvider",
    "TTSProvider",
    "EngineProvider",
    "register_provider",
    "convert_tools_for_provider",
    "discover_providers",
    "build_llm",
    "build_stt",
    "build_tts",
    "build_engine",
    "PipelineConfig",
    "defaults",
    "validate_config",
]