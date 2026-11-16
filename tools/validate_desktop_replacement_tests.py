"""Focused regression receipt for actual web-first desktop entry points."""
import hashlib
from pathlib import Path
import validate_self_evolution as validator

ROOT = Path(__file__).resolve().parents[1]
validator.REPORT = ROOT / 'VALIDACAO_SUBSTITUICAO_TESTES.json'
validator.MODULES = [
    'tests.test_desktop_replacement', 'tests.test_web_layout_modes',
    'tests.test_central_web_host', 'tests.test_central_web_server',
    'tests.test_native_wrapper', 'tests.test_settings_ui',
    'tests.test_cinematic_ui', 'tests.test_advanced_app_startup',
    'tests.test_central_audio_signals', 'tests.test_selected_speech_routes',
]


def snapshot():
    paths = (list(ROOT.glob('*.py')) + list((ROOT / 'tests').glob('*.py'))
             + [Path(__file__), ROOT / 'tools' / 'validate_self_evolution.py'])
    return {str(p.relative_to(ROOT)).replace('\\', '/'):
            hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(set(paths))}


validator.snapshot = snapshot
if __name__ == '__main__':
    raise SystemExit(validator.main())
