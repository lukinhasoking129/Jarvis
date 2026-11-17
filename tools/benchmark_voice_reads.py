r"""Synthetic WAV -> real cached Whisper -> personal read -> real Piper WAV.

No microphone, speaker, GUI, LLM inference, cloud, downloads or personal stores.
Only a local Whisper snapshot directory is accepted. Example:
  .venv\Scripts\python.exe -B tools/benchmark_voice_reads.py --stt-model C:\cache\snapshot
Exit zero requires exact command routing, real records and first answer WAV <5s.
Times start AFTER synthetic input WAV preparation, not at speech onset.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import io
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
COMMANDS = (
    ('Mostre minhas tarefas pendentes.', 'listar_tarefas', 'Tarefa sintética'),
    ('Mostre meus lembretes ativos.', 'listar_lembretes', 'Lembrete sintético'),
    ('Mostre minhas ideias.', 'listar_ideias', 'Ideia sintética'),
    ('Mostre minhas rotinas.', 'listar_rotinas', 'Rotina sintética'),
)

LIST_COMMANDS = (
    ('Liste minhas tarefas', 'listar_tarefas', 'Tarefa sintética'),
    ('Liste meus lembretes', 'listar_lembretes', 'Lembrete sintético'),
    ('Liste minhas ideias', 'listar_ideias', 'Ideia sintética'),
    ('Liste minhas rotinas', 'listar_rotinas', 'Rotina sintética'),
)


def synthesis_provenance():
    """Describe actual synthesis inputs; hashes are evidence, not guessed labels."""
    from importlib.metadata import version
    voice = 'pt_BR-faber-medium'
    model = ROOT / 'piper_models' / (voice + '.onnx')
    config = ROOT / 'piper_models' / (voice + '.onnx.json')
    with model.open('rb') as source:
        model_hash = hashlib.file_digest(source, 'sha256').hexdigest()
    return {'provider': 'piper', 'version': version('piper-tts'), 'voice': voice,
            'model_sha256': model_hash,
            'config_sha256': hashlib.sha256(config.read_bytes()).hexdigest(),
            'length_scale': 1.0, 'noise_scale': 0.667, 'noise_w_scale': 0.8,
            'normalize_audio': True, 'volume': 1.0, 'speaker_id': None,
            'sample_rate': json.loads(config.read_text(encoding='utf-8'))['audio']['sample_rate'],
            'generation_scope': 'PiperTTS.speak complete WAV; before measured turn'}


def verify_input_manifest(directory, texts, *, synthesis=None):
    """Never relabel cached audio with a different command or unknown provenance."""
    path = directory / 'manifest.json'
    expected = list(texts)
    if not path.exists():
        if any(directory.glob('input-*.wav')):
            raise ValueError('Cached WAVs require manifest.json; use a new synthetic input directory')
        initial = {'texts': expected}
        if synthesis is not None:
            initial['synthesis'] = synthesis
        path.write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding='utf-8')
    data = json.loads(path.read_text(encoding='utf-8'))
    if data.get('texts') != expected:
        raise ValueError('Cached WAV command manifest does not match selected command set')
    if synthesis is not None and data.get('synthesis') != synthesis:
        raise ValueError('Cached WAV synthesis provenance missing or changed; use a new synthetic input directory')
    for index in range(len(expected)):
        name = f'input-{index}.wav'
        # Never mix freshly generated audio with previously recorded missing WAVs.
        if name in data.get('sha256', {}) and not (directory / name).is_file():
            raise ValueError('Recorded WAV is missing; use a new synthetic input directory')
    return data


def record_input_hash(directory, manifest, path, data, *, generated):
    digest = hashlib.sha256(data).hexdigest()
    hashes = manifest.setdefault('sha256', {})
    if not generated and hashes.get(path.name) != digest:
        raise ValueError('Cached WAV hash missing or changed; use a new synthetic input directory')
    hashes[path.name] = digest
    (directory / 'manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return digest


def wav_info(data):
    import numpy as np
    with wave.open(io.BytesIO(data), 'rb') as audio:
        frames = audio.readframes(audio.getnframes())
        if audio.getsampwidth() != 2 or not frames or not np.any(np.frombuffer(frames, dtype='<i2')):
            raise ValueError('Missing non-silent PCM16 WAV')
        return {'seconds': round(audio.getnframes() / audio.getframerate(), 3),
                'rate': audio.getframerate(), 'channels': audio.getnchannels()}


def network_guard(event, args):
    # Partial CPython audit only; native DLL networking is outside this guard.
    if event == 'socket.connect':
        if args[0].family not in (socket.AF_INET, socket.AF_INET6):
            return
        host = args[1][0]
    elif event in ('socket.getaddrinfo', 'socket.gethostbyname'):
        host = args[0]
    else:
        return
    if isinstance(host, bytes):
        host = host.decode('ascii')
    if str(host).lower().rstrip('.') == 'localhost':
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise RuntimeError('Non-loopback networking forbidden in synthetic voice benchmark')


async def measure(fixture, stt_model, *, beam_size=5, vad_filter=True, input_dir=None,
                  cpu_threads=2, command_set='mostre'):
    from autonomous_mode import get_autonomous_engine_config
    from local_providers.engine_pipeline import PipelineEngine
    from local_providers.stt_whisper import WhisperSTT
    from local_providers.tts_piper import PiperTTS
    from speed_policy import match_personal_read

    commands = {'mostre': COMMANDS, 'liste': LIST_COMMANDS}[command_set]
    if type(cpu_threads) is not int or not 1 <= cpu_threads <= 8:
        raise ValueError('cpu_threads must be an integer between 1 and 8')
    app = fixture.app
    due = (dt.datetime.now() + dt.timedelta(days=1)).isoformat(timespec='seconds')
    for kind, title in zip(('tarefa', 'lembrete', 'ideia', 'rotina'), (row[2] for row in COMMANDS)):
        app.memory.upsert(kind, title, 'Registro de teste.',
                          due_at=due if kind == 'lembrete' else None,
                          trigger_text='Iniciar rotina sintética' if kind == 'rotina' else '',
                          schedule_time='09:00' if kind == 'rotina' else '')
    fixture.actions.side_effect = lambda name, args: type(app.actions).execute(app.actions, name, args)
    config = get_autonomous_engine_config(app._pipeline_context_for_turn)
    config['personal_read_shortcuts'] = True
    engine = PipelineEngine(config)
    llm = SimpleNamespace(chat=AsyncMock(side_effect=RuntimeError('LLM inference forbidden')),
                          shutdown=AsyncMock())
    stt = WhisperSTT({'model_size': str(stt_model), 'language': 'pt', 'device': 'cpu',
                      'compute_type': 'int8', 'cpu_threads': cpu_threads, 'num_workers': 1,
                      'beam_size': beam_size, 'vad_filter': vad_filter})
    tts = PiperTTS({'model_dir': str(ROOT / 'piper_models'), 'voice': 'pt_BR-faber-medium'})
    engine.set_components(llm=llm, stt=stt, tts=tts)
    started = time.perf_counter()
    rows, response_times, audio_chunks = [], [], []
    input_hashes = []
    try:
        provenance = synthesis_provenance()
        await stt.warmup()
        await tts.warmup()
        startup = time.perf_counter() - started
        handle = await engine.start_session('Synthetic frozen policy, no LLM permitted.', fixture.tools)
        handle.on_tool_call = app._handle_pipeline_tools
        turn_started = 0

        async def response(message):
            response_times.append((message, time.perf_counter() - turn_started))

        async def audio(data):
            audio_chunks.append({'at_seconds': round(time.perf_counter() - turn_started, 6),
                                 **wav_info(data)})

        handle.on_response, handle.on_audio = response, audio
        with tempfile.TemporaryDirectory(prefix='jarvis-synthetic-wav-') as directory:
            inputs = input_dir or Path(directory)
            manifest = verify_input_manifest(inputs, [row[0] for row in commands], synthesis=provenance)
            for index, (text, expected, marker) in enumerate(commands):
                path = inputs / f'input-{index}.wav'
                preparation = time.perf_counter()
                generated = not path.exists()
                if generated:
                    await tts.speak(text, path)
                data = path.read_bytes()
                input_hashes.append(record_input_hash(inputs, manifest, path, data, generated=generated))
                input_info = wav_info(data)
                preparation = time.perf_counter() - preparation
                response_times.clear()
                audio_chunks.clear()
                turn_started = time.perf_counter()
                row = {'input': text, 'expected_tool': expected, 'input_wav': input_info,
                       'synthetic_input_preparation_seconds': round(preparation, 6)}
                try:
                    await handle.send_audio(data)
                    elapsed = time.perf_counter() - turn_started
                    users = [(msg, elapsed) for msg, elapsed in response_times if msg.role == 'user']
                    answers = [(msg, elapsed) for msg, elapsed in response_times if msg.role == 'model']
                    transcript = users[0][0].text if len(users) == 1 else ''
                    decision = match_personal_read(transcript)
                    answer = answers[-1][0] if answers else None
                    quality = bool(decision and decision['name'] == expected and answer and
                                   answer.meta.get('personal_read_shortcut') is True and marker in answer.text)
                    first_audio = audio_chunks[0]['at_seconds'] if audio_chunks else None
                    row.update(transcript=transcript, quality_pass=quality,
                               stt_seconds=round(users[0][1], 6) if users else None,
                               text_seconds=round(answers[-1][1], 6) if answers else None,
                               first_answer_wav_seconds=first_audio, complete_seconds=round(elapsed, 6),
                               audio_chunks=list(audio_chunks),
                               pass_threshold=quality and first_audio is not None and first_audio < 5)
                except Exception as exc:
                    users = [(msg, seconds) for msg, seconds in response_times if msg.role == 'user']
                    transcript = users[0][0].text if len(users) == 1 else ''
                    row.update(error=type(exc).__name__ + ': ' + str(exc), quality_pass=False,
                               transcript=transcript, matched_read=match_personal_read(transcript),
                               stt_seconds=round(users[0][1], 6) if users else None,
                               pass_threshold=False, complete_seconds=round(time.perf_counter()-turn_started, 6))
                rows.append(row)
                print(json.dumps(row, ensure_ascii=True), flush=True)
        return {'scope': 'Synthetic pre-recorded Piper WAV to real local Whisper/engine/App read/SQLite/Piper WAV; no GUI, LLM, microphone or speaker.',
                'real_stt': True, 'real_tts': True, 'real_llm': False, 'hardware_audio_tested': False,
                'startup_seconds': round(startup, 6), 'records_per_kind': 1,
                'stt_options': {'beam_size': beam_size, 'vad_filter': vad_filter,
                                'cpu_threads': cpu_threads, 'compute_type': 'int8'},
                'command_set': command_set, 'stt_model_path': str(stt_model),
                'tts_synthesis': provenance,
                'input_wav_sha256': input_hashes,
                'threshold_first_answer_wav_seconds': 5, 'llm_chat_calls': llm.chat.await_count,
                'pass': all(row['pass_threshold'] for row in rows) and llm.chat.await_count == 0,
                'rows': rows,
                'limits': ['Synthetic clean same-voice speech is not microphone/accent/noise accuracy.',
                           'WAV callback receipt does not mean speaker playback or GUI readiness.',
                           'Only CPython audit events guarded; native DLL networking not OS-sandboxed.']}
    finally:
        await engine.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stt-model', required=True, type=Path)
    parser.add_argument('--output', default='reports/speed/voice-personal-reads.json')
    parser.add_argument('--beam-size', type=int, choices=range(1, 11), default=5)
    parser.add_argument('--no-vad', action='store_true')
    parser.add_argument('--cpu-threads', type=int, choices=range(1, 9), default=2)
    parser.add_argument('--command-set', choices=('mostre', 'liste'), default='mostre')
    parser.add_argument('--input-dir', type=Path,
                        help='Reuse/save only four synthetic input-N.wav files for paired tests')
    args = parser.parse_args()
    model = args.stt_model.resolve()
    if not model.is_dir() or not (model / 'model.bin').is_file():
        parser.error('--stt-model must be an existing local faster-whisper snapshot with model.bin')
    input_dir = args.input_dir.resolve() if args.input_dir else None
    if input_dir is not None:
        allowed = (ROOT / 'reports' / 'speed').resolve()
        if not input_dir.is_relative_to(allowed):
            parser.error('--input-dir must be under reports/speed (synthetic test data only)')
        input_dir.mkdir(parents=True, exist_ok=True)
    sys.addaudithook(network_guard)
    result = {'pass': False, 'scope': 'Synthetic voice read benchmark; initialization failed'}
    with tempfile.TemporaryDirectory(prefix='jarvis-voice-speed-') as temporary:
        home = Path(temporary)
        env = {key: str(home) for key in ('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'JARVIS_DATA_DIR')}
        env.update(HF_HUB_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1', HF_HUB_DISABLE_IMPLICIT_TOKEN='1',
                   HF_TOKEN='', GOOGLE_APPLICATION_CREDENTIALS='', GEMINI_API_KEY='', VERTEX_API_KEY='')
        with patch.dict(os.environ, env), patch.object(Path, 'home', return_value=home):
            from tests.test_capability_tools import CapabilityRouteTests
            fixture = CapabilityRouteTests('test_actual_declarations_all_survive_host_64_tool_40000_char_budget')
            fixture.setUp()
            try:
                result = asyncio.run(measure(fixture, model, beam_size=args.beam_size,
                                             vad_filter=not args.no_vad, input_dir=input_dir,
                                             cpu_threads=args.cpu_threads, command_set=args.command_set))
            except Exception as exc:
                result['error'] = type(exc).__name__ + ': ' + str(exc)
            finally:
                fixture.doCleanups()
    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True), flush=True)
    return 0 if result['pass'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
