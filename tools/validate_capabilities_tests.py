"""Serial capability regression receipt. Does not run real OAuth/models/renderers.

Use only while other Tk validators are idle. Historical reports stay unchanged.
"""
from pathlib import Path
import hashlib
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import validate_memory_revision as runner

original_snapshot = runner.snapshot


def capability_snapshot():
    result = original_snapshot()
    for relative in ('tools/validate_capabilities_tests.py',):
        path = ROOT / relative
        result[relative] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                            'bytes': path.stat().st_size}
    return dict(sorted(result.items()))


if __name__ == '__main__':
    runner.REPORT = ROOT / 'VALIDACAO_CAPACIDADES_TESTES.json'
    runner.LOG_DIR = ROOT / 'validation_capabilities_tests'
    runner.snapshot = capability_snapshot
    raise SystemExit(runner.main())
