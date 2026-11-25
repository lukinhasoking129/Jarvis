"""Palavra de ativação local e dependente da voz, sem transcrição ou nuvem."""
from __future__ import annotations

import json
import math
import queue
import shutil
import threading
import time
from pathlib import Path

from audio import input_rate, resolve_device, resample_audio


WAKE_THRESHOLD = 0.78
WAKE_CORROBORATION = 0.68
WAKE_COOLDOWN_SECONDS = 2.0
_FINGERPRINT_SIZE = 93 * 40
MODEL_FILE = "ativacao_voz.npz"
LEGACY_MODEL_FILE = "wake_jarvis.npz"


def model_path(data_dir: Path) -> Path:
    """Caminho do modelo atual. Copia o arquivo antigo uma vez e nunca o apaga."""
    new = data_dir / MODEL_FILE
    legacy = data_dir / LEGACY_MODEL_FILE
    if new.exists() or not legacy.exists():
        return new
    try:
        shutil.copy2(legacy, new)
    except OSError:
        # Remove cópia parcial para que a próxima execução não use arquivo corrompido.
        try:
            new.unlink(missing_ok=True)
        except OSError:
            pass
        return legacy
    return new


def _quality_samples(samples):
    """Reject invalid/mostly clipped/impulsive audio, not classify a speaker.

    Coarse safeguards only: they do not prove speech or identify the wake word.
    Thresholds intentionally reject gross corruption rather than quiet microphones.
    """
    import numpy as np
    values = np.asarray(samples, dtype="float32").reshape(-1)
    if not len(values) or not np.isfinite(values).all():
        raise ValueError("A amostra contém áudio inválido.")
    if float(np.mean(np.abs(values) >= .999)) >= .2:
        raise ValueError("A amostra ficou saturada demais. Reduza o ganho do microfone.")
    return values


def _match_score(candidate, templates):
    """One strong match must be corroborated by another enrolled repetition.

    This avoids one outlier template being sufficient by itself. It is still a
    spectral heuristic, not speaker verification or acoustic echo cancellation.
    """
    import numpy as np
    scores = np.asarray([similarity(candidate, template) for template in templates])
    if not np.isfinite(scores).all() or len(scores) < 2:
        return -1.0
    best = float(np.max(scores))
    return best if np.count_nonzero(scores >= WAKE_CORROBORATION) >= 2 else -1.0


def _resample_time(matrix, columns=40):
    import numpy as np
    if matrix.shape[1] == columns:
        return matrix
    old = np.linspace(0, 1, matrix.shape[1])
    new = np.linspace(0, 1, columns)
    return np.vstack([np.interp(new, old, row) for row in matrix])


def fingerprint(samples, rate=16000):
    """Gera apenas características espectrais; o áudio original não é persistido."""
    import numpy as np
    values = _quality_samples(samples)
    if rate != 16000:
        values = resample_audio(values, rate)
    if not 3200 <= len(values) <= 40000:
        raise ValueError("A amostra da palavra precisa durar entre 0,2 e 2,5 segundos.")
    values = values - float(np.mean(values))
    peak = float(np.max(np.abs(values)))
    if peak < .008:
        raise ValueError("A palavra ficou baixa demais.")
    # A single click can have a large peak yet almost no sustained signal.
    if float(np.sqrt(np.mean(values * values))) < peak * .015:
        raise ValueError("A amostra ficou impulsiva demais. Repita a palavra sem ruídos.")
    values = values / peak
    window = 400
    hop = 160
    frames = []
    for start in range(0, len(values) - window + 1, hop):
        frame = values[start:start + window] * np.hanning(window)
        spectrum = np.abs(np.fft.rfft(frame))
        frames.append(np.log1p(spectrum[8:101] * 10))
    if len(frames) < 4:
        raise ValueError("A amostra ficou curta demais.")
    matrix = np.asarray(frames, dtype="float32").T
    matrix = _resample_time(matrix, 40)
    matrix -= matrix.mean(axis=1, keepdims=True)
    scale = matrix.std(axis=1, keepdims=True)
    matrix /= np.maximum(scale, 1e-4)
    vector = matrix.reshape(-1)
    norm = float(np.linalg.norm(vector))
    if not np.isfinite(norm) or norm <= 0:
        raise ValueError("Não foi possível caracterizar a palavra.")
    return (vector / norm).astype("float32")


def similarity(first, second):
    import numpy as np
    if first.shape != second.shape:
        return -1.0
    return float(np.dot(first, second))


def utterances(samples, rate):
    """Separa palavras curtas usando somente energia acústica."""
    import numpy as np
    try:
        values = _quality_samples(samples)
    except ValueError:
        return []
    frame_size = max(1, round(rate * .03))
    frames = [values[index:index + frame_size]
              for index in range(0, len(values) - frame_size + 1, frame_size)]
    if not frames:
        return []
    levels = np.asarray([float(np.sqrt(np.mean(frame * frame))) for frame in frames])
    noise = float(np.percentile(levels, 30))
    signal = float(np.percentile(levels, 95))
    if signal < .0003:
        return []
    # O piso acompanha o nível da gravação, sem classificar silêncio digital
    # como voz e sem exigir que microfones mais baixos alcancem um valor fixo.
    threshold = max(.0002, noise * 2.8, min(.0025, signal * .22))
    result = []
    start = None
    quiet = 0
    for index, level in enumerate(levels):
        voiced = level >= threshold
        if start is None and voiced:
            start = max(0, index - 3)
            quiet = 0
        elif start is not None:
            quiet = 0 if voiced else quiet + 1
            if quiet >= 10:
                end = index - quiet + 4
                segment = values[start * frame_size:min(len(values), end * frame_size)]
                if .2 <= len(segment) / rate <= 2.5:
                    result.append(segment.copy())
                start = None
                quiet = 0
    if start is not None:
        segment = values[start * frame_size:]
        if .2 <= len(segment) / rate <= 2.5:
            result.append(segment.copy())
    return result


