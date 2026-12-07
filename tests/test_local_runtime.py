"""Worker/GUI regressions without a display, models or microphone."""
import asyncio
import queue
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx

from assistente import App, CONVERSATION_MODES
from local_providers.base import EngineSession, Msg
from local_runtime import LocalPipelineRuntime


class RuntimeTests(unittest.TestCase):
    def test_two_inputs_share_build_loop_and_shutdown_once(self):
        events = queue.Queue()
        observed = []
        shutdowns = []
        session = None

        async def build(config):
            observed.append(("build", asyncio.get_running_loop()))
            return None, None, None, engine

        async def start(*args):
            return session

        async def send(value):
            observed.append((value, asyncio.get_running_loop()))
            await session.on_response(Msg(role="model", text=str(value)))

        async def close():
            shutdowns.append("session")

        async def shutdown():
            shutdowns.append("engine")

        engine = SimpleNamespace(start_session=start, shutdown=shutdown)
        session = EngineSession("test", send, send, send, None, None, close, close)

        async def build_with_llm(config):
            _, stt, tts, result = await build(config)
            return object(), stt, tts, result

        runtime = LocalPipelineRuntime(object(), "prompt", [], events)
        with patch("local_runtime.discover_providers"), patch(
                "local_runtime.build_pipeline", side_effect=build_with_llm):
            thread = threading.Thread(target=runtime.run)
            thread.start()
            try:
                self.assertEqual(events.get(timeout=3), ("ready", None))
                for kind, value in (("text", "primeiro"), ("audio", b"wav")):
                    self.assertTrue(runtime.submit(kind, value))
                    self.assertEqual(events.get(timeout=3)[0], "working")
                    self.assertEqual(events.get(timeout=3)[0], "response")
                    self.assertEqual(events.get(timeout=3)[0], "turn_done")
            finally:
                runtime.stop()
                runtime.stop()  # idempotent, never cancels cleanup a second time
                thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len({id(loop) for _, loop in observed}), 1)
        self.assertEqual(shutdowns, ["session", "engine"])
        self.assertEqual(events.get(timeout=1), ("stopped", None))
        self.assertFalse(runtime.submit("text", "closed"))

    def test_close_failure_still_shuts_down_engine_and_clears_loop(self):
        events = queue.Queue()
        runtime = LocalPipelineRuntime(object(), "prompt", [], events)
        shutdowns = []

        async def close():
            raise RuntimeError("close failed")

        async def shutdown():
            shutdowns.append("engine")

        async def start(*args):
            runtime.stop_event.set()
            return SimpleNamespace(on_close=close)

        engine = SimpleNamespace(start_session=start, shutdown=shutdown)

        async def build(config):
            return object(), None, None, engine

        with patch("local_runtime.discover_providers"), patch(
                "local_runtime.build_pipeline", side_effect=build):
            runtime.run()
        self.assertEqual(shutdowns, ["engine"])
        self.assertIsNone(runtime.loop)
        self.assertIsNone(runtime.task)
        self.assertIsNone(runtime.session)
        self.assertFalse(runtime.ready.is_set())
        observed = list(events.queue)
        self.assertIn(("error", "RuntimeError: close failed"), observed)
        self.assertEqual(observed[-1], ("stopped", None))

    def test_startup_failure_is_reported_and_never_ready(self):
        events = queue.Queue()
        runtime = LocalPipelineRuntime(object(), "prompt", [], events)
        async def fail(config):
            raise ValueError("Modelo ausente")
        with patch("local_runtime.discover_providers"), patch(
                "local_runtime.build_pipeline", side_effect=fail):
            runtime.run()
        self.assertEqual(events.get_nowait(), ("error", "ValueError: Modelo ausente"))
        self.assertEqual(events.get_nowait(), ("stopped", None))
        self.assertFalse(runtime.ready.is_set())

    def _run_failing(self, config, error):
        events = queue.Queue()
        runtime = LocalPipelineRuntime(config, "prompt", [], events)
        async def fail(cfg):
            raise error
        with patch("local_runtime.discover_providers"), patch(
                "local_runtime.build_pipeline", side_effect=fail):
            runtime.run()
        self.assertFalse(runtime.ready.is_set())
        return events.get_nowait()

    def test_ollama_offline_message(self):
        config = SimpleNamespace(llm_id="llm:ollama", llm_config={"base_url": "http://127.0.0.1:11434"})
        error = httpx.ConnectError("connection refused",
                                   request=httpx.Request("POST", "http://127.0.0.1:11434/v1/chat/completions"))
        self.assertEqual(self._run_failing(config, error),
                         ("error", "O Ollama não está respondendo. Abra o Ollama e tente de novo."))

    def test_missing_model_message(self):
        config = SimpleNamespace(llm_id="llm:ollama", llm_config={"base_url": "http://127.0.0.1:11434"})
        request = httpx.Request("POST", "http://127.0.0.1:11434/api/chat")
        response = httpx.Response(404, request=request)
        error = httpx.HTTPStatusError("model not found", request=request, response=response)
        self.assertEqual(self._run_failing(config, error),
                         ("error", "O modelo escolhido não está instalado no Ollama. "
                                   "Confira o nome em Configurações › Conversa e instale com ollama pull."))

    def test_other_provider_offline_keeps_original_text(self):
        config = SimpleNamespace(llm_id="llm:openai-compatible", llm_config={"base_url": "http://127.0.0.1:1234"})
        error = httpx.ConnectError("connection refused",
                                   request=httpx.Request("POST", "http://127.0.0.1:1234/v1/chat/completions"))
        self.assertEqual(self._run_failing(config, error),
                         ("error", "ConnectError: connection refused"))

    def test_ollama_selected_but_other_service_fails_keeps_original_text(self):
        config = SimpleNamespace(llm_id="llm:ollama", llm_config={"base_url": "http://127.0.0.1:11434"})
        request = httpx.Request("POST", "http://127.0.0.1:8880/tts")
        response = httpx.Response(404, request=request)
        error = httpx.HTTPStatusError("not found", request=request, response=response)
        self.assertEqual(self._run_failing(config, error),
                         ("error", "HTTPStatusError: not found"))

    def test_interrupt_preserves_session_frozen_cancel_predicate_and_next_turn(self):
        events = queue.Queue()
        entered = threading.Event()
        cancelled = threading.Event()
        effects = []
        snapshots = []
        predicates = []
        history = []
        runtime = None

        async def send(value):
            if value == "cancel":
                predicates.append(runtime.turn_cancellation_predicate())
                entered.set()
                await asyncio.Event().wait()
                effects.append("must not run")
            else:
                # Old worker cancellation remains true during a new turn.
                self.assertTrue(predicates[0]())
                self.assertFalse(runtime.turn_cancelled())
                await session.on_response(Msg(role="model", text="answer"))
                self.assertEqual(runtime.playback_text, "answer")
                history.extend([{"role": "user", "text": value}, {"role": "model", "text": "answer"}])

        async def start(*args, **kwargs):
            self.assertEqual(kwargs["initial_history"], [{"role": "user", "text": "old"}, {"role": "model", "text": "old answer"}])
            return session

        closed = []
        async def close():
            closed.append("session")
        async def shutdown():
            closed.append("engine")
        engine = SimpleNamespace(start_session=start, shutdown=shutdown, export_history=lambda session_id: list(history))
        session = EngineSession("test", send, send, send, None, None, close, close)
        async def build(config):
            return object(), None, None, engine
        runtime = LocalPipelineRuntime({}, "prompt", [], events,
            initial_history=[{"role": "user", "text": "old"}, {"role": "model", "text": "old answer"}],
            on_history=lambda value: snapshots.append((threading.get_ident(), value)),
            on_turn_cancel=cancelled.set)
        with patch("local_runtime.discover_providers"), patch("local_runtime.build_pipeline", side_effect=build):
            thread = threading.Thread(target=runtime.run)
            thread.start()
            try:
                self.assertEqual(events.get(timeout=3), ("ready", None))
                self.assertFalse(runtime.interrupt_turn())
                self.assertTrue(runtime.submit("text", "cancel"))
                self.assertEqual(events.get(timeout=3), ("working", None))
                self.assertTrue(entered.wait(2))
                playback_event = runtime.playback_stop_event
                self.assertTrue(runtime.interrupt_turn())
                self.assertTrue(playback_event.is_set())
                self.assertTrue(cancelled.is_set())
                self.assertEqual(events.get(timeout=3), ("turn_interrupted", None))
                self.assertEqual(events.get(timeout=3), ("turn_done", None))
                self.assertTrue(runtime.ready.is_set())
                self.assertFalse(runtime.stop_event.is_set())
                self.assertTrue(runtime.submit("text", "next"))
                self.assertEqual(events.get(timeout=3), ("working", None))
                self.assertEqual(events.get(timeout=3)[0], "response")
                self.assertEqual(events.get(timeout=3), ("turn_done", None))
                self.assertIsNot(runtime.playback_stop_event, playback_event)
                self.assertTrue(playback_event.is_set())
                result = runtime.history_snapshot()
                self.assertEqual(result[0]["text"], "next")
                result[0]["text"] = "mutated"
                self.assertEqual(runtime.history_snapshot()[0]["text"], "next")
                self.assertEqual(effects, [])
                self.assertEqual({owner for owner, snapshot in snapshots}, {thread.ident})
            finally:
                runtime.stop()
                thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(closed, ["session", "engine"])

    def test_history_callback_error_is_sanitized_and_does_not_stop_ready(self):
        events = queue.Queue()
        runtime = None
        async def close():
            pass
        session = EngineSession("test", close, close, close, None, None, close, close)
        async def start(*args):
            runtime.stop_event.set()
            return session
        engine = SimpleNamespace(start_session=start, shutdown=close, export_history=lambda sid: [])
        async def build(config):
            return object(), None, None, engine
        def failed(history):
            raise RuntimeError("PRIVATE history path")
        runtime = LocalPipelineRuntime({}, "prompt", [], events, on_history=failed)
        with patch("local_runtime.discover_providers"), patch("local_runtime.build_pipeline", side_effect=build):
            runtime.run()
        observed = list(events.queue)
        self.assertTrue(any(kind == "error" for kind, value in observed))
        self.assertNotIn("PRIVATE", str(observed))


