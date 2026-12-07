"""Blocos 'hud' e 'conversation', nomes dos dispositivos, sinal 'spoken' e o comando
conversation_mode do host da Central (central_web_host.py).

Sem Tk: o app é um SimpleNamespace com uma Var simples (get/set).
"""
import collections
import types
import unittest
from unittest import mock

import central_web_host as bridge


class Var:
    """Imita tk.BooleanVar/StringVar: get() e set()."""

    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


class Quebrada:
    """Variável cujo get() sempre falha."""

    def get(self):
        raise RuntimeError("tk morto")


def make_app(**overrides):
    state = dict(_central_messages=collections.deque(maxlen=40))
    state.update(overrides)
    return types.SimpleNamespace(**state)


class HudBlockTests(unittest.TestCase):
    def test_sem_atributos_os_dois_ficam_ligados(self):
        self.assertEqual(bridge._hud_block(types.SimpleNamespace()),
                         {'panel_on_top': True, 'compact_on_top': True, 'motion': 'sistema'})

    def test_panel_desligado_so_afeta_o_painel(self):
        app = types.SimpleNamespace(panel_on_top=Var(False), compact_on_top=Var(True))
        self.assertEqual(bridge._hud_block(app),
                         {'panel_on_top': False, 'compact_on_top': True, 'motion': 'sistema'})

    def test_compact_desligado_so_afeta_o_compacto(self):
        app = types.SimpleNamespace(panel_on_top=Var(True), compact_on_top=Var(False))
        self.assertEqual(bridge._hud_block(app),
                         {'panel_on_top': True, 'compact_on_top': False, 'motion': 'sistema'})

    def test_get_que_falha_conta_como_ligado(self):
        app = types.SimpleNamespace(panel_on_top=Quebrada(), compact_on_top=Quebrada())
        self.assertEqual(bridge._hud_block(app),
                         {'panel_on_top': True, 'compact_on_top': True, 'motion': 'sistema'})

    def test_objeto_qualquer_nao_desliga(self):
        app = types.SimpleNamespace(panel_on_top=object(), compact_on_top=None)
        self.assertEqual(bridge._hud_block(app),
                         {'panel_on_top': True, 'compact_on_top': True, 'motion': 'sistema'})

    def test_motion_vem_da_preferencia(self):
        app = types.SimpleNamespace(panel_on_top=Var(True), compact_on_top=Var(True),
                                    motion_preference=Var('reduzido'))
        self.assertEqual(bridge._hud_block(app)['motion'], 'reduzido')

    def test_motion_valor_estranho_ou_erro_vira_sistema(self):
        for value in ('xyz', None, 3):
            with self.subTest(value=value):
                app = types.SimpleNamespace(panel_on_top=Var(True), compact_on_top=Var(True),
                                            motion_preference=Var(value))
                self.assertEqual(bridge._hud_block(app)['motion'], 'sistema')
        app = types.SimpleNamespace(panel_on_top=Var(True), compact_on_top=Var(True),
                                    motion_preference=Quebrada())
        self.assertEqual(bridge._hud_block(app)['motion'], 'sistema')

    def test_motion_sem_atributo_vira_sistema(self):
        self.assertEqual(bridge._hud_block(types.SimpleNamespace())['motion'], 'sistema')


class SpokenSignalTests(unittest.TestCase):
    def test_resposta_do_assistente_com_voz_ligada_marca_falada(self):
        app = make_app(speak_enabled=Var(True))
        bridge.remember(app, bridge.appearance.DEFAULT['name'], "oi")
        self.assertIs(app._central_messages[-1]['spoken'], True)
        self.assertEqual(app._central_messages[-1]['role'], 'assistant')

    def test_resposta_do_assistente_com_tudo_desligado_nao_marca_falada(self):
        app = make_app(speak_enabled=Var(False), live_active=False,
                       _pipeline_running=False, force_speech=False)
        bridge.remember(app, bridge.appearance.DEFAULT['name'], "oi")
        self.assertIs(app._central_messages[-1]['spoken'], False)

    def test_voz_ao_vivo_ativa_marca_falada(self):
        app = make_app(speak_enabled=Var(False), live_active=True)
        bridge.remember(app, bridge.appearance.DEFAULT['name'], "oi")
        self.assertIs(app._central_messages[-1]['spoken'], True)

    def test_pipeline_local_rodando_marca_falada(self):
        app = make_app(speak_enabled=Var(False), _pipeline_running=True)
        bridge.remember(app, bridge.appearance.DEFAULT['name'], "oi")
        self.assertIs(app._central_messages[-1]['spoken'], True)

    def test_force_speech_marca_falada(self):
        app = make_app(speak_enabled=Var(False), force_speech=True)
        bridge.remember(app, bridge.appearance.DEFAULT['name'], "oi")
        self.assertIs(app._central_messages[-1]['spoken'], True)

    def test_turno_ao_vivo_nao_falado_marca_nao_falada(self):
        app = make_app(speak_enabled=Var(True), live_active=True, _live_turn_unspoken=True)
        bridge.remember(app, bridge.appearance.DEFAULT['name'], "oi")
        self.assertIs(app._central_messages[-1]['spoken'], False)

    def test_turno_ao_vivo_falado_marca_falada(self):
        app = make_app(speak_enabled=Var(False), live_active=True, _live_turn_unspoken=False)
        bridge.remember(app, bridge.appearance.DEFAULT['name'], "oi")
        self.assertIs(app._central_messages[-1]['spoken'], True)

    def test_speak_enabled_que_falha_conta_como_nao_falada(self):
        app = make_app(speak_enabled=Quebrada())
        bridge.remember(app, bridge.appearance.DEFAULT['name'], "oi")
        self.assertIs(app._central_messages[-1]['spoken'], False)

    def test_mensagem_do_usuario_nao_tem_chave_spoken(self):
        app = make_app(speak_enabled=Var(True))
        bridge.remember(app, 'Você', "olá")
        self.assertEqual(app._central_messages[-1]['role'], 'user')
        self.assertNotIn('spoken', app._central_messages[-1])


