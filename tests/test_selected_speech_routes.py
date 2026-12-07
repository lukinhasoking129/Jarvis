"""Real App route/lifecycle wiring with temp stores and captured speech/runtime.

No VoiceStudio server, Gemini request, model discovery, playback or audio device.
The existing owner-thread Tk fixture blocks sockets and physical audio as well.
"""
from contextlib import contextmanager
from copy import deepcopy
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests import test_advanced_app_startup as fixtures
import voicestudio_host


CONFIG = dict(voicestudio_host.DEFAULT_CONFIG, profile_id="authorized-profile")
SELECTED = {"tts_backend": "voicestudio", "voicestudio": CONFIG}


class CapturedSpeech:
    """Speech boundary only; construction never starts a thread or provider."""
    def __init__(self, events, config, output_preference=None, *, signals=None, gain=None):
        self.events = events
        self.config = deepcopy(config)
        self.output_preference = deepcopy(output_preference)
        self.signals = signals
        self.gain = gain
        self.generation = 1_000_000_001 + id(self)
        self.say = Mock(side_effect=self._say)
        self.stop = Mock(side_effect=self._stop)
        self.close = Mock(side_effect=self._stop)

    def _stop(self):
        self.generation += 1

    def _say(self, text):
        self._stop()
        self.say.return_value = self.generation
        return self.generation


class SelectedSpeechRouteTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.AdvancedAppStartupTests()

    @contextmanager
    def host(self, *, selected=False, audio=None):
        with self.fixture.host(audio=SELECTED if selected else audio) as h:
            workers = []

            def construct(*args, **kwargs):
                worker = CapturedSpeech(*args, **kwargs)
                workers.append(worker)
                return worker

            with patch("selected_speech.SelectedSpeech", side_effect=construct) as factory:
                h.workers = workers
                h.speech_factory = factory
                # The App and its validation/control methods remain real. Only
                # authentication/remote transport boundaries are replaced.
                h.app.connection = Mock(mode="vertex", label="Synthetic Gemini")
                h.app.live = Mock(spec=["start", "stop", "set_ptt"])
                h.app.live.start.side_effect = lambda *args, **kwargs: SimpleNamespace(
                    external_speech=kwargs["external_speech"])
                yield h

    @staticmethod
    def answer(h, text="Synthetic complete answer"):
        app = h.app
        if app.request_cancel is None:
            app.request_cancel = threading.Event()
        app.request_inflight = True
        app.events.put(("answer", ("Synthetic question", text, 0.25, 0.0, None, 0)))
        app.poll()

    @staticmethod
    def live_stopped(h, job):
        h.app.events.put(("live_event", (job, "stopped", {
            "amount": 0.0, "reserved": False, "reserved_amount": 0.0,
            "budget_ended": False, "error": False, "seconds": 0.25,
            "memories_saved": 0,
        })))
        h.app.poll()

    def test_economic_antonio_uses_edge_without_constructing_selected_speech(self):
        with self.host(audio={"tts_backend": "antonio"}) as h:
            self.answer(h)
            h.app.speaker.say.assert_called_once_with("Synthetic complete answer")
            h.speech_factory.assert_not_called()
            self.assertEqual(h.app.waiting_for_speech, h.app.speaker.say.return_value)
            self.assertEqual(h.app.last_answer, "Synthetic complete answer")
            self.assertFalse(h.app.request_inflight)

    def test_economic_explicit_omnivoice_reuses_selected_worker_and_never_edge(self):
        output = {"name": "Synthetic selected output", "hostapi": "WASAPI"}
        with self.host(selected=True) as h:
            h.app.output_preference = output
            self.answer(h)
            self.answer(h, "Second complete answer")
            h.speech_factory.assert_called_once()
            worker, = h.workers
            self.assertIs(worker.events, h.app.events)
            self.assertEqual(worker.config, CONFIG)
            self.assertEqual(worker.output_preference, output)
            self.assertIs(worker.signals, h.app._central_signals)
            self.assertEqual([call.args[0] for call in worker.say.call_args_list],
                             ["Synthetic complete answer", "Second complete answer"])
            self.assertEqual(h.app.waiting_for_speech, worker.say.return_value)
            h.app.speaker.say.assert_not_called()

    def test_economic_disabled_speech_never_constructs_either_output(self):
        for selected in (False, True):
            with self.subTest(selected=selected), self.host(selected=selected) as h:
                h.app.speak_enabled.set(False)
                self.answer(h)
                h.speech_factory.assert_not_called()
                h.app.speaker.say.assert_not_called()
                self.assertIsNone(h.app.waiting_for_speech)
                self.assertEqual(h.app.last_answer, "Synthetic complete answer")

    def test_economic_forced_spoken_reply_keeps_explicit_omnivoice_when_checkbox_off(self):
        with self.host(selected=True) as h:
            h.app.speak_enabled.set(False)
            h.app.force_speech = True
            self.answer(h)
            worker, = h.workers
            worker.say.assert_called_once_with("Synthetic complete answer")
            h.app.speaker.say.assert_not_called()
            self.assertEqual(h.app.waiting_for_speech, worker.generation)

    def test_explicit_replay_keeps_selected_omnivoice_when_checkbox_off(self):
        with self.host(selected=True) as h:
            h.app.speak_enabled.set(False)
            h.app.last_answer = "Synthetic explicit replay"
            h.app.replay()
            worker, = h.workers
            worker.say.assert_called_once_with("Synthetic explicit replay")
            h.app.speaker.say.assert_not_called()

    def test_economic_invalid_explicit_selection_preserves_answer_without_fallback(self):
        with self.host(selected=True) as h:
            h.app.tts_config_error = "Synthetic invalid selected voice"
            self.answer(h)
            h.speech_factory.assert_not_called()
            h.app.speaker.say.assert_not_called()
            self.assertIsNone(h.app.waiting_for_speech)
            self.assertEqual(h.app.last_answer, "Synthetic complete answer")
            self.assertEqual(h.app.speech_status.get(), "Synthetic invalid selected voice")

    def test_canceled_economic_answer_is_text_only(self):
        with self.host(selected=True) as h:
            h.app.request_cancel = threading.Event()
            h.app.request_cancel.set()
            self.answer(h)
            h.speech_factory.assert_not_called()
            h.app.speaker.say.assert_not_called()
            self.assertEqual(h.app.last_answer, "Synthetic complete answer")

    def test_replay_uses_current_explicit_selection_not_legacy_edge(self):
        with self.host(selected=True) as h:
            h.app.last_answer = "Synthetic replay answer"
            h.app.replay()
            worker, = h.workers
            worker.say.assert_called_once_with("Synthetic replay answer")
            h.app.speaker.say.assert_not_called()
            self.assertEqual(h.app.waiting_for_speech, worker.say.return_value)
            h.app.replay()
            worker.stop.assert_called()
            self.assertEqual(worker.say.call_count, 2)
            self.assertEqual(len(h.workers), 1)

    def test_antonio_replay_uses_edge_and_local_replay_stays_text_only(self):
        with self.host(audio={"tts_backend": "antonio"}) as h:
            h.app.last_answer = "Synthetic replay answer"
            h.app.replay()
            h.app.speaker.say.assert_called_once_with("Synthetic replay answer")
            h.app.conversation_mode.set(fixtures.assistente.CONVERSATION_MODES[2])
            h.app.replay()
            self.assertEqual(h.app.speaker.say.call_count, 1)
            h.speech_factory.assert_not_called()

    def test_invalid_selected_replay_does_not_fallback(self):
        with self.host(selected=True) as h:
            h.app.last_answer = "Synthetic replay answer"
            h.app.tts_config_error = "Synthetic invalid selected voice"
            h.app.replay()
            h.app.speaker.say.assert_not_called()
            h.speech_factory.assert_not_called()
            self.assertEqual(h.app.speech_status.get(), "Synthetic invalid selected voice")

    def test_live_explicit_selection_passes_owner_created_external_speech(self):
        with self.host(selected=True) as h:
            h.app.start_live_conversation(startup_prompt="Synthetic greeting")
            worker, = h.workers
            self.assertIs(h.app.live.start.call_args.kwargs["external_speech"], worker)
            self.assertIs(h.app.live_job.external_speech, worker)
            self.assertEqual(h.app.live.start.call_args.kwargs["startup_prompt"],
                             "Synthetic greeting")
            self.assertTrue(h.app.live_active)
            worker.say.assert_not_called()  # Live owns transcript dispatch.
            h.app.speaker.say.assert_not_called()

    def test_live_native_default_or_disabled_selection_passes_none(self):
        for selected in (False, True):
            with self.subTest(selected=selected), self.host(selected=selected) as h:
                if selected:
                    h.app.speak_enabled.set(False)
                h.app.start_live_conversation()
                self.assertIsNone(h.app.live.start.call_args.kwargs["external_speech"])
                h.speech_factory.assert_not_called()

    def test_live_restart_closes_old_manager_and_ignores_late_old_job_event(self):
        with self.host(selected=True) as h:
            h.app.start_live_conversation()
            old_job, old_worker = h.app.live_job, h.workers[0]
            h.app.pause_conversation()
            h.app.live.stop.assert_called_once()
            old_worker.stop.assert_called()
            self.live_stopped(h, old_job)
            self.assertFalse(h.app.live_active)
            h.app.start_live_conversation()
            new_job, new_worker = h.app.live_job, h.workers[1]
            old_worker.close.assert_called_once()
            self.assertIsNot(new_worker, old_worker)
            self.assertIs(new_job.external_speech, new_worker)
            self.live_stopped(h, old_job)
            self.assertTrue(h.app.live_active)
            self.assertIs(h.app.live_job, new_job)
            new_worker.close.assert_not_called()

    def test_invalid_selected_live_refuses_start_without_native_fallback(self):
        with self.host(selected=True) as h:
            h.app.tts_config_error = "Synthetic invalid selected voice"
            h.app.start_live_conversation()
            h.app.live.start.assert_not_called()
            h.speech_factory.assert_not_called()
            self.assertFalse(h.app.live_active)

    def test_local_omnivoice_suppresses_acceptance_ack_but_keeps_stage_callback(self):
        with self.host(selected=True) as h:
            runtime = self.fixture.start(h)
            self.assertIsNotNone(runtime)
            self.assertEqual(runtime.config.tts_id, "tts:voicestudio")
            self.assertNotIn("acceptance_ack", runtime.config.engine_config)
            self.assertTrue(callable(runtime.config.engine_config["on_stage"]))
            h.speech_factory.assert_not_called()  # Pipeline owns its own TTS provider.

    def test_default_local_keeps_existing_ack_callback(self):
        with self.host() as h:
            runtime = self.fixture.start(h)
            callback = runtime.config.engine_config["acceptance_ack"]
            with patch.object(h.app._voice_session, "acceptance_ack", return_value="Vou explicar."):
                self.assertEqual(callback("Synthetic explain request"), "Vou explicar.")
            with patch.object(h.app._voice_session, "acceptance_ack", return_value="Vou pesquisar."):
                self.assertIsNone(callback("Synthetic search request"))

    def test_local_stage_callback_tags_runtime_and_updates_real_owner_status(self):
        with self.host(selected=True) as h:
            runtime = self.fixture.start(h)
            callback = runtime.config.engine_config["on_stage"]
            event = {"stage": "generation", "status": "started"}
            callback(event)
            self.assertEqual(h.app._pipeline_result_queue.get_nowait(),
                             ("stage", (runtime, event)))
            for event, variable, expected in (
                ({"stage": "generation", "status": "started"}, "status", "Gerando texto"),
                ({"stage": "generation", "status": "completed", "elapsed_ms": 1250},
                 "status", "1.2s"),
                ({"stage": "synthesis", "status": "started"}, "status", "Texto pronto"),
                ({"stage": "synthesis", "status": "first_audio", "elapsed_ms": 2500},
                 "speech_status", "2.5s"),
                ({"stage": "synthesis", "status": "failed"}, "speech_status", "texto preservado"),
            ):
                with self.subTest(event=event):
                    callback(event)
                    h.app._poll_pipeline()
                    self.assertIn(expected, getattr(h.app, variable).get())

    def test_local_stale_or_stopped_runtime_stage_cannot_overwrite_new_session(self):
        with self.host(selected=True) as h:
            first = self.fixture.start(h)
            old_callback = first.config.engine_config["on_stage"]
            self.fixture.idle(h.app)
            second = self.fixture.start(h)
            self.assertIsNot(first, second)
            h.app.status.set("Current runtime status")
            h.app.speech_status.set("Current runtime speech")
            old_callback({"stage": "generation", "status": "started"})
            old_callback({"stage": "synthesis", "status": "failed"})
            h.app._poll_pipeline()
            self.assertEqual(h.app.status.get(), "Current runtime status")
            self.assertEqual(h.app.speech_status.get(), "Current runtime speech")
            h.app._pipeline_running = False
            second.config.engine_config["on_stage"]({"stage": "generation", "status": "started"})
            h.app._poll_pipeline()
            self.assertEqual(h.app.status.get(), "Current runtime status")

    def test_selected_current_completion_rearms_conversation_only_after_success(self):
        with self.host(selected=True) as h:
            self.answer(h)
            worker, = h.workers
            token = worker.generation
            h.app.conversation = True
            h.app.set_busy(True)
            h.app.events.put(("selected_speech_event", (
                worker, token, "speech_status", "Synthetic current speech status")))
            h.app.events.put(("selected_speech_event", (
                worker, token, "speech_done", (token, True))))
            with patch.object(h.app, "schedule_listen") as listen:
                h.app.poll()
                listen.assert_called_once()
            self.assertEqual(h.app.speech_status.get(), "Synthetic current speech status")
            self.assertIsNone(h.app.waiting_for_speech)
            self.assertFalse(h.app.busy)

    def test_selected_current_failure_pauses_without_fallback_or_rearm(self):
        with self.host(selected=True) as h:
            self.answer(h)
            worker, = h.workers
            token = worker.generation
            h.app.conversation = True
            h.app.events.put(("selected_speech_event", (
                worker, token, "speech_done", (token, False))))
            with patch.object(h.app, "schedule_listen") as listen:
                h.app.poll()
                listen.assert_not_called()
            self.assertFalse(h.app.conversation)
            self.assertIsNone(h.app.waiting_for_speech)
            self.assertIn("Texto preservado", h.app.status.get())
            h.app.speaker.say.assert_not_called()

    def test_selected_stale_queued_generation_cannot_mutate_status_or_rearm(self):
        with self.host(selected=True) as h:
            self.answer(h)
            worker, = h.workers
            stale_token = worker.generation
            worker.stop()
            h.app.waiting_for_speech = worker.generation
            h.app.conversation = True
            h.app.set_busy(True)
            h.app.speech_status.set("Current selected speech")
            for event_kind, event_value in (
                ("speech_status", "Stale selected speech"),
                ("speech_done", (stale_token, True)),
            ):
                h.app.events.put(("selected_speech_event", (
                    worker, stale_token, event_kind, event_value)))
            with patch.object(h.app, "schedule_listen") as listen:
                h.app.poll()
                listen.assert_not_called()
            self.assertEqual(h.app.speech_status.get(), "Current selected speech")
            self.assertEqual(h.app.waiting_for_speech, worker.generation)
            self.assertTrue(h.app.busy)
            h.app.conversation = False

    def test_selected_stale_replaced_manager_cannot_mutate_current_conversation(self):
        with self.host(selected=True) as h:
            self.answer(h)
            old_worker, = h.workers
            voicestudio_host.stop_remote(h.app, close=True)
            new_worker = voicestudio_host.remote_speech(h.app)
            self.assertIsNot(old_worker, new_worker)
            token = old_worker.generation
            # Deliberate token collision proves identity, not just generation,
            # is checked before delivering an already-queued stale event.
            new_worker.generation = token
            h.app.waiting_for_speech = token
            h.app.conversation = True
            h.app.set_busy(True)
            h.app.speech_status.set("Current manager speech")
            h.app.events.put(("selected_speech_event", (
                old_worker, token, "speech_status", "Old manager speech")))
            h.app.events.put(("selected_speech_event", (
                old_worker, token, "speech_done", (token, True))))
            with patch.object(h.app, "schedule_listen") as listen:
                h.app.poll()
                listen.assert_not_called()
            self.assertEqual(h.app.speech_status.get(), "Current manager speech")
            self.assertEqual(h.app.waiting_for_speech, token)
            self.assertTrue(h.app.busy)
            h.app.conversation = False

    def test_pause_cancels_selected_output_and_pending_economic_request(self):
        with self.host(selected=True) as h:
            self.answer(h)
            worker, = h.workers
            h.app.conversation = True
            h.app.pause_conversation()
            worker.stop.assert_called_once()
            worker.close.assert_not_called()
            self.assertTrue(h.app.request_cancel.is_set())
            self.assertIsNone(h.app.waiting_for_speech)
            self.assertFalse(h.app.conversation)
            h.app.speaker.stop.assert_called()
            h.app.voice.cancel.assert_called()

    def test_starting_microphone_and_ptt_cancel_selected_output(self):
        with self.host(selected=True) as h:
            self.answer(h)
            worker, = h.workers
            h.app.begin_mic()
            worker.stop.assert_called_once()
            h.app.voice.record.assert_called_once()
            h.app.recording = False
            h.app.busy = True  # PTT only interrupts; it cannot start another request.
            h.app._ptt_press()
            self.assertEqual(worker.stop.call_count, 2)
            worker.close.assert_not_called()

    def test_pause_active_local_runtime_cancels_without_joining_owner(self):
        with self.host(selected=True) as h:
            runtime = self.fixture.start(h)
            with patch.object(h.app.pipeline_thread, "is_alive", return_value=True), \
                    patch.object(h.app.pipeline_thread, "join") as join:
                h.app.pause_conversation()
                self.assertTrue(runtime.stop_event.is_set())
                self.assertTrue(runtime.playback_stop_event.is_set())
                self.assertFalse(h.app._pipeline_running)
                join.assert_not_called()

    def test_close_stops_runtime_and_closes_selected_manager_once(self):
        with self.host(selected=True) as h:
            self.answer(h)
            worker, = h.workers
            runtime = self.fixture.start(h)
            h.app.close()
            self.assertTrue(h.app.closed)
            self.assertTrue(runtime.stop_event.is_set())
            self.assertTrue(h.app.request_cancel.is_set())
            worker.close.assert_called_once()
            self.assertIsNone(h.app._selected_speech)
            h.app.live.stop.assert_called()
            h.app.close()
            worker.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