class WakeWordEngine:
    def __init__(self, model_path: Path, events, *, clock=time.monotonic):
        self.model_path = Path(model_path)
        self.events = events
        self.stop_event = threading.Event()
        self.thread = None
        self._training = False
        self._clock = clock
        self._cooldown_until = float("-inf")
        self._trigger_lock = threading.Lock()

    @property
    def training(self) -> bool:
        """True enquanto a gravação da palavra de ativação roda."""
        return self._training

    def _accept_trigger(self, score, now):
        """Atomic one-shot/cooldown across stop/restart without storing audio."""
        if not math.isfinite(now) or not WAKE_THRESHOLD <= score <= 1.0001:
            return False
        with self._trigger_lock:
            if now < self._cooldown_until:
                return False
            self._cooldown_until = now + WAKE_COOLDOWN_SECONDS
            return True

    def trained(self):
        return self.model_path.is_file()

    def trained_name(self) -> str | None:
        """Nome gravado na ativação; arquivo antigo sem a chave vale como "Jarvis"."""
        import numpy as np
        if not self.model_path.is_file():
            return None
        try:
            with np.load(self.model_path, allow_pickle=False) as stored:
                if "name" not in stored.files:
                    return "Jarvis"
                return str(stored["name"])
        except Exception:
            return None

    def _templates(self):
        import numpy as np
        try:
            with np.load(self.model_path, allow_pickle=False) as stored:
                templates = stored["templates"]
        except Exception:
            return None
        # Keep the existing NPZ schema; reject corrupt or unbounded matrices.
        if (templates.ndim != 2 or templates.shape[1] != _FINGERPRINT_SIZE
                or not 3 <= len(templates) <= 32 or templates.dtype.kind not in "fi"
                or not np.isfinite(templates).all()):
            return None
        norms = np.linalg.norm(templates, axis=1)
        return templates if np.all((norms >= .9) & (norms <= 1.1)) else None

    def stop(self):
        self.stop_event.set()
        thread = self.thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=.75)

    def train(self, preference=None, name='Jarvis'):
        if self.training:
            return False
        self.stop()
        self._training = True
        self.stop_event = threading.Event()
        stop_event = self.stop_event

        def work():
            try:
                import numpy as np
                import sounddevice as sd
                device = resolve_device(sd, preference)
                rate = input_rate(sd, device)
                self.events.put(("wake_training", f"Diga “{name}” três vezes, pausando entre elas…"))
                recording = sd.rec(round(rate * 9), samplerate=rate, channels=1,
                                   dtype="float32", device=device)
                sd.wait()
                if stop_event.is_set():
                    return
                segments = utterances(recording.reshape(-1), rate)
                if len(segments) < 3:
                    raise ValueError("Não detectei três repetições claras. Tente novamente em um local silencioso.")
                templates = np.vstack([fingerprint(segment, rate)
                                       for segment in segments[:3]])
                self.model_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.model_path.with_suffix(".tmp.npz")
                np.savez_compressed(temporary, templates=templates, name=np.array(name))
                temporary.replace(self.model_path)
                self.events.put(("wake_trained", f"Palavra local “{name}” configurada."))
            except Exception as exc:
                message = str(exc) if isinstance(exc, ValueError) else (
                    "Não consegui treinar a palavra de ativação. Confira o microfone.")
                self.events.put(("wake_error", message))
            finally:
                self._training = False

        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()
        return True

    def start(self, preference=None, profile_id="default"):
        templates = self._templates()
        if templates is None or self.training or (self.thread and self.thread.is_alive()):
            return False
        label = self.trained_name() or "Jarvis"
        self.stop_event = threading.Event()
        stop_event = self.stop_event

        def work():
            try:
                import numpy as np
                import sounddevice as sd
                device = resolve_device(sd, preference)
                rate = input_rate(sd, device)
                blocks = queue.Queue(maxsize=100)

                def callback(data, frames, timestamp, status):
                    if status:
                        return
                    try:
                        blocks.put_nowait(data[:, 0].copy())
                    except queue.Full:
                        pass

                buffer = np.zeros(0, dtype="float32")
                last_check = float("-inf")
                with sd.InputStream(device=device, samplerate=rate, channels=1,
                                    dtype="float32", blocksize=max(1, round(rate * .03)),
                                    callback=callback):
                    self.events.put(("wake_state", f"Aguardando “{label}” localmente."))
                    while not stop_event.is_set():
                        try:
                            block = blocks.get(timeout=.2)
                        except queue.Empty:
                            continue
                        now = self._clock()
                        if now < self._cooldown_until:
                            # Do not replay stale queued/buffered audio on re-arm.
                            buffer = np.zeros(0, dtype="float32")
                            continue
                        buffer = np.concatenate((buffer, block))
                        buffer = buffer[-round(rate * 3):]
                        if now - last_check < .25:
                            continue
                        last_check = now
                        segments = utterances(buffer, rate)
                        if not segments:
                            continue
                        try:
                            candidate = fingerprint(segments[-1], rate)
                        except ValueError:
                            continue
                        score = _match_score(candidate, templates)
                        if not stop_event.is_set() and self._accept_trigger(score, now):
                            stop_event.set()
                            self.events.put(("wake_detected", score))
                            return
            except Exception:
                self.events.put(("wake_error", "A escuta local foi interrompida. Confira o microfone."))

        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()
        return True
