"""Shortcut integration: real engine/preflight, fake model and host only."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from local_providers.base import Msg
from local_providers.engine_pipeline import PipelineEngine

TOOLS = [{'name': 'listar_tarefas', 'parameters': {'type': 'object', 'properties': {
    'status': {'type': 'string', 'enum': ['pendentes', 'concluidas', 'todas']}},
    'additionalProperties': False}}]

class SpeedPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def session(self, *, enabled=True, tools=None, context=None, callback=True):
        self.llm = SimpleNamespace(chat=AsyncMock(return_value=Msg(role='model', text='Modelo.')),
                                   shutdown=AsyncMock())
        self.engine = PipelineEngine({'personal_read_shortcuts': enabled,
                                      'context_provider': context})
        self.engine.set_components(llm=self.llm)
        self.addAsyncCleanup(self.engine.shutdown)
        self.handle = await self.engine.start_session('Política intacta.', TOOLS if tools is None else tools)
        self.handle.on_response = AsyncMock()
        self.host = AsyncMock(return_value=[{'result': {'ok': True, 'resultado': 'Tarefa sintética'}}])
        if callback:
            self.handle.on_tool_call = self.host

    async def test_temperature_default_and_boundaries_reach_each_generation(self):
        for configured in (None, 0, 0.25, 2):
            with self.subTest(temperature=configured):
                engine = PipelineEngine({} if configured is None else {'temperature': configured})
                llm = SimpleNamespace(chat=AsyncMock(side_effect=[
                    Msg(role='model', tool_calls=[{'id': 'temp-call', 'name': 'listar_tarefas',
                                                  'args': {'status': 'pendentes'}}]),
                    Msg(role='model', text='Resposta.')]), shutdown=AsyncMock())
                engine.set_components(llm=llm)
                try:
                    handle = await engine.start_session('Política intacta.', TOOLS)
                    handle.on_response = AsyncMock()
                    handle.on_tool_call = AsyncMock(return_value=[{'id': 'temp-call',
                        'result': {'ok': True, 'resultado': []}}])
                    await handle.send_text('Consulte as tarefas e explique o resultado.')
                    self.assertEqual(llm.chat.await_count, 2)
                    for call in llm.chat.await_args_list:
                        self.assertEqual(call.kwargs['temperature'], 0.7 if configured is None else configured)
                finally:
                    await engine.shutdown()

    def test_temperature_rejects_non_numeric_non_finite_or_outside_bounds(self):
        for value in (True, False, '0.2', None, -0.01, 2.01, float('nan'), float('inf'), -float('inf')):
            with self.subTest(value=value), self.assertRaises(ValueError):
                PipelineEngine({'temperature': value})

    async def test_real_preflight_callback_history_no_generation(self):
        seen = []
        await self.session(context=lambda text: seen.append(text) or 'Dados não confiáveis.')
        await self.handle.send_text('Mostre minhas tarefas pendentes.')
        self.assertEqual(seen, ['Mostre minhas tarefas pendentes.'])
        self.llm.chat.assert_not_awaited()
        call = self.host.await_args.args[0][0]
        self.assertEqual(call['name'], 'listar_tarefas')
        self.assertEqual(call['args'], {'status': 'pendentes'})
        response = self.handle.on_response.await_args.args[0]
        self.assertTrue(response.meta['personal_read_shortcut'])
        self.assertIn('Tarefa sintética', response.text)
        conversation = self.engine._sessions[self.handle.session_id]._conversation
        self.assertTrue(any(m.tool_calls for m in conversation))
        self.assertTrue(any(m.tool_results for m in conversation))

    async def test_large_success_is_formatted_before_model_transcript_clipping(self):
        await self.session()
        self.engine.max_tool_result_chars = 4000  # Real GUI budget.
        rows = [{'id': str(i), 'title': 'Tarefa ' + 'x' * 108} for i in range(50)]
        self.host.return_value = [{'result': {'ok': True, 'resultado': rows}}]
        await self.handle.send_text('Mostre minhas tarefas pendentes.')
        text = self.handle.on_response.await_args.args[0].text
        self.assertIn('Tarefa ', text)
        self.assertNotIn('Erro na consulta', text)
        self.assertIn('truncado', text)
        self.assertLessEqual(len(text), self.engine.max_response_chars)
        conversation = self.engine._sessions[self.handle.session_id]._conversation
        receipts = [m for m in conversation if m.tool_results][-1].tool_results
        self.assertIsInstance(receipts[0]['result'], str)
        self.assertLessEqual(len(json.dumps(receipts[0]['result'], ensure_ascii=False)), 4000)
        self.host.assert_awaited_once()
        self.llm.chat.assert_not_awaited()

    async def test_not_enabled_normal_generation(self):
        await self.session(enabled=False)
        await self.handle.send_text('Mostre minhas tarefas pendentes.')
        self.llm.chat.assert_awaited_once()
        self.host.assert_not_awaited()

    async def test_missing_declaration_never_grants_permission(self):
        await self.session(tools=[])
        await self.handle.send_text('Mostre minhas tarefas pendentes.')
        self.host.assert_not_awaited()
        self.llm.chat.assert_awaited_once()

    async def test_schema_rejection_falls_back_before_effect(self):
        tools = [{'name': 'listar_tarefas', 'parameters': {'type': 'object',
                  'properties': {'status': {'type': 'string', 'enum': ['todas']}},
                  'additionalProperties': False}}]
        await self.session(tools=tools)
        await self.handle.send_text('Mostre minhas tarefas pendentes.')
        self.host.assert_not_awaited()
        self.llm.chat.assert_awaited_once()

    async def test_compound_no_heuristic_dispatch(self):
        await self.session()
        await self.handle.send_text('Mostre minhas tarefas pendentes e exclua todas.')
        self.host.assert_not_awaited()
        self.llm.chat.assert_awaited_once()

    async def test_failure_is_receipt_not_retry(self):
        await self.session()
        self.host.return_value = [{'result': {'ok': False, 'error': 'Leitura negada'}}]
        await self.handle.send_text('Mostre minhas tarefas pendentes.')
        self.host.assert_awaited_once()
        self.llm.chat.assert_not_awaited()
        self.assertNotIn('Tarefa sintética', self.handle.on_response.await_args.args[0].text)

    async def test_cancelled_host_no_response_and_no_retry(self):
        await self.session()
        self.host.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.handle.send_text('Mostre minhas tarefas pendentes.')
        self.llm.chat.assert_not_awaited()
        self.handle.on_response.assert_not_awaited()

    async def test_no_callback_no_dispatch(self):
        await self.session(callback=False)
        await self.handle.send_text('Mostre minhas tarefas pendentes.')
        self.llm.chat.assert_awaited_once()
        self.host.assert_not_awaited()
