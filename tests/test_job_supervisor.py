"""Real Windows Job Objects; exclusively synthetic python -c fixtures.

No repository application code, network, model, installer or arbitrary shell runs.
"""
import ctypes
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import job_supervisor as jobs
from input_manifest import build_manifest
from job_supervisor import JobRecipe, JobSupervisor, TERMINAL_STATUSES


class RecipeTests(unittest.TestCase):
    def test_defaults_and_validation(self):
        recipe = JobRecipe("test", Path(sys.executable), (), Path.cwd())
        self.assertEqual((recipe.timeout_seconds, recipe.memory_mb, recipe.cpu_percent), (300, 2048, 25))
        for changes in [{"executable": "python.exe"}, {"args": ["-c", "pass"]},
                        {"args": ("nul\0",)}, {"timeout_seconds": 601},
                        {"timeout_seconds": float("nan")}, {"memory_mb": 2049},
                        {"cpu_percent": 26}]:
            with self.subTest(changes=changes):
                params = dict(name="fixture", executable=Path(sys.executable), args=(), cwd=Path.cwd())
                params.update(changes)
                self.assertRaises(ValueError, JobRecipe, **params)
        if os.name == "nt":
            shell = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
            self.assertRaises(ValueError, JobRecipe, "shell", shell, (), Path.cwd())

    def test_missing_during_monitor_ignored_but_other_errors_fail_closed(self):
        root = Path("synthetic-monitor-root")
        walked = [(str(root), [], ["transient.pyc.123", "retained.bin"])]
        retained = SimpleNamespace(st_mode=0o100600, st_size=7, st_file_attributes=0)
        with patch.object(jobs.os, "walk", return_value=walked), \
             patch.object(Path, "lstat", side_effect=[FileNotFoundError("atomic rename"), retained]):
            self.assertEqual(jobs._tree_bytes(root), 7)
        for failure in (PermissionError("denied"), OSError("unexpected filesystem failure")):
            with self.subTest(failure=type(failure).__name__), \
                 patch.object(jobs.os, "walk", return_value=walked), \
                 patch.object(Path, "lstat", side_effect=failure):
                with self.assertRaises(type(failure)):
                    jobs._tree_bytes(root)
        symlink = SimpleNamespace(st_mode=0o120777, st_size=7, st_file_attributes=0x400)
        with patch.object(jobs.os, "walk", return_value=walked), \
             patch.object(Path, "lstat", return_value=symlink):
            with self.assertRaisesRegex(OSError, "link/reparse"):
                jobs._tree_bytes(root)

    def test_untrusted_is_blocked_without_process_creation(self):
        with tempfile.TemporaryDirectory() as temp, JobSupervisor(temp) as supervisor:
            with patch.object(jobs, "_WindowsJob", side_effect=AssertionError("must not launch")):
                identifier = supervisor.submit(JobRecipe("blocked", Path(sys.executable), ("-c", "pass"), Path(temp)))
                self.assertEqual(supervisor.get(identifier).status, "blocked")
                self.assertFalse(supervisor.cancel(identifier))
                self.assertTrue(supervisor.prepare_interaction())

    def test_retains_only_twenty_results_and_refuses_submit_after_close(self):
        with tempfile.TemporaryDirectory() as temp:
            supervisor = JobSupervisor(temp)
            recipe = JobRecipe("blocked", Path(sys.executable), (), Path(temp))
            identifiers = [supervisor.submit(recipe) for _ in range(25)]
            self.assertEqual(len(supervisor.list_jobs()), 20)
            self.assertIsNone(supervisor.get(identifiers[0]))
            supervisor.close()
            self.assertRaises(RuntimeError, supervisor.submit, recipe)


