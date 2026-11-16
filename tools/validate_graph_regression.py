"""Frozen-source full regression for the graph and silent notices increment."""
from pathlib import Path
import ast
import hashlib
import json
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'validation_graph_notices'
REPORT = ROOT / 'VALIDACAO_TEIA_REGRESSAO.json'


def sources():
    paths = list(ROOT.glob('*.py')) + list((ROOT / 'local_providers').glob('*.py'))
    paths += list((ROOT / 'tests').glob('test_*.py'))
    paths += [ROOT / name for name in ('central_web.js', 'central_web.html', 'central_web.css', 'native_wrapper.py')]
    paths += list((ROOT / 'native_hud').glob('*.cjs'))
    return sorted(set(paths))


def hashes(paths):
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def main():
    OUT.mkdir(exist_ok=True)
    paths = sources()
    before = hashes(paths)
    start = time.monotonic()
    report = {'status': 'FAILED', 'scope': 'Full unittest discovery; real Tk/tempSQLite and mocked inference/audio/network boundaries, not model/hardware validation.', 'sources_before': before}
    try:
        for path in paths:
            if path.suffix == '.py':
                ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
        report['python_ast_files'] = sum(path.suffix == '.py' for path in paths)
        log = OUT / 'regression_unittest.log'
        with log.open('w', encoding='utf-8') as stream:
            run = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests'], cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT, timeout=1200)
        report['python_exit_code'] = run.returncode
        report['test_log'] = str(log.relative_to(ROOT))
        lines = log.read_text(encoding='utf-8').splitlines()
        report['unittest_summary'] = [line for line in lines if line.startswith(('Ran ', 'OK', 'FAILED'))]
        if run.returncode != 0:
            raise RuntimeError('Full unittest suite failed; inspect recorded log')
        report['status'] = 'PASS'
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        raise
    finally:
        report['sources_after'] = hashes(paths)
        report['sources_unchanged'] = before == report['sources_after']
        if not report['sources_unchanged']:
            report['status'] = 'FAILED'
        report['seconds'] = round(time.monotonic() - start, 3)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({k: report[k] for k in ('status', 'seconds', 'sources_unchanged', 'python_exit_code', 'unittest_summary', 'error') if k in report}))
    if report['status'] != 'PASS':
        raise SystemExit(1)


if __name__ == '__main__':
    main()
