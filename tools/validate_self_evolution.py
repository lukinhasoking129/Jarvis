"""Serial self-evolution regression receipt; no real LLM/cloud/audio account calls.

Focused suites, not a global Jarvis success claim. Sources must remain frozen.
"""
from __future__ import annotations
import ast
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / 'VALIDACAO_AUTOEVOLUCAO.json'
MODULES = [
    'tests.test_evolution_store', 'tests.test_evolution_host', 'tests.test_evolution_ui',
    'tests.test_advanced_app_startup', 'tests.test_app_advanced', 'tests.test_skill_plugins',
    'tests.test_capability_tools', 'tests.test_advanced_tools', 'tests.test_runtime_identity',
    'tests.test_session_policy', 'tests.test_memory_route_contracts',
    'tests.test_central_web_host', 'tests.test_central_web_server',
]


def snapshot():
    paths = list(ROOT.glob('*.py')) + list((ROOT/'tests').glob('*.py')) + [Path(__file__)]
    return {str(p.relative_to(ROOT)).replace('\\', '/'): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(paths)}


def main():
    start = time.monotonic()
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    folder = ROOT / 'validation_self_evolution' / stamp
    folder.mkdir(parents=True, exist_ok=True)
    before = snapshot()
    report = {'status': 'running', 'sources_before': before, 'suites': MODULES,
              'scope': 'Focused contracts, real temporary SQLite/Tk; mocked transports/consent/audio. No LLM inference, Gemini, user data or hardware validation.'}
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    errors = []
    for relative in before:
        try:
            ast.parse((ROOT/relative).read_text(encoding='utf-8-sig'), filename=relative)
        except Exception as exc:
            errors.append({'source': relative, 'error': str(exc)})
    report['syntax'] = {'checked': len(before), 'errors': errors}
    try:
        run = subprocess.run([sys.executable, '-B', '-X', 'faulthandler', '-m', 'unittest', *MODULES, '-v'],
                             cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300)
        output = run.stdout + run.stderr
        (folder/'tests.txt').write_text(output, encoding='utf-8')
        match = re.search(r'Ran (\d+) tests? in ([\d.]+)s', output)
        unsafe = any(s in output for s in ('Exception ignored while', 'main thread is not in main loop', 'Tcl_AsyncDelete'))
        report['tests'] = {'exit_code': run.returncode, 'count': int(match[1]) if match else None,
                           'seconds': float(match[2]) if match else None,
                           'summary': next((s for s in reversed(output.splitlines()) if s.startswith(('OK', 'FAILED'))), None),
                           'tk_or_unraisable_error': unsafe, 'log': str((folder/'tests.txt').relative_to(ROOT))}
        report['sources_after'] = snapshot()
        report['sources_unchanged'] = before == report['sources_after']
        report['status'] = 'passed' if run.returncode == 0 and match and not unsafe and not errors and report['sources_unchanged'] else 'failed'
    except Exception as exc:
        report['status'] = 'failed'
        report['validator_error'] = type(exc).__name__ + ': ' + str(exc)
    report['seconds'] = round(time.monotonic()-start, 3)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if not k.startswith('sources_')}, ensure_ascii=False, indent=2))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
