"""Explicit named audio routing; no streams, hardware probes or imports at startup.

Device indices are ephemeral: save only identity={name,hostapi}. Duplicate identities
are rejected rather than silently selecting another device. An empty preference
explicitly selects the current OS/PortAudio default, not a fallback for missing
saved hardware. Measurements describe digital PCM submitted to PortAudio; they do
not establish physical audibility, microphone quality or actual speaker loudness.
"""
from __future__ import annotations

import io
import math
import numbers
import wave
from collections.abc import Mapping

MAX_DURATION = 180.0
MAX_RATE = 192000
MIN_RATE = 8000
MAX_WAV_BYTES = int(MAX_DURATION * MAX_RATE * 2 * 2 + 65536)
BLOCK_SECONDS = 0.04


class DeviceAudioError(ValueError):
    """A device/format is unavailable; never silently reroute playback."""


def _backend(sd=None):
    if sd is not None:
        return sd
    try:
        import sounddevice
        return sounddevice
    except (ImportError, OSError):
        raise DeviceAudioError("Áudio indisponível: instale/verifique sounddevice e PortAudio.") from None


def _kind(kind):
    if kind not in ("input", "output"):
        raise DeviceAudioError("Tipo de áudio deve ser input ou output.")
    return kind


def _rate(value):
    if (type(value) not in (int, float) or not MIN_RATE <= value <= MAX_RATE
            or not math.isfinite(value) or int(value) != value):
        raise DeviceAudioError("Taxa de áudio inválida (8000–192000 Hz inteiros).")
    return int(value)


def list_devices(kind, *, sd=None):
    """Enumerate named metadata only; never open or start an audio stream."""
    kind = _kind(kind)
    sd = _backend(sd)
    try:
        hosts = sd.query_hostapis()
        devices = sd.query_devices()
        result = []
        for index, info in enumerate(devices):
            channels = int(info.get(f"max_{kind}_channels", 0))
            if channels <= 0:
                continue
            identity = {"name": str(info["name"]), "hostapi": str(hosts[info["hostapi"]]["name"])}
            rate = _rate(info["default_samplerate"])
            result.append({"index": index, **identity, "identity": identity,
                           "max_channels": channels, "default_samplerate": rate})
        return result
    except DeviceAudioError:
        raise
    except Exception:
        raise DeviceAudioError("Não foi possível enumerar os dispositivos de áudio.") from None


def input_devices(*, sd=None):
    return list_devices("input", sd=sd)


def output_devices(*, sd=None):
    return list_devices("output", sd=sd)


def _resolve(preference, kind, sd):
    devices = list_devices(kind, sd=sd)
    if preference is None or (isinstance(preference, Mapping) and not preference):
        try:
            defaults = sd.default.device
            index = defaults[0 if kind == "input" else 1]
        except Exception:
            raise DeviceAudioError("Dispositivo padrão de áudio indisponível.") from None
        matches = [device for device in devices if device["index"] == index]
    else:
        if (not isinstance(preference, Mapping) or set(preference) != {"name", "hostapi"}
                or any(not isinstance(preference[key], str) or not preference[key]
                       for key in ("name", "hostapi"))):
            raise DeviceAudioError("Selecione áudio pela identidade nome e hostapi.")
        matches = [device for device in devices if device["identity"] == dict(preference)]
    if not matches:
        raise DeviceAudioError("Dispositivo de áudio escolhido indisponível; selecione outro explicitamente.")
    if len(matches) != 1:
        raise DeviceAudioError("Identidade de áudio duplicada; escolha outro hostapi/dispositivo.")
    return matches[0]


def resolve_device(preference, kind="output", *, sd=None):
    """Resolve exact saved identity, or an explicitly requested current default."""
    kind = _kind(kind)
    return _resolve(preference, kind, _backend(sd))["index"]


def check_device(preference, kind="output", *, samplerate=24000, channels=1, sd=None):
    """Check settings without opening streams; native-rate conversion is explicit.

    Only the rate may fall back to this same device's native rate. Stereo may be
    downmixed for a mono-only output. Device identity never changes on failure.
    """
    kind = _kind(kind)
    requested_rate = _rate(samplerate)
    if type(channels) is not int or channels not in (1, 2):
        raise DeviceAudioError("Áudio deve ter um ou dois canais.")
    sd = _backend(sd)
    selected = _resolve(preference, kind, sd)
    actual_channels = min(channels, selected["max_channels"])
    checker = getattr(sd, f"check_{kind}_settings", None)
    if checker is None:
        raise DeviceAudioError("Verificação de áudio indisponível.")
    for rate in dict.fromkeys((requested_rate, selected["default_samplerate"])):
        try:
            checker(device=selected["index"], samplerate=rate, channels=actual_channels, dtype="float32")
        except Exception:
            continue
        return {**selected, "requested_samplerate": requested_rate, "samplerate": rate,
                "requested_channels": channels, "channels": actual_channels,
                "resampled": rate != requested_rate, "downmixed": actual_channels != channels}
    raise DeviceAudioError("Dispositivo escolhido não aceita o formato de áudio; não houve redirecionamento.")


