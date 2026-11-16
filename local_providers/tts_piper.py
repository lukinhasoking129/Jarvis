"""
TTS providers — Piper, Kokoro, ElevenLabs, EdgeTTS.
Based on Mark-LVI core/tts.py with Jarvis adaptations.
"""
from __future__ import annotations
import asyncio
import io
import os
import subprocess
import tempfile
from pathlib import Path
from typing import AsyncIterator

import httpx
from speech_flow import SentenceChunker, prefetch_one
from .base import (
    ProviderDecl,
    Field,
    BaseTTS,
    register_provider,
)


class SpokenWav(bytes):
    """Complete WAV bytes with the exact text passed to its synthesizer.

    Compatible with existing bytes audio callbacks. Metadata identifies only this
    chunk, not the whole generated response, and is not proof of actual playback.
    Consumers must register echo tracking only when they really play this WAV.
    Other TTS providers without trustworthy chunk spans keep yielding plain bytes.
    """

    def __new__(cls, audio: bytes, spoken_text: str) -> SpokenWav:
        wav = super().__new__(cls, audio)
        wav.spoken_text = spoken_text
        return wav


# ──────────────────────────────────────────────────────────────
# Piper TTS (offline, fast, good quality)
# ──────────────────────────────────────────────────────────────
@register_provider(ProviderDecl(
    id="tts:piper",
    kind="tts",
    label="Piper (offline)",
    hint="Fast offline TTS. ~50MB per voice. Good quality, low latency.",
    requires=["piper"],
    install="pip install piper-tts",
    needs=[
        Field("voice", "Voice", "str", default="pt_BR-faber-medium",
              hint="Voice model ID (e.g., pt_BR-faber-medium, en_US-lessac-medium)"),
        Field("model_dir", "Model Directory", "path", default="",
              hint="Directory containing .onnx and .json voice files"),
        Field("length_scale", "Speed", "float", default=1.0, min_val=0.5, max_val=2.0,
              hint="Speech rate (1.0 = normal)"),
        Field("noise_scale", "Noise", "float", default=0.667, min_val=0.1, max_val=1.0,
              hint="Prosody variation"),
        Field("noise_w", "Noise Width", "float", default=0.8, min_val=0.1, max_val=1.0),
        Field("sample_rate", "Sample Rate", "int", default=22050,
              options=[16000, 22050, 44100]),
    ],
    caps={
        "offline": True,
        "streaming": True,
        "streaming_mode": "sentence_wav",
        "audio_format": "wav",
        "sample_rate": 22050,
    },
    factory="local_providers.tts_piper:create_piper_tts",
))
class PiperTTS(BaseTTS):
    """Piper offline TTS."""

    def __init__(self, config: dict):
        super().__init__(config)
        self.voice = config.get("voice", "pt_BR-faber-medium")
        self.model_dir = Path(config.get("model_dir", "")) if config.get("model_dir") else None
        self.length_scale = config.get("length_scale", 1.0)
        self.noise_scale = config.get("noise_scale", 0.667)
        self.noise_w = config.get("noise_w", 0.8)
        self._voice = None
        # One native call per voice, including cancellation/shutdown. ONNX work
        # cannot be killed safely; cancellation waits for it before releasing.
        self._voice_lock = asyncio.Lock()

    async def _native_call(self, function, *args):
        worker = asyncio.get_running_loop().run_in_executor(None, function, *args)
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            # Retrieve a late worker exception without replacing cancellation.
            if worker.done() and not worker.cancelled():
                worker.exception()
            raise

    async def _ensure_voice(self):
        if self._voice is None:
            self._voice = await self._native_call(self._load_voice)
            self._warmed = True

    async def _warmup_impl(self) -> None:
        async with self._voice_lock:
            await self._ensure_voice()

    def _load_voice(self):
        from piper import PiperVoice
        if self.model_dir and self.model_dir.exists():
            model_path = self.model_dir / f"{self.voice}.onnx"
            config_path = self.model_dir / f"{self.voice}.onnx.json"
            if model_path.exists():
                return PiperVoice.load(str(model_path), str(config_path))
        # Try default piper voices location
        return PiperVoice.load(self.voice)

    async def speak(self, text: str, output_path: Path) -> None:
        async with self._voice_lock:
            await self._ensure_voice()
            await self._native_call(self._synthesize, text, output_path)

    def _write_wav(self, text, destination):
        from piper.config import SynthesisConfig
        syn_config = SynthesisConfig(
            length_scale=self.length_scale,
            noise_scale=self.noise_scale,
            noise_w_scale=self.noise_w,
        )
        import wave
        # Each result is a finalized WAV, not raw PCM or a fragmentary header.
        with wave.open(destination, "wb") as wav:
            self._voice.synthesize_wav(text, wav, syn_config=syn_config)

    def _synthesize(self, text: str, output_path: Path) -> None:
        self._write_wav(text, str(output_path))

    def _synthesize_bytes(self, text: str) -> bytes:
        output = io.BytesIO()
        self._write_wav(text, output)
        return output.getvalue()

    async def _sentence_audio(self, text_iter: AsyncIterator[str]) -> AsyncIterator[bytes]:
        chunker = SentenceChunker()
        try:
            async for text in text_iter:
                for sentence in chunker.feed(text):
                    async with self._voice_lock:
                        await self._ensure_voice()
                        yield_audio = await self._native_call(self._synthesize_bytes, sentence)
                    yield SpokenWav(yield_audio, sentence)
            for sentence in chunker.feed("", final=True):
                async with self._voice_lock:
                    await self._ensure_voice()
                    yield_audio = await self._native_call(self._synthesize_bytes, sentence)
                yield SpokenWav(yield_audio, sentence)
        finally:
            close = getattr(text_iter, "aclose", None)
            if close is not None:
                await close()

    async def stream(self, text_iter: AsyncIterator[str]) -> AsyncIterator[bytes]:
        """Complete SpokenWav sentence chunks with exact spoken_text metadata.

        One next synthesis overlaps consumer playback. Not PCM/token streaming:
        the first WAV awaits one full chunk synthesis.
        Read-ahead is bounded to one chunk. Early consumers must aclose() this
        iterator; cancellation drains the one native call before discarding it.
        """
        audio = prefetch_one(self._sentence_audio(text_iter))
        try:
            async for wav in audio:
                yield wav
        finally:
            await audio.aclose()

    async def shutdown(self) -> None:
        async with self._voice_lock:
            self._voice = None
            self._warmed = False


