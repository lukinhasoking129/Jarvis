"""Night-study host tests with synthetic core/provider; no Tk, files or network."""
from copy import deepcopy
import datetime as dt
from pathlib import Path
import queue
import sys
import threading
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


CONFIG = {
    "enabled": True, "start": "22:00", "end": "06:00", "max_minutes": 30,
    "max_documents": 8, "max_proposals": 4, "max_session_chars": 12000,
}


class FakeStudy:
    def __init__(self, db_path=None, *, knowledge=None, learning=None, config_path=None, config=None):
        self.config = SimpleNamespace(**dict(CONFIG, **(config or {})))
        self.latest_result = {"summary": "synthetic summary"}
        self.receipts = []
        self.run_calls = []
        self.closed = False
        self.in_window = Mock(return_value=True)
        self.run = AsyncMock(return_value={
            "status": "completed", "session_id": "fake-session",
            "documents": 1, "proposals": 1,
        })

    def latest(self):
        return dict(self.latest_result)

    def drain_events(self):
        receipts, self.receipts = self.receipts, []
        return receipts

    def close(self):
        self.closed = True


class FakeStudyConfig:
    @classmethod
    def from_mapping(cls, values):
        return SimpleNamespace(**dict(CONFIG, **(values or {})))


# The core may be delivered independently.  Supply only its import contract so
# this file tests the host, never a real database, model, provider or scheduler.
core_stub = ModuleType("night_study")
core_stub.NightStudy = FakeStudy
core_stub.StudyConfig = FakeStudyConfig
sys.modules.setdefault("night_study", core_stub)

import night_study_host as host


class FakeProvider:
    instances = []

    def __init__(self, config):
        self.config = deepcopy(config)
        self.complete = AsyncMock(return_value="synthetic model response")
        self.shutdown = AsyncMock()
        self.instances.append(self)

    @classmethod
    def reset(cls):
        cls.instances.clear()


class ControlledThread:
    """Thread double for refusal/join paths; no worker body is ever started."""
    instances = []

    def __init__(self, *, target, args=(), daemon=None, name=None):
        self.target, self.args = target, args
        self.daemon, self.name = daemon, name
        self.alive = False
        self.start_calls = 0
        self.join_calls = []
        self.instances.append(self)

    def start(self):
        self.start_calls += 1
        self.alive = True

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        self.join_calls.append(timeout)

    @classmethod
    def reset(cls):
        cls.instances.clear()