def _decode_wav(wavbytes):
    if not isinstance(wavbytes, bytes) or not 44 <= len(wavbytes) <= MAX_WAV_BYTES:
        raise DeviceAudioError("WAV PCM inválido ou excede o limite de tamanho.")
    try:
        with wave.open(io.BytesIO(wavbytes), "rb") as reader:
            channels = reader.getnchannels()
            rate = _rate(reader.getframerate())
            frames = reader.getnframes()
            if (reader.getcomptype() != "NONE" or reader.getsampwidth() != 2
                    or channels not in (1, 2) or frames <= 0 or frames / rate > MAX_DURATION):
                raise DeviceAudioError("Use WAV PCM16 mono/estéreo de até 180 segundos.")
            raw = reader.readframes(frames)
            if len(raw) != frames * channels * 2:
                raise DeviceAudioError("WAV truncado.")
    except DeviceAudioError:
        raise
    except (wave.Error, EOFError, ValueError, OSError):
        raise DeviceAudioError("WAV PCM inválido.") from None
    import numpy as np
    pcm = np.frombuffer(raw, dtype="<i2").reshape(-1, channels).astype("float32") / 32768.0
    return pcm, rate


def _cancelled(stop_event):
    return stop_event is not None and stop_event.is_set()


def _rms(pcm):
    import numpy as np
    return float(np.sqrt(np.mean(np.square(pcm, dtype="float64")))) if pcm.size else 0.0


def _notify_level(on_level, level):
    """Meter observers must never interrupt playback or stream cleanup."""
    if on_level is not None:
        try:
            on_level(level)
        except Exception:
            pass


def _apply_gain(pcm, gain):
    """Scale float PCM by a volume in 0..1; invalid input is 1.0, out-of-range clamps."""
    if isinstance(gain, bool) or not isinstance(gain, numbers.Real) or not math.isfinite(gain):
        gain = 1.0
    gain = min(1.0, max(0.0, float(gain)))
    if gain == 1.0:
        return pcm
    import numpy as np
    return np.clip(pcm * gain, -1.0, 1.0).astype("float32")


def play_wav(wavbytes, preference, stop_event, *, sd=None, on_started=None, on_level=None, gain=1.0):
    """Play WAV; report submitted PCM RMS * 6 in [0, 1], then always reset.

    Positive levels follow successful writes only, not decoding or stream startup.
    A final zero also resets observers on cancellation or format/device errors.
    These digital levels do not establish physical speaker audibility.
    """
    try:
        return _play_wav(wavbytes, preference, stop_event, sd=sd,
                         on_started=on_started, on_level=on_level, gain=gain)
    finally:
        _notify_level(on_level, 0.0)


