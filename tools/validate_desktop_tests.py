"""Serial desktop regression receipt, without overwriting memory/model history.

Keep other Tk validators idle. Uses the existing syntax/unittest/pip-check runner,
with separate reports and an expanded snapshot for this design revision.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import validate_memory_revision as runner

original_snapshot = runner.snapshot


def desktop_snapshot():
    import hashlib
    result = original_snapshot()
    for relative in ('tools/validate_desktop_design.py', 'tools/validate_desktop_tests.py'):
        path = ROOT / relative
        result[relative] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                            'bytes': path.stat().st_size}
    return dict(sorted(result.items()))


if __name__ == '__main__':
    runner.REPORT = ROOT / 'VALIDACAO_DESIGN_TESTES.json'
    runner.LOG_DIR = ROOT / 'validation_desktop_tests'
    runner.snapshot = desktop_snapshot
    raise SystemExit(runner.main())
