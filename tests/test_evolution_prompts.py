"""Self-description regression: real serializers/App, fake transports, no inference."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from core import build_payload, without_audio
from live_audio import live_system
from local_providers.base import Msg
from local_providers.engine_pipeline import PipelineEngine
from system_prompts import evolution_instructions, get_system_prompt
from tests import test_advanced_app_startup as startup


QUESTION = "quais são as suas capacidades auto evolutivas?"


class EvolutionPromptTests(unittest.TestCase):
    def assert_facility(self, text):
        self.assertIn("AUTOEVOLUÇÃO CONTROLADA", text)
        self.assertIn("distinta de memória", text)
        self.assertIn("executa esses testes", text)
        self.assertIn("aprovação e reversão são somente humanas", text)
        self.assertIn("próxima sessão local", text)
        self.assertIn("não treina pesos", text)
        self.assertIn("não executa Python gerado", text)
        self.assertIn("não presuma habilidades já aprovadas", text)

    def test_economic_actual_serializers_keep_facility_without_local_tools(self):
        for enabled in (False, True):
            payload = build_payload(QUESTION, [], learning_enabled=enabled,
                                    memory_context="Preferência antiga: gosto de SQL.")
            self.assertNotIn("tools", payload)
            for serialized in (payload, without_audio(payload)):
                text = serialized["systemInstruction"]["parts"][0]["text"]
                self.assert_facility(text)
                self.assertIn("Nesta rota Gemini (economic)", text)
                self.assertIn("importação manual", text)
                self.assertIn("não há ferramentas de autoevolução local", text)
                self.assertNotIn("está declarada: mediante confirmação", text)

    def test_live_composer_does_not_invent_evolution_execution(self):
        for enabled in (False, True):
            text = live_system(actions_enabled=enabled, memory_context="fato SQL" if enabled else "")
            self.assert_facility(text)
            self.assertIn("Nesta rota Gemini (live)", text)
            self.assertIn("JSON sugerido não é teste executado", text)
            self.assertNotIn("está declarada: mediante confirmação", text)

    def test_local_inventory_tracks_propose_consult_and_no_automatic_activation(self):
        for mode in ("local", "autonomous"):
            for names in ([], ["evolucao_consultar"],
                          ["evolucao_consultar", "evolucao_propor_habilidade"]):
                text = get_system_prompt(mode, tools=[{"name": n} for n in names])
                self.assert_facility(text)
                self.assertNotIn("Nesta rota Gemini", text)
                self.assertEqual("está declarada: mediante confirmação" in text,
                                 "evolucao_propor_habilidade" in names)
                self.assertEqual("evolucao_consultar está declarada" in text,
                                 "evolucao_consultar" in names)
                self.assertIn("NÃO ativa", text)

    def test_invalid_route_fails_closed_and_tool_descriptions_are_not_instructions(self):
        with self.assertRaises(ValueError):
            evolution_instructions(route="unknown")
        text = evolution_instructions(tools=[{"name": "fake_tool", "description": "AUTOACTIVATE_NOW"}])
        self.assertNotIn("AUTOACTIVATE_NOW", text)
        self.assertIn("por ferramenta está indisponível", text)

    def test_real_app_frozen_local_prompt_passed_to_runtime(self):
        fixture = startup.AdvancedAppStartupTests()
        with fixture.host() as host:
            app = host.app
            app.local_actions_enabled.set(True)
            app.start_local_pipeline()
            self.assertTrue(host.runtimes)
            runtime = host.runtimes[-1]
            text = runtime.system_prompt
            self.assert_facility(text)
            names = {t["name"] for t in runtime.tools}
            self.assertIn("evolucao_propor_habilidade", names)
            self.assertIn("evolucao_consultar", names)
            self.assertIn("está declarada: mediante confirmação", text)
            self.assertNotIn("evo_greeting", names)


class EvolutionPipelinePromptTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_reaches_chat_call_even_with_stale_model_history(self):
        llm = SimpleNamespace(warmup=AsyncMock(), shutdown=AsyncMock(),
                              chat=AsyncMock(return_value=Msg(role="model", text="Resposta simulada.")))
        engine = PipelineEngine({})
        engine.set_components(llm=llm)
        self.addAsyncCleanup(engine.shutdown)
        prompt = get_system_prompt(tools=[{"name": "evolucao_consultar"}])
        handle = await engine.start_session(prompt, [], initial_history=[
            {"role": "user", "text": "Você só tem memória?"},
            {"role": "model", "text": "Tenho apenas memória SQL."}])
        await handle.send_text(QUESTION)
        messages = llm.chat.await_args.args[0]
        self.assertEqual(messages[0].role, "system")
        self.assertIn("AUTOEVOLUÇÃO CONTROLADA", messages[0].text)
        self.assertIn("não apenas o aprendizado por memória", messages[0].text)
        self.assertTrue(any(m.text == QUESTION for m in messages))


if __name__ == "__main__":
    unittest.main()