@unittest.skipUnless(os.name == "nt", "Windows Job Objects only (no fallback)")
class WindowsJobTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        self.supervisor = JobSupervisor(self.root / "jobs")
        self.addCleanup(self.supervisor.close)

    def recipe(self, source="pass", **kwargs):
        return JobRecipe("synthetic", Path(sys.executable), ("-c", source), self.work, **kwargs)

    def wait(self, identifier, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.supervisor.get(identifier)
            if result.status in TERMINAL_STATUSES:
                return result
            time.sleep(0.02)
        self.fail(f"Job did not finish: {self.supervisor.get(identifier)}")

    def running(self, identifier):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.supervisor.get(identifier)
            if result.status == "running":
                return result
            if result.status in TERMINAL_STATUSES:
                self.fail(f"Did not start: {result}")
            time.sleep(0.01)
        self.fail("Job did not start")

    def test_real_limits_priority_and_suspended_assignment(self):
        runtime = self.root / "direct"
        runtime.mkdir()
        snapshot, artifacts = runtime / "snapshot", runtime / "artifacts"
        snapshot.mkdir()
        artifacts.mkdir()
        environment = jobs._environment(runtime, snapshot, artifacts)
        process = jobs._WindowsJob(self.recipe("import time; time.sleep(30)"), self.work, environment)
        self.addCleanup(process.close)
        try:
            limits = jobs._EXTENDED_LIMITS()
            self.assertTrue(jobs._QueryJobInfo(process.job, 9, ctypes.byref(limits), ctypes.sizeof(limits), None))
            self.assertEqual(limits.JobMemoryLimit, 2048 * 1024 * 1024)
            self.assertEqual(limits.BasicLimitInformation.LimitFlags & 0x2220, 0x2220)
            self.assertEqual(limits.BasicLimitInformation.PriorityClass, 0x4000)
            cpu = jobs._CPU_RATE()
            self.assertTrue(jobs._QueryJobInfo(process.job, 15, ctypes.byref(cpu), ctypes.sizeof(cpu), None))
            self.assertEqual((cpu.ControlFlags, cpu.CpuRate), (5, 2500))
        finally:
            process.terminate()

    def test_assign_failure_never_resumes_unconfined_process(self):
        marker = self.work / "must-not-exist.txt"
        source = f"from pathlib import Path; Path({str(marker)!r}).write_text('BAD')"
        with patch.object(jobs, "_AssignJob", return_value=False), \
             patch.object(jobs, "_ResumeThread", wraps=jobs._ResumeThread) as resume:
            result = self.wait(self.supervisor.submit(self.recipe(source), trusted=True))
            self.assertEqual(result.status, "failed")
            self.assertIn("AssignProcessToJobObject", result.error)
            resume.assert_not_called()
        self.assertFalse(marker.exists())

    def test_pass_fail_output_environment_and_snapshot(self):
        (self.work / "input.txt").write_text("approved", encoding="utf-8")
        (self.work / "not-selected.txt").write_text("not copied")
        manifest = build_manifest(self.work, ["input.txt"])
        source = ("import os,json,pathlib; "
                  "print(json.dumps({'input':pathlib.Path('input.txt').read_text(),"
                  "'unselected':pathlib.Path('not-selected.txt').exists(),"
                  "'cwd':os.getcwd(),'home':os.environ.get('HOME'),"
                  "'secret':os.environ.get('SYNTHETIC_CLOUD_API_KEY'),"
                  "'pythonpath':os.environ.get('PYTHONPATH')})); "
                  "pathlib.Path(os.environ['JARVIS_ARTIFACT_DIR'],'result.txt').write_text('ok')")
        with patch.dict(os.environ, {"SYNTHETIC_CLOUD_API_KEY": "fake", "PYTHONPATH": "fake"}):
            result = self.wait(self.supervisor.submit(self.recipe(source), trusted=True, manifest=manifest))
        self.assertEqual(result.status, "passed", result.error)
        self.assertEqual(result.exitcode, 0)
        self.assertGreater(result.seconds, 0)
        self.assertEqual(result.manifest_hash, manifest.sha256)
        self.assertEqual(len(result.sha256), 64)
        output = json.loads(result.log_path.read_text(encoding="utf-8"))
        self.assertEqual(output["input"], "approved")
        self.assertFalse(output["unselected"])
        self.assertEqual(Path(output["cwd"]), result.snapshot_dir)
        self.assertTrue(Path(output["home"]).is_relative_to(result.snapshot_dir.parent))
        self.assertIsNone(output["secret"])
        self.assertIsNone(output["pythonpath"])
        self.assertEqual((result.artifact_dir / "result.txt").read_text(), "ok")
        failed = self.wait(self.supervisor.submit(self.recipe("raise SystemExit(7)"), trusted=True))
        self.assertEqual((failed.status, failed.exitcode), ("failed", 7))

    def test_modified_manifest_fails_before_process_creation(self):
        (self.work / "input.txt").write_text("approved")
        manifest = build_manifest(self.work, ["input.txt"])
        (self.work / "input.txt").write_text("tampered")
        with patch.object(jobs, "_WindowsJob", side_effect=AssertionError("must not execute")):
            result = self.wait(self.supervisor.submit(self.recipe(), trusted=True, manifest=manifest))
        self.assertEqual(result.status, "failed")
        self.assertIn("ManifestError", result.error)

    def test_single_runner_four_queued_and_cancel_pending(self):
        first = self.supervisor.submit(self.recipe("import time;time.sleep(30)"), trusted=True)
        self.running(first)
        queued = [self.supervisor.submit(self.recipe(), trusted=True) for _ in range(4)]
        self.assertEqual(sum(x.status == "running" for x in self.supervisor.list_jobs()), 1)
        self.assertRaises(RuntimeError, self.supervisor.submit, self.recipe(), trusted=True)
        self.assertTrue(self.supervisor.cancel(queued[0]))
        self.assertEqual(self.supervisor.get(queued[0]).status, "cancelled")
        self.assertTrue(self.supervisor.prepare_interaction(timeout=2))
        self.assertEqual(self.wait(first).status, "cancelled")
        self.assertTrue(all(self.supervisor.get(x).status == "cancelled" for x in queued))

    def test_log_and_artifact_monitor(self):
        log = self.wait(self.supervisor.submit(self.recipe("import sys;sys.stdout.write('x'*1100000);sys.stdout.flush()"), trusted=True))
        self.assertEqual(log.status, "failed", log)
        self.assertIn("stdout/stderr", log.error)
        self.assertLessEqual(log.log_path.stat().st_size, jobs.LOG_LIMIT_BYTES)
        source = ("import os,pathlib,time;pathlib.Path(os.environ['JARVIS_ARTIFACT_DIR'],'large.bin')"
                  ".write_bytes(b'x'*22000000);time.sleep(3)")
        artifacts = self.wait(self.supervisor.submit(self.recipe(source), trusted=True))
        self.assertEqual(artifacts.status, "failed", artifacts)
        self.assertIn("Artifacts", artifacts.error)

    @staticmethod
    def alive(pid):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel.OpenProcess
        open_process.argtypes, open_process.restype = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong], ctypes.c_void_p
        close_handle = kernel.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        wait = kernel.WaitForSingleObject
        wait.argtypes, wait.restype = [ctypes.c_void_p, ctypes.c_ulong], ctypes.c_ulong
        handle = open_process(0x100000, False, pid)
        if not handle:
            return False
        try:
            return wait(handle, 0) == 258
        finally:
            close_handle(handle)

    def tree(self, timeout_seconds=30):
        grandchild = "import time;time.sleep(30)"
        child = ("import os,subprocess,sys,time,pathlib; "
                 f"p=subprocess.Popen([sys.executable,'-c',{grandchild!r}]); "
                 "pathlib.Path(os.environ['JARVIS_ARTIFACT_DIR'],'tree.txt').write_text(str(os.getpid())+','+str(p.pid));time.sleep(30)")
        parent = f"import subprocess,sys,time;subprocess.Popen([sys.executable,'-c',{child!r}]);time.sleep(30)"
        identifier = self.supervisor.submit(self.recipe(parent, timeout_seconds=timeout_seconds), trusted=True)
        running = self.running(identifier)
        marker = running.artifact_dir / "tree.txt"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if marker.exists() and "," in marker.read_text():
                pids = [running.pid, *map(int, marker.read_text().split(","))]
                self.assertTrue(all(self.alive(pid) for pid in pids))
                return identifier, pids
            time.sleep(0.01)
        self.fail("Synthetic child/grandchild did not start")

    def test_real_child_and_grandchild_killed_on_cancel_timeout_and_close(self):
        for action in ["cancel", "timeout", "close"]:
            with self.subTest(action=action):
                identifier, pids = self.tree(timeout_seconds=2 if action == "timeout" else 30)
                if action == "cancel":
                    self.assertTrue(self.supervisor.prepare_interaction(timeout=2))
                elif action == "close":
                    self.supervisor.close()
                result = self.wait(identifier)
                self.assertEqual(result.status, "timeout" if action == "timeout" else "cancelled", result.error)
                self.assertFalse(any(self.alive(pid) for pid in pids), pids)

    def test_closing_job_handle_itself_kills_tree(self):
        runtime = self.root / "kill-close"
        runtime.mkdir()
        snapshot, artifacts = runtime / "snapshot", runtime / "artifacts"
        snapshot.mkdir()
        artifacts.mkdir()
        child = "import time;time.sleep(30)"
        source = ("import subprocess,sys,os,pathlib,time;"
                  f"p=subprocess.Popen([sys.executable,'-c',{child!r}]);"
                  "pathlib.Path(os.environ['JARVIS_ARTIFACT_DIR'],'pid.txt').write_text(str(p.pid));time.sleep(30)")
        process = jobs._WindowsJob(self.recipe(source), self.work, jobs._environment(runtime, snapshot, artifacts))
        self.addCleanup(process.close)
        marker = artifacts / "pid.txt"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if marker.exists() and marker.read_text().strip():
                break
            time.sleep(0.01)
        self.assertTrue(marker.exists())
        pids = [process.pid, int(marker.read_text())]
        process.close()  # no explicit TerminateJobObject: proves KILL_ON_JOB_CLOSE
        deadline = time.monotonic() + 2
        while any(self.alive(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(any(self.alive(pid) for pid in pids))

    def test_cleanup_acknowledgement_failure_blocks_inference_and_new_jobs(self):
        original = jobs._WindowsJob.terminate

        def fail_acknowledgement(process):
            original(process)  # actually clean fixture; simulate failed OS acknowledgement
            raise OSError("synthetic missing acknowledgement")

        with patch.object(jobs._WindowsJob, "terminate", fail_acknowledgement):
            result = self.wait(self.supervisor.submit(self.recipe(), trusted=True))
        self.assertEqual(result.status, "failed")
        self.assertIn("cleanup failed", result.error)
        self.assertFalse(self.supervisor.prepare_interaction(timeout=2))
        self.assertRaises(RuntimeError, self.supervisor.submit, self.recipe(), trusted=True)

    def test_callback_failure_does_not_kill_supervision_and_retention_deletes_verified_paths(self):
        self.supervisor._events = lambda result: (_ for _ in ()).throw(RuntimeError("bad GUI"))
        with patch.object(jobs, "RETENTION_RESULTS", 1):
            first = self.wait(self.supervisor.submit(self.recipe(), trusted=True))
            second = self.wait(self.supervisor.submit(self.recipe(), trusted=True))
            self.assertEqual(second.status, "passed", second.error)
            deadline = time.monotonic() + 1
            while first.snapshot_dir.parent.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertFalse(first.snapshot_dir.parent.exists())
            self.assertTrue(second.snapshot_dir.parent.exists())


if __name__ == "__main__":
    unittest.main()
