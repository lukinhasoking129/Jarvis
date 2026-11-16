"""Advanced Voice Service — streaming TTS, keep-alive, fallback, sentence grouping."""
from __future__ import annotations

import asyncio
import re
import threading
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from device_audio import DeviceAudioError, play_wav, output_devices
from local_providers.base import TTSProvider, Msg, register_provider, ProviderDecl, Field, DEFAULT_CAPS
from voice_policy import InstalledVoice, discover_piper_voices, normalize_language, LanguageChoice, choose_language


# ─── Sentence splitting ───

SENTENCE_SPLIT_RE = re.compile(r'(?<=[.!?…])\s+(?=[A-ZÀ-ÿ0-9"\'\(])')

def split_into_sentence_groups(text: str, target_chars: int = 178) -> list[str]:
    """
    Divide texto em grupos de ~178 chars, nunca quebrando dentro de uma sentença.
    Retorna lista de grupos prontos para TTS streaming.
    """
    if not text or not text.strip():
        return []
    
    # Primeiro divide em sentenças
    sentences = SENTENCE_SPLIT_RE.split(text.strip())
    if not sentences:
        sentences = [text.strip()]
    
    groups = []
    current_group = ""
    
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        
        # Se a sentença sozinha já passa do limite, mantém ela inteira
        if len(sentence) > target_chars * 1.5:
            if current_group:
                groups.append(current_group.strip())
                current_group = ""
            groups.append(sentence)
            continue
        
        # Tenta adicionar ao grupo atual
        test_group = (current_group + " " + sentence).strip() if current_group else sentence
        
        if len(test_group) <= target_chars:
            current_group = test_group
        else:
            # Grupo cheio, inicia novo
            if current_group:
                groups.append(current_group.strip())
            current_group = sentence
    
    if current_group:
        groups.append(current_group.strip())
    
    return groups


# ─── Piper TTS Provider (streaming) ───

@dataclass
class PiperStreamConfig:
    voice_id: str
    model_path: Path
    config_path: Path
    sample_rate: int
    length_scale: float = 1.0
    noise_scale: float = 0.667
    noise_w: float = 0.8


