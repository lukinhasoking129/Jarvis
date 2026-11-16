"""Actual installed Piper voice, synthetic text only; never plays/records audio.

WAV validity and bounded delivery timing are evidence, not perceived fluency.
No LLM, download, cloud or microphone. Source hashes are before/after observations.
"""
from __future__ import annotations
import asyncio
from contextlib import aclosing
import hashlib
import io
import json
from pathlib import Path
import sys
import time
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from local_providers.tts_piper import PiperTTS
from speech_flow import split_speech_text


def snapshot():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in (
        'speech_flow.py', 'local_providers/tts_piper.py', 'tools/validate_piper_flow.py')}


async def run():
    text = ('Olá, Sr. Lucas. O teste local usa 3.14 como número decimal. '
            'O próximo trecho é preparado enquanto o atual está em reprodução simulada. '
            'Esta validação não usa microfone nem alto-falante.')
    report = {'status': 'running', 'source_before': snapshot(), 'speaker_tested': False,
              'microphone_tested': False, 'model_llm_tested': False,
              'scope': 'Actual Piper/ONNX WAV synthesis; async sleep simulates consumer playback, not audible speech.',
              'chunks': [], 'text_chunks': split_speech_text(text)}
    tts = PiperTTS({'voice': 'pt_BR-faber-medium', 'model_dir': str(ROOT / 'piper_models')})
    started = time.perf_counter()
    try:
        await tts.warmup()
        report['warmup_seconds'] = round(time.perf_counter() - started, 3)
        async def source():
            yield text
        async with aclosing(tts.stream(source())) as stream:
            previous = time.perf_counter()
            async for data in stream:
                now = time.perf_counter()
                with wave.open(io.BytesIO(data), 'rb') as wav:
                    frames = wav.readframes(wav.getnframes())
                    assert wav.getsampwidth() == 2 and wav.getnchannels() == 1
                    assert frames and any(frames), 'Empty or silent PCM'
                    info = {'sample_rate': wav.getframerate(), 'channels': wav.getnchannels(),
                            'audio_seconds': round(wav.getnframes() / wav.getframerate(), 3)}
                report['chunks'].append({**info, 'bytes': len(data),
                    'sha256': hashlib.sha256(data).hexdigest(),
                    'consumer_wait_seconds': round(now - previous, 3)})
                await asyncio.sleep(.15)  # explicitly synthetic playback
                previous = time.perf_counter()
        assert len(report['chunks']) == len(report['text_chunks'])
        report['status'] = 'passed'
    except Exception as exc:
        report['status'] = 'failed'
        report['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        await tts.shutdown()
        report['voice_released'] = tts._voice is None
        report['source_after'] = snapshot()
        report['sources_unchanged'] = report['source_before'] == report['source_after']
        report['seconds'] = round(time.perf_counter() - started, 3)
        if not report['sources_unchanged'] or not report['voice_released']:
            report['status'] = 'failed'
    return report


if __name__ == '__main__':
    result = asyncio.run(run())
    (ROOT / 'VALIDACAO_VOZ_PIPER.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result['status'] == 'passed' else 1)
