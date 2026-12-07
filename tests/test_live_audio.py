import asyncio
from contextlib import nullcontext
import queue
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from actions import ACTION_DECLARATIONS
from core import LIVE_LOCATION, Ledger
from device_audio import DeviceAudioError
from live_audio import (LIVE_OPEN_TIMEOUT_SECONDS, LiveConversation, LiveJob,
                        LiveNoiseGate, PcmPlaybackBuffer, describe_live_error,
                        live_system)


class PlaybackBufferTests(unittest.TestCase):
    def test_read_pads_and_clear_drops_pending_audio(self):
        buffer = PcmPlaybackBuffer()
        buffer.append(b"1234")
        self.assertEqual(buffer.read(2), b"12")
        self.assertEqual(buffer.read(4), b"34\0\0")
        buffer.append(b"old answer")
        buffer.clear()
        self.assertEqual(buffer.read(3), b"\0\0\0")

    def test_invalid_audio_is_ignored(self):
        buffer = PcmPlaybackBuffer()
        buffer.append(None)
        buffer.append("")
        self.assertEqual(len(buffer), 0)


class NoiseGateTests(unittest.TestCase):
    def test_short_noise_is_zeroed_but_sustained_voice_keeps_preroll(self):
        import numpy as np
        gate = LiveNoiseGate(start_frames=3, tail_frames=3, pending_frames=3)
        quiet = np.zeros(640, dtype="float32")
        click = np.full(640, .05, dtype="float32")
        voice = np.full(640, .02, dtype="float32")
        outputs = []
        for block in (quiet, click, quiet, quiet, quiet, quiet):
            outputs.extend(gate.feed(block))
        self.assertTrue(outputs)
        self.assertTrue(all(float(abs(block).max()) == 0 for block in outputs))

        gate = LiveNoiseGate(start_frames=3, tail_frames=3, pending_frames=5)
        outputs = []
        for block in (quiet, voice, voice, voice):
            outputs.extend(gate.feed(block))
        self.assertEqual(len(outputs), 4)
        self.assertGreater(float(abs(outputs[-1]).max()), 0)

    def test_sql_prompt_forbids_unverified_identifiers(self):
        prompt = live_system(screen_enabled=True, actions_enabled=True)
        self.assertIn("Nunca invente tabela, coluna, parâmetro", prompt)
        self.assertIn("abrir_arquivo_autorizado", prompt)


class LivePromptVoiceTests(unittest.TestCase):
    def test_live_prompt_does_not_fix_voice_gender_or_age(self):
        prompts = (live_system(),
                   live_system(screen_enabled=True, actions_enabled=True, wake_word_enabled=True))
        for prompt in prompts:
            lowered = " ".join(prompt.lower().split())
            self.assertNotIn("masculina", lowered)
            self.assertNotIn("madura", lowered)
            self.assertNotIn("feminina", lowered)
            self.assertIn("natural, calma e calorosa", lowered)


