"""Local pipeline regressions: mocked providers, no hardware/network/downloads."""
import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import wave

from local_providers.base import Msg
from local_providers.engine_pipeline import PipelineEngine
from local_providers.registry import PipelineConfig, build_pipeline


def component(**kwargs):
    return SimpleNamespace(warmup=AsyncMock(), shutdown=AsyncMock(), **kwargs)


def wav_bytes(frames=b"\x01\x00" * 1600):
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(frames)
    return output.getvalue()


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def make_session(self, *, llm=None, stt=None, tts=None, tools=None):
        engine = PipelineEngine({})
        engine.set_components(
            llm=llm if llm is not None else component(
                chat=AsyncMock(return_value=Msg(role="model", text="Resposta."))),
            stt=stt, tts=tts,
        )
        handle = await engine.start_session("Sistema", tools or [])
        self.addAsyncCleanup(engine.shutdown)
        return engine, handle

    async def test_late_response_callback_receives_text_without_tts(self):
        engine, handle = await self.make_session()
        first, second = AsyncMock(), AsyncMock()
        handle.on_response = first
        await handle.send_text("Primeira")
        handle.on_response = second
        await handle.send_text("Segunda")

        first.assert_awaited_once_with(Msg(role="model", text="Resposta."))
        second.assert_awaited_once_with(Msg(role="model", text="Resposta."))
        state = engine._sessions[handle.session_id]
        self.assertEqual([msg.role for msg in state._conversation],
                         ["system", "user", "model", "user", "model"])

    async def test_late_tool_callback_is_used_and_can_be_replaced(self):
        calls = [{"name": "horario", "args": {}}]
        llm = component(chat=AsyncMock(side_effect=[
            Msg(role="model", tool_calls=calls),
            Msg(role="model", text="Uma hora."),
            Msg(role="model", tool_calls=calls),
            Msg(role="model", text="Duas horas."),
        ]))
        _, handle = await self.make_session(llm=llm, tools=[{
            "name": "horario", "description": "Hora de teste",
            "parameters": {"type": "OBJECT", "properties": {}}}])
        first = AsyncMock(return_value=[{"result": "1"}])
        second = AsyncMock(return_value=[{"result": "2"}])
        response = AsyncMock()
        handle.on_response = response
        handle.on_tool_call = first
        await handle.send_text("Que horas?")
        handle.on_tool_call = second
        await handle.send_text("E agora?")

        first.assert_awaited_once_with(calls)
        second.assert_awaited_once_with(calls)
        self.assertEqual([call.args[0].text for call in response.await_args_list],
                         ["Uma hora.", "Duas horas."])
        self.assertEqual(llm.chat.await_count, 4)

    async def test_no_tool_callback_does_not_generate_empty_tool_result(self):
        llm = component(chat=AsyncMock(return_value=Msg(
            role="model", tool_calls=[{"name": "missing", "args": {}}])))
        engine, handle = await self.make_session(llm=llm)
        await handle.send_text("Ferramenta")
        llm.chat.assert_awaited_once()
        self.assertNotIn("tool", [msg.role for msg in
                                 engine._sessions[handle.session_id]._conversation])

    async def test_audio_is_synthesized_once_and_current_callback_gets_each_chunk(self):
        texts = []

        async def stream(text_iter):
            async for text in text_iter:
                texts.append(text)
            yield b"first"
            yield b"second"

        tts = component(stream=Mock(side_effect=stream))
        _, handle = await self.make_session(tts=tts)
        response = AsyncMock()
        second_audio = AsyncMock()

        async def replace_audio_callback(chunk):
            handle.on_audio = second_audio

        first_audio = AsyncMock(side_effect=replace_audio_callback)
        handle.on_response = response
        handle.on_audio = first_audio
        await handle.send_text("Oi")

        response.assert_awaited_once_with(Msg(role="model", text="Resposta."))
        tts.stream.assert_called_once()
        self.assertEqual(texts, ["Resposta."])
        first_audio.assert_awaited_once_with(b"first")
        second_audio.assert_awaited_once_with(b"second")

    async def test_audio_delivery_does_not_require_response_callback(self):
        async def stream(text_iter):
            async for _ in text_iter:
                yield b"audio"

        _, handle = await self.make_session(tts=component(stream=Mock(side_effect=stream)))
        handle.on_audio = AsyncMock()
        await handle.send_text("Oi")
        handle.on_audio.assert_awaited_once_with(b"audio")

    async def test_no_audio_consumer_skips_synthesis_but_delivers_text(self):
        tts = component(stream=Mock())
        _, handle = await self.make_session(tts=tts)
        handle.on_response = AsyncMock()
        await handle.send_text("Oi")
        handle.on_response.assert_awaited_once()
        tts.stream.assert_not_called()

    async def test_short_wav_transcribes_immediately_and_reports_user_then_model(self):
        audio = wav_bytes()
        paths = []

        async def transcribe(path):
            paths.append(path)
            self.assertEqual(path.read_bytes(), audio)
            with wave.open(str(path), "rb") as wav:
                self.assertEqual(wav.getnframes(), 1600)
                self.assertEqual(wav.getframerate(), 16000)
                self.assertEqual(wav.readframes(1600), b"\x01\x00" * 1600)
            return "  Olá de voz  "

        stt = component(transcribe=AsyncMock(side_effect=transcribe))
        engine, handle = await self.make_session(stt=stt)
        handle.on_response = AsyncMock()
        self.assertLess(len(audio), 64000)
        await handle.send_audio(audio)

        stt.transcribe.assert_awaited_once()
        self.assertEqual([call.args[0] for call in handle.on_response.await_args_list],
                         [Msg(role="user", text="Olá de voz"),
                          Msg(role="model", text="Resposta.")])
        self.assertEqual(engine._llm.chat.await_args.args[0][-1].text, "Olá de voz")
        self.assertFalse(paths[0].exists())

    async def test_raw_pcm_still_buffers_and_wraps_valid_wav(self):
        paths = []
        pcm = b"\x01\x00" * 32000

        async def transcribe(path):
            paths.append(path)
            with wave.open(str(path), "rb") as wav:
                self.assertEqual(wav.getnchannels(), 1)
                self.assertEqual(wav.getsampwidth(), 2)
                self.assertEqual(wav.getframerate(), 16000)
                self.assertEqual(wav.readframes(32000), pcm)
            return "Transcrito"

        stt = component(transcribe=AsyncMock(side_effect=transcribe))
        engine, handle = await self.make_session(stt=stt)
        await handle.send_audio(pcm[:1000])
        stt.transcribe.assert_not_awaited()
        await handle.send_audio(pcm[1000:])
        stt.transcribe.assert_awaited_once()
        self.assertFalse(engine._sessions[handle.session_id]._audio_buffer)
        self.assertFalse(paths[0].exists())

    async def test_empty_transcription_has_no_response_or_llm_turn(self):
        stt = component(transcribe=AsyncMock(return_value=" \n "))
        engine, handle = await self.make_session(stt=stt)
        handle.on_response = AsyncMock()
        await handle.send_audio(wav_bytes())
        handle.on_response.assert_not_awaited()
        engine._llm.chat.assert_not_awaited()

    async def test_stt_failure_cleans_temp_file_and_propagates(self):
        paths = []
        failure = RuntimeError("STT failed")

        async def transcribe(path):
            paths.append(path)
            raise failure

        stt = component(transcribe=AsyncMock(side_effect=transcribe))
        engine, handle = await self.make_session(stt=stt)
        with self.assertRaises(RuntimeError) as raised:
            await handle.send_audio(wav_bytes())
        self.assertIs(raised.exception, failure)
        self.assertFalse(paths[0].exists())
        self.assertFalse(engine._sessions[handle.session_id]._audio_buffer)

    async def test_text_and_audio_share_one_turn_lock(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def chat(messages, *args, **kwargs):
            text = messages[-1].text
            if text == "Primeiro":
                entered.set()
                await release.wait()
            return Msg(role="model", text="Resposta " + text)

        llm = component(chat=AsyncMock(side_effect=chat))
        stt = component(transcribe=AsyncMock(return_value="Voz"))
        engine, handle = await self.make_session(llm=llm, stt=stt)
        first = asyncio.create_task(handle.send_text("Primeiro"))
        await entered.wait()
        audio = asyncio.create_task(handle.send_audio(wav_bytes()))
        last = asyncio.create_task(handle.send_text("Último"))
        # A loop checkpoint lets both contenders attempt the session lock.
        checkpoint = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(checkpoint.set_result, None)
        await checkpoint
        stt.transcribe.assert_not_awaited()
        self.assertEqual(llm.chat.await_count, 1)
        release.set()
        await asyncio.gather(first, audio, last)

        history = engine._sessions[handle.session_id]._conversation
        self.assertEqual([(msg.role, msg.text) for msg in history], [
            ("system", "Sistema"), ("user", "Primeiro"),
            ("model", "Resposta Primeiro"), ("user", "Voz"),
            ("model", "Resposta Voz"), ("user", "Último"),
            ("model", "Resposta Último"),
        ])

    async def test_close_preserves_lifecycle_and_prevents_further_input(self):
        engine, handle = await self.make_session()
        handle.on_response = AsyncMock()
        await handle.on_close()
        await handle.on_close()
        await handle.send_text("Ignorado")
        await handle.send_audio(wav_bytes())
        self.assertNotIn(handle.session_id, engine._sessions)
        handle.on_response.assert_not_awaited()
        engine._llm.chat.assert_not_awaited()


class PipelineBuildTests(unittest.IsolatedAsyncioTestCase):
    def builders(self, llm, stt, tts, engine=None):
        mocks = {}
        for name, value in (("llm", llm), ("stt", stt), ("tts", tts), ("engine", engine)):
            mock = self.enterContext(patch(
                "local_providers.registry.build_" + name,
                new=AsyncMock(return_value=value)))
            mocks[name] = mock
        return mocks

    async def test_pipeline_reuses_exact_configured_instances_without_duplicates(self):
        llm = component(chat=AsyncMock(return_value=Msg(role="model", text="Ok")))
        stt, tts = component(), component()
        engine = PipelineEngine({})
        builders = self.builders(llm, stt, tts, engine)
        cfg = PipelineConfig(
            llm_id="llm:custom", llm_config={"model": "configured"},
            stt_id="stt:custom", stt_config={"language": "pt"},
            tts_id="tts:custom", tts_config={"voice": "custom"},
            engine_id="engine:pipeline", engine_config={"max_turn_tokens": 512},
        )
        with patch("local_providers.engine_pipeline.build_llm", new=AsyncMock()) as duplicate_llm, \
             patch("local_providers.engine_pipeline.build_stt", new=AsyncMock()) as duplicate_stt, \
             patch("local_providers.engine_pipeline.build_tts", new=AsyncMock()) as duplicate_tts:
            result = await build_pipeline(cfg)
            for duplicate in (duplicate_llm, duplicate_stt, duplicate_tts):
                duplicate.assert_not_awaited()

        self.assertEqual(result, (llm, stt, tts, engine))
        builders["llm"].assert_awaited_once_with(cfg.llm_id, cfg.llm_config)
        builders["stt"].assert_awaited_once_with(cfg.stt_id, cfg.stt_config)
        builders["tts"].assert_awaited_once_with(cfg.tts_id, cfg.tts_config)
        builders["engine"].assert_awaited_once_with(cfg.engine_id, cfg.engine_config)
        handle = await engine.start_session("System", [])
        state = engine._sessions[handle.session_id]
        self.assertIs(state.llm, llm)
        self.assertIs(state.stt, stt)
        self.assertIs(state.tts, tts)
        await engine.warmup()
        for provider in (llm, stt, tts):
            provider.warmup.assert_awaited_once()
        await engine.shutdown()
        await engine.shutdown()
        for provider in (llm, stt, tts):
            provider.shutdown.assert_awaited_once()

    async def test_disabled_stt_tts_are_not_rebuilt_from_engine_defaults(self):
        llm = component()
        engine = PipelineEngine({})
        builders = self.builders(llm, None, None, engine)
        with patch("local_providers.engine_pipeline.build_stt", new=AsyncMock()) as stt, \
             patch("local_providers.engine_pipeline.build_tts", new=AsyncMock()) as tts:
            await build_pipeline(PipelineConfig("llm:test", {}, engine_id="engine:pipeline"))
        builders["stt"].assert_not_awaited()
        builders["tts"].assert_not_awaited()
        stt.assert_not_awaited()
        tts.assert_not_awaited()
        self.assertIsNone(engine._stt)
        self.assertIsNone(engine._tts)
        await engine.shutdown()

    async def test_standalone_warmup_failure_preserves_cause_and_cleans_all(self):
        failure = RuntimeError("warmup original")
        llm, stt, tts = component(), component(), component()
        stt.warmup.side_effect = failure
        tts.shutdown.side_effect = RuntimeError("cleanup secondary")
        self.builders(llm, stt, tts)
        with self.assertRaises(RuntimeError) as raised:
            await build_pipeline(PipelineConfig(
                "llm:test", {}, "stt:test", {}, "tts:test", {}))
        self.assertIs(raised.exception, failure)
        self.assertIn("cleanup secondary", " ".join(failure.__notes__))
        for provider in (llm, stt, tts):
            provider.shutdown.assert_awaited_once()

    async def test_engine_warmup_failure_is_not_swallowed_or_double_cleaned(self):
        failure = RuntimeError("engine component failed")
        llm, stt, tts = component(), component(), component()
        llm.warmup.side_effect = failure
        engine = PipelineEngine({})
        self.builders(llm, stt, tts, engine)
        with self.assertRaises(RuntimeError) as raised:
            await build_pipeline(PipelineConfig(
                "llm:test", {}, "stt:test", {}, "tts:test", {}, "engine:pipeline"))
        self.assertIs(raised.exception, failure)
        self.assertFalse(engine._warmed)
        for provider in (llm, stt, tts):
            provider.shutdown.assert_awaited_once()

    async def test_construction_failure_cleans_previously_created_components(self):
        llm, stt = component(), component()
        builders = self.builders(llm, stt, None)
        failure = ValueError("TTS config failed")
        builders["tts"].side_effect = failure
        with self.assertRaises(ValueError) as raised:
            await build_pipeline(PipelineConfig(
                "llm:test", {}, "stt:test", {}, "tts:test", {}))
        self.assertIs(raised.exception, failure)
        llm.shutdown.assert_awaited_once()
        stt.shutdown.assert_awaited_once()

    async def test_cancelled_pipeline_build_cleans_engine_owned_components(self):
        llm, stt, tts = component(), component(), component()
        entered = asyncio.Event()

        async def wait_for_cancel():
            entered.set()
            await asyncio.get_running_loop().create_future()

        stt.warmup.side_effect = wait_for_cancel
        engine = PipelineEngine({})
        self.builders(llm, stt, tts, engine)
        task = asyncio.create_task(build_pipeline(PipelineConfig(
            "llm:test", {}, "stt:test", {}, "tts:test", {}, "engine:pipeline")))
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        for provider in (llm, stt, tts):
            provider.shutdown.assert_awaited_once()
        self.assertFalse(engine._warmed)


class DirectEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_engine_builds_using_its_explicit_configs(self):
        llm, stt, tts = component(), component(), component()
        engine = PipelineEngine({
            "llm_provider": "llm:explicit", "llm_config": {"model": "chosen"},
            "stt_provider": "stt:explicit", "stt_config": '{"language": "pt"}',
            "tts_provider": "tts:explicit", "tts_config": {"voice": "chosen"},
        })
        with patch("local_providers.engine_pipeline.build_llm", new=AsyncMock(return_value=llm)) as build_llm, \
             patch("local_providers.engine_pipeline.build_stt", new=AsyncMock(return_value=stt)) as build_stt, \
             patch("local_providers.engine_pipeline.build_tts", new=AsyncMock(return_value=tts)) as build_tts:
            await engine.warmup()
            await engine.warmup()
        build_llm.assert_awaited_once_with("llm:explicit", {"model": "chosen"})
        build_stt.assert_awaited_once_with("stt:explicit", {"language": "pt"})
        build_tts.assert_awaited_once_with("tts:explicit", {"voice": "chosen"})
        for provider in (llm, stt, tts):
            provider.warmup.assert_awaited_once()
        await engine.shutdown()

    async def test_direct_engine_warmup_propagates_failure_with_cleanup(self):
        llm, stt, tts = component(), component(), component()
        failure = RuntimeError("direct warmup failed")
        stt.warmup.side_effect = failure
        llm.shutdown.side_effect = RuntimeError("secondary cleanup")
        engine = PipelineEngine({})
        with patch("local_providers.engine_pipeline.build_llm", new=AsyncMock(return_value=llm)), \
             patch("local_providers.engine_pipeline.build_stt", new=AsyncMock(return_value=stt)), \
             patch("local_providers.engine_pipeline.build_tts", new=AsyncMock(return_value=tts)):
            with self.assertRaises(RuntimeError) as raised:
                await engine.warmup()
        self.assertIs(raised.exception, failure)
        self.assertFalse(engine._warmed)
        self.assertIn("secondary cleanup", " ".join(failure.__notes__))
        for provider in (llm, stt, tts):
            provider.shutdown.assert_awaited_once()
        await engine.shutdown()
        for provider in (llm, stt, tts):
            provider.shutdown.assert_awaited_once()

    async def test_direct_engine_construction_failure_cleans_partial_components(self):
        stt = component()
        failure = ValueError("LLM factory failed")
        engine = PipelineEngine({})
        with patch("local_providers.engine_pipeline.build_stt", new=AsyncMock(return_value=stt)), \
             patch("local_providers.engine_pipeline.build_llm", new=AsyncMock(side_effect=failure)):
            with self.assertRaises(ValueError) as raised:
                await engine.warmup()
        self.assertIs(raised.exception, failure)
        stt.shutdown.assert_awaited_once()

    async def test_shutdown_attempts_all_components_and_propagates_first_error(self):
        llm, stt, tts = component(), component(), component()
        failure = RuntimeError("shutdown failed")
        stt.shutdown.side_effect = failure
        engine = PipelineEngine({})
        engine.set_components(llm=llm, stt=stt, tts=tts)
        with self.assertRaises(RuntimeError) as raised:
            await engine.shutdown()
        self.assertIs(raised.exception, failure)
        for provider in (llm, stt, tts):
            provider.shutdown.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