# ──────────────────────────────────────────────────────────────
# Kokoro TTS (offline, high quality, ~330MB)
# ──────────────────────────────────────────────────────────────
@register_provider(ProviderDecl(
    id="tts:kokoro",
    kind="tts",
    label="Kokoro (offline, HQ)",
    hint="High-quality offline TTS. ~330MB model. GPU preferred.",
    requires=["kokoro_onnx", "numpy", "soundfile"],
    install="pip install kokoro-onnx numpy soundfile",
    needs=[
        Field("model_path", "Model Path", "path", default="",
              hint="Path to kokoro-v1.0.onnx"),
        Field("voices_path", "Voices Path", "path", default="",
              hint="Path to voices-v1.0.bin"),
        Field("voice", "Voice", "str", default="pf_dora",
              hint="Voice name (pf_dora, pm_alex, etc.)"),
        Field("speed", "Speed", "float", default=1.0, min_val=0.5, max_val=2.0),
    ],
    caps={
        "offline": True,
        "streaming": True,
        "sample_rate": 24000,
        "high_quality": True,
    },
    factory="local_providers.tts_piper:create_kokoro_tts",
))
class KokoroTTS(BaseTTS):
    """Kokoro offline TTS."""

    def __init__(self, config: dict):
        super().__init__(config)
        self.model_path = config.get("model_path", "")
        self.voices_path = config.get("voices_path", "")
        self.voice = config.get("voice", "pf_dora")
        self.speed = config.get("speed", 1.0)
        self._model = None

    async def _warmup_impl(self) -> None:
        loop = asyncio.get_event_loop()
        self._model = await loop.run_in_executor(None, self._load_model)

    def _load_model(self):
        from kokoro_onnx import Kokoro
        if not self.model_path or not self.voices_path:
            raise ValueError("Kokoro requires model_path and voices_path")
        return Kokoro(self.model_path, self.voices_path)

    async def speak(self, text: str, output_path: Path) -> None:
        if self._model is None:
            await self.warmup()
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, self._synthesize, text, output_path)

    def _synthesize(self, text: str, output_path: Path) -> None:
        import soundfile as sf
        audio, sr = self._model.create(text, voice=self.voice, speed=self.speed)
        sf.write(str(output_path), audio, sr)

    async def stream(self, text_iter: AsyncIterator[str]) -> AsyncIterator[bytes]:
        if self._model is None:
            await self.warmup()

        buffer = ""
        async for text_chunk in text_iter:
            buffer += text_chunk
            import re
            sentences = re.split(r'(?<=[.!?])\s+', buffer)
            for sent in sentences[:-1]:
                if sent.strip():
                    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                        temp_path = Path(f.name)
                    try:
                        await self.speak(sent.strip(), temp_path)
                        yield temp_path.read_bytes()
                    finally:
                        temp_path.unlink(missing_ok=True)
            buffer = sentences[-1] if sentences else ""

        if buffer.strip():
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                temp_path = Path(f.name)
            try:
                await self.speak(buffer.strip(), temp_path)
                yield temp_path.read_bytes()
            finally:
                temp_path.unlink(missing_ok=True)

    async def shutdown(self) -> None:
        self._model = None


