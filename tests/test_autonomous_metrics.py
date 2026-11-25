"""Metadata-only App events remain usable by the memory dialog summary."""
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from autonomous_metrics import AutonomousMetric, MetricsLogger, generate_daily_summary
from assistente import App


class AutonomousMetricsTests(unittest.TestCase):
    def test_real_app_metadata_events_count_commits_not_historical_approvals(self):
        with tempfile.TemporaryDirectory() as directory:
            logger = MetricsLogger(Path(directory))
            app = App.__new__(App)
            app._pipeline_tools_policy = {"autonomous": True}
            app._local_assistant = SimpleNamespace(session_id="test-session", turn_id="1")
            try:
                with patch("assistente.get_metrics_logger", return_value=logger):
                    for status in ("approved", "unchanged", "pending", "failed"):
                        app._record_pipeline_metric(
                            "tool_call", tool_name="propor_aprendizado", status=status,
                            approved=status in ("approved", "unchanged"), success=status != "failed",
                            evidence="PRIVATE-CONTENT", user_prompt="PRIVATE-CONTENT",
                            tool_args={"conteudo": "PRIVATE-CONTENT"})
                    for success in (True, False):
                        app._record_pipeline_metric("tool_call", tool_name="pesquisar_web",
                                                    success=success, latency_ms=20)
                    app._record_pipeline_metric("loop_guardian_block", reason="tool_repetition")
            finally:
                logger.close()
            summary = generate_daily_summary(Path(directory), datetime.now().date().isoformat())
            self.assertEqual(summary["total_events"], 7)
            self.assertEqual(summary["learning"]["auto_approved"], 1)
            self.assertEqual(summary["web_search"]["total"], 2)
            self.assertEqual(summary["web_search"]["success_rate"], 50.0)
            self.assertEqual(summary["loop_guardian"]["reasons"], {"tool_repetition": 1})
            self.assertEqual(summary["tool_calls"]["total"], 6)
            for path in Path(directory).glob("*.jsonl"):
                content = path.read_text(encoding="utf-8")
                self.assertNotIn("PRIVATE-CONTENT", content)
                for line in content.splitlines():
                    row = json.loads(line)
                    self.assertIsNone(row["user_prompt"])
                    self.assertIsNone(row["tool_args"])
                    self.assertIsNone(row["evidence_text"])

    def test_rotation_and_writes_share_lock_and_legacy_events_still_count(self):
        with tempfile.TemporaryDirectory() as directory:
            logger = MetricsLogger(Path(directory))
            rotate = logger._rotate_if_needed
            observed = []

            def checked_rotate():
                observed.append(logger._lock.locked())
                rotate()

            try:
                with patch.object(logger, "_rotate_if_needed", side_effect=checked_rotate):
                    metric = AutonomousMetric(
                        event_id="legacy", timestamp=datetime.now().isoformat(),
                        session_id="s", turn_id="t", event_type="learning_auto_approve",
                        memory_kind="projeto", evidence_length=10, auto_approved=True)
                    logger.log(metric)
                self.assertEqual(observed, [True])
                self.assertIsNone(asdict(metric)["evidence_text"])
            finally:
                logger.close()
            summary = generate_daily_summary(Path(directory), datetime.now().date().isoformat())
            self.assertEqual(summary["learning"]["auto_approved"], 1)
            self.assertEqual(summary["learning"]["by_kind"], {"projeto": 1})


if __name__ == "__main__":
    unittest.main()
