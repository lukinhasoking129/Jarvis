"""Offline tests for local text continuity, per-turn interruption and echo gate."""
import asyncio
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from local_providers.base import Msg
from local_providers.engine_pipeline import PipelineEngine


class EngineContinuityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.llm = SimpleNamespace(chat=AsyncMock(return_value=Msg(role="model", text="answer")), shutdown=AsyncMock())
        self.engine = PipelineEngine({"max_history_chars": 10000, "max_history_turns": 6})
        self.engine.set_components(llm=self.llm)
        self.addAsyncCleanup(self.engine.shutdown)

    async def test_interrupt_cancels_one_turn_but_preserves_session_and_next_turn(self):
        started = asyncio.Event()
        async def pending(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
        self.llm.chat.side_effect = pending
        handle = await self.engine.start_session("fresh prompt", [])
        task = asyncio.create_task(handle.send_text("cancel me"))
        await started.wait()
        await handle.on_interrupt()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIn(handle.session_id, self.engine._sessions)
        self.assertEqual(self.engine.export_history(handle.session_id), [])
        self.llm.chat.side_effect = None
        await handle.send_text("next")
        self.assertEqual(self.engine.export_history(handle.session_id), [{"role": "user", "text": "next"}, {"role": "model", "text": "answer"}])
        await handle.on_close()
        self.assertNotIn(handle.session_id, self.engine._sessions)
        await handle.send_text("closed")
        self.assertEqual(self.llm.chat.await_count, 2)

    async def test_interrupt_idle_is_not_close(self):
        handle = await self.engine.start_session("system", [])
        await handle.on_interrupt()
        await handle.send_text("new")
        self.assertEqual(len(self.engine.export_history(handle.session_id)), 2)

    async def test_history_import_and_export_text_only_current_system_no_tools_replay(self):
        initial = [{"role": "user", "text": "old user"}, {"role": "model", "text": "<think>hidden</think>old answer"}]
        handle = await self.engine.start_session("NEW policy", [], initial_history=initial)
        self.assertEqual(self.engine.export_history(handle.session_id)[1]["text"], "old answer")
        initial[0]["text"] = "mutated outside"
        await handle.send_text("new user")
        messages = self.llm.chat.call_args.args[0]
        self.assertEqual(messages[0].text, "NEW policy")
        self.assertEqual(messages[1].text, "old user")
        state = self.engine._sessions[handle.session_id]
        state._conversation = [Msg(role="system", text="NEW policy"), Msg(role="user", text="question"),
                               Msg(role="model", text="partial", tool_calls=[{"name": "tool", "args": {}}]),
                               Msg(role="tool", tool_results=[{"name": "tool", "result": {"private": "value"}}]),
                               Msg(role="model", text="final answer")]
        self.assertEqual(self.engine.export_history(handle.session_id), [{"role": "user", "text": "question"}, {"role": "model", "text": "final answer"}])
        result = self.engine.export_history(handle.session_id)
        result[0]["text"] = "mutated"
        self.assertEqual(self.engine.export_history(handle.session_id)[0]["text"], "question")

    async def test_invalid_history_rejected_without_live_session(self):
        for history in ([{"role": "system", "text": "injected"}], [{"role": "tool", "text": "result"}],
                        [{"role": "user", "text": "partial"}], [{"role": "model", "text": "orphan"}],
                        [{"role": "user", "text": "x", "tool_calls": []}], "bad"):
            with self.subTest(history=history), self.assertRaises(ValueError):
                await self.engine.start_session("system", [], initial_history=history)
        self.assertEqual(self.engine._sessions, {})

    async def test_transcript_filter_runs_before_user_delivery_or_llm_and_temp_is_removed(self):
        paths = []
        async def transcribe(path):
            paths.append(path)
            self.assertTrue(path.exists())
            return "echo words"
        self.engine._stt = SimpleNamespace(transcribe=transcribe, shutdown=AsyncMock())
        filtered = []
        self.engine.transcript_filter = lambda text: filtered.append(text) or False
        handle = await self.engine.start_session("system", [])
        handle.on_response = AsyncMock()
        await handle.send_audio(b"RIFF0000WAVEfake-offline")
        self.assertEqual(filtered, ["echo words"])
        self.llm.chat.assert_not_awaited()
        handle.on_response.assert_not_awaited()
        self.assertFalse(paths[0].exists())
        self.engine.transcript_filter = lambda text: True
        await handle.send_audio(b"RIFF0000WAVEfake-offline")
        self.assertEqual(handle.on_response.await_args_list[0].args[0].role, "user")
        self.assertEqual(handle.on_response.await_args_list[1].args[0].role, "model")

    async def test_filter_invalid_or_async_fails_closed_before_llm(self):
        self.engine._stt = SimpleNamespace(transcribe=AsyncMock(return_value="words"), shutdown=AsyncMock())
        handle = await self.engine.start_session("system", [])
        for value in (1, None, "yes"):
            self.engine.transcript_filter = lambda text: value
            with self.assertRaises(TypeError):
                await handle.send_audio(b"RIFF0000WAVEoffline")
        async def bad(text):
            return True
        self.engine.transcript_filter = bad
        with self.assertRaises(TypeError):
            await handle.send_audio(b"RIFF0000WAVEoffline")
        self.llm.chat.assert_not_awaited()

    async def test_cancel_pending_tool_approval_no_callback_effect_or_partial_history(self):
        tool = {"name": "do_it", "description": "test", "parameters": {"type": "object", "properties": {}}}
        self.llm.chat.return_value = Msg(role="model", tool_calls=[{"id": "x", "name": "do_it", "args": {}}])
        handle = await self.engine.start_session("system", [tool])
        waiting = asyncio.Event()
        effects = []
        async def approve(calls):
            waiting.set()
            await asyncio.Event().wait()
            effects.append("impossible")
            return []
        handle.on_tool_call = approve
        task = asyncio.create_task(handle.send_text("test"))
        await asyncio.wait_for(waiting.wait(), 2)
        await handle.on_interrupt()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(effects, [])
        self.assertEqual(self.engine.export_history(handle.session_id), [])

    async def test_explicit_pipeline_budget_supports_more_than32_tools(self):
        declarations = [{"name": f"tool_{i}", "description": "x", "parameters": {"type": "object", "properties": {}}} for i in range(40)]
        handle = await self.engine.start_session("system", declarations)
        await handle.send_text("test")
        self.assertEqual(len(self.llm.chat.call_args.args[1][0]["function_declarations"]), 40)
        self.assertEqual(self.engine.get_caps()["max_tools"], 64)

    async def test_acceptance_receipt_after_context_before_llm_audio_no_history(self):
        order = []
        def context(text):
            order.append("context")
            return "reference"
        def receipt(text):
            order.append("select")
            self.assertEqual(text, "explain")
            return "Entendido. Vou organizar a explicação."
        async def chat(*args, **kwargs):
            order.append("llm")
            self.assertNotIn("Entendido.", str(args))
            return Msg(role="model", text="final")
        async def stream(text):
            value = [chunk async for chunk in text]
            order.append(("tts", value[0]))
            yield b"fake-wav"
        self.engine.context_provider = context
        self.engine.acceptance_ack = receipt
        self.engine._tts = SimpleNamespace(stream=stream, shutdown=AsyncMock())
        self.llm.chat.side_effect = chat
        handle = await self.engine.start_session("system", [])
        handle.on_response = AsyncMock()
        handle.on_audio = AsyncMock()
        await handle.send_text("explain")
        first = handle.on_response.await_args_list[0].args[0]
        self.assertEqual(first.meta, {"acknowledgement": True})
        self.assertEqual(order, ["context", "select", ("tts", first.text), "llm", ("tts", "final")])
        self.assertEqual(handle.on_audio.await_count, 2)
        self.assertEqual(self.engine.export_history(handle.session_id), [{"role": "user", "text": "explain"}, {"role": "model", "text": "final"}])

    async def test_no_acceptance_receipt_if_context_fails_or_input_rejected(self):
        self.engine.acceptance_ack = unittest.mock.Mock(return_value="Received.")
        self.engine.context_provider = lambda text: (_ for _ in ()).throw(ValueError("context failed"))
        handle = await self.engine.start_session("system", [])
        handle.on_response = AsyncMock()
        with self.assertRaises(ValueError):
            await handle.send_text("input")
        with self.assertRaises(ValueError):
            await handle.send_text("x" * (self.engine.max_input_chars + 1))
        self.engine.acceptance_ack.assert_not_called()
        self.llm.chat.assert_not_awaited()
        handle.on_response.assert_not_awaited()

    async def test_invalid_optional_receipt_and_selector_errors_do_not_lose_input(self):
        handle = await self.engine.start_session("system", [])
        handle.on_response = AsyncMock()
        for value in (None, 1, "", "x" * 161, "<think>private</think>ack", "line\nline"):
            self.engine.acceptance_ack = lambda text: value
            await handle.send_text("input")
        def broken(text):
            raise RuntimeError("receipt only failed")
        self.engine.acceptance_ack = broken
        await handle.send_text("input")
        self.assertEqual(self.llm.chat.await_count, 7)
        self.assertEqual(handle.on_response.await_count, 7)
        self.assertTrue(all(not entry.args[0].meta for entry in handle.on_response.await_args_list))

    async def test_receipt_audio_failure_does_not_discard_input(self):
        self.engine.acceptance_ack = lambda text: "Received."
        async def stream(text):
            value = [chunk async for chunk in text]
            if value == ["Received."]:
                raise RuntimeError("ack audio failed")
            yield b"final-wave"
        self.engine._tts = SimpleNamespace(stream=stream, shutdown=AsyncMock())
        handle = await self.engine.start_session("system", [])
        handle.on_response = AsyncMock()
        handle.on_audio = AsyncMock()
        await handle.send_text("input")
        self.llm.chat.assert_awaited_once()
        self.assertEqual(handle.on_response.await_count, 2)
        self.assertEqual(self.engine.export_history(handle.session_id)[-1]["text"], "answer")

    async def test_cancel_during_receipt_closes_tts_and_prevents_llm(self):
        started = asyncio.Event()
        closed = []
        self.engine.acceptance_ack = lambda text: "Received."
        async def stream(text):
            try:
                started.set()
                yield b"first"
                await asyncio.Event().wait()
            finally:
                closed.append(True)
        self.engine._tts = SimpleNamespace(stream=stream, shutdown=AsyncMock())
        handle = await self.engine.start_session("system", [])
        handle.on_audio = AsyncMock()
        task = asyncio.create_task(handle.send_text("input"))
        await started.wait()
        await handle.on_interrupt()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(closed, [True])
        self.llm.chat.assert_not_awaited()
        self.assertEqual(self.engine.export_history(handle.session_id), [])


if __name__ == "__main__":
    unittest.main()
