"""
STT providers — faster-whisper and Vosk.
Based on Mark-LVI core/stt.py with Jarvis adaptations.
"""
from __future__ import annotations
import asyncio
import os
from pathlib import Path
from typing import AsyncIterator

from .base import (
    ProviderDecl,
    Field,
    BaseSTT,
    register_provider,
)


# ──────────────────────────────────────────────────────────────
# faster-whisper STT (offline, GPU/CPU)
# ──────────────────────────────────────────────────────────────
@register_provider(ProviderDecl(
    id="stt:whisper",
    kind="stt",
    label="Whisper (faster-whisper)",
    hint="Offline speech recognition. Models: tiny, base, small, medium, large-v3. GPU preferred.",
    requires=["faster_whisper", "numpy"],
    install="pip install faster-whisper numpy",
    needs=[
        Field("model_size", "Model Size", "select", default="base",
              options=["tiny", "base", "small", "medium", "large-v3"],
              hint="Larger = more accurate, slower. base=good balance."),
        Field("device", "Device", "select", default="auto",
              options=["auto", "cuda", "cpu"],
              hint="auto = try GPU, fallback to CPU; cuda for NVIDIA GPU, cpu for CPU-only"),
        Field("compute_type", "Precision", "select", default="auto",
              options=["auto", "float16", "int8", "float32"],
              hint="auto = float16 for GPU, int8 for CPU"),
        Field("language", "Language", "str", default="pt",
              hint="ISO code: pt, en, es, etc. Empty = auto-detect"),
        Field("vad_filter", "VAD Filter", "bool", default=True,
              hint="Voice Activity Detection - filters silence"),
        Field("beam_size", "Beam Size", "int", default=5, min_val=1, max_val=10,
              hint="Decoding beam size"),
        Field("cpu_threads", "CPU Threads", "int", default=2, min_val=1, max_val=128),
        Field("num_workers", "Workers", "int", default=1, min_val=1, max_val=8),
    ],
    caps={
        "streaming": True,
        "offline": True,
    },
    factory="local_providers.stt_whisper:create_whisper_stt",
))
class WhisperSTT(BaseSTT):
    """faster-whisper STT provider."""

    def __init__(self, config: dict):
        super().__init__(config)
        self.model_size = config.get("model_size", "base")
        self.device = config.get("device", "auto")  # auto = try cuda, fallback to cpu
        self.compute_type = config.get("compute_type", "auto")  # auto = float16 for cuda, int8 for cpu
        # Whisper accepts ISO language codes (pt), not locale tags (pt-BR/pt_BR).
        language = str(config.get("language", "pt") or "").strip().lower()
        self.language = language.replace("_", "-").split("-", 1)[0] or None
        self.vad_filter = config.get("vad_filter", True)
        self.beam_size = config.get("beam_size", 5)
        self.cpu_threads = int(config.get("cpu_threads", 2))
        self.num_workers = int(config.get("num_workers", 1))
        if self.cpu_threads < 1 or self.num_workers < 1:
            raise ValueError("cpu_threads e num_workers devem ser positivos")
        self._model = None
        self._actual_device = None
        self._actual_compute_type = None

    def _resolve_device_and_compute(self):
        """Resolve device and compute type, with auto-fallback."""
        if self.device != "auto":
            precision = self.compute_type
            if precision == "auto":
                precision = "float16" if self.device == "cuda" else "int8"
            return self.device, precision
        
        # Try CUDA first
        try:
            import torch
            if torch.cuda.is_available():
                return "cuda", "float16" if self.compute_type == "auto" else self.compute_type
        except ImportError:
            pass
        
        # Fallback to CPU
        return "cpu", "int8" if self.compute_type == "auto" else self.compute_type

    async def _warmup_impl(self) -> None:
        """Load model in background with auto-fallback."""
        loop = asyncio.get_event_loop()
        self._model = await loop.run_in_executor(None, self._load_model)

    def _load_model(self):
        from faster_whisper import WhisperModel
        device, compute_type = self._resolve_device_and_compute()
        self._actual_device = device
        self._actual_compute_type = compute_type
        return WhisperModel(
            self.model_size,
            device=device,
            compute_type=compute_type,
            cpu_threads=self.cpu_threads,
            num_workers=self.num_workers,
        )

    async def transcribe(self, audio_path: Path) -> str:
        if self._model is None:
            await self.warmup()
        def decode():
            segments, _ = self._model.transcribe(
                str(audio_path), language=self.language,
                vad_filter=self.vad_filter, beam_size=self.beam_size)
            # Faster-Whisper defers inference until this generator is consumed.
            return " ".join(seg.text for seg in segments).strip()

        return await asyncio.to_thread(decode)

    async def stream(self, audio_iter: AsyncIterator[bytes]) -> AsyncIterator[str]:
        """Streaming transcription via chunks."""
        # For true streaming, we'd use a different approach.
        # This is a simplified version that buffers chunks.
        buffer = bytearray()
        async for chunk in audio_iter:
            buffer.extend(chunk)
            # Process every ~2 seconds of audio (32000 bytes at 16kHz 16-bit)
            if len(buffer) >= 32000:
                # Save temp file and transcribe
                import tempfile
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                    f.write(buffer)
                    temp_path = Path(f.name)
                try:
                    text = await self.transcribe(temp_path)
                    if text:
                        yield text
                    buffer.clear()
                finally:
                    temp_path.unlink(missing_ok=True)

    async def shutdown(self) -> None:
        self._model = None


