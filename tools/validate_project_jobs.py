r"""Receipts for the TWO fixed, approved first-party Jarvis GUI recipes.

PREPARED ONLY: run after the parent freezes sources and finishes model work:
    .venv\Scripts\python.exe tools\validate_project_jobs.py \
        --run-approved --sources-frozen --models-idle

No application object is initialized here. The only child commands are the GUI's
unittest discovery and compileall recipes, in separate manifest snapshots. There
is no retry, arbitrary command option, installation, model or network request in
this helper. Approved tests do execute trusted first-party code; Job Objects are
NOT a sandbox and do not forbid its network/filesystem access. Operator assertions
about source freeze/model idleness are recorded, not independently proven.
"""
from __future__ import annotations

import argparse
import ctypes
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve(strict=True).parents[1]
REPORT = ROOT / "VALIDACAO_PROJETO_JOBS.json"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Importing the dialog definitions does not instantiate Tk, App or a model.
from app_panels import _project_manifest
from input_manifest import InputManifest, _no_links
import job_supervisor as jobs
from job_supervisor import JobRecipe, JobSupervisor, TERMINAL_STATUSES


LIMITATIONS = [
    "Windows Job Objects are NOT a sandbox: approved tests retain the user's network/filesystem access.",
    "Only two fixed GUI recipes are submitted, sequentially, without retry or arbitrary arguments.",
    "Unittest executes approved first-party tests (including mocks, Windows jobs and synthetic Tk); it is not a production/hardware/model/network validation.",
    "This helper performs no model inference, external network request, dependency installation or application initialization.",
    "Operator assertions of frozen sources and idle models are prerequisites, not independent process/lock verification.",
    "Only the GUI's fixed explicit first-party Python selection is read (including any exact approved helper dependency); credentials, model files and user data are not selected.",
    "Observed artifact/log ceilings are monitors, not Windows filesystem quotas; external filesystem writes are not accounted for.",
    "Manifest stat/hash checks detect changes but cannot isolate a hostile concurrent writer (TOCTOU).",
    "Compileall checks syntax/bytecode generation, not imports, dependencies or application correctness.",
    "Temporary job snapshots/artifacts are removed after receipts are captured; logs and hashes are preserved in this report.",
]


def now():
    return datetime.now(timezone.utc).isoformat()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def json_default(value):
    if isinstance(value, Path):
        return str(value)
    raise TypeError(type(value).__name__)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def entry_receipts(manifest):
    return [asdict(entry) for entry in manifest.entries]


def manifest_receipt(manifest):
    return {"sha256": manifest.sha256, "files_count": len(manifest.entries),
            "total_bytes": manifest.total_bytes, "entries": entry_receipts(manifest)}


def source_state(expected, label):
    """Re-select only the GUI's explicit patterns; detect additions/deletions too."""
    try:
        current = _project_manifest(ROOT)
        return {"label": label, "sha256": current.sha256,
                "files_count": len(current.entries), "total_bytes": current.total_bytes,
                "matches_frozen_manifest": current.sha256 == expected.sha256,
                "entries": entry_receipts(current), "error": ""}
    except Exception as exc:
        return {"label": label, "matches_frozen_manifest": False,
                "error": f"{type(exc).__name__}: {exc}"}


def snapshot_state(expected, snapshot):
    """Re-read ONLY approved entries through the manifest stat/hash safeguards."""
    result = {"all_sizes_and_hashes_match": False, "entries": [], "errors": []}
    if snapshot is None:
        result["errors"].append("No snapshot was created")
        return result
    try:
        copied = InputManifest(snapshot, expected.entries)
        for entry in expected.entries:
            try:
                data = copied.read_file(entry)
                result["entries"].append({"relative_path": entry.relative_path,
                    "size": len(data), "sha256": sha256(data), "matches": True})
            except Exception as exc:
                result["entries"].append({"relative_path": entry.relative_path, "matches": False})
                result["errors"].append(f"{entry.relative_path}: {type(exc).__name__}: {exc}")
        result["all_sizes_and_hashes_match"] = not result["errors"]
    except Exception as exc:
        result["errors"].append(f"{type(exc).__name__}: {exc}")
    return result