class NightStudyHostTests(unittest.TestCase):
    def setUp(self):
        ControlledThread.reset()
        FakeProvider.reset()
        self.app = SimpleNamespace(
            data_dir=Path("synthetic-night-study"), knowledge=object(), learning=object(),
            closed=False, busy=False, _pipeline_running=False, _pipeline_working=False,
            live_active=False, recording=False, request_inflight=False,
            creative_tasks=SimpleNamespace(status=lambda: {"active": False, "pending": 0}),
            specialist_agents=SimpleNamespace(status=lambda: {"active": False, "pending": 0}),
            events=queue.Queue(), root=SimpleNamespace(after=Mock(return_value="after-id")),
            _night_tick=Mock(), _completion_notice=Mock(), append=Mock(),
        )
        self.study = FakeStudy()
        with patch.object(host, "NightStudy", return_value=self.study) as study_class:
            host.initialize(self.app)
        study_class.assert_called_once_with(
            self.app.data_dir / "estudo_noturno.sqlite3", knowledge=self.app.knowledge,
            learning=self.app.learning,
            config_path=self.app.data_dir / "estudo_noturno.json")
        self.profile = {
            "base_url": "http://127.0.0.1:11434", "model": "synthetic",
            "native_api": True, "keep_alive": "24h", "num_ctx": 4096,
            "num_thread": 4, "max_tokens": 256, "temperature": 0.8,
        }
        self.runtime = self.enterContext(patch.object(
            host, "runtime_llm_config", return_value=("llm:ollama", dict(self.profile))))
        self.threads = patch.object(host.threading, "Thread", ControlledThread)
        self.thread_patcher = self.enterContext(self.threads)
        self.addCleanup(self._release_real_worker)

    def _release_real_worker(self):
        stop = getattr(self.app, "_night_stop", None)
        if stop is not None:
            stop.set()
        thread = getattr(self.app, "_night_thread", None)
        if isinstance(thread, ControlledThread):
            thread.alive = False
        elif isinstance(thread, threading.Thread) and thread is not threading.current_thread():
            thread.join(3)
            if thread.is_alive():
                raise AssertionError("synthetic night-study worker did not finish")

    def provider_config(self, **changes):
        self.runtime.return_value = ("llm:ollama", dict(self.profile, **changes))
        return host._provider_config(self.app)

    def test_only_native_ollama_without_cloud_is_accepted(self):
        for provider, config in (
            ("llm:openai", dict(self.profile)),
            ("llm:ollama", dict(self.profile, native_api=False)),
            ("llm:ollama", dict(self.profile, native_api=1)),
            ("llm:ollama", dict(self.profile, allow_cloud=True)),
        ):
            with self.subTest(provider=provider, config=config):
                self.runtime.return_value = (provider, config)
                with self.assertRaises(ValueError):
                    host._provider_config(self.app)
        resolved = self.provider_config()
        self.runtime.assert_called_with(self.app, autonomous=False)
        self.assertNotIn("allow_cloud", resolved)

    def test_provider_profile_is_unloaded_and_bounded_without_mutating_source(self):
        original = dict(self.profile, num_ctx=8192, num_thread=16, max_tokens=1024)
        self.runtime.return_value = ("llm:ollama", original)
        resolved = host._provider_config(self.app)
        self.assertEqual(resolved["keep_alive"], 0)
        self.assertEqual(resolved["num_ctx"], 4096)
        self.assertEqual(resolved["num_thread"], 4)
        self.assertEqual(resolved["max_tokens"], 256)
        self.assertEqual(resolved["temperature"], 0.1)
        self.assertEqual(original["keep_alive"], "24h")
        self.assertEqual(original["num_ctx"], 8192)
        self.assertEqual(original["num_thread"], 16)
        self.assertEqual(original["max_tokens"], 1024)
        self.assertEqual(original["temperature"], 0.8)

    def test_provider_smaller_native_limits_are_preserved(self):
        resolved = self.provider_config(num_ctx=1024, num_thread=2, max_tokens=64)
        self.assertEqual((resolved["num_ctx"], resolved["num_thread"], resolved["max_tokens"]),
                         (1024, 2, 64))

    def test_contention_refuses_start_before_provider_or_thread(self):
        flags = ("busy", "_pipeline_running", "_pipeline_working", "live_active",
                 "recording", "request_inflight")
        for flag in flags:
            with self.subTest(flag=flag):
                setattr(self.app, flag, True)
                started, message = host.start(self.app, manual=True)
                setattr(self.app, flag, False)
                self.assertFalse(started)
                self.assertIn("ocioso", message)
        for service_name in ("creative_tasks", "specialist_agents"):
            for field in ("active", "pending"):
                with self.subTest(service=service_name, field=field):
                    service = getattr(self.app, service_name)
                    service.status = Mock(return_value={field: True})
                    started, _ = host.start(self.app, manual=True)
                    self.assertFalse(started)
        self.app.creative_tasks.status = Mock(side_effect=RuntimeError("synthetic"))
        started, _ = host.start(self.app, manual=True)
        self.assertFalse(started)
        self.runtime.assert_not_called()
        self.assertEqual(ControlledThread.instances, [])

    def test_scheduled_start_requires_opt_in_and_closed_app_never_starts(self):
        self.study.config.enabled = False
        started, _ = host.start(self.app)
        self.assertFalse(started)
        started, _ = host.start(self.app, manual="yes")
        self.assertFalse(started)
        self.app.closed = True
        started, _ = host.start(self.app, manual=True)
        self.assertFalse(started)
        self.runtime.assert_not_called()
        self.assertEqual(ControlledThread.instances, [])

    def test_duplicate_start_has_exactly_one_worker(self):
        first, _ = host.start(self.app, manual=True)
        second, message = host.start(self.app)
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertIn("Já existe", message)
        self.assertEqual(len(ControlledThread.instances), 1)
        worker = ControlledThread.instances[0]
        self.assertEqual(worker.start_calls, 1)
        self.assertEqual(worker.name, "jarvis-night-study")
        self.assertTrue(worker.daemon)
        self.runtime.assert_called_once()

    def test_start_configures_provider_correctly(self):
        """Verify host start configures provider with correct bounded settings."""
        started, _ = host.start(self.app, manual=True)
        self.assertTrue(started)

        # Verify provider was created with correct config via _provider_config
        resolved = self.provider_config()
        self.assertEqual(resolved["keep_alive"], 0)
        self.assertEqual(resolved["num_ctx"], 4096)
        self.assertEqual(resolved["num_thread"], 4)
        self.assertEqual(resolved["max_tokens"], 256)
        self.assertEqual(resolved["temperature"], 0.1)

        # Worker thread created
        self.assertEqual(len(ControlledThread.instances), 1)
        worker = ControlledThread.instances[0]
        self.assertEqual(worker.name, "jarvis-night-study")
        self.assertTrue(worker.daemon)
        self.assertEqual(worker.start_calls, 1)

        # Cleanup
        self._release_real_worker()

    def test_failed_fake_provider_still_unloads_and_reports_plain_failure(self):
        self.study.run = AsyncMock(side_effect=RuntimeError("synthetic failure"))
        with patch("local_providers.llm_openai.OllamaLLM", FakeProvider):
            host._worker(self.app, self.provider_config())
        model = FakeProvider.instances[0]
        model.shutdown.assert_awaited_once()
        kind, result = self.app.events.get_nowait()
        self.assertEqual(kind, "night_study")
        self.assertEqual(result, {"status": "failed", "error": "RuntimeError: synthetic failure",
                                  "documents": 0, "proposals": 0})
        self.assertIsNone(self.app._night_deadline)

    def test_stop_is_cooperative_and_close_joins_then_closes_core(self):
        host.start(self.app, manual=True)
        worker = ControlledThread.instances[0]
        stop_event = self.app._night_stop
        started, message = host.stop(self.app)
        self.assertTrue(started)
        self.assertIn("geração atual", message)
        self.assertTrue(stop_event.is_set())
        worker.alive = False
        host.close(self.app)
        self.assertEqual(worker.join_calls, [5])
        self.assertTrue(self.study.closed)
        self.assertTrue(host.stop(self.app)[0])
        self.assertIn("Nenhum", host.stop(self.app)[1])

    def test_close_timeout_raises_and_does_not_close_core(self):
        host.start(self.app, manual=True)
        worker = ControlledThread.instances[0]
        with self.assertRaisesRegex(RuntimeError, "não confirmou encerramento"):
            host.close(self.app)
        self.assertEqual(worker.join_calls, [5])
        self.assertFalse(self.study.closed)
        self.assertTrue(self.app._night_stop.is_set())

    def test_close_called_from_worker_does_not_join_itself(self):
        current = threading.current_thread()
        self.app._night_thread = current
        with patch.object(host.threading, "current_thread", return_value=current), \
                patch.object(current, "join", side_effect=AssertionError("must not self-join")):
            host.close(self.app)
        self.assertTrue(self.study.closed)

    def test_drain_emits_completion_and_failure_notices_and_appends(self):
        self.study.receipts = [
            {"session_id": "one", "status": "completed", "message": "finished"},
            {"session_id": "two", "status": "cancelled", "message": "stopped"},
        ]
        host.drain(self.app)
        self.assertEqual(self.app._completion_notice.call_args_list[0].args,
                         ("night:one", "Estudo noturno concluído; revise as propostas"))
        self.assertTrue(self.app._completion_notice.call_args_list[0].kwargs["success"])
        self.assertEqual(self.app._completion_notice.call_args_list[1].args,
                         ("night:two", "Estudo noturno interrompido"))
        self.assertFalse(self.app._completion_notice.call_args_list[1].kwargs["success"])
        self.assertEqual([call.args for call in self.app.append.call_args_list],
                         [("Estudo noturno", "finished"), ("Estudo noturno", "stopped")])
        self.assertEqual(self.study.receipts, [])

    def test_tick_does_not_start_outside_window_and_still_reschedules(self):
        self.study.in_window.return_value = False
        host.tick(self.app)
        self.assertEqual(ControlledThread.instances, [])
        self.runtime.assert_not_called()
        self.app.root.after.assert_called_once_with(30000, self.app._night_tick)
        self.assertEqual(self.app._night_next_tick, "after-id")

    def test_tick_never_starts_or_reschedules_when_closed(self):
        self.app.closed = True
        host.tick(self.app)
        self.study.in_window.assert_not_called()
        self.app.root.after.assert_not_called()
        self.assertEqual(ControlledThread.instances, [])

    def test_tick_stops_running_worker_for_contention_window_disable_and_deadline(self):
        scenarios = ("busy", "outside", "disabled", "deadline")
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                self.setUp()
                host.start(self.app)
                stop_event = self.app._night_stop
                if scenario == "busy":
                    self.app.busy = True
                elif scenario == "outside":
                    self.study.in_window.return_value = False
                elif scenario == "disabled":
                    self.study.config.enabled = False
                else:
                    self.app._night_deadline = time.monotonic() - 1
                host.tick(self.app)
                self.assertTrue(stop_event.is_set())
                self.assertIn("Parada solicitada", self.app._night_status)
                self.app.root.after.assert_called_once_with(30000, self.app._night_tick)
                self.tearDown()

    def test_manual_worker_survives_disabled_and_outside_window_tick(self):
        for scenario in ("disabled", "outside"):
            with self.subTest(scenario=scenario):
                self.setUp()
                if scenario == "disabled":
                    self.study.config.enabled = False
                else:
                    self.study.in_window.return_value = False
                self.assertTrue(host.start(self.app, manual=True)[0])
                stop_event = self.app._night_stop
                host.tick(self.app)
                self.assertFalse(stop_event.is_set())
                self.assertTrue(ControlledThread.instances[0].is_alive())
                self.assertEqual(len(ControlledThread.instances), 1)
                self.assertIsNone(self.app._night_scheduled_window)
                self.app.root.after.assert_called_once_with(30000, self.app._night_tick)
                self.tearDown()

    def test_scheduled_session_is_not_restarted_in_same_window(self):
        with patch.object(host.dt, "datetime", wraps=dt.datetime) as clock:
            clock.now.return_value = dt.datetime(2026, 11, 6, 23, 0)
            host.tick(self.app)
            self.assertEqual(len(ControlledThread.instances), 1)
            self.assertEqual(self.app._night_scheduled_window, dt.date(2026, 11, 6))
            ControlledThread.instances[0].alive = False
            clock.now.return_value = dt.datetime(2026, 11, 7, 1, 0)
            host.tick(self.app)
            self.assertEqual(len(ControlledThread.instances), 1)
            self.assertEqual(self.app._night_scheduled_window, dt.date(2026, 11, 6))

    def test_new_window_can_start_and_manual_start_does_not_consume_schedule(self):
        host.start(self.app, manual=True)
        self.assertIsNone(self.app._night_scheduled_window)
        ControlledThread.instances[0].alive = False
        with patch.object(host.dt, "datetime", wraps=dt.datetime) as clock:
            clock.now.return_value = dt.datetime(2026, 11, 6, 23, 0)
            host.tick(self.app)
            self.assertEqual(self.app._night_scheduled_window, dt.date(2026, 11, 6))
            self.assertEqual(len(ControlledThread.instances), 2)
            ControlledThread.instances[-1].alive = False
            self.study.in_window.return_value = False
            clock.now.return_value = dt.datetime(2026, 11, 7, 7, 0)
            host.tick(self.app)
            self.assertIsNone(self.app._night_scheduled_window)
            self.study.in_window.return_value = True
            clock.now.return_value = dt.datetime(2026, 11, 7, 23, 0)
            host.tick(self.app)
            self.assertEqual(self.app._night_scheduled_window, dt.date(2026, 11, 7))
            self.assertEqual(len(ControlledThread.instances), 3)


if __name__ == "__main__":
    unittest.main()
