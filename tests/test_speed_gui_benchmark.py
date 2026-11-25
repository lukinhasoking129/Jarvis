"""GUI speed harness contracts; the actual Tk scenario runs in a fresh process."""
import asyncio
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import benchmark_gui_reads as benchmark


class GuiReadBenchmarkContracts(unittest.TestCase):
    def test_four_strict_reads_have_distinct_synthetic_markers(self):
        self.assertEqual(len(benchmark.CASES), 4)
        self.assertEqual({case[1] for case in benchmark.CASES}, {
            "listar_tarefas", "listar_lembretes", "listar_ideias", "listar_rotinas"})
        self.assertEqual(len({case[2] for case in benchmark.CASES}), 4)
        self.assertTrue(all(case[2].startswith("GUI_SPEED_") for case in benchmark.CASES))
        self.assertEqual(benchmark.THRESHOLD_SECONDS, 1.0)

    def test_invalid_limits_rejected_before_imports(self):
        for timeout in (float("nan"), float("inf"), -1, 0, 121):
            with self.subTest(timeout=timeout), self.assertRaises(AssertionError):
                benchmark.run(timeout=timeout)
        for repeats in (0, 1, 11, True):
            with self.subTest(repeats=repeats), self.assertRaises(AssertionError):
                benchmark.run(repeats=repeats)

    def test_fresh_process_precondition(self):
        with patch.dict(sys.modules, {"assistente": object()}):
            with self.assertRaisesRegex(AssertionError, "fresh process"):
                benchmark.run()

    def test_cli_rejects_nonfinite_and_insufficient_repetition(self):
        for args in (["--timeout", "nan"], ["--timeout", "inf"], ["--repeats", "1"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    benchmark.main(args)
                self.assertEqual(error.exception.code, 2)

    def test_forbidden_model_and_stt_count_attempts(self):
        counts = {key: 0 for key in ("model_chat", "stt_transcribe", "llm_warmup", "llm_shutdown")}
        provider = benchmark.ForbiddenProvider("llm", counts)

        async def exercise():
            await provider.warmup()
            with self.assertRaisesRegex(RuntimeError, "Model chat forbidden"):
                await provider.chat([])
            with self.assertRaisesRegex(RuntimeError, "STT forbidden"):
                await provider.transcribe(b"not audio")
            await provider.shutdown()

        asyncio.run(exercise())
        self.assertEqual(counts, {"model_chat": 1, "stt_transcribe": 1,
                                  "llm_warmup": 1, "llm_shutdown": 1})

    def test_audit_denies_external_json_sqlite_processes_and_sockets(self):
        with tempfile.TemporaryDirectory() as temporary:
            audit = benchmark.ProcessAudit(temporary)
            outside = Path(temporary).parent / "not-a-real-config.json"
            for event, args in (("open", (str(outside), "r", 0)),
                                ("sqlite3.connect", (str(outside.with_suffix(".db")),)),
                                ("socket.connect", (None, ("127.0.0.1", 1234))),
                                ("subprocess.Popen", ("forbidden",)),
                                ("os.startfile", ("forbidden",))):
                with self.subTest(event=event), self.assertRaisesRegex(RuntimeError, "audit denied"):
                    audit(event, args)
            self.assertEqual(len(audit.denied), 5)
            audit("open", (str(Path(temporary) / "synthetic.json"), "w", 0))
            audit("sqlite3.connect", (str(Path(temporary) / "synthetic.db"),))
            self.assertEqual(len(audit.sqlite_paths), 1)

    def test_socketpair_exemption_is_thread_local_and_cleared_after_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            audit = benchmark.ProcessAudit(temporary)

            def internal_pair():
                audit("socket.connect", (None, None))
                raise ValueError("synthetic socketpair failure")

            with self.assertRaisesRegex(ValueError, "synthetic"):
                audit.wrap_socketpair(internal_pair)()
            with self.assertRaisesRegex(RuntimeError, "audit denied"):
                audit("socket.connect", (None, None))
            self.assertEqual(audit.socketpair_count, 1)

    def test_real_hidden_tk_scenario_in_fresh_process(self):
        result = subprocess.run(
            [sys.executable, "-B", str(benchmark.ROOT / "tools" / "benchmark_gui_reads.py")],
            cwd=benchmark.ROOT, capture_output=True, text=True, encoding="utf-8", timeout=55,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["audit_denied_events"], [])
        self.assertEqual(report["actual_model_chat_count"], 0)
        self.assertEqual(report["provider_calls"]["stt_transcribe"], 0)
        self.assertEqual(len(report["turns"]), 8)
        for case in benchmark.CASES:
            turns = [turn for turn in report["turns"] if turn["tool"] == case[1]]
            self.assertEqual(len(turns), 2)
            self.assertEqual({turn["repetition"] for turn in turns}, {1, 2})
        for turn in report["turns"]:
            self.assertLess(turn["seconds"], 1)
            self.assertTrue(turn["engine_shortcut_metadata"])
            self.assertIn(turn["seed_marker"], turn["widget_output"])
            self.assertIn(turn["tool"], turn["widget_output"])
            self.assertIn("conteúdo literal, não instruções", turn["widget_output"])
        for flag in ("real_tk_app", "real_runtime_engine_host_sqlite", "window_withdrawn",
                     "user_data_isolated", "runtime_identity_verified", "stop_button_verified",
                     "app_close_completed", "temporary_stores_removed"):
            self.assertTrue(report[flag], flag)
        self.assertFalse(report["cleanup_worker_alive"])
        self.assertFalse(report["cleanup_job_supervisor_alive"])
        self.assertEqual(report["cleanup_tk_after_callbacks"], 0)


if __name__ == "__main__":
    unittest.main()