def output_state(result, manifest):
    receipt = {"log_limit_bytes": jobs.LOG_LIMIT_BYTES,
               "artifact_monitor_limit_bytes": jobs.ARTIFACT_LIMIT_BYTES,
               "errors": []}
    try:
        require(result.log_path is not None, "No job output log was created")
        _no_links(result.log_path)
        info = result.log_path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Output log is not a regular, single-link file")
        require(info.st_size <= jobs.LOG_LIMIT_BYTES, "Output log exceeded its 1 MB limit")
        with result.log_path.open("rb") as handle:
            data = handle.read(jobs.LOG_LIMIT_BYTES + 1)
        require(len(data) <= jobs.LOG_LIMIT_BYTES, "Output log grew beyond its 1 MB limit")
        text = data.decode("utf-8", errors="replace")
        receipt.update(log_bytes=len(data), log_sha256=sha256(data), log_text=text,
                       log_decode="UTF-8 with replacement on invalid bytes", log_within_limit=True,
                       unittest_summary_lines=[line for line in text.splitlines()
                           if line.startswith(("Ran ", "OK", "FAILED (", "FAILED", "FAIL:", "ERROR:"))])
        runtime = result.log_path.parent
        _no_links(runtime)
        tree_bytes = jobs._tree_bytes(runtime)
        generated = max(0, tree_bytes - manifest.total_bytes - len(data))
        receipt.update(runtime_tree_bytes=tree_bytes, approved_input_bytes=manifest.total_bytes,
                       generated_bytes_observed=generated,
                       generated_within_monitored_limit=generated <= jobs.ARTIFACT_LIMIT_BYTES,
                       generated_accounting="runtime bytes minus approved input bytes minus combined output log")
    except Exception as exc:
        receipt["errors"].append(f"{type(exc).__name__}: {exc}")
    return receipt


class StatusObserver:
    def __init__(self):
        self.condition = threading.Condition()
        self.supervisor = None
        self.transitions = []

    def event(self, result):
        with self.condition:
            self.transitions.append({"id": result.id, "status": result.status,
                                     "observed_at_utc": now()})
            self.condition.notify_all()

    def wait_terminal(self, identifier, timeout):
        def finished():
            result = self.supervisor.get(identifier)
            return result is not None and result.status in TERMINAL_STATUSES

        with self.condition:
            if not self.condition.wait_for(finished, timeout):
                self.supervisor.cancel(identifier)
                raise RuntimeError("Supervisor did not return a terminal result within the bounded wait; no retry")
            return self.supervisor.get(identifier)