# ──────────────────────────────────────────────────────────────
# ElevenLabs TTS (cloud, highest quality)
# ──────────────────────────────────────────────────────────────
@register_provider(ProviderDecl(
    id="tts:elevenlabs",
    kind="tts",
    label="ElevenLabs (cloud)",
    hint="Premium cloud TTS. Requires API key. Best quality, streaming.",
    requires=["httpx"],
    install="pip install httpx",
    needs=[
        Field("api_key", "API Key", "password", default="",
              hint="Your ElevenLabs API key"),
        Field("voice_id", "Voice ID", "str", default="21m00Tcm4TlvDq8ikWAM",
              hint="Voice ID from ElevenLabs (default: Rachel)"),
        Field("model_id", "Model", "select", default="eleven_multilingual_v2",
              options=["eleven_multilingual_v2", "eleven_turbo_v2_5", "eleven_flash_v2_5"],
              hint="v2 = best quality, turbo = faster, flash = fastest"),
        Field("stability", "Stability", "float", default=0.5, min_val=0, max_val=1),
        Field("similarity_boost", "Similarity", "float", default=0.75, min_val=0, max_val=1),
        Field("style", "Style Exaggeration", "float", default=0, min_val=0, max_val=1),
    ],
    caps={
        "streaming": True,
        "sample_rate": 22050,
        "high_quality": True,
        "cloud": True,
    },
    factory="local_providers.tts_piper:create_elevenlabs_tts",
))
class ElevenLabsTTS(BaseTTS):
    """ElevenLabs cloud TTS."""

    def __init__(self, config: dict):
        super().__init__(config)
        self.api_key = config.get("api_key", "")
        self.voice_id = config.get("voice_id", "21m00Tcm4TlvDq8ikWAM")
        self.model_id = config.get("model_id", "eleven_multilingual_v2")
        self.stability = config.get("stability", 0.5)
        self.similarity_boost = config.get("similarity_boost", 0.75)
        self.style = config.get("style", 0)
        self._client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url="https://api.elevenlabs.io/v1",
                timeout=30.0,
                headers={"xi-api-key": self.api_key},
            )
        return self._client

    async def _warmup_impl(self) -> None:
        # Test API key
        if not self.api_key:
            raise ValueError("ElevenLabs API key required")
        try:
            resp = await self.client.get("/voices")
            resp.raise_for_status()
        except Exception as e:
            raise ValueError(f"ElevenLabs auth failed: {e}")

    async def speak(self, text: str, output_path: Path) -> None:
        if not self.api_key:
            raise ValueError("API key not set")
        resp = await self.client.post(
            f"/text-to-speech/{self.voice_id}",
            json={
                "text": text,
                "model_id": self.model_id,
                "voice_settings": {
                    "stability": self.stability,
                    "similarity_boost": self.similarity_boost,
                    "style": self.style,
                    "use_speaker_boost": True,
                },
            },
        )
        resp.raise_for_status()
        output_path.write_bytes(resp.content)

    async def stream(self, text_iter: AsyncIterator[str]) -> AsyncIterator[bytes]:
        """Stream using ElevenLabs streaming endpoint."""
        if not self.api_key:
            raise ValueError("API key not set")

        # Buffer text and send in chunks
        buffer = ""
        async for chunk in text_iter:
            buffer += chunk
            import re
            sentences = re.split(r'(?<=[.!?])\s+', buffer)
            for sent in sentences[:-1]:
                if sent.strip():
                    async with self.client.stream(
                        "POST",
                        f"/text-to-speech/{self.voice_id}/stream",
                        json={
                            "text": sent.strip(),
                            "model_id": self.model_id,
                            "voice_settings": {
                                "stability": self.stability,
                                "similarity_boost": self.similarity_boost,
                            },
                        },
                    ) as resp:
                        resp.raise_for_status()
                        async for audio_chunk in resp.aiter_bytes():
                            yield audio_chunk
            buffer = sentences[-1] if sentences else ""

        if buffer.strip():
            async with self.client.stream(
                "POST",
                f"/text-to-speech/{self.voice_id}/stream",
                json={
                    "text": buffer.strip(),
                    "model_id": self.model_id,
                    "voice_settings": {
                        "stability": self.stability,
                        "similarity_boost": self.similarity_boost,
                    },
                },
            ) as resp:
                resp.raise_for_status()
                async for audio_chunk in resp.aiter_bytes():
                    yield audio_chunk

    async def shutdown(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None


# ──────────────────────────────────────────────────────────────
# EdgeTTS (free Microsoft, online)
# ──────────────────────────────────────────────────────────────
@register_provider(ProviderDecl(
    id="tts:edge",
    kind="tts",
    label="Edge TTS (free, online)",
    hint="Free Microsoft neural voices. Requires internet. Good Portuguese support.",
    requires=["edge_tts"],
    install="pip install edge-tts",
    needs=[
        Field("voice", "Voice", "select", default="pt-BR-AntonioNeural",
              options=["pt-BR-AntonioNeural", "pt-BR-FranciscaNeural",
                       "en-US-GuyNeural", "en-US-JennyNeural"],
              hint="Neural voice name"),
        Field("rate", "Rate", "str", default="+0%",
              hint="Speech rate: -50% to +100%"),
        Field("volume", "Volume", "str", default="+0%",
              hint="Volume: -50% to +100%"),
        Field("pitch", "Pitch", "str", default="+0Hz",
              hint="Pitch: -50Hz to +50Hz"),
    ],
    caps={
        "streaming": True,
        "sample_rate": 24000,
        "cloud": True,
        "free": True,
    },
    factory="local_providers.tts_piper:create_edge_tts",
))
class EdgeTTS(BaseTTS):
    """EdgeTTS (Microsoft free neural voices)."""

    def __init__(self, config: dict):
        super().__init__(config)
        self.voice = config.get("voice", "pt-BR-AntonioNeural")
        self.rate = config.get("rate", "+0%")
        self.volume = config.get("volume", "+0%")
        self.pitch = config.get("pitch", "+0Hz")

    async def _warmup_impl(self) -> None:
        # No model to load
        pass

    async def speak(self, text: str, output_path: Path) -> None:
        import edge_tts
        communicate = edge_tts.Communicate(
            text, self.voice,
            rate=self.rate,
            volume=self.volume,
            pitch=self.pitch,
        )
        await communicate.save(str(output_path))

    async def stream(self, text_iter: AsyncIterator[str]) -> AsyncIterator[bytes]:
        import edge_tts
        buffer = ""
        async for chunk in text_iter:
            buffer += chunk
            import re
            sentences = re.split(r'(?<=[.!?])\s+', buffer)
            for sent in sentences[:-1]:
                if sent.strip():
                    communicate = edge_tts.Communicate(
                        sent.strip(), self.voice,
                        rate=self.rate, volume=self.volume, pitch=self.pitch,
                    )
                    async for chunk in communicate.stream():
                        if chunk["type"] == "audio":
                            yield chunk["data"]
            buffer = sentences[-1] if sentences else ""

        if buffer.strip():
            communicate = edge_tts.Communicate(
                buffer.strip(), self.voice,
                rate=self.rate, volume=self.volume, pitch=self.pitch,
            )
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    yield chunk["data"]

    async def shutdown(self) -> None:
        pass


# ──────────────────────────────────────────────────────────────
# Factory functions
# ──────────────────────────────────────────────────────────────
def create_piper_tts(config: dict) -> PiperTTS:
    return PiperTTS(config)


def create_kokoro_tts(config: dict) -> KokoroTTS:
    return KokoroTTS(config)


def create_elevenlabs_tts(config: dict) -> ElevenLabsTTS:
    return ElevenLabsTTS(config)


def create_edge_tts(config: dict) -> EdgeTTS:
    return EdgeTTS(config)