"""Offline integration receipts for real Windows jobs and approved static recipes.

Only this validator's Python -c fixtures run. Known synthetic sources are
compiled in a snapshot; live checkout sources are only hashed/copied, never
imported or executed. Analysis CLI is trusted infrastructure; input is synthetic.
No GUI clicks, network, model, installation or unknown input execution is tested.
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
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis_workbench import AnalysisRequest
from app_panels import _project_manifest
from input_manifest import build_manifest
import job_supervisor as jobs
from job_supervisor import JobRecipe, JobSupervisor, TERMINAL_STATUSES


class ValidationFailure(AssertionError):
    pass


def require(condition, message):
    if not condition:
        raise ValidationFailure(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def serializable(value):
    if isinstance(value, Path):
        return str(value)
    raise TypeError(type(value).__name__)


def job_receipt(result):
    return asdict(result)


class ObservedJobs:
    """Condition-backed status waits, not periodic DSH or subprocess polling."""
    def __init__(self):
        self.condition = threading.Condition()
        self.transitions = []
        self.supervisor = None

    def event(self, result):
        with self.condition:
            self.transitions.append({"id": result.id, "status": result.status})
            self.condition.notify_all()

    def wait(self, identifier, statuses=TERMINAL_STATUSES, timeout=70):
        def ready():
            result = self.supervisor.get(identifier)
            return result is not None and result.status in statuses

        with self.condition:
            if not self.condition.wait_for(ready, timeout):
                raise ValidationFailure(f"Bounded status wait expired: {identifier}")
            return self.supervisor.get(identifier)


class Windows:
    def __init__(self):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.create_event = self.bind("CreateEventW", [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p], ctypes.c_void_p)
        self.open_process = self.bind("OpenProcess", [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong], ctypes.c_void_p)
        self.wait = self.bind("WaitForSingleObject", [ctypes.c_void_p, ctypes.c_ulong], ctypes.c_ulong)
        self.close = self.bind("CloseHandle", [ctypes.c_void_p], ctypes.c_int)
        self.is_in_job = self.bind("IsProcessInJob", [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)], ctypes.c_int)

    def bind(self, name, args, result):
        function = getattr(self.kernel, name)
        function.argtypes, function.restype = args, result
        return function


def run_validation(report):
    if os.name != "nt":
        report.update(status="unsupported", errors=["Requires real Windows Job Objects; no unconfined fallback."])
        return
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    require(python.is_absolute() and python.is_file(), "The approved .venv Python executable is required")
    require(Path(sys.executable).resolve() == python.resolve(), "Run this validator using the project .venv Python")
    script = ROOT / "analysis_workbench.py"
    require(script.is_absolute() and script.is_file(), "Analysis CLI is missing")
    report["runtime"] = {"platform": platform.platform(), "python": sys.version,
                         "executable": str(python), "analysis_cli": str(script)}
    report["checks"] = checks = {}
    report["limits_receipts"] = limits_receipts = []
    live = {}
    original_job = jobs._WindowsJob

    class ReceiptJob(original_job):
        def __init__(self, recipe, cwd, environment):
            super().__init__(recipe, cwd, environment)
            try:
                limits = jobs._EXTENDED_LIMITS()
                require(jobs._QueryJobInfo(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits), None), "Cannot query real job limits")
                cpu = jobs._CPU_RATE()
                require(jobs._QueryJobInfo(self.job, 15, ctypes.byref(cpu), ctypes.sizeof(cpu), None), "Cannot query real CPU hard cap")
                receipt = {"name": recipe.name, "pid": self.pid, "cwd": str(cwd),
                           "timeout_seconds": recipe.timeout_seconds,
                           "job_memory_limit_bytes": limits.JobMemoryLimit,
                           "limit_flags": limits.BasicLimitInformation.LimitFlags,
                           "priority_class": limits.BasicLimitInformation.PriorityClass,
                           "cpu_control_flags": cpu.ControlFlags, "cpu_rate": cpu.CpuRate,
                           "kill_on_job_close": bool(limits.BasicLimitInformation.LimitFlags & 0x2000)}
                require(limits.JobMemoryLimit == recipe.memory_mb * 1024 * 1024, "Real memory cap differs from recipe")
                require(cpu.ControlFlags == 5 and cpu.CpuRate == recipe.cpu_percent * 100, "Real CPU hard cap differs from recipe")
                require(receipt["kill_on_job_close"] and receipt["priority_class"] == 0x4000, "Real lifetime/priority flags missing")
                limits_receipts.append(receipt)
                live[self.pid] = self
            except BaseException:
                self.terminate()
                self.close()
                raise

    observer = ObservedJobs()
    windows = Windows()
    temp_path = None
    with tempfile.TemporaryDirectory(prefix="jarvis-validate-jobs-") as temporary, \
         patch.object(jobs, "_WindowsJob", ReceiptJob):
        temp_path = Path(temporary)
        source_root = temp_path / "synthetic"
        source_root.mkdir()
        marker = temp_path / "INPUT_MUST_NOT_EXECUTE.txt"
        source = ("from pathlib import Path\n"
                  f"Path({str(marker)!r}).write_text('INPUT EXECUTED', encoding='utf-8')\n"
                  "def greet(name: str) -> str:\n    return 'hello ' + name\n"
                  "if __name__ == '__main__':\n    print(greet('synthetic'))\n").encode("utf-8")
        (source_root / "main.py").write_bytes(source)
        original_hash = digest(source)
        shadow_marker = temp_path / "SHADOW_MUST_NOT_IMPORT.txt"
        shadow_code = ("from pathlib import Path\n"
                       f"Path({str(shadow_marker)!r}).write_text('SHADOW IMPORTED')\n"
                       "raise RuntimeError('synthetic shadow must not be imported')\n")
        shadow_names = ("input_manifest.py", "json.py", "pathlib.py", "ctypes.py", "pypdf.py")
        for name in shadow_names:
            (source_root / name).write_text(shadow_code, encoding="utf-8")
        (source_root / "document.pdf").write_bytes(b"%PDF-1.4\n%synthetic deliberately incomplete document\n%%EOF\n")
        manifest = build_manifest(source_root, ("main.py", *shadow_names, "document.pdf"))
        request = AnalysisRequest("code", ".", ("main.py",), "Identify imports, definitions and entry guard in this known synthetic source.")
        request_path = temp_path / "request-metadata.json"  # outside input root AND snapshot
        request_path.write_text(json.dumps(request.to_dict(), ensure_ascii=False), encoding="utf-8")
        require(not request_path.is_relative_to(source_root), "Request metadata must not be an analyzed input")

        with JobSupervisor(temp_path / "jobs", events=observer.event) as supervisor:
            observer.supervisor = supervisor
            recipe = JobRecipe("validate-static-analysis", python,
                ("-I", str(script), "--request", str(request_path), "--output", "result.json"),
                source_root, timeout_seconds=60, memory_mb=512, cpu_percent=25)
            result = observer.wait(supervisor.submit(recipe, trusted=True, manifest=manifest))
            require(result.status == "passed" and result.exitcode == 0, f"Analysis CLI failed: {result}")
            result_path = result.snapshot_dir / "result.json"
            raw = result_path.read_bytes()
            analysis = json.loads(raw)
            require(analysis["status"] == "success", f"Unexpected report status: {analysis['status']}")
            require(bool(analysis["evidence"]), "Analysis report has no evidence")
            require(all(item["file"] == "main.py" and item["sha256"] == original_hash for item in analysis["evidence"]), "Evidence provenance/hash differs from original")
            require(any(item["type"] == "python_entry" for item in analysis["evidence"]), "Synthetic entry guard was not reported")
            require((result.snapshot_dir / "main.py").read_bytes() == source, "Snapshot bytes differ")
            require((source_root / "main.py").read_bytes() == source, "Analysis changed original bytes")
            require(not marker.exists(), "Static analysis executed its input")
            require(not shadow_marker.exists(), "Analysis imported a snapshot shadow module")
            require(not (result.snapshot_dir / request_path.name).exists(), "Metadata was copied as input")
            checks["analysis_cli"] = {"passed": True, "job": job_receipt(result),
                "manifest_sha256": manifest.sha256, "source_sha256": original_hash,
                "report_sha256": digest(raw), "report_status": analysis["status"],
                "evidence_count": len(analysis["evidence"]),
                "evidence_types": sorted({item["type"] for item in analysis["evidence"]}),
                "all_evidence_hashes_match": True, "request_outside_snapshot": True,
                "input_executed": False, "original_bytes_unchanged": True,
                "summary": analysis["summary"], "analysis_limitations": analysis["limitations"]}

            checks["analysis_cli"]["isolated_mode"] = True
            checks["analysis_cli"]["snapshot_shadow_modules_not_imported"] = list(shadow_names)

            # Trigger the optional PDF import path with a known malformed PDF and
            # synthetic pypdf/stdlib shadows. It must reject/ignore cwd modules.
            pdf_request = AnalysisRequest("document", ".", ("document.pdf",), "Inspect the known incomplete PDF without importing input modules.")
            pdf_metadata = temp_path / "pdf-request-metadata.json"
            pdf_metadata.write_text(json.dumps(pdf_request.to_dict()), encoding="utf-8")
            pdf_recipe = JobRecipe("validate-analysis-import-isolation", python,
                ("-I", str(script), "--request", str(pdf_metadata), "--output", "pdf-result.json"),
                source_root, timeout_seconds=60, memory_mb=512, cpu_percent=25)
            pdf_result = observer.wait(supervisor.submit(pdf_recipe, trusted=True, manifest=manifest))
            pdf_analysis = json.loads((pdf_result.snapshot_dir / "pdf-result.json").read_bytes())
            require(pdf_result.status == "failed" and pdf_result.exitcode == 1, "Incomplete PDF unexpectedly succeeded")
            require(pdf_analysis["status"] in ("error", "unsupported"), "Incomplete PDF did not produce a bounded report")
            require(not shadow_marker.exists(), "PDF analysis imported a snapshot shadow module")
            checks["analysis_import_isolation"] = {"passed": True, "job": job_receipt(pdf_result),
                "expected_failure_for_incomplete_pdf": True, "analysis_status": pdf_analysis["status"],
                "isolated_mode": True, "snapshot_shadow_modules_not_imported": list(shadow_names)}

            # Use the same GUI selection and compile recipe against known local
            # first-party fixtures. The live checkout is still being edited by
            # other workers; verify a real manifest copy, not unstable originals.
            fixture_project = temp_path / "fixture-project"
            (fixture_project / "tests").mkdir(parents=True)
            (fixture_project / "local_providers").mkdir()
            fixture_sources = {"main.py": source,
                "tests/test_fixture.py": b"import unittest\nclass Example(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(2+2,4)\n",
                "local_providers/provider_fixture.py": b"def describe():\n    return 'synthetic local fixture'\n"}
            for name, data in fixture_sources.items():
                (fixture_project / name).write_bytes(data)
            fixture_manifest = _project_manifest(fixture_project)
            require({entry.relative_path for entry in fixture_manifest.entries} == set(fixture_sources),
                    "GUI selector missed known first-party fixture sources")
            build = JobRecipe("Compilar fontes Python", python, ("-m", "compileall", "-q", "."),
                              fixture_project, timeout_seconds=600, memory_mb=2048, cpu_percent=25)
            compiled = observer.wait(supervisor.submit(build, trusted=True, manifest=fixture_manifest), timeout=90)
            require(compiled.status == "passed" and compiled.exitcode == 0, f"GUI compile recipe failed: {compiled}")
            bytecode = list(compiled.snapshot_dir.rglob("*.pyc"))
            require(len(bytecode) == len(fixture_manifest.entries), "Known selected files did not produce bytecode")
            for entry in fixture_manifest.entries:
                require(fixture_manifest.read_file(entry) == fixture_sources[entry.relative_path], "Compile changed an original fixture")
                require((compiled.snapshot_dir / entry.relative_path).read_bytes() == fixture_sources[entry.relative_path], "Compile changed snapshot source bytes")
            require(not marker.exists(), "Compilation executed top-level fixture statements")
            checks["gui_compile_recipe"] = {"passed": True, "job": job_receipt(compiled),
                "selector": "app_panels._project_manifest(fixture_project)",
                "command": [str(python), "-m", "compileall", "-q", "."],
                "manifest_sha256": fixture_manifest.sha256, "selected_files": len(fixture_manifest.entries),
                "selected_bytes": fixture_manifest.total_bytes,
                "source_sha256": {entry.relative_path: entry.sha256 for entry in fixture_manifest.entries},
                "snapshot_bytecode_count": len(bytecode), "original_bytes_unchanged": True,
                "source_imported_or_executed": False, "input_scope": "known temporary first-party fixtures"}

            project_manifest = _project_manifest(ROOT)
            require(project_manifest.entries, "GUI project manifest selected no checkout sources")
            require(all(not entry.relative_path.startswith("tools/") for entry in project_manifest.entries),
                    "GUI checkout manifest unexpectedly selected tools")
            project_copy = project_manifest.copy_to_snapshot(temp_path / "checkout-manifest-copy")
            for entry in project_manifest.entries:
                data = (project_copy / entry.relative_path).read_bytes()
                require(len(data) == entry.size and digest(data) == entry.sha256, "Checkout snapshot differs from manifest bytes/hash")
            checks["checkout_gui_manifest_snapshot"] = {"passed": True,
                "selector": "app_panels._project_manifest(ROOT)", "manifest_sha256": project_manifest.sha256,
                "selected_files": len(project_manifest.entries), "selected_bytes": project_manifest.total_bytes,
                "source_sha256": {entry.relative_path: entry.sha256 for entry in project_manifest.entries},
                "all_snapshot_sizes_and_hashes_match": True, "tools_selected": False,
                "originals_compared_after_copy": False, "checkout_code_executed": False,
                "limitation": "Concurrent workers edit live checkout; no post-run immutability assertion or live-checkout compile claim."}

            env_source = ("import json,os,pathlib; print(json.dumps({'cloud_key_present':"
                "'JARVIS_VALIDATION_FAKE_CLOUD_KEY' in os.environ,'home':os.environ.get('HOME'),"
                "'appdata':os.environ.get('APPDATA'),'pythonpath_present':'PYTHONPATH' in os.environ,"
                "'keys':sorted(os.environ)}))")
            with patch.dict(os.environ, {"JARVIS_VALIDATION_FAKE_CLOUD_KEY": "synthetic", "PYTHONPATH": "synthetic"}):
                env_result = observer.wait(supervisor.submit(JobRecipe("validate-minimal-environment", python,
                    ("-I", "-c", env_source), fixture_project, timeout_seconds=60, memory_mb=512), trusted=True))
            require(env_result.status == "passed", f"Environment fixture failed: {env_result}")
            environment = json.loads(env_result.log_path.read_text(encoding="utf-8"))
            require(not environment["cloud_key_present"] and not environment["pythonpath_present"], "Environment inherited injected variables")
            require(Path(environment["home"]).is_relative_to(env_result.snapshot_dir.parent), "Real HOME was inherited")
            require(Path(environment["appdata"]).is_relative_to(env_result.snapshot_dir.parent), "Real APPDATA was inherited")
            checks["minimal_environment"] = {"passed": True, "job": job_receipt(env_result),
                "fake_cloud_key_removed": True, "pythonpath_removed": True,
                "temporary_home_and_appdata": True, "environment_key_names": environment["keys"]}

            # A named local Win32 event signals readiness; no periodic marker
            # polling is needed. All three processes are our Python -c fixture.
            event_name = "Local\\JarvisValidate-" + uuid.uuid4().hex
            event = windows.create_event(None, True, False, event_name)
            require(bool(event), "Cannot create local readiness event")
            handles = []
            try:
                grandchild = "import time; time.sleep(60)"
                child = ("import ctypes,json,os,pathlib,subprocess,sys,time;"
                    f"p=subprocess.Popen([sys.executable,'-I','-c',{grandchild!r}]);"
                    "pathlib.Path(os.environ['JARVIS_ARTIFACT_DIR'],'tree.json').write_text("
                    "json.dumps({'child':os.getpid(),'grandchild':p.pid}));"
                    "k=ctypes.WinDLL('kernel32',use_last_error=True);"
                    "k.OpenEventW.argtypes=[ctypes.c_ulong,ctypes.c_int,ctypes.c_wchar_p];"
                    "k.OpenEventW.restype=ctypes.c_void_p;k.SetEvent.argtypes=[ctypes.c_void_p];"
                    "k.CloseHandle.argtypes=[ctypes.c_void_p];"
                    f"h=k.OpenEventW(2,False,{event_name!r});assert h;assert k.SetEvent(h);k.CloseHandle(h);time.sleep(60)")
                parent = f"import subprocess,sys,time;subprocess.Popen([sys.executable,'-I','-c',{child!r}]);time.sleep(60)"
                tree_id = supervisor.submit(JobRecipe("validate-cancel-process-tree", python,
                    ("-I", "-c", parent), fixture_project, timeout_seconds=60, memory_mb=512), trusted=True)
                running = observer.wait(tree_id, {"running", *TERMINAL_STATUSES}, timeout=10)
                require(running.status == "running", f"Tree fixture did not start: {running}")
                require(windows.wait(event, 5000) == 0, "Child/grandchild readiness event timed out")
                child_ids = json.loads((running.artifact_dir / "tree.json").read_text())
                pids = [running.pid, child_ids["child"], child_ids["grandchild"]]
                for pid in pids:
                    handle = windows.open_process(0x100000 | 0x1000, False, pid)
                    require(bool(handle), "Cannot open fixture process handle")
                    handles.append(handle)
                    require(windows.wait(handle, 0) == 258, "Fixture process is not alive before cancellation")
                    membership = ctypes.c_int()
                    require(windows.is_in_job(handle, live[running.pid].job, ctypes.byref(membership)) and membership.value,
                            "Fixture descendant is outside the exact supervised Job Object")
                before = time.monotonic()
                acknowledged = supervisor.prepare_interaction(timeout=2)
                elapsed = time.monotonic() - before
                require(acknowledged and elapsed <= 2, "prepare_interaction did not acknowledge cleanup within 2 seconds")
                cancelled = observer.wait(tree_id, timeout=3)
                require(cancelled.status == "cancelled", f"Unexpected tree cancellation status: {cancelled}")
                require(all(windows.wait(handle, 0) == 0 for handle in handles), "A root/child/grandchild process handle is still unsignalled")
                checks["conversation_priority_tree_cancel"] = {"passed": True, "job": job_receipt(cancelled),
                    "fixture_pids": pids, "all_members_of_exact_job": True,
                    "prepare_interaction_acknowledged": acknowledged, "acknowledgement_seconds": elapsed,
                    "all_three_process_handles_signalled": True,
                    "readiness": "local named Win32 event, bounded wait"}
            finally:
                for handle in handles:
                    windows.close(handle)
                windows.close(event)
            require(supervisor.prepare_interaction(timeout=2), "Supervisor is not idle before close")
        require(not supervisor._thread.is_alive(), "Supervisor management thread survived close")
        report["cleanup"] = {"supervisor_thread_stopped": True, "all_jobs_terminal": all(
            result.status in TERMINAL_STATUSES for result in supervisor.list_jobs()),
            "temporary_paths_removed": False}
        report["status_transitions"] = observer.transitions
    report["cleanup"]["temporary_paths_removed"] = not temp_path.exists()
    require(report["cleanup"]["temporary_paths_removed"], "Temporary validation files survived cleanup")
    report["status"] = "passed"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "VALIDACAO_TAREFAS.json")
    args = parser.parse_args(argv)
    report = {"schema_version": 1, "started_at_utc": datetime.now(timezone.utc).isoformat(),
              "status": "failed", "errors": [], "limitations": [
                  "Windows Job Object is NOT a sandbox: trusted code can still access network and user files.",
                  "No network, model, installer, actual GUI click or unknown input execution was exercised.",
                  "GUI compilation selector/command were exercised headlessly against known synthetic first-party fixtures; visual UI and human approval flow were not simulated.",
                  "Live checkout sources were only manifest-selected and hash-verified in a copy, not compiled/executed, because other workers were editing concurrently.",
                  "Compilation checks Python syntax only, not imports, dependencies or application behavior.",
                  "CPU/memory/priority/lifetime limits were queried from real Job Objects; no memory exhaustion or CPU benchmark was attempted.",
                  "Artifact/log ceilings are monitored limits, not Windows filesystem quotas.",
                  "Manifest stat/hash checks detect changes but do not provide hostile-writer TOCTOU isolation.",
                  "Temporary snapshot/artifact paths in receipts are intentionally removed after validation.",
              ]}
    started = time.monotonic()
    try:
        run_validation(report)
    except Exception as exc:
        report["errors"].append(f"{type(exc).__name__}: {exc}")
        report["traceback"] = traceback.format_exc()
    report["elapsed_seconds"] = time.monotonic() - started
    report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=serializable) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "checks": list(report.get("checks", {})),
                      "limits_receipts": len(report.get("limits_receipts", [])),
                      "errors": report["errors"], "elapsed_seconds": report["elapsed_seconds"],
                      "report": str(args.output.resolve())}, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
