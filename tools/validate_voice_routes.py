"""Explicit OmniVoice routes and latency regressions; no live inference/audio."""
import hashlib
from pathlib import Path
import validate_self_evolution as validator

ROOT = Path(__file__).resolve().parents[1]
validator.REPORT = ROOT / 'VALIDACAO_VOZ_ROTAS.json'
validator.MODULES = [
    'tests.test_selected_speech', 'tests.test_selected_speech_routes',
    'tests.test_live_external_voice', 'tests.test_live_audio', 'tests.test_live_policy',
    'tests.test_local_language_latency', 'tests.test_local_pipeline',
    'tests.test_pipeline_limits', 'tests.test_engine_continuity',
    'tests.test_local_runtime', 'tests.test_tts_voicestudio',
    'tests.test_voicestudio_host', 'tests.test_voicestudio_ui',
    'tests.test_advanced_app_startup', 'tests.test_advanced_voice_routes',
    'tests.test_device_audio', 'tests.test_central_audio_signals',
    'tests.test_voice_policy', 'tests.test_voice_integration',
    'tests.test_piper_flow', 'tests.test_speech_flow', 'tests.test_speech_delivery',
    'tests.test_evolution_prompts',
]


def snapshot():
    paths = (list(ROOT.glob('*.py')) + list((ROOT/'tests').glob('*.py'))
             + list((ROOT/'local_providers').glob('*.py'))
             + [Path(__file__), ROOT/'tools'/'validate_self_evolution.py'])
    return {str(p.relative_to(ROOT)).replace('\\', '/'):
            hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(set(paths))}


validator.snapshot = snapshot
if __name__ == '__main__':
    raise SystemExit(validator.main())
