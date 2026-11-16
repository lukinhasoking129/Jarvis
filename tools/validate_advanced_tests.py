"""Serial advanced-feature contract suite; no real accounts/models/audio proof.
Keep all source/test writers and other Tk validators idle while running.
"""
from pathlib import Path
import hashlib
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import validate_memory_revision as runner

original_snapshot = runner.snapshot
original_step = runner.run_step


def advanced_snapshot():
    result = original_snapshot()
    path = Path(__file__).resolve()
    result[path.relative_to(ROOT).as_posix()] = {
        'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'bytes': path.stat().st_size}
    return dict(sorted(result.items()))


def advanced_step(name, argv, timeout):
    return original_step(name, argv, 600 if name == 'unittest' else timeout)


if __name__ == '__main__':
    runner.REPORT = ROOT / 'VALIDACAO_RECURSOS_AVANCADOS.json'
    runner.LOG_DIR = ROOT / 'validation_advanced_tests'
    runner.snapshot = advanced_snapshot
    runner.run_step = advanced_step
    raise SystemExit(runner.main())