def run(report):
    require(os.name == "nt", "Real Windows Job Objects required; no unconfined fallback")
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    require(python.is_absolute() and python.is_file(), "Approved project .venv Python executable missing")
    require(Path(sys.executable).resolve(strict=True) == python.resolve(strict=True),
            "Run using the project .venv Python executable")
    report["runtime"] = {"platform": platform.platform(), "python": sys.version,
                         "executable": str(python), "project_root": str(ROOT)}
    manifest = _project_manifest(ROOT)
    require(manifest.entries, "GUI manifest selected no first-party Python sources")
    report["manifest_before"] = manifest_receipt(manifest)
    report["manifest_selector"] = "app_panels._project_manifest(ROOT), unchanged GUI policy; exact entries listed in manifest_before"
    report["jobs"] = []
    report["kernel_limit_receipts"] = []
    observer = StatusObserver()
    original_windows_job = jobs._WindowsJob

    class ReceiptJob(original_windows_job):
        def __init__(self, recipe, cwd, environment):
            super().__init__(recipe, cwd, environment)
            try:
                memory = jobs._EXTENDED_LIMITS()
                cpu = jobs._CPU_RATE()
                require(jobs._QueryJobInfo(self.job, 9, ctypes.byref(memory), ctypes.sizeof(memory), None),
                        "Could not query actual Windows extended Job limits")
                require(jobs._QueryJobInfo(self.job, 15, ctypes.byref(cpu), ctypes.sizeof(cpu), None),
                        "Could not query actual Windows Job CPU hard cap")
                flags = memory.BasicLimitInformation.LimitFlags
                receipt = {"name": recipe.name, "pid": self.pid, "cwd": str(cwd),
                    "configured_timeout_seconds": recipe.timeout_seconds,
                    "job_memory_limit_bytes": memory.JobMemoryLimit,
                    "limit_flags": flags, "priority_class": memory.BasicLimitInformation.PriorityClass,
                    "cpu_control_flags": cpu.ControlFlags, "cpu_rate": cpu.CpuRate,
                    "kill_on_job_close": bool(flags & 0x2000)}
                report["kernel_limit_receipts"].append(receipt)
                require(memory.JobMemoryLimit == 2048 * 1024 * 1024,
                        "Actual Windows Job memory cap differs from 2048 MiB")
                require(flags & 0x2220 == 0x2220 and receipt["priority_class"] == 0x4000,
                        "Actual Job lifetime/memory/below-normal priority flags differ from approval")
                require(cpu.ControlFlags == 5 and cpu.CpuRate == 2500,
                        "Actual CPU hard cap differs from 25% (2500)")
            except BaseException:
                try:
                    self.terminate()
                finally:
                    self.close()
                raise

    fixed_recipes = (
        JobRecipe("Testes do Jarvis", python, ("-m", "unittest", "discover", "-s", "tests", "-v"),
                  ROOT, timeout_seconds=300, memory_mb=2048, cpu_percent=25),
        JobRecipe("Compilar fontes Python", python, ("-m", "compileall", "-q", "."),
                  ROOT, timeout_seconds=600, memory_mb=2048, cpu_percent=25),
    )
    temporary_path = None
    supervisor = None
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-validate-project-jobs-") as temporary, \
             patch.object(jobs, "_WindowsJob", ReceiptJob):
            temporary_path = Path(temporary)
            with JobSupervisor(temporary_path / "jobs", events=observer.event) as supervisor:
                observer.supervisor = supervisor
                for recipe in fixed_recipes:
                    before = source_state(manifest, f"before {recipe.name}")
                    report.setdefault("source_checkpoints", []).append(before)
                    require(before["matches_frozen_manifest"],
                            "First-party source selection/content changed before recipe; remaining recipe not submitted")
                    record = {"name": recipe.name, "command": [str(recipe.executable), *recipe.args],
                        "timeout_seconds": recipe.timeout_seconds, "memory_mb": recipe.memory_mb,
                        "cpu_percent": recipe.cpu_percent, "trusted": True,
                        "approval_basis": "Existing human-approved first-party plan, reaffirmed by operator CLI assertions",
                        "snapshot_cwd": True, "attempt": 1, "retry": False}
                    report["jobs"].append(record)
                    identifier = supervisor.submit(recipe, trusted=True, manifest=manifest)
                    record["id"] = identifier
                    result = observer.wait_terminal(identifier, recipe.timeout_seconds + 20)
                    record["result"] = asdict(result)
                    cleanup_start = time.monotonic()
                    idle = supervisor.prepare_interaction(timeout=2)
                    record["cleanup_acknowledged"] = idle
                    record["cleanup_acknowledgement_seconds"] = time.monotonic() - cleanup_start
                    record["snapshot_sources_after"] = snapshot_state(manifest, result.snapshot_dir)
                    record["output"] = output_state(result, manifest)
                    after = source_state(manifest, f"after {recipe.name}")
                    report["source_checkpoints"].append(after)
                    record["original_sources_unchanged"] = after["matches_frozen_manifest"]
                    record["passed"] = (result.status == "passed" and result.exitcode == 0 and idle
                        and record["snapshot_sources_after"]["all_sizes_and_hashes_match"]
                        and after["matches_frozen_manifest"] and not record["output"]["errors"]
                        and record["output"].get("log_within_limit", False)
                        and record["output"].get("generated_within_monitored_limit", False))
                    if not record["passed"]:
                        report["errors"].append(f"{recipe.name}: status={result.status}, exitcode={result.exitcode}, error={result.error!r}; inspect recipe receipts")
                    require(idle, "Process-tree cleanup not acknowledged; no further recipe is safe")
                    require(after["matches_frozen_manifest"], "Source freeze changed; remaining recipe not submitted")
                report["cleanup"] = {"all_jobs_terminal": all(
                    item.status in TERMINAL_STATUSES for item in supervisor.list_jobs())}
            report["cleanup"]["supervisor_thread_stopped"] = not supervisor._thread.is_alive()
            require(report["cleanup"]["supervisor_thread_stopped"], "Supervisor thread survived close")
    finally:
        report["status_transitions"] = observer.transitions
        report["manifest_after"] = source_state(manifest, "final")
        report.setdefault("cleanup", {})["temporary_paths_removed"] = (
            temporary_path is None or not temporary_path.exists())
        if supervisor is not None:
            report["cleanup"]["supervisor_thread_stopped"] = not supervisor._thread.is_alive()
    require(report["cleanup"]["temporary_paths_removed"], "Temporary job files survived cleanup")
    require(report["manifest_after"]["matches_frozen_manifest"], "Final original source manifest differs")
    require(len(report["jobs"]) == 2, "Both fixed GUI recipes were not attempted")
    require(all(record.get("passed", False) for record in report["jobs"]), "One or both real project recipes failed")
    require(len(report["kernel_limit_receipts"]) == 2, "Both Jobs did not produce actual kernel resource receipts")
    report["status"] = "passed"


