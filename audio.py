"""Captura com detecção de fala para áudio direto ao Gemini e voz Antônio."""
from __future__ import annotations

import asyncio
import json
import math
import io
import queue
import wave
from collections import deque
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

import appearance
import device_audio
from core import UserError

VOICE = "pt-BR-AntonioNeural"


def spoken_text(text):
    text = re.sub(r"```.*?```", " Trecho de código disponível na tela. ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", " link disponível na tela ", text)
    text = re.sub(r"(?m)^\s*[#>*-]+\s*", "", text)
    return re.sub(r"\s+", " ", text.replace("**", "").replace("`", "")).strip()[:7000]


def _gain_value(getter):
    # Erro ao ler o volume nunca corta a fala: vale 1,0.
    try:
        return getter() if getter else 1.0
    except Exception:
        return 1.0


class Speaker:
    """Processo separado permite interromper download e reprodução imediatamente."""
    def __init__(self, events, output=None, gain=None):
        self.events = events
        self.output = output
        self.gain = gain
        self.lock = threading.Lock()
        self.proc = None
        self.generation = 0

    def stop(self):
        with self.lock:
            self.generation += 1
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
            self.events.put(("speech_status", "Voz parada."))
            self.events.put(("central_speech", (self.generation, False)))

    def say(self, text):
        self.stop()
        with self.lock:
            generation = self.generation
        text = spoken_text(text)
        def emit(message, *, playing=False):
            with self.lock:
                if generation == self.generation:
                    self.events.put(("speech_status", message))
                    if playing:
                        self.events.put(("central_speech", (generation, True)))

        def done(success):
            with self.lock:
                if generation == self.generation:
                    self.events.put(("central_speech", (generation, False)))
                    self.events.put(("speech_done", (generation, success)))

        if not text:
            done(True)
            return generation
        output = self.output() if self.output else None
        request = json.dumps({"text": text, "output": output, "gain": _gain_value(self.gain)},
                             ensure_ascii=False).encode("utf-8")

        def work():
            if os.name != "nt":
                emit("A reprodução deste pacote requer Windows.")
                done(False)
                return
            proc = None
            success = False
            try:
                with tempfile.TemporaryDirectory(prefix="jarvis-voz-") as folder:
                    with self.lock:
                        if generation != self.generation:
                            return
                        proc = subprocess.Popen(
                            [sys.executable, str(Path(__file__).resolve()), "--speak", str(Path(folder) / "voz.mp3")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                        self.proc = proc
                    emit("Preparando voz Antônio pela internet…")
                    try:
                        proc.stdin.write(request)
                        proc.stdin.close()
                        for line in proc.stdout:
                            if line.strip() == b"playing":
                                emit("Antônio está falando. Use Parar voz para interromper.", playing=True)
                        code = proc.wait()
                    finally:
                        if proc.poll() is None:
                            proc.terminate()
                        proc.wait()
                        proc.stdout.close()
                    if code == 0:
                        success = True
                        emit("Leitura concluída.")
                    elif code == 2:
                        emit(f"Instale a voz executando 1_INSTALAR.bat e reabra {appearance.assistant_name()}.")
                    elif code == 4:
                        emit("Falha no alto-falante escolhido. Confira em Configurações › Voz e áudio." if output
                             else "Falha na saída de áudio do Windows. Confira o alto-falante padrão.")
                    else:
                        emit("Voz online indisponível. Confira a internet e tente Ouvir resposta.")
            except OSError:
                emit("Não foi possível iniciar a voz. Confira a instalação e a saída de áudio.")
            finally:
                with self.lock:
                    if self.proc is proc:
                        self.proc = None
                done(success)
        threading.Thread(target=work, daemon=True).start()
        return generation


def _mp3_to_wavs(path, max_seconds=170):
    # device_audio aceita até 180 s por WAV; pedaços menores mantêm a fala longa (até ~7 min).
    import soundfile
    data, rate = soundfile.read(path, dtype="int16")
    step = int(rate * max_seconds)
    wavs = []
    for start in range(0, len(data), step):
        buffer = io.BytesIO()
        soundfile.write(buffer, data[start:start + step], rate, format="WAV", subtype="PCM_16")
        wavs.append(buffer.getvalue())
    return wavs


def speech_child(path):
    try:
        import edge_tts
    except ImportError:
        return 2
    try:
        request = json.loads(sys.stdin.buffer.read(60000).decode("utf-8"))
        text, output, gain = request["text"], request["output"], request["gain"]
    except (ValueError, KeyError, TypeError):
        return 3
    async def generate():
        # Um único áudio evita reiniciar o sintetizador a cada frase.
        await asyncio.wait_for(edge_tts.Communicate(text, VOICE, rate="+0%", pitch="+0Hz").save(path), 60)
    try:
        asyncio.run(generate())
        wavs = _mp3_to_wavs(path)
    except Exception:
        return 3
    stop = threading.Event()
    announced = []
    def on_started():
        if not announced:
            announced.append(True)
            print("playing", flush=True)
    try:
        for wav in wavs:
            device_audio.play_wav(wav, output, stop, on_started=on_started, gain=gain)
    except Exception:
        return 4
    return 0


def input_devices(sd):
    hosts = sd.query_hostapis()
    return [(i, {"name": d["name"], "hostapi": hosts[d["hostapi"]]["name"]})
            for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]


def resolve_device(sd, preference):
    if not preference:
        return None
    matches = [index for index, identity in input_devices(sd) if identity == preference]
    if not matches:
        raise UserError("O microfone escolhido não está conectado. Escolha outro em Configurações › Voz e áudio.")
    if len(matches) > 1:
        raise UserError("Há mais de um microfone com esse nome. Escolha outro em Configurações › Voz e áudio.")
    return matches[0]


def input_rate(sd, device):
    info = sd.query_devices(device, "input")
    for rate in dict.fromkeys((16000, int(info["default_samplerate"]))):
        try:
            sd.check_input_settings(device=device, samplerate=rate, channels=1, dtype="float32")
            return rate
        except sd.PortAudioError:
            pass
    raise UserError("Esse microfone não aceitou gravação mono. Escolha outra entrada em Configurações › Voz e áudio.")


def resample_audio(audio, rate):
    if rate == 16000:
        return audio
    from scipy.signal import resample_poly
    divisor = math.gcd(int(rate), 16000)
    return resample_poly(audio, 16000 // divisor, int(rate) // divisor).astype("float32")


class UtteranceDetector:
    """Quadros PCM de 30 ms; preserva início e só termina após fala + silêncio."""
    def __init__(self, silence_seconds=1.4):
        self.silence_frames = max(1, math.ceil(silence_seconds / .03 - 1e-9))
        self.preroll = deque(maxlen=10)
        self.frames = []
        self.started = False
        self.run = 0
        self.voiced = 0
        self.quiet = 0

    def feed(self, frame, is_speech):
        if not self.started:
            self.preroll.append(frame)
            self.run = self.run + 1 if is_speech else 0
            if self.run >= 3:
                self.started = True
                self.voiced = self.run
                self.frames = list(self.preroll)
            return False
        self.frames.append(frame)
        if is_speech:
            self.voiced += 1
            self.quiet = 0
        else:
            self.quiet += 1
        return self.quiet >= self.silence_frames or len(self.frames) >= 1000

    def wav(self):
        if self.voiced < 8:
            raise UserError("Não detectei uma frase. Nenhum áudio foi enviado. Fale mais perto ou ajuste o microfone.")
        pcm = b"".join(self.frames[:1000])
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(pcm)
        return buffer.getvalue(), len(pcm) / 32000


@dataclass
class CaptureJob:
    id: int
    stop: threading.Event = field(default_factory=threading.Event)
    cancelled: threading.Event = field(default_factory=threading.Event)
    listening: threading.Event = field(default_factory=threading.Event)
    hold_mode: bool = False


class AdaptiveSpeechGate:
    """Detecção leve de fala depois de medir o ruído ambiente por 300 ms."""
    def __init__(self, calibration_rms):
        import numpy as np
        baseline = float(np.median(calibration_rms)) if calibration_rms else 0.0
        self.noise = max(0.0003, baseline)

    def is_speech(self, samples):
        import numpy as np
        rms = float(np.sqrt(np.mean(samples * samples)))
        peak = float(np.max(np.abs(samples)))
        threshold = max(0.0012, self.noise * 2.8)
        speech = rms >= threshold and peak >= threshold * 1.4
        if not speech and rms < threshold:
            self.noise = self.noise * .98 + rms * .02
        return speech


class VoiceInput:
    def __init__(self, events):
        self.events = events
        self.job = None
        self.counter = 0
        self.capture_lock = threading.Lock()

    def finish(self):
        if self.job is None or (not self.job.hold_mode and not self.job.listening.is_set()):
            return False
        self.job.stop.set()
        return True

    def cancel(self):
        if self.job is not None:
            self.job.cancelled.set()
            self.job.stop.set()

    def record(self, preference=None, test=False, silence_seconds=1.4, *, hold_mode=False):
        self.cancel()
        self.counter += 1
        job = CaptureJob(self.counter, hold_mode=bool(hold_mode))
        self.job = job
        threading.Thread(target=self._work, args=(job, preference, test, silence_seconds), daemon=True).start()
        return job.id

    def _work(self, job, preference, test, silence_seconds):
        def emit(kind, value):
            if not job.cancelled.is_set():
                self.events.put(("voice_event", (job.id, kind, value)))
        try:
            import numpy as np
            import sounddevice as sd
            # Serializa fechamento/abertura ao pausar e retomar rapidamente.
            with self.capture_lock:
                if job.cancelled.is_set():
                    return
                if job.hold_mode and job.stop.is_set():
                    emit("voice_error", "Gravação encerrada antes de o microfone abrir. Nada foi enviado.")
                    return
                device = resolve_device(sd, preference)
                rate = input_rate(sd, device)
                # Hold capture ignores silence until key-up; a hard 30 s PCM cap remains.
                detector = UtteranceDetector(60 if job.hold_mode else silence_seconds)
                blocks = queue.Queue(maxsize=100)
                overflow = threading.Event()
                meter_at = 0.0
                test_peak = 0.0
                pending = b""
                def callback(data, frames, timestamp, status):
                    if status:
                        overflow.set()
                    try:
                        blocks.put_nowait(data.copy())
                    except queue.Full:
                        overflow.set()
                with sd.InputStream(device=device, samplerate=rate, blocksize=round(rate * .03),
                                    channels=1, dtype="float32", callback=callback):
                    if job.cancelled.is_set():
                        return
                    if job.hold_mode and job.stop.is_set():
                        emit("voice_error", "Gravação encerrada antes de o microfone abrir. Nada foi enviado.")
                        return
                    job.listening.set()
                    emit("voice_state", ("preparing", "Calibrando o ruído ambiente por um instante…"))
                    calibration = []
                    gate = AdaptiveSpeechGate([])
                    if not test and not job.hold_mode:
                        calibration_deadline = time.monotonic() + 3
                        while (len(calibration) < 10 and not job.stop.is_set()
                               and time.monotonic() < calibration_deadline):
                            try:
                                data = blocks.get(timeout=.5).reshape(-1)
                            except queue.Empty:
                                continue
                            calibration.append(float(np.sqrt(np.mean(data * data))))
                        if len(calibration) < 3:
                            raise UserError("O microfone abriu, mas não entregou áudio. Nenhum pedido foi enviado. Escolha outra entrada em Configurações › Voz e áudio.")
                        gate = AdaptiveSpeechGate(calibration)
                    emit("voice_state", ("listening", "Ouvindo enquanto Ctrl+Espaço estiver pressionado; solte para enviar (limite de 30 s de fala)."
                         if job.hold_mode else ("Ouvindo. Fale agora; uma pausa de "
                         f"{silence_seconds:.1f}s encerra e envia sua fala." if not test else "Ouvindo para teste local de 5 segundos. Nada será enviado.")))
                    started = time.monotonic()
                    while not job.stop.is_set():
                        elapsed = time.monotonic() - started
                        if elapsed >= (5 if test else 45) or (not test and not job.hold_mode and not detector.started and elapsed >= 15):
                            break
                        try:
                            data = blocks.get(timeout=.1).reshape(-1)
                        except queue.Empty:
                            continue
                        rms = float(np.sqrt(np.mean(data * data)))
                        test_peak = max(test_peak, rms)
                        now = time.monotonic()
                        if now - meter_at >= .1:
                            meter_at = now
                            emit("voice_level", min(100, rms * 1000))
                        if test:
                            continue
                        # Blocos nativos de 30 ms, convertidos a PCM mono 16 kHz.
                        normalized = resample_audio(data, rate)
                        pending += (np.clip(normalized, -1, 1) * 32767).astype("<i2").tobytes()
                        finished = False
                        while len(pending) >= 960:
                            frame, pending = pending[:960], pending[960:]
                            was_started = detector.started
                            samples = np.frombuffer(frame, dtype="<i2").astype("float32") / 32767
                            finished = detector.feed(frame, gate.is_speech(samples))
                            if detector.started and not was_started:
                                emit("voice_state", ("listening", "Fala detectada. Solte Ctrl+Espaço para enviar." if job.hold_mode else "Fala detectada. Continue; faça uma pausa ao terminar."))
                            if finished:
                                break
                        if finished:
                            break
                job.listening.clear()
                if job.cancelled.is_set():
                    return
                if overflow.is_set():
                    raise UserError("A captura perdeu trechos de áudio. Nenhum pedido enviado. Feche outros aplicativos ou escolha outra entrada de microfone.")
                if test:
                    if test_peak < .0003:
                        raise UserError("Microfone mudo ou muito baixo. Confira a entrada, o volume e o botão de mute.")
                    emit("voice_test_done", "Microfone recebeu áudio. Agora use Falar e enviar áudio ou Iniciar modo selecionado.")
                else:
                    wav, seconds = detector.wav()
                    emit("voice_audio", (wav, seconds))
        except ImportError:
            emit("voice_error", f"Faltam dependências de áudio. Execute 3_INSTALAR_MICROFONE.bat e reabra {appearance.assistant_name()}.")
        except UserError as exc:
            emit("voice_error", str(exc))
        except Exception as exc:
            emit("voice_error", "Não consegui capturar sua fala. Confira Configurações › Voz e áudio e a permissão de microfone "
                 f"para aplicativos da área de trabalho no Windows. ({type(exc).__name__})")
        finally:
            job.listening.clear()
            emit("voice_level", 0)


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--speak":
    sys.exit(speech_child(sys.argv[2]))
