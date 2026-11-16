r"""Real local-model smoke test; no microphone, speaker, credentials or cloud calls.

Run from the project: .venv\Scripts\python.exe tools\validate_local.py
Requires the already-installed Ollama qwen2.5:7b, Whisper base and Piper voice.
A process-local audit hook rejects non-loopback Python socket/DNS audit events.
Windows native overlapped ConnectEx can bypass those events; destinations are a
partial observation, not proof of network isolation. Ollama is a separate service.
"""
from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)
os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"
connections = set()


def audit_network(event, args):
    # Covers Python socket audit events, not native Windows overlapped ConnectEx.
    if event == "socket.connect":
        sock, address = args
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            return
        host = address[0]
    elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
        host = args[0]
    else:
        return
    if isinstance(host, bytes):
        host = host.decode("ascii")
    allowed = str(host).lower().rstrip(".") == "localhost"
    if not allowed:
        try:
            allowed = ipaddress.ip_address(host).is_loopback
        except ValueError:
            allowed = False
    if not allowed:
        raise RuntimeError(f"Non-loopback network denied during local validation: {host}")
    if event == "socket.connect":
        connections.add(f"{host}:{address[1]}")


sys.addaudithook(audit_network)
from local_providers.registry import PipelineConfig, build_pipeline, discover_providers


def wav_info(data):
    import numpy as np
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getsampwidth() == 2
        frames = wav.readframes(wav.getnframes())
        result = {"rate": wav.getframerate(), "channels": wav.getnchannels(),
                  "seconds": round(wav.getnframes() / wav.getframerate(), 3)}
    assert frames and np.any(np.frombuffer(frames, dtype="<i2")), "Empty/silent synthesis"
    return result


async def main():
    import av
    import importlib.metadata as metadata
    report = {"python": sys.version.split()[0], "av": av.__version__,
              "faster_whisper": metadata.version("faster-whisper"),
              "microphone_tested": False, "speaker_tested": False,
              "cloud_tested": False,
              "network_observation": "Partial CPython socket/DNS audit events only; native Windows ConnectEx and the separate Ollama service are not covered. Not OS network isolation.",
              "turns": [], "audio_chunks": []}
    discover_providers()
    config = PipelineConfig(
        llm_id="llm:ollama", llm_config={"model": "qwen2.5:7b"},
        stt_id="stt:whisper", stt_config={"language": "pt-BR", "device": "cpu", "compute_type": "int8"},
        tts_id="tts:piper", tts_config={"voice": "pt_BR-faber-medium", "model_dir": str(ROOT / "piper_models")},
        engine_id="engine:pipeline", engine_config={"max_turn_tokens": 96})
    engine = session = None
    messages = []
    started = time.perf_counter()
    try:
        llm, stt, tts, engine = await build_pipeline(config)
        report["startup_seconds"] = round(time.perf_counter() - started, 3)
        print("Ready:", report["startup_seconds"], "seconds", flush=True)
        session = await engine.start_session(
            "Você é o Jarvis. Responda em português, com uma única frase curta. Não execute ações.", [])

        async def response(message):
            messages.append({"role": message.role, "text": message.text})
            print(message.role + ": " + (message.text or ""), flush=True)

        async def audio(data):
            report["audio_chunks"].append(wav_info(data))

        session.on_response, session.on_audio = response, audio
        for text in ("Responda apenas: teste local funcionando.", "Quanto é dois mais dois? Responda brevemente."):
            before, clock = len(messages), time.perf_counter()
            await session.send_text(text)
            assert len(messages) == before + 1 and messages[-1]["role"] == "model"
            assert messages[-1]["text"], "Missing text callback"
            report["turns"].append({"kind": "text", "seconds": round(time.perf_counter() - clock, 3)})
        with tempfile.TemporaryDirectory(prefix="jarvis-validation-") as directory:
            path = Path(directory) / "input.wav"
            await tts.speak("Quanto é dois mais dois?", path)
            report["synthetic_input"] = wav_info(path.read_bytes())
            before, clock = len(messages), time.perf_counter()
            await session.send_audio(path.read_bytes())
            added = messages[before:]
            assert [m["role"] for m in added] == ["user", "model"], added
            assert all(m["text"] for m in added)
            report["turns"].append({"kind": "synthetic_audio", "seconds": round(time.perf_counter() - clock, 3),
                                    "transcript": added[0]["text"]})
        assert len(report["audio_chunks"]) >= 3
        report["messages"] = messages
        report["status"] = "passed"
    finally:
        try:
            if session is not None:
                await session.on_close()
        finally:
            if engine is not None:
                await engine.shutdown()
    report["total_seconds"] = round(time.perf_counter() - started, 3)
    report["socket_destinations"] = sorted(connections)
    output = ROOT / "VALIDACAO_LOCAL.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("PASS:", output.name, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