# ──────────────────────────────────────────────────────────────
# Vosk STT (streaming, Kaldi-based)
# ──────────────────────────────────────────────────────────────
@register_provider(ProviderDecl(
    id="stt:vosk",
    kind="stt",
    label="Vosk (streaming)",
    hint="Low-latency streaming STT. Requires model download (~50-150MB).",
    requires=["vosk"],
    install="pip install vosk",
    needs=[
        Field("model_path", "Model Path", "path", default="",
              hint="Path to Vosk model directory (e.g., ~/vosk-model-pt)"),
        Field("sample_rate", "Sample Rate", "int", default=16000,
              options=None, min_val=8000, max_val=48000),
    ],
    caps={
        "streaming": True,
        "offline": True,
        "low_latency": True,
    },
    factory="local_providers.stt_whisper:create_vosk_stt",
))
class VoskSTT(BaseSTT):
    """Vosk streaming STT provider."""

    def __init__(self, config: dict):
        super().__init__(config)
        self.model_path = config.get("model_path", "")
        self.sample_rate = config.get("sample_rate", 16000)
        self._model = None
        self._rec = None

    async def _warmup_impl(self) -> None:
        if not self.model_path or not Path(self.model_path).exists():
            raise ValueError(f"Vosk model not found at {self.model_path}")
        loop = asyncio.get_event_loop()
        self._model = await loop.run_in_executor(None, self._load_model)

    def _load_model(self):
        from vosk import Model, KaldiRecognizer
        model = Model(self.model_path)
        self._rec = KaldiRecognizer(model, self.sample_rate)
        return model

    async def transcribe(self, audio_path: Path) -> str:
        if self._model is None:
            await self.warmup()
        import wave
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._transcribe_file, audio_path)

    def _transcribe_file(self, path: Path) -> str:
        import wave
        with wave.open(str(path), "rb") as wf:
            assert wf.getframerate() == self.sample_rate
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == 2
            data = wf.readframes(wf.getnframes())
            self._rec.AcceptWaveform(data)
            result = self._rec.FinalResult()
            import json
            return json.loads(result).get("text", "")

    async def stream(self, audio_iter: AsyncIterator[bytes]) -> AsyncIterator[str]:
        if self._model is None:
            await self.warmup()
        async for chunk in audio_iter:
            if self._rec.AcceptWaveform(chunk):
                import json
                result = json.loads(self._rec.Result())
                text = result.get("text", "")
                if text:
                    yield text
            else:
                import json
                result = json.loads(self._rec.PartialResult())
                text = result.get("partial", "")
                if text:
                    yield text
        # Final
        import json
        result = json.loads(self._rec.FinalResult())
        text = result.get("text", "")
        if text:
            yield text

    async def shutdown(self) -> None:
        self._model = None
        self._rec = None


# ──────────────────────────────────────────────────────────────
# Factory functions
# ──────────────────────────────────────────────────────────────
def create_whisper_stt(config: dict) -> WhisperSTT:
    return WhisperSTT(config)


def create_vosk_stt(config: dict) -> VoskSTT:
    return VoskSTT(config)