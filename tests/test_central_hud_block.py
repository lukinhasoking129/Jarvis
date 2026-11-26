"""Bloco 'hud' e sinal 'spoken' do snapshot da Central (central_web_host.py).

Sem Tk: o app é um SimpleNamespace com uma Var simples (get()).
"""
import collections
import types
import unittest

import central_web_host as bridge


class Var:
    """Imita tk.BooleanVar: só get()."""

    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value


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
                         {'panel_on_top': True, 'compact_on_top': True})

    def test_panel_desligado_so_afeta_o_painel(self):
        app = types.SimpleNamespace(panel_on_top=Var(False), compact_on_top=Var(True))
        self.assertEqual(bridge._hud_block(app),
                         {'panel_on_top': False, 'compact_on_top': True})

    def test_compact_desligado_so_afeta_o_compacto(self):
        app = types.SimpleNamespace(panel_on_top=Var(True), compact_on_top=Var(False))
        self.assertEqual(bridge._hud_block(app),
                         {'panel_on_top': True, 'compact_on_top': False})

    def test_get_que_falha_conta_como_ligado(self):
        app = types.SimpleNamespace(panel_on_top=Quebrada(), compact_on_top=Quebrada())
        self.assertEqual(bridge._hud_block(app),
                         {'panel_on_top': True, 'compact_on_top': True})

    def test_objeto_qualquer_nao_desliga(self):
        app = types.SimpleNamespace(panel_on_top=object(), compact_on_top=None)
        self.assertEqual(bridge._hud_block(app),
                         {'panel_on_top': True, 'compact_on_top': True})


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

    def test_speak_enabled_que_falha_conta_como_nao_falada(self):
        app = make_app(speak_enabled=Quebrada())
        bridge.remember(app, bridge.appearance.DEFAULT['name'], "oi")
        self.assertIs(app._central_messages[-1]['spoken'], False)

    def test_mensagem_do_usuario_nao_tem_chave_spoken(self):
        app = make_app(speak_enabled=Var(True))
        bridge.remember(app, 'Você', "olá")
        self.assertEqual(app._central_messages[-1]['role'], 'user')
        self.assertNotIn('spoken', app._central_messages[-1])


if __name__ == '__main__':
    unittest.main()