class PiperTTSProvider(TTSProvider):
    """Piper TTS com streaming por sentenças, keep-alive e fallback."""
    
    def __init__(self, config: dict):
        super().__init__(config)
        self.model_dir = Path(config.get("model_dir", "piper_models"))
        self.voice_id = config.get("voice", "")
        self.length_scale = config.get("length_scale", 1.0)
        self.noise_scale = config.get("noise_scale", 0.667)
        self.noise_w = config.get("noise_w", 0.8)
        
        self._piper = None
        self._voice_config: Optional[PiperStreamConfig] = None
        self._warmed = False
        self._last_use = 0.0
        self._keep_alive_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
    
    async def warmup(self) -> None:
        if self._warmed:
            return
        await self._ensure_voice_loaded()
        # Keep-alive: renderiza "Standing By" a cada 10 min se ocioso
        self._start_keep_alive()
        self._warmed = True
    
    async def _ensure_voice_loaded(self) -> PiperStreamConfig:
        if self._voice_config and self._voice_config.voice_id == self.voice_id:
            return self._voice_config
        
        voices = discover_piper_voices(self.model_dir)
        voice = next((v for v in voices if v.id == self.voice_id), None)
        
        if voice is None:
            # Fallback: primeira voz disponível
            voice = voices[0] if voices else None
        
        if voice is None:
            raise DeviceAudioError("Nenhuma voz Piper instalada. Instale arquivos .onnx + .onnx.json em piper_models/")
        
        # Importa piper apenas quando necessário
        try:
            from piper import PiperVoice
        except ImportError:
            raise DeviceAudioError("piper-tts não instalado. Execute: pip install piper-tts")
        
        piper_voice = PiperVoice.load(str(voice.model_path), config_path=str(voice.config_path))
        
        self._voice_config = PiperStreamConfig(
            voice_id=voice.id,
            model_path=voice.model_path,
            config_path=voice.config_path,
            sample_rate=voice.sample_rate,
            length_scale=self.length_scale,
            noise_scale=self.noise_scale,
            noise_w=self.noise_w
        )
        self._piper = piper_voice
        return self._voice_config
    
    def _start_keep_alive(self):
        """Inicia task de keep-alive a cada 10 minutos."""
        if self._keep_alive_task and not self._keep_alive_task.done():
            return
        
        async def keep_alive_loop():
            while True:
                await asyncio.sleep(600)  # 10 minutos
                now = time.monotonic()
                if now - self._last_use > 550:  # Se não usado nos últimos ~9 min
                    try:
                        await self._render_standing_by()
                    except Exception:
                        pass  # Silencioso
        
        self._keep_alive_task = asyncio.create_task(keep_alive_loop())
    
    async def _render_standing_by(self):
        """Renderiza 'Standing By' e descarta áudio para manter modelo carregado."""
        if not self._piper:
            return
        try:
            import io
            import wave
            import numpy as np
            
            # Gera áudio silencioso curto
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self._voice_config.sample_rate)
                wf.writeframes(b"\x00\x00" * 100)  # ~6ms de silêncio
            
            # Força síntese interna (descarta resultado)
            await self._piper.synthesize_stream_raw("Standing By", 
                length_scale=self.length_scale,
                noise_scale=self.noise_scale,
                noise_w=self.noise_w)
        except Exception:
            pass
    
    async def speak(self, text: str, output_path: Path) -> None:
        await self._ensure_voice_loaded()
        self._last_use = time.monotonic()
        
        import io
        import wave
        
        # Streaming por grupos de sentenças
        groups = split_into_sentence_groups(text, 178)
        
        all_audio = []
        for group in groups:
            try:
                audio_chunks = []
                async for chunk in self._piper.synthesize_stream_raw(group,
                    length_scale=self.length_scale,
                    noise_scale=self.noise_scale,
                    noise_w=self.noise_w):
                    audio_chunks.append(chunk)
                
                if audio_chunks:
                    combined = b"".join(audio_chunks)
                    all_audio.append(combined)
            except Exception as e:
                # Se falhar em um grupo, tenta próximo
                continue
        
        if not all_audio:
            raise DeviceAudioError("Piper não gerou áudio para nenhum grupo.")
        
        # Salva WAV completo
        combined_audio = b"".join(all_audio)
        with wave.open(str(output_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self._voice_config.sample_rate)
            wf.writeframes(combined)
    
    async def stream(self, text_iter: AsyncIterator[str]) -> AsyncIterator[bytes]:
        """Streaming real: processa grupos de sentenças conforme chegam."""
        await self._ensure_voice_loaded()
        self._last_use = time.monotonic()
        
        buffer = ""
        async for text_chunk in text_iter:
            buffer += text_chunk
            
            # Procura sentenças completas no buffer
            while True:
                # Encontra próxima sentença completa
                match = SENTENCE_SPLIT_RE.search(buffer)
                if not match:
                    break
                
                sentence_end = match.end()
                sentence = buffer[:sentence_end].strip()
                buffer = buffer[sentence_end:]
                
                if not sentence:
                    continue
                
                # Verifica tamanho do grupo
                if len(sentence) > 178 * 1.5:
                    # Sentença longa demais, envia sozinha
                    pass
                
                # Gera áudio para esta sentença
                try:
                    async for chunk in self._piper.synthesize_stream_raw(sentence,
                        length_scale=self.length_scale,
                        noise_scale=self.noise_scale,
                        noise_w=self.noise_w):
                        yield chunk
                except Exception:
                    continue
        
        # Processa resto do buffer
        if buffer.strip():
            try:
                async for chunk in self._piper.synthesize_stream_raw(buffer.strip(),
                    length_scale=self.length_scale,
                    noise_scale=self.noise_scale,
                    noise_w=self.noise_w):
                    yield chunk
            except Exception:
                pass
    
    def get_caps(self) -> dict:
        return {**DEFAULT_CAPS, "streaming": True, "offline": True}
    
    async def shutdown(self) -> None:
        if self._keep_alive_task:
            self._keep_alive_task.cancel()
            try:
                await self._keep_alive_task
            except asyncio.CancelledError:
                pass
        self._piper = None
        self._voice_config = None
        self._warmed = False


# ─── Fallback Voice Manager ───

@dataclass
class FallbackConfig:
    enabled: bool = True
    timeout_seconds: float = 1.0
    fallback_voice: str = "pt-BR-AntonioNeural"  # Edge TTS
    mark_response: bool = True


class VoiceManager:
    """
    Gerencia voz primária (Piper) com fallback automático.
    Divisão em grupos de ~178 chars, streaming, keep-alive.
    """
    
    def __init__(self, app, piper_model_dir: Path):
        self.app = app
        self.piper_model_dir = piper_model_dir
        
        self.primary_provider: Optional[PiperTTSProvider] = None
        self.fallback_config = FallbackConfig()
        self.volume = 1.0
        self.current_voice_id = ""
        
        self._lock = threading.RLock()
        self._playback_queue: asyncio.Queue = asyncio.Queue()
        self._playback_task: Optional[asyncio.Task] = None
        self._stop_event = threading.Event()
        
        # Cache de vozes disponíveis
        self._cached_voices: list[InstalledVoice] = []
        self._refresh_voices()
    
    def _refresh_voices(self):
        self._cached_voices = discover_piper_voices(self.piper_model_dir)
        if self._cached_voices and not self.current_voice_id:
            self.current_voice_id = self._cached_voices[0].id
    
    def get_available_voices(self) -> list[InstalledVoice]:
        return list(self._cached_voices)
    
    def set_voice(self, voice_id: str) -> bool:
        voice = next((v for v in self._cached_voices if v.id == voice_id), None)
        if voice:
            with self._lock:
                self.current_voice_id = voice_id
                if self.primary_provider:
                    self.primary_provider.voice_id = voice_id
                    self.primary_provider._voice_config = None  # Força reload
            return True
        return False
    
    def set_volume(self, volume: float):
        with self._lock:
            self.volume = max(0.0, min(1.0, float(volume)))
    
    async def speak_streaming(self, text: str) -> tuple[str, bool]:
        """
        Fala o texto com streaming por grupos de sentenças.
        Retorna (texto_falado, usou_fallback).
        """
        if not text or not text.strip():
            return "", False
        
        text = text.strip()
        
        # Tenta voz primária (Piper)
        used_fallback = False
        start_time = time.monotonic()
        # Medidor de saída da Central: níveis reais do PCM enviado ao dispositivo.
        signals = getattr(self.app, '_central_signals', None)
        playback_key = f'piper-{time.monotonic_ns()}'
        def report_level(level):
            if signals is not None:
                signals.output(level)
        
        try:
            if self.primary_provider is None:
                self.primary_provider = PiperTTSProvider({
                    "model_dir": str(self.piper_model_dir),
                    "voice": self.current_voice_id,
                })
                await self.primary_provider.warmup()
            
            # Gera grupos de sentenças
            groups = split_into_sentence_groups(text, 178)
            
            # Streaming: toca primeiro grupo enquanto gera o próximo
            for i, group in enumerate(groups):
                # Timeout check para fallback
                if self.fallback_config.enabled and time.monotonic() - start_time > self.fallback_config.timeout_seconds:
                    raise TimeoutError("Piper demorou mais de 1s")
                
                # Gera WAV temporário para este grupo
                import tempfile
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                    temp_path = Path(f.name)
                
                try:
                    await asyncio.wait_for(
                        self.primary_provider.speak(group, temp_path),
                        timeout=2.0
                    )
                    
                    # Toca no dispositivo de saída
                    from device_audio import play_wav
                    output_pref = getattr(self.app, 'output_preference', None)
                    stop_event = threading.Event()
                    
                    def on_started():
                        if signals is not None:
                            signals.playback(playback_key, True)
                    
                    receipt = await asyncio.to_thread(
                        play_wav,
                        temp_path.read_bytes(),
                        output_pref,
                        stop_event,
                        on_started=on_started,
                        on_level=report_level
                    )
                    
                    if receipt.get("cancelled"):
                        break
                        
                finally:
                    temp_path.unlink(missing_ok=True)
                
        except (TimeoutError, Exception) as e:
            # Fallback para Edge TTS
            used_fallback = True
            fallback_text = text
            if self.fallback_config.mark_response:
                fallback_text = f"[Voz de fallback] {text}"
            
            try:
                await self._speak_fallback(fallback_text)
            except Exception:
                # Último recurso: texto apenas
                pass
        finally:
            if signals is not None:
                signals.playback(playback_key, False)
        

        return text, used_fallback
    
    async def _speak_fallback(self, text: str):
        """Fallback usando Edge TTS (online)."""
        import tempfile
        import edge_tts
        
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            temp_path = Path(f.name)
        
        try:
            communicate = edge_tts.Communicate(text, self.fallback_config.fallback_voice)
            await communicate.save(str(temp_path))
            
            from device_audio import play_wav
            output_pref = getattr(self.app, 'output_preference', None)
            stop_event = threading.Event()
            
            # MP3 precisa ser convertido ou tocado via MCI
            # Por simplicidade, usa o método existente
            from audio import speech_child
            import subprocess
            import sys
            
            proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--speak", str(temp_path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            proc.stdin.write(text.encode("utf-8"))
            proc.stdin.close()
            proc.wait()
            
        finally:
            temp_path.unlink(missing_ok=True)
    
    def shutdown(self):
        self._stop_event.set()
        if self._playback_task:
            self._playback_task.cancel()
        if self.primary_provider:
            asyncio.run(self.primary_provider.shutdown())


# ─── Registration ───

@register_provider(ProviderDecl(
    id="tts:piper_advanced",
    kind="tts",
    label="Piper Avançado (streaming, keep-alive, fallback)",
    hint="Piper TTS com streaming por sentenças, keep-alive 10min, fallback Edge TTS",
    requires=["piper-tts", "numpy"],
    install="pip install piper-tts numpy",
    needs=[
        Field("model_dir", "Model Directory", "str", default="piper_models"),
        Field("voice", "Voice ID", "str", default=""),
        Field("length_scale", "Length Scale", "float", default=1.0, min_val=0.5, max_val=2.0),
        Field("noise_scale", "Noise Scale", "float", default=0.667, min_val=0.1, max_val=1.0),
        Field("noise_w", "Noise Width", "float", default=0.8, min_val=0.1, max_val=1.0),
        Field("fallback_enabled", "Fallback Enabled", "bool", default=True),
        Field("fallback_timeout", "Fallback Timeout (s)", "float", default=1.0, min_val=0.5, max_val=5.0),
    ],
    caps={**DEFAULT_CAPS, "streaming": True, "offline": True, "fallback": True},
    factory="voice_advanced:create_piper_advanced",
))
def create_piper_advanced(config: dict) -> PiperTTSProvider:
    return PiperTTSProvider(config)