class ReceiveTests(unittest.TestCase):
    def test_session_keeps_screen_and_optional_confirmation_choices(self):
        live = LiveConversation(queue.Queue(), object())
        with patch("live_audio.threading.Thread") as thread:
            identifier = live.start(
                object(), screen_enabled=True, actions_enabled=True,
                confirmations_enabled=False)
        self.assertEqual(identifier, 1)
        self.assertTrue(live.job.screen_enabled)
        self.assertFalse(live.job.confirmations_enabled)
        thread.return_value.start.assert_called_once()

    def test_interruption_flushes_audio_and_completed_transcript_is_emitted(self):
        events = queue.Queue()
        live = LiveConversation(events, object())
        job = LiveJob(7)
        job.playback.append(b"resposta antiga")

        class Transcription:
            text = "Tudo certo, Lucas."
        class Content:
            interrupted = True
            output_transcription = Transcription()
            turn_complete = True
        class Message:
            usage_metadata = {"promptTokenCount": 3}
            server_content = Content()
            data = b"nova"
        class Session:
            def receive(self):
                async def messages():
                    yield Message()
                    job.stop.set()
                return messages()

        asyncio.run(live._receive_audio(job, Session()))
        emitted = list(events.queue)
        self.assertIn(("live_event", (7, "interrupted",
                      "Interrupção detectada; áudio anterior descartado.")), emitted)
        self.assertIn(("live_event", (7, "turn", "Tudo certo, Lucas.")), emitted)
        self.assertEqual(job.last_usage, {"promptTokenCount": 3})
        self.assertEqual(job.playback.read(4), b"nova")

    def test_error_text_hides_api_key(self):
        key = "AIza" + "A" * 35
        text = describe_live_error(Exception("403 PERMISSION_DENIED " + key))
        self.assertIn("Acesso negado", text)
        self.assertNotIn(key, text)

    def test_sdk_client_reuses_explicit_vertex_credentials_and_native_audio_config(self):
        events = queue.Queue()
        live = LiveConversation(events, object())
        job = LiveJob(8)
        seen = {}

        class Value:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        class Modality:
            AUDIO = "AUDIO"
        class StartSensitivity:
            START_SENSITIVITY_LOW = "LOW"
        fake_types = SimpleNamespace(
            HttpOptions=Value, LiveConnectConfig=Value, SpeechConfig=Value,
            VoiceConfig=Value, PrebuiltVoiceConfig=Value,
            AudioTranscriptionConfig=Value, RealtimeInputConfig=Value,
            AutomaticActivityDetection=Value, SessionResumptionConfig=Value,
            ContextWindowCompressionConfig=Value, SlidingWindow=Value,
            ProactivityConfig=Value, FunctionResponse=Value, Modality=Modality,
            StartSensitivity=StartSensitivity)

        class Connect:
            async def __aenter__(self):
                return object()
            async def __aexit__(self, *args):
                return False
        class Live:
            def connect(self, **kwargs):
                seen["connect"] = kwargs
                return Connect()
        class Aio:
            live = Live()
            async def aclose(self):
                seen["closed"] = True
        class Client:
            aio = Aio()
        class Genai:
            @staticmethod
            def Client(**kwargs):
                seen["client"] = kwargs
                return Client()

        connection = SimpleNamespace(project="jarvis-test", credentials=object())
        async def drive(*args):
            job.stop.set()
            return "stop"
        live._drive_session = drive
        asyncio.run(live._run(job, connection, queue.Queue(), 16000,
                              __import__("threading").Event(), __import__("threading").Event(),
                              "Gacrux", .9, False, False, False, "ledger-id",
                              Genai, fake_types))
        self.assertTrue(seen["client"]["enterprise"])
        self.assertEqual(seen["client"]["location"], LIVE_LOCATION)
        self.assertIs(seen["client"]["credentials"], connection.credentials)
        self.assertEqual(seen["client"]["http_options"].async_client_args,
                         {"open_timeout": LIVE_OPEN_TIMEOUT_SECONDS})
        config = seen["connect"]["config"]
        self.assertEqual(config.response_modalities, ["AUDIO"])
        self.assertTrue(config.enable_affective_dialog)
        self.assertEqual(config.context_window_compression.trigger_tokens, 100000)
        self.assertEqual(config.context_window_compression.sliding_window.target_tokens, 4000)
        self.assertEqual(config.speech_config.language_code, "pt-BR")
        self.assertEqual(config.speech_config.voice_config.prebuilt_voice_config.voice_name,
                         "Gacrux")
        self.assertEqual(
            config.realtime_input_config.automatic_activity_detection.start_of_speech_sensitivity,
            "LOW")
        self.assertTrue(seen["closed"])

    def test_detail_request_requires_an_active_healthy_shared_screen(self):
        live = LiveConversation(queue.Queue(), object())
        self.assertFalse(live.request_detail())
        live.job = LiveJob(82, screen_enabled=True)
        self.assertTrue(live.request_detail())
        self.assertTrue(live.job.detail_requested.is_set())
        live.job.vision_failed = True
        self.assertFalse(live.request_detail())

    def test_opening_handshake_timeout_is_retried_once_before_media(self):
        events = queue.Queue()
        live = LiveConversation(events, object())
        job = LiveJob(81)
        seen = {"attempts": 0, "drives": 0}

        class Value:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        class Modality:
            AUDIO = "AUDIO"
        fake_types = SimpleNamespace(
            HttpOptions=Value, LiveConnectConfig=Value, SpeechConfig=Value,
            VoiceConfig=Value, PrebuiltVoiceConfig=Value,
            AudioTranscriptionConfig=Value, RealtimeInputConfig=Value,
            AutomaticActivityDetection=Value, SessionResumptionConfig=Value,
            ContextWindowCompressionConfig=Value, SlidingWindow=Value,
            ProactivityConfig=Value, FunctionResponse=Value, Modality=Modality)

        class Connect:
            async def __aenter__(self):
                seen["attempts"] += 1
                if seen["attempts"] == 1:
                    raise TimeoutError("timed out during opening handshake")
                return object()
            async def __aexit__(self, *args):
                return False
        class Live:
            def connect(self, **kwargs):
                return Connect()
        class Aio:
            live = Live()
            async def aclose(self):
                seen["closed"] = True
        class Client:
            aio = Aio()
        class Genai:
            @staticmethod
            def Client(**kwargs):
                return Client()

        async def drive(*args):
            seen["drives"] += 1
            job.stop.set()
            return "stop"

        live._drive_session = drive
        connection = SimpleNamespace(project="jarvis-test", credentials=object())
        blocks = queue.Queue()
        blocks.put(object())
        input_fault = __import__("threading").Event()
        input_fault.set()
        with patch("live_audio.asyncio.sleep", new=AsyncMock()) as sleep:
            asyncio.run(live._run(
                job, connection, blocks, 16000,
                input_fault, __import__("threading").Event(),
                "Gacrux", .9, False, False, False, "ledger-id", Genai, fake_types))

        self.assertEqual(seen["attempts"], 2)
        self.assertEqual(seen["drives"], 1)
        self.assertEqual(job.opening_retries, 1)
        self.assertTrue(blocks.empty())
        self.assertFalse(input_fault.is_set())
        sleep.assert_awaited_once()
        states = [value[2] for kind, value in list(events.queue)
                  if kind == "live_event" and value[1] == "state"]
        self.assertTrue(any("Nova tentativa segura 2/2" in state for state in states))
        self.assertTrue(any("segunda tentativa" in state for state in states))

    def test_opening_handshake_error_explains_network_and_safe_attempts(self):
        result = describe_live_error(
            TimeoutError("timed out during opening handshake"), opening_retries=1)
        self.assertIn("WebSocket HTTPS", result)
        self.assertIn("2 vezes", result)
        self.assertIn("Nenhuma dessas tentativas enviou áudio", result)
        self.assertNotIn("Nenhuma tentativa automática foi feita", result)

    def test_policy_close_for_unavailable_publisher_model_has_specific_hint(self):
        message = ("1008 None. Publisher model `projects/test/locations/global/"
                   "publishers/google/models/gemini-live-2.5-flash-native-audio` "
                   "was not found or the project does not have access to it")
        result = describe_live_error(Exception(message))
        self.assertIn("não disponibilizou", result)
        self.assertIn(LIVE_LOCATION, result)

    def test_session_does_not_stop_after_eight_completed_responses(self):
        events = queue.Queue()
        live = LiveConversation(events, object())
        job = LiveJob(9)

        class Content:
            interrupted = False
            output_transcription = None
            turn_complete = True
        class Message:
            usage_metadata = None
            server_content = Content()
            data = None
        class Session:
            calls = 0
            def receive(self):
                async def messages():
                    self.calls += 1
                    yield Message()
                    if self.calls >= 12:
                        job.stop.set()
                return messages()

        asyncio.run(live._receive_audio(job, Session()))
        self.assertTrue(job.stop.is_set())
        self.assertFalse(job.budget_ended)
        self.assertEqual(job.turns, 12)

    def test_goaway_uses_latest_resumption_handle(self):
        events = queue.Queue()
        live = LiveConversation(events, object())
        job = LiveJob(10)

        class Update:
            resumable = True
            new_handle = "resume-handle"
        class Message:
            usage_metadata = None
            session_resumption_update = Update()
            go_away = object()
            tool_call = None
            server_content = None
            data = None
        class Session:
            def receive(self):
                async def messages():
                    yield Message()
                return messages()

        outcome = asyncio.run(live._receive_audio(job, Session()))
        self.assertEqual(outcome, "resume")
        self.assertEqual(job.session_handle, "resume-handle")

    def test_local_action_is_not_executed_without_confirmation(self):
        events = queue.Queue()
        calls = []

        class Actions:
            def declarations(self, include_semantic=False):
                return ACTION_DECLARATIONS
            def describe(self, name, arguments):
                return "Abrir Calculadora"
            def focus_sensitive(self, name):
                return False
            def execute(self, name, arguments):
                calls.append((name, arguments))
                return {"ok": True}

        class FunctionResponse:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        class Session:
            response = None
            async def send_tool_response(self, function_responses):
                self.response = function_responses

        live = LiveConversation(events, object(), Actions())
        live._wait_for_approval = lambda job, pending: False
        job = LiveJob(11, actions_enabled=True)
        call = SimpleNamespace(id="call-1", name="abrir_aplicativo",
                               args={"nome": "calculadora"})
        session = Session()
        asyncio.run(live._handle_tool_calls(
            job, session, SimpleNamespace(function_calls=[call]),
            SimpleNamespace(FunctionResponse=FunctionResponse)))
        self.assertEqual(calls, [])
        self.assertFalse(session.response[0].response["ok"])
        emitted = list(events.queue)
        pending = next(value[2] for kind, value in emitted
                       if kind == "live_event" and value[1] == "action_request")
        self.assertEqual(pending.description, "Abrir Calculadora")

    def test_duplicate_local_action_in_same_turn_is_not_confirmed_or_executed_twice(self):
        events = queue.Queue()
        calls = []

        class Actions:
            def declarations(self, include_semantic=False):
                return ACTION_DECLARATIONS
            def describe(self, name, arguments):
                return "Digitar teste123"
            def focus_sensitive(self, name):
                return True
            def execute(self, name, arguments):
                calls.append((name, arguments))
                return {"ok": True}

        class FunctionResponse:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        class Session:
            responses = []
            async def send_tool_response(self, function_responses):
                self.responses.extend(function_responses)

        live = LiveConversation(events, object(), Actions())
        approvals = []

        def approve(job, pending):
            approvals.append(pending.description)
            return True

        live._wait_for_approval = approve
        job = LiveJob(12, actions_enabled=True)
        session = Session()
        first = SimpleNamespace(id="call-1", name="digitar_texto",
                                args={"texto": "teste123"})
        duplicate = SimpleNamespace(id="call-2", name="digitar_texto",
                                    args={"texto": "teste123"})

        asyncio.run(live._handle_tool_calls(
            job, session, SimpleNamespace(function_calls=[first]),
            SimpleNamespace(FunctionResponse=FunctionResponse)))
        asyncio.run(live._handle_tool_calls(
            job, session, SimpleNamespace(function_calls=[duplicate]),
            SimpleNamespace(FunctionResponse=FunctionResponse)))

        self.assertEqual(approvals, ["Digitar teste123"])
        self.assertEqual(calls, [("digitar_texto", {"texto": "teste123"})])
        self.assertFalse(session.responses[-1].response["ok"])
        self.assertIn("não será repetida", session.responses[-1].response["erro"])

    def test_legacy_confirmation_toggle_cannot_bypass_os_confirmation(self):
        events = queue.Queue()
        calls = []

        class Actions:
            def declarations(self, include_semantic=False):
                return ACTION_DECLARATIONS
            def describe(self, name, arguments):
                return "Focar Opera GX"
            def focus_sensitive(self, name):
                return False
            def execute(self, name, arguments):
                calls.append((name, arguments))
                return {"ok": True}

        class FunctionResponse:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        class Session:
            response = None
            async def send_tool_response(self, function_responses):
                self.response = function_responses

        live = LiveConversation(events, object(), Actions())
        live._wait_for_approval = lambda *args: True
        job = LiveJob(13, actions_enabled=True, confirmations_enabled=False)
        session = Session()
        call = SimpleNamespace(id="call-auto", name="focar_janela",
                               args={"titulo": "Opera GX"})

        asyncio.run(live._handle_tool_calls(
            job, session, SimpleNamespace(function_calls=[call]),
            SimpleNamespace(FunctionResponse=FunctionResponse)))

        self.assertEqual(calls, [("focar_janela", {"titulo": "Opera GX"})])
        self.assertTrue(session.response[0].response["ok"])
        emitted = list(events.queue)
        self.assertTrue(any(value[1] == "action_request" for kind, value in emitted
                            if kind == "live_event"))
        self.assertFalse(any(value[1] == "action_auto" for kind, value in emitted
                             if kind == "live_event"))

    def test_screen_click_is_rejected_when_vision_was_not_enabled(self):
        events = queue.Queue()

        class Actions:
            def declarations(self, include_semantic=False):
                return ACTION_DECLARATIONS
            def describe(self, name, arguments):
                raise AssertionError("A validação deve acontecer antes da confirmação.")

        class FunctionResponse:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        class Session:
            response = None
            async def send_tool_response(self, function_responses):
                self.response = function_responses

        live = LiveConversation(events, object(), Actions())
        job = LiveJob(14, actions_enabled=True, screen_enabled=False, confirmations_enabled=False)
        session = Session()
        call = SimpleNamespace(id="click-1", name="clicar_tela",
                               args={"x": 500, "y": 500})

        asyncio.run(live._handle_tool_calls(
            job, session, SimpleNamespace(function_calls=[call]),
            SimpleNamespace(FunctionResponse=FunctionResponse)))

        self.assertFalse(session.response[0].response["ok"])
        self.assertIn("tela não está compartilhada", session.response[0].response["erro"])

    def test_screen_click_requires_main_monitor_coordinate_space(self):
        events = queue.Queue()

        class Actions:
            def declarations(self, include_semantic=False):
                return ACTION_DECLARATIONS
            def describe(self, name, arguments):
                raise AssertionError("A validação deve acontecer antes da confirmação.")

        class FunctionResponse:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        class Session:
            response = None
            async def send_tool_response(self, function_responses):
                self.response = function_responses

        live = LiveConversation(events, object(), Actions())
        job = LiveJob(141, actions_enabled=True, screen_enabled=True, vision_scope="active",
                      confirmations_enabled=False)
        session = Session()
        call = SimpleNamespace(id="click-active", name="clicar_tela",
                               args={"x": 500, "y": 500})
        asyncio.run(live._handle_tool_calls(
            job, session, SimpleNamespace(function_calls=[call]),
            SimpleNamespace(FunctionResponse=FunctionResponse)))
        self.assertFalse(session.response[0].response["ok"])
        self.assertIn("monitor principal", session.response[0].response["erro"])

    def test_memory_write_without_review_inbox_is_not_saved(self):
        events = queue.Queue()
        calls = []

        class Memory:
            def declarations(self):
                return [{"name": "registrar_memoria", "parameters": {"type": "OBJECT"}}]
            @staticmethod
            def is_tool(name):
                return name == "registrar_memoria"
            def execute_tool(self, name, arguments, source):
                calls.append((name, arguments, source))
                return {"ok": True, "summary": "Preferência atualizada: voz"}

        class FunctionResponse:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        class Session:
            response = None
            async def send_tool_response(self, function_responses):
                self.response = function_responses

        live = LiveConversation(events, object(), memory=Memory())
        live._wait_for_approval = lambda *args: self.fail(
            "Ferramentas de memória não devem abrir confirmação de ação local.")
        job = LiveJob(15, confirmations_enabled=True, memory_enabled=True)
        call = SimpleNamespace(id="memory-1", name="registrar_memoria", args={
            "tipo": "preferencia", "titulo": "voz", "conteudo": "masculina"})
        session = Session()

        asyncio.run(live._handle_tool_calls(
            job, session, SimpleNamespace(function_calls=[call]),
            SimpleNamespace(FunctionResponse=FunctionResponse)))

        self.assertEqual(calls, [])
        self.assertEqual(job.memories_saved, 0)
        self.assertFalse(session.response[0].response["ok"])
        self.assertFalse(any(value[1] == "memory_saved" for kind, value in events.queue
                             if kind == "live_event"))

    def test_multistep_plan_is_displayed_without_executing_an_action(self):
        events = queue.Queue()

        class FunctionResponse:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)
        class Session:
            response = None
            async def send_tool_response(self, function_responses):
                self.response = function_responses

        live = LiveConversation(events, object())
        job = LiveJob(16, actions_enabled=True)
        call = SimpleNamespace(id="plan-1", name="planejar_tarefa", args={
            "objetivo": "Abrir e consultar o projeto",
            "passos": ["Abrir o SQL Developer", "Localizar a consulta"]})
        session = Session()
        asyncio.run(live._handle_tool_calls(
            job, session, SimpleNamespace(function_calls=[call]),
            SimpleNamespace(FunctionResponse=FunctionResponse)))
        self.assertTrue(session.response[0].response["ok"])
        plan = next(value[2] for kind, value in events.queue
                    if kind == "live_event" and value[1] == "plan")
        self.assertEqual(len(plan["passos"]), 2)


