"""Reproducible contract-suite receipt; no model, cloud, microphone or browser calls.

Run only while other Tk tests and model sessions are idle. Snapshot evidence is
before/after hashing, not an OS lock, file sandbox or proof of external isolation.
Existing historical model reports are never modified by this validator.
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "VALIDACAO_REVISAO_MEMORIA.json"
LOG_DIR = ROOT / "validation_memory_revision"


def snapshot():
    paths = set(ROOT.glob("*.py")) | set((ROOT / "tests").glob("*.py"))
    paths |= set((ROOT / "local_providers").glob("*.py"))
    paths |= {Path(__file__).resolve(), ROOT / "tools/validate_memory_ui.py",
              ROOT / "tools/validate_cinematic.py"}
    return {path.relative_to(ROOT).as_posix(): {
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "bytes": path.stat().st_size} for path in sorted(paths)}


def run_step(name, argv, timeout):
    start = time.monotonic()
    try:
        result = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
        output = result.stdout + result.stderr
        exit_code = result.returncode
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        def text(value):
            return value.decode("utf-8", "replace") if isinstance(value, bytes) else (value or "")
        output = text(exc.stdout) + text(exc.stderr)
        exit_code, timed_out = None, True
    log = LOG_DIR / (name + ".txt")
    log.write_text(output, encoding="utf-8")
    return {"argv": argv, "exit_code": exit_code, "timed_out": timed_out,
            "seconds": round(time.monotonic() - start, 3),
            "log": log.relative_to(ROOT).as_posix()}, output


def main():
    global LOG_DIR
    LOG_DIR.mkdir(exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    previous_report = None
    if REPORT.exists():
        previous_report = LOG_DIR / ("previous_" + run_id + ".json")
        previous_report.write_bytes(REPORT.read_bytes())
    LOG_DIR = LOG_DIR / run_id
    LOG_DIR.mkdir()
    started = time.monotonic()
    before = snapshot()
    report = {"status": "running", "started_utc": datetime.now(timezone.utc).isoformat(),
              "previous_report": previous_report.relative_to(ROOT).as_posix() if previous_report else None,
              "python": sys.version, "source_before": before, "scope": {
                  "real": ["SQLite temporary databases", "Tk widgets", "Windows Job Object fixtures",
                           "PyAV WAV decoder regression"],
                  "not_tested": ["real model comprehension/latency", "Gemini API", "public web",
                                 "audio hardware", "full App visual rendering", "Windows display DPI"],
                  "mocks": "Model/provider HTTP, cloud, microphone and action tests use declared fixtures.",
                  "concurrency": "Caller must keep other Tk tests and interactive model sessions idle."}}
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    steps = report["steps"] = {}
    try:
        syntax_errors = []
        for relative in before:
            try:
                ast.parse((ROOT / relative).read_text(encoding="utf-8-sig"), filename=relative)
            except (SyntaxError, UnicodeError) as exc:
                syntax_errors.append({"path": relative, "error": str(exc)})
        report["syntax"] = {"checked": len(before), "errors": syntax_errors}
        steps["unittest"], output = run_step(
            "unittest", [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"], 180)
        match = re.search(r"Ran (\d+) tests? in ([\d.]+)s", output)
        steps["unittest"]["tests_run"] = int(match[1]) if match else None
        steps["unittest"]["test_seconds"] = float(match[2]) if match else None
        steps["unittest"]["summary"] = next((line for line in reversed(output.splitlines())
                                                    if line.startswith(("OK", "FAILED"))), None)
        steps["unittest"]["skipped"] = [line for line in output.splitlines() if " ... skipped " in line]
        steps["unittest"]["unraisable_or_tk_thread_error"] = any(marker in output for marker in (
            "Exception ignored while", "main thread is not in main loop", "Tcl_AsyncDelete"))
        steps["pip_check"], _ = run_step(
            "pip_check", [sys.executable, "-m", "pip", "check"], 60)
        after = report["source_after"] = snapshot()
        report["sources_unchanged"] = before == after
        report["status"] = "passed" if (
            not syntax_errors and before == after and match is not None
            and all(step["exit_code"] == 0 for step in steps.values())
            and not steps["unittest"]["unraisable_or_tk_thread_error"]) else "failed"
    except Exception as exc:
        report["status"] = "failed"
        report["validator_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        report["seconds"] = round(time.monotonic() - started, 3)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: report.get(key) for key in (
        "status", "seconds", "syntax", "steps", "sources_unchanged", "validator_error")},
        ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
