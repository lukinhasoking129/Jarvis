"""Personal capabilities through the real local dispatcher; temporary data only."""
import asyncio
import datetime as dt
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from actions import LocalActions, PERSONAL_ACTIONS
from assistente import App, CONVERSATION_MODES
from knowledge import KnowledgeBase
from learning import LearningInbox
from local_assistant import LocalAssistant
from memory import MemoryStore
from session_policy import SessionPolicy


class Value:
    def __init__(self, value): self.value = value
    def get(self): return self.value


class ResourceIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.memory = MemoryStore(self.base / 'memory.db')
        self.knowledge = KnowledgeBase(self.base / 'knowledge.db', self.base / 'knowledge.json')
        app = self.app = App.__new__(App)
        app.actions = LocalActions(self.base / 'audit.jsonl', platform_name='nt',
                                   memory=self.memory, knowledge=self.knowledge)
        app._local_assistant = LocalAssistant(self.memory, self.knowledge, LearningInbox(self.memory))
        app._local_assistant.reset_turn('Pedido confiável do usuário.')
        app.local_actions_enabled = Value(True)
        app.semantic_ui_enabled = Value(True)
        app.model_profile = {'allow_cloud': False}
        app._pipeline_tools_policy = {'actions': True}
        app._pipeline_runtime = SimpleNamespace(stop_event=threading.Event(), events=queue.Queue())
        app._confirm_pipeline_request = AsyncMock(return_value=True)
        self.tools = app._get_pipeline_tools()

    async def execute(self, name, **args):
        return await self.app._execute_pipeline_tool({'name': name, 'args': args})

    def test_inventory_connects_personal_services_without_blind_controls_or_nested_llm(self):
        names = {t['name'] for t in self.tools}
        self.assertTrue(PERSONAL_ACTIONS <= names)
        self.assertTrue({'git_status', 'git_log', 'git_diff', 'git_commit', 'buscar_arquivo_local'} <= names)
        self.assertFalse(names & {'clicar_tela', 'digitar_texto', 'usar_atalho', 'gerar_codigo', 'resumir_texto'})
        self.assertLessEqual(len(self.tools), 64)

    async def test_tasks_create_list_complete_and_delete_through_dispatcher(self):
        created = await self.execute('adicionar_tarefa', titulo='Entregar relatório', prioridade='alta')
        self.assertTrue(created['ok'], created)
        self.app._confirm_pipeline_request.assert_awaited_once()
        self.app._confirm_pipeline_request.reset_mock()
        listed = await self.execute('listar_tarefas')
        self.assertIn('Entregar relatório', listed['resultado'])
        self.app._confirm_pipeline_request.assert_not_awaited()
        completed = await self.execute('concluir_tarefa', id=str(created['id']))
        self.assertTrue(completed['ok'], completed)
        self.assertEqual(self.memory.get(created['id'])['status'], 'done')
        self.assertTrue((await self.execute('remover_tarefa', id=str(created['id'])))['ok'])
        self.assertIsNone(self.memory.get(created['id']))

    async def test_ideas_routines_and_daily_summary_use_real_stores(self):
        idea = await self.execute('adicionar_ideia', titulo='Automatizar revisão', descricao='Criar um checklist.')
        self.assertTrue(idea['ok'], idea)
        routine = await self.execute('criar_rotina_local', nome='Trabalho', instrucoes='Abra o editor.', horario='09:00')
        self.assertTrue(routine['ok'], routine)
        self.assertEqual(self.memory.get(routine['id'])['schedule_time'], '09:00')
        self.assertIn('Trabalho', (await self.execute('listar_rotinas'))['resultado'])
        summary = await self.execute('gerar_resumo_diario')
        self.assertTrue(summary['ok'], summary)
        self.assertIn('Automatizar revisão', summary['resultado'])
        self.assertTrue((await self.execute('remover_rotina', id=str(routine['id'])))['ok'])

    async def test_denied_confirmation_and_wrong_kind_ids_cannot_modify_data(self):
        self.app._confirm_pipeline_request.return_value = False
        self.assertFalse((await self.execute('adicionar_tarefa', titulo='Não gravar'))['ok'])
        self.assertEqual(self.memory.records(), [])
        self.app._confirm_pipeline_request.return_value = True
        preference = self.memory.upsert('preferencia', 'Estilo', 'Respostas curtas.')
        for name in ('remover_tarefa', 'remover_rotina', 'concluir_tarefa'):
            self.assertFalse((await self.execute(name, id=str(preference['id'])))['ok'])
        self.assertIsNotNone(self.memory.get(preference['id']))

    async def test_disabled_actions_allow_personal_reads_but_block_changes(self):
        self.app.local_actions_enabled.value = False
        self.app._pipeline_tools_policy['actions'] = False
        names = {t['name'] for t in self.app._get_pipeline_tools()}
        self.assertIn('listar_tarefas', names)
        self.assertNotIn('adicionar_tarefa', names)
        self.assertTrue((await self.execute('listar_tarefas'))['ok'])
        self.assertFalse((await self.execute('adicionar_tarefa', titulo='Não gravar'))['ok'])

    async def test_remote_and_memory_toggles_gate_private_resources(self):
        self.app.model_profile['allow_cloud'] = True
        names = {t['name'] for t in self.app._get_pipeline_tools()}
        self.assertFalse(names & PERSONAL_ACTIONS)
        self.assertFalse((await self.execute('listar_tarefas'))['ok'])
        self.app.model_profile['allow_cloud'] = False
        self.app._local_assistant.memory_enabled = False
        names = {t['name'] for t in self.app._get_pipeline_tools()}
        self.assertFalse(names & PERSONAL_ACTIONS)
        self.assertIn('buscar_conhecimento_local', names)

    async def test_git_requires_authorized_repository_and_does_not_use_parent_repo(self):
        repo = self.base / 'project'
        repo.mkdir()
        subprocess.run(['git', 'init', str(repo)], check=True, capture_output=True)
        self.assertFalse((await self.execute('git_status', caminho=str(repo)))['ok'])
        self.knowledge.set_roots([str(repo)])
        self.assertTrue((await self.execute('git_status', caminho=str(repo)))['ok'])
        self.assertTrue(self.app._pipeline_private_data)
        self.assertFalse((await self.execute('adicionar_tarefa', titulo='Bloqueada após conteúdo externo'))['ok'])
        self.assertFalse((await self.execute('git_status', caminho=str(self.base)))['ok'])

    async def test_git_and_personal_write_batches_are_rejected_before_any_effect(self):
        self.app._pipeline_session_policy = SessionPolicy.from_declarations(
            self.tools, session_id=self.app._local_assistant.session_id, actions_enabled=True,
            action_tools=[t['name'] for t in self.app._pipeline_action_declarations])
        read = {'name': 'git_status', 'args': {}}
        write = {'name': 'adicionar_tarefa', 'args': {'titulo': 'Não gravar'}}
        for batch in ([read, write], [write, read]):
            self.app._pipeline_turn = None
            result = await self.app._handle_pipeline_tools(batch)
            self.assertTrue(all(not r['result']['ok'] for r in result))
            self.assertEqual(self.memory.records(), [])

    def test_routines_start_selected_local_mode_and_startup_is_not_replayed(self):
        self.app.conversation_mode = Value(CONVERSATION_MODES[2])
        self.app.start_local_pipeline = Mock()
        self.app._pipeline_running = False
        self.app._run_saved_routine({'title': 'Trabalho', 'content': 'Abra o editor.'})
        self.assertIn('Abra o editor', self.app.start_local_pipeline.call_args.kwargs['startup_prompt'])
        runtime = SimpleNamespace(submit=Mock(return_value=True))
        self.app._pipeline_runtime = runtime
        self.app._pipeline_running = True
        self.app._pipeline_startup = (runtime, 'Objetivo confirmado')
        self.app.append = Mock()
        self.assertTrue(self.app._submit_pipeline_startup())
        self.assertFalse(self.app._submit_pipeline_startup())
        runtime.submit.assert_called_once_with('text', 'Objetivo confirmado')