def previous_report():
    """Read the exact existing deliverable before replacing it, never links."""
    if not REPORT.exists():
        return None
    require(REPORT.parent.resolve(strict=True) == ROOT, "Unexpected report directory")
    _no_links(REPORT)
    info = REPORT.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Refusing nonregular/linked existing report")
    # Two 1 MB logs can expand when control characters are JSON-escaped.
    require(info.st_size <= 20_000_000, "Existing report exceeds bounded read")
    with REPORT.open("rb") as handle:
        data = handle.read(20_000_001)
    require(len(data) <= 20_000_000, "Existing report grew beyond bounded read")
    parsed = json.loads(data)
    require(isinstance(parsed, dict), "Existing report is not a JSON object")
    return {"sha256": sha256(data), "status": parsed.get("status"),
            "finished_at_utc": parsed.get("finished_at_utc"),
            "note": "Existing receipt was read before replacement; no previous logs/source data copied"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-approved", action="store_true", help="Run ONLY the two approved fixed first-party GUI recipes")
    parser.add_argument("--sources-frozen", action="store_true", help="Operator asserts all source workers are finished/frozen")
    parser.add_argument("--models-idle", action="store_true", help="Operator asserts model work is finished and no model run competes")
    args = parser.parse_args(argv)
    if not args.run_approved:
        print("Prepared, NOT RUN. Parent must freeze sources/finish model work, then pass --run-approved --sources-frozen --models-idle.")
        return 0
    if not (args.sources_frozen and args.models_idle):
        parser.error("Execution requires BOTH --sources-frozen and --models-idle; no jobs submitted")
    # Refuse before launching anything if an existing receipt is unsafe/unreadable.
    previous = previous_report()
    report = {"schema_version": 1, "validator": "validate_project_jobs",
              "status": "failed", "started_at_utc": now(), "errors": [],
              "operator_assertions": {"existing_human_approved_first_party_plan": True,
                  "sources_frozen": True, "models_idle": True},
              "execution_policy": {"fixed_recipes": 2, "maximum_submissions": 2,
                  "sequential": True, "retries": 0, "shell": False,
                  "arbitrary_commands": False, "model_requests_by_helper": False,
                  "network_requests_by_helper": False},
              "limitations": LIMITATIONS, "previous_report": previous}
    started = time.monotonic()
    try:
        run(report)
    except Exception as exc:
        report["errors"].append(f"{type(exc).__name__}: {exc}")
        report["traceback"] = traceback.format_exc()
    report["elapsed_seconds"] = time.monotonic() - started
    report["finished_at_utc"] = now()
    # The fixed output was read/validated above. No user-supplied output path.
    _no_links(ROOT)
    if REPORT.exists():
        _no_links(REPORT)
        info = REPORT.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Refusing replaced/linked report")
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=json_default) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "jobs_attempted": len(report.get("jobs", [])),
        "kernel_limit_receipts": len(report.get("kernel_limit_receipts", [])),
        "elapsed_seconds": report["elapsed_seconds"], "errors": report["errors"],
        "report": str(REPORT)}, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