class LiveOutputDeviceTests(unittest.TestCase):
    """Alto-falante e volume escolhidos no ao vivo, com sounddevice falso."""
    PREF = {"name": "Fone X", "hostapi": "MME"}

    def setUp(self):
        self.events = queue.Queue()
        self.ledger = SimpleNamespace(reserve=Mock(return_value="reservation"), release=Mock())
        self.live = LiveConversation(self.events, self.ledger)

    def fake_sd(self):
        return SimpleNamespace(InputStream=Mock(return_value=nullcontext()),
                               OutputStream=Mock(return_value=nullcontext()),
                               check_output_settings=Mock())

    def errors(self):
        return [item[1][2] for item in self.events.queue if item[1][1] == "error"]

    def run_work(self, job, fake_sd, *, output_preference=None, gain=None, resolve=None, on_run=None):
        # Importa numpy antes do patch.dict, como em test_live_external_voice.py.
        import numpy  # noqa: F401
        connection = SimpleNamespace(mode="vertex", validate=Mock(), load_auth=Mock())

        async def run(*args):
            if on_run is not None:
                on_run()
            job.stop.set()

        self.live.job = job
        self.live._run = run
        with patch.dict("sys.modules", {"sounddevice": fake_sd,
                                        "google": SimpleNamespace(genai=SimpleNamespace(types=object())),
                                        "google.genai": SimpleNamespace(types=object())}), \
             patch("live_audio.resolve_device", return_value=0), \
             patch("live_audio.input_rate", return_value=16000), \
             patch("device_audio.resolve_device", resolve or Mock(return_value=3)):
            self.live._work(job, connection, None, "Gacrux", .9, False, False, False,
                            output_preference=output_preference, gain=gain)

    def volume_played(self, gain, samples=(1000, -2000)):
        import numpy as np
        job = LiveJob(34)
        job.playback.append(np.array(samples, dtype="<i2").tobytes())
        fake_sd = self.fake_sd()
        played = []

        def on_run():
            outdata = np.zeros((len(samples), 1), dtype="int16")
            fake_sd.OutputStream.call_args.kwargs["callback"](outdata, len(samples), None, None)
            played.append(outdata[:, 0].tolist())

        self.run_work(job, fake_sd, gain=gain, on_run=on_run)
        return played[0]

    def test_saida_usa_alto_falante_escolhido(self):
        fake_sd = self.fake_sd()
        resolve = Mock(return_value=3)
        self.run_work(LiveJob(31), fake_sd, output_preference=self.PREF, resolve=resolve)
        resolve.assert_called_once_with(self.PREF, "output", sd=fake_sd)
        self.assertEqual(fake_sd.check_output_settings.call_args.kwargs["device"], 3)
        self.assertEqual(fake_sd.OutputStream.call_args.kwargs["device"], 3)

    def test_sem_escolha_usa_padrao(self):
        fake_sd = self.fake_sd()
        resolve = Mock(return_value=3)
        self.run_work(LiveJob(32), fake_sd, output_preference=None, resolve=resolve)
        resolve.assert_not_called()
        self.assertIsNone(fake_sd.check_output_settings.call_args.kwargs["device"])
        self.assertIsNone(fake_sd.OutputStream.call_args.kwargs["device"])

    def test_alto_falante_sumido_avisa(self):
        fake_sd = self.fake_sd()
        resolve = Mock(side_effect=DeviceAudioError("sumiu"))
        self.run_work(LiveJob(33), fake_sd, output_preference=self.PREF, resolve=resolve)
        self.assertEqual(self.errors(), [
            "O alto-falante escolhido não está conectado. Escolha outro em Configurações › Voz e áudio."])
        fake_sd.check_output_settings.assert_not_called()
        fake_sd.OutputStream.assert_not_called()

    def test_volume_reduz_amostras(self):
        self.assertEqual(self.volume_played(Mock(return_value=0.5)), [500, -1000])

    def test_volume_quebrado_nao_corta_som(self):
        for gain in (Mock(side_effect=RuntimeError("volume")), Mock(return_value="alto"),
                     Mock(return_value=float("nan"))):
            with self.subTest(gain=gain):
                self.assertEqual(self.volume_played(gain), [1000, -2000])


if __name__ == "__main__":
    unittest.main()