class LocalGUIRoutingTests(unittest.TestCase):
    def test_full_mode_label_routes_text_even_while_settings_are_busy(self):
        app = App.__new__(App)
        app.busy = True
        app.prompt = MagicMock()
        app.prompt.get.return_value = "Olá"
        app.conversation_mode = MagicMock()
        app.conversation_mode.get.return_value = CONVERSATION_MODES[2]
        app.send_text_to_pipeline = MagicMock(return_value=True)
        app.append = MagicMock()
        app.send()
        app.send_text_to_pipeline.assert_called_once_with("Olá")
        app.append.assert_called_once_with("Você", "Olá")

    def test_poll_emits_response_on_ui_thread_and_restores_on_stop(self):
        app = App.__new__(App)
        app._pipeline_result_queue = queue.Queue()
        app._pipeline_result_queue.put(("response", Msg(role="model", text="Resposta")))
        app._pipeline_result_queue.put(("stopped", None))
        for name in ("append", "voice", "mic_level", "set_busy",
                     "conversation_button", "mic_button"):
            setattr(app, name, MagicMock())
        app._poll_pipeline()
        app.append.assert_called_once_with("Jarvis local", "Resposta")
        self.assertEqual(app.last_answer, "Resposta")
        app.voice.cancel.assert_called_once()
        app.set_busy.assert_called_once_with(False)
        self.assertFalse(app._pipeline_running)

    def test_local_mic_button_is_usable_while_settings_are_busy(self):
        app = App.__new__(App)
        app.busy = True
        app.recording = False
        app.conversation_mode = MagicMock()
        app.conversation_mode.get.return_value = CONVERSATION_MODES[2]
        app.begin_mic = MagicMock()
        app.toggle_mic()
        app.begin_mic.assert_called_once_with()

    def test_pipeline_microphone_does_not_validate_cloud_credentials(self):
        app = App.__new__(App)
        app.conversation_mode = MagicMock()
        app.conversation_mode.get.return_value = CONVERSATION_MODES[2]
        app._pipeline_running = True
        app._start_pipeline_audio_capture = MagicMock()
        app.connection = MagicMock()
        app.begin_mic()
        app.connection.validate.assert_not_called()
        app._start_pipeline_audio_capture.assert_called_once()


if __name__ == "__main__":
    unittest.main()
