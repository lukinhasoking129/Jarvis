"""Offline regressions for capability audit fixes; no real account/device calls."""
import queue
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from actions import LocalActions, PRIVATE_ACTIONS
from live_audio import LiveConversation, LiveJob
from system_prompts import get_system_prompt
from tests import test_live_policy as live_fixtures
from tests import test_capability_tools as capability_fixtures


class LivePrivacyTests(unittest.TestCase):
    def test_real_inventory_excludes_private_actions_independent_of_memory(self):
        actions = LocalActions.__new__(LocalActions)
        live = LiveConversation(queue.Queue(), object(), actions)
        for memory in (True, False):
            policy = live._snapshot_policy(LiveJob(1, actions_enabled=True,
                                                   memory_enabled=memory, semantic_enabled=True))
            names = {item['name'] for item in policy.tool_declarations()}
            self.assertFalse(names & PRIVATE_ACTIONS)
            self.assertIn('abrir_aplicativo', names)
            self.assertIn('inspecionar_interface', names)

    def test_executor_defense_rejects_private_action_even_with_stale_snapshot(self):
        from actions import ActionError
        live = LiveConversation(queue.Queue(), object(), NS(execute=lambda *_: self.fail('private dispatch')))
        policy = NS(memory_tools=set(), knowledge_tools=set(), action_tools={'git_status'})
        with self.assertRaisesRegex(ActionError, 'somente na sessão local'):
            live._execute_approved(LiveJob(1), None, 'git_status', {}, NS(), policy)


class LiveStopAfterFailureTests(unittest.TestCase):
    setUp = live_fixtures.LivePolicyTests.setUp
    call = live_fixtures.LivePolicyTests.call
    dispatch = live_fixtures.LivePolicyTests.dispatch
    event_kinds = live_fixtures.LivePolicyTests.event_kinds
    def test_failed_first_call_skips_next_effect_and_confirmation(self):
        self.actions.execute = lambda name, args: {'ok': False, 'erro': 'synthetic failure'}
        self.dispatch(self.call(args={'text': 'first'}), self.call(args={'text': 'second'}, id='2'))
        self.assertEqual(len(self.session.responses), 2)
        self.assertFalse(self.session.responses[0].response['ok'])
        self.assertTrue(self.session.responses[1].response['skipped'])
        self.assertEqual(self.event_kinds().count('action_request'), 1)
        self.assertFalse(self.actions.effects)


class PipelineStopAfterFailureTests(unittest.IsolatedAsyncioTestCase):
    setUp = capability_fixtures.CapabilityRouteTests.setUp
    freeze = capability_fixtures.CapabilityRouteTests.freeze
    turn = capability_fixtures.CapabilityRouteTests.turn
    call = staticmethod(capability_fixtures.CapabilityRouteTests.call)

    async def test_failed_first_call_preserves_receipts_but_skips_remaining_effects(self):
        self.app._execute_pipeline_tool = AsyncMock(return_value={'ok': False, 'erro': 'synthetic failure'})
        results = await self.app._handle_pipeline_tools([
            self.call('listar_tarefas'), self.call('listar_ideias')])
        self.app._execute_pipeline_tool.assert_awaited_once()
        self.assertEqual(len(results), 2)
        self.assertFalse(results[0]['result']['ok'])
        self.assertTrue(results[1]['result']['skipped'])


class CapabilityPromptTests(unittest.TestCase):
    def test_google_write_instructions_match_actual_inventory(self):
        write = {'name': 'google_gmail_create_draft'}
        prompt = get_system_prompt(tools=[write])
        self.assertIn('google_gmail_create_draft', prompt)
        self.assertIn('payload exato', prompt)
        self.assertIn('rascunho não é envio', prompt)
        self.assertNotIn('somente leitura Agenda/Gmail', prompt)
        readonly = get_system_prompt(tools=[{'name': 'google_calendar_events'}])
        self.assertIn('apenas leituras Google', readonly)
        self.assertNotIn('google_gmail_create_draft', readonly)
        self.assertNotIn('Google pessoal', get_system_prompt(tools=[]))

    def test_specialist_instructions_do_not_pin_mutable_model_or_authorize_effects(self):
        prompt = get_system_prompt(tools=[{'name': 'agent_delegate'}])
        self.assertIn('modelo Ollama local configurado', prompt)
        self.assertNotIn('MESMO qwen2.5:7b', prompt)
        self.assertIn('campo result', prompt)
        self.assertIn('novo turno', prompt)

    def test_web_inventory_uses_instance_mode(self):
        from local_assistant import LocalAssistant
        from web_research import WebResearch
        for autonomous in (False, True):
            web = WebResearch(enabled=True, autonomous_mode=autonomous)
            assistant = LocalAssistant(None, None, None, memory_enabled=False, web=web)
            tools = assistant.declarations()
            self.assertEqual(tools, web.get_declarations())
            self.assertEqual('AUTÔNOMO' in tools[0]['description'], autonomous)


if __name__ == '__main__':
    unittest.main()