class DeviceNameTests(unittest.TestCase):
    def test_nome_salvo_vai_para_o_medidor(self):
        app = types.SimpleNamespace(audio_preference={'name': 'Microfone USB', 'hostapi': 'WASAPI'})
        self.assertEqual(bridge._device_name(app, 'audio_preference'), 'Microfone USB')

    def test_sem_preferencia_ou_forma_estranha_vira_padrao(self):
        for value in (None, 'Microfone', {'hostapi': 'MME'}, {'name': 3}, ['x']):
            with self.subTest(value=value):
                app = types.SimpleNamespace(output_preference=value)
                self.assertEqual(bridge._device_name(app, 'output_preference'), '')
        self.assertEqual(bridge._device_name(types.SimpleNamespace(), 'output_preference'), '')

    def test_nome_longo_e_cortado(self):
        app = types.SimpleNamespace(audio_preference={'name': 'é' * 200, 'hostapi': 'MME'})
        self.assertLessEqual(len(bridge._device_name(app, 'audio_preference').encode('utf-8')), 120)


class ConversationModeTests(unittest.TestCase):
    """Troca do modo na barra da conversa (P11, decisão 5A): só nesta sessão, nada em disco."""

    def setUp(self):
        from assistente import conversation_mode_label
        self.label = conversation_mode_label
        patcher = mock.patch.object(bridge, 'snapshot', return_value={'ok': 1})
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, mode='economico', **flags):
        return types.SimpleNamespace(conversation_mode=Var(self.label(mode)), status=Var(''),
                                     default_conversation_mode='economico',
                                     save_audio_preferences=mock.Mock(), _central_server=mock.Mock(),
                                     **flags)

    def test_bloco_traz_o_id_do_modo_atual(self):
        for mode in ('economico', 'ao_vivo', 'local'):
            with self.subTest(mode=mode):
                self.assertEqual(bridge._conversation_block(self.make(mode)), {'mode': mode, 'active': False})

    def test_bloco_marca_conversa_ativa(self):
        self.assertEqual(bridge._conversation_block(self.make('local', busy=True)), {'mode': 'local', 'active': True})

    def test_bloco_sem_modo_conhecido(self):
        app = self.make()
        app.conversation_mode = Var('outro rótulo')
        self.assertEqual(bridge._conversation_block(app)['mode'], None)
        self.assertEqual(bridge._conversation_block(types.SimpleNamespace())['mode'], None)
        app.conversation_mode = Quebrada()
        self.assertEqual(bridge._conversation_block(app)['mode'], None)

    def test_troca_sem_conversa_muda_so_a_sessao(self):
        app = self.make('economico')
        bridge._command(app, {'type': 'conversation_mode', 'mode': 'ao_vivo'})
        self.assertEqual(app.conversation_mode.get(), self.label('ao_vivo'))
        self.assertEqual(app.default_conversation_mode, 'economico')
        app.save_audio_preferences.assert_not_called()
        app._central_server.publish.assert_called_once_with({'ok': 1})

    def test_troca_com_conversa_ativa_e_recusada(self):
        for flag in ('busy', 'live_active', 'recording', 'request_inflight', '_pipeline_running'):
            with self.subTest(flag=flag):
                app = self.make('economico', **{flag: True})
                bridge._command(app, {'type': 'conversation_mode', 'mode': 'local'})
                self.assertEqual(app.conversation_mode.get(), self.label('economico'))
                self.assertEqual(app.status.get(), 'Encerre a conversa antes de trocar o modo.')
                app._central_server.publish.assert_called_once_with({'ok': 1})

    def test_pipeline_ainda_vivo_tambem_recusa(self):
        app = self.make('economico', pipeline_thread=types.SimpleNamespace(is_alive=lambda: True))
        bridge._command(app, {'type': 'conversation_mode', 'mode': 'local'})
        self.assertEqual(app.conversation_mode.get(), self.label('economico'))


class HubStudyTests(unittest.TestCase):
    def test_configurar_estudo_nao_abre_mais_a_janela_tk(self):
        self.assertNotIn('open_study', bridge._HUB_OPEN)


if __name__ == '__main__':
    unittest.main()