def _play_wav(wavbytes, preference, stop_event, *, sd=None, on_started=None, on_level=None, gain=1.0):
    """Play bounded PCM16 WAV to the selected output, returning digital metrics.

    Blocking, intended for a worker thread. Cancellation is cooperative between
    <=40 ms writes (a driver can block longer); it aborts queued audio and closes
    the stream. No MCI/default-only path, implicit device fallback, or retries.
    """
    pcm, source_rate = _decode_wav(wavbytes)
    source_rms = _rms(pcm)
    pcm = _apply_gain(pcm, gain)
    receipt = {"measurement_scope": "digital PCM only; physical audibility not measured",
               "source_samplerate": source_rate, "source_channels": pcm.shape[1],
               "source_frames": len(pcm), "source_duration_seconds": len(pcm) / source_rate,
               "source_rms": source_rms, "frames_written": 0, "duration_seconds": 0.0,
               "rms": 0.0, "cancelled": False, "underflow": False}
    if _cancelled(stop_event):
        return {**receipt, "cancelled": True}
    sd = _backend(sd)
    selected = check_device(preference, "output", samplerate=source_rate, channels=pcm.shape[1], sd=sd)
    receipt.update({"device_index": selected["index"], "identity": selected["identity"],
                    "samplerate": selected["samplerate"], "channels": selected["channels"],
                    "resampled": selected["resampled"], "downmixed": selected["downmixed"]})
    if selected["downmixed"]:
        pcm = pcm.mean(axis=1, keepdims=True, dtype="float32")
    if selected["resampled"]:
        if _cancelled(stop_event):
            return {**receipt, "cancelled": True}
        try:
            from scipy.signal import resample_poly
            divisor = math.gcd(source_rate, selected["samplerate"])
            pcm = resample_poly(pcm, selected["samplerate"] // divisor,
                                source_rate // divisor, axis=0).astype("float32")
        except (ImportError, ValueError, MemoryError):
            raise DeviceAudioError("Conversão de taxa indisponível; nenhum outro dispositivo foi usado.") from None
    import numpy as np
    # Resampling can overshoot; ensure finite, bounded float PCM at the boundary.
    if not np.isfinite(pcm).all():
        raise DeviceAudioError("PCM não finito.")
    pcm = np.ascontiguousarray(np.clip(pcm, -1.0, 1.0), dtype="float32")
    if _cancelled(stop_event):
        return {**receipt, "cancelled": True}
    stream = None
    started = False
    energy = 0.0
    samples = 0
    try:
        stream = sd.OutputStream(device=selected["index"], samplerate=selected["samplerate"],
                                 channels=selected["channels"], dtype="float32")
        if _cancelled(stop_event):
            receipt["cancelled"] = True
        else:
            stream.start()
            started = True
            if on_started is not None:
                on_started()
            block = max(1, int(selected["samplerate"] * BLOCK_SECONDS))
            for offset in range(0, len(pcm), block):
                if _cancelled(stop_event):
                    receipt["cancelled"] = True
                    break
                chunk = pcm[offset:offset + block]
                underflow = stream.write(chunk)
                if on_level is not None:
                    _notify_level(on_level, min(1.0, max(0.0, _rms(chunk) * 6.0)))
                receipt["underflow"] = receipt["underflow"] or bool(underflow)
                receipt["frames_written"] += len(chunk)
                energy += float(np.sum(np.square(chunk, dtype="float64")))
                samples += chunk.size
            receipt["cancelled"] = receipt["cancelled"] or _cancelled(stop_event)
        if started:
            if receipt["cancelled"]:
                stream.abort()
            else:
                stream.stop()
            started = False
    except Exception:
        raise DeviceAudioError("Falha na saída de áudio escolhida; reprodução não foi redirecionada.") from None
    finally:
        if stream is not None:
            cleanup_failed = False
            try:
                if started:
                    stream.abort()
            except Exception:
                cleanup_failed = True
            try:
                stream.close()
            except Exception:
                cleanup_failed = True
            if cleanup_failed:
                raise DeviceAudioError("Falha ao encerrar a saída de áudio escolhida.") from None
    receipt["duration_seconds"] = receipt["frames_written"] / selected["samplerate"]
    receipt["rms"] = math.sqrt(energy / samples) if samples else 0.0
    return receipt


def preview_output(preference, *, confirmed=False, stop_event=None, sd=None):
    """Human-confirmed 350 ms quiet 440 Hz tone; digital measurements, not SPL."""
    if confirmed is not True:
        raise DeviceAudioError("Confirme explicitamente antes de reproduzir o som de teste.")
    import numpy as np
    rate = 24000
    frames = int(rate * 0.35)
    signal = 0.04 * np.sin(2 * np.pi * 440 * np.arange(frames) / rate)
    fade = int(rate * 0.02)
    signal[:fade] *= np.linspace(0, 1, fade)
    signal[-fade:] *= np.linspace(1, 0, fade)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes((signal * 32767).astype("<i2").tobytes())
    return play_wav(buffer.getvalue(), preference, stop_event, sd=sd)


def measure_input_level(device, seconds=3.0, stop_event=None, *, sd=None):
    """Peak 0..1 of a short mic read (<=5 s); opens and closes one input stream.

    device is a PortAudio index for this session (None = current default). Nothing
    is saved or recorded; the stream is closed before returning.
    """
    if device is not None and (type(device) is not int or device < 0):
        raise DeviceAudioError("Microfone inválido para medição.")
    if isinstance(seconds, bool) or not isinstance(seconds, numbers.Real) or not math.isfinite(seconds) or seconds <= 0:
        raise DeviceAudioError("Duração de medição inválida.")
    import numpy as np
    seconds = min(float(seconds), 5.0)
    sd = _backend(sd)
    try:
        stream = sd.InputStream(device=device, channels=1, dtype="float32")
    except Exception:
        raise DeviceAudioError("Não foi possível abrir o microfone escolhido; nenhum outro foi usado.") from None
    peak = 0.0
    try:
        stream.start()
        wanted = int(stream.samplerate * seconds)
        block = max(1, int(stream.samplerate * 0.05))
        read = 0
        while read < wanted and not _cancelled(stop_event):
            count = min(block, wanted - read)
            data, _overflow = stream.read(count)
            if len(data):
                peak = max(peak, float(np.max(np.abs(data))))
            read += count
    except Exception:
        raise DeviceAudioError("Falha ao ler o microfone escolhido.") from None
    finally:
        try:
            stream.close()
        except Exception:
            raise DeviceAudioError("Falha ao encerrar a entrada de áudio escolhida.") from None
    return min(1.0, peak)
