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
