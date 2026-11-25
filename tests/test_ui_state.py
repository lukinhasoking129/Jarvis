import queue
import threading
import unittest
from unittest.mock import MagicMock

from assistente import App


class AppStateTests(unittest.TestCase):
    def app(self):
        app = App.__new__(App)
        app.conversation = True
        app.rearm_epoch = 1
        app.waiting_for_speech = 8
        app.request_cancel = threading.Event()
        app.request_inflight = False
        app.voice = MagicMock()
        app.speaker = MagicMock()
        app.live = MagicMock()
        app.live_active = False
        app.voice_job = 4
        app.mic_level = MagicMock()
        app.recording = False
        app.voice_state = "idle"
        app.busy = True
        app.mic_button = MagicMock()
        app.conversation_button = MagicMock()
        app.status = MagicMock()
        def set_busy(value):
            app.busy = value
        app.set_busy = set_busy
        return app

    def test_pause_during_speech_unblocks_interface_and_closes_microphone(self):
        app = self.app()
        app.pause_conversation()
        self.assertFalse(app.conversation)
        self.assertFalse(app.busy)
        self.assertIsNone(app.waiting_for_speech)
        self.assertIsNone(app.voice_job)
        self.assertTrue(app.request_cancel.is_set())
        app.voice.cancel.assert_called_once()
        app.speaker.stop.assert_called_once()
        app.conversation_button.configure.assert_called_with(
            text="Iniciar conversa por voz", state="normal")

    def test_pause_during_cloud_request_keeps_interface_blocked(self):
        app = self.app()
        app.waiting_for_speech = None
        app.request_inflight = True
        app.pause_conversation()
        self.assertTrue(app.busy)
        app.conversation_button.configure.assert_called_with(
            text="Iniciar conversa por voz", state="disabled")

    def test_pause_live_requests_shutdown_and_waits_for_stopped_event(self):
        app = self.app()
        app.live_active = True
        app.pause_conversation()
        app.live.stop.assert_called_once()
        self.assertTrue(app.busy)
        app.conversation_button.configure.assert_called_with(
            text="ENCERRANDO…", state="disabled")


if __name__ == "__main__":
    unittest.main()
