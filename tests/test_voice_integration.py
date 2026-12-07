"""Synthetic services + hidden real Tk; no device/model/network/App startup."""
import gc
from pathlib import Path
import queue
import tempfile
import threading
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from voice_integration import (VoiceSessionPolicy, audio_devices_dialog, device_choices,
                               _enumerate_devices, _preview_worker)
from voice_policy import InstalledVoice


TEXT = "Agora vou conferir os detalhes da configuração antes de explicar os próximos passos com cuidado."
IDENTITY = {"name": "Synthetic headset", "hostapi": "Synthetic API"}
DEVICE = {"identity": IDENTITY, "index": 7}


def voice(language="pt-BR"):
    return InstalledVoice(language + "-fake", language, Path("models/fake.onnx"), Path("models/fake.onnx.json"), 22050)


class VoiceSessionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.policy = VoiceSessionPolicy(voices=(voice(),), clock=lambda: self.now)

    def test_language_configs_copy_and_leave_base_unchanged(self):
        base = {"model_size": "base", "language": "xx"}
        self.assertEqual(self.policy.stt_config(base), {"model_size": "base", "language": "pt"})
        self.assertEqual(base["language"], "xx")
        tts = self.policy.tts_config({"length_scale": 1.1})
        self.assertEqual(tts["voice"], "pt-BR-fake")
        self.assertEqual(tts["model_dir"], "models")
        self.assertEqual(tts["length_scale"], 1.1)
        self.assertEqual(tts["sample_rate"], 22050)

    def test_explicit_foreign_language_is_text_only_not_wrong_voice(self):
        choice = self.policy.set_language("en-US")
        self.assertEqual(choice.stt_language, "en")
        self.assertEqual(self.policy.stt_config()["language"], "en")
        self.assertIsNone(self.policy.tts_config())
        self.assertIsNone(self.policy.acceptance_ack("Search the manual"))

    def test_auto_does_not_fake_detected_language(self):
        self.policy.set_language("auto")
        self.assertEqual(self.policy.stt_config()["language"], "")
        self.assertEqual(self.policy.language_preference, "auto")
        self.policy.set_language("auto", detected_language="en")
        self.assertEqual(self.policy.stt_config()["language"], "")
        self.assertIsNone(self.policy.tts_config())

    def test_actual_playback_filters_echo_not_short_interruption_or_ptt(self):
        self.assertEqual(self.policy.filter_transcript(TEXT), TEXT)
        ident = self.policy.playback_started(TEXT, duration_seconds=2)
        self.assertTrue(self.policy.playback_active)
        self.assertIsNone(self.policy.filter_transcript(TEXT))
        self.assertEqual(self.policy.filter_transcript(TEXT, explicit_user=True), TEXT)
        self.assertEqual(self.policy.filter_transcript("  Pare agora  "), "Pare agora")
        self.policy.playback_finished(ident, at=102)
        self.assertFalse(self.policy.playback_active)
        self.now = 130
        self.assertIsNone(self.policy.filter_transcript(TEXT, captured_at=103))
        self.assertEqual(self.policy.filter_transcript(TEXT), TEXT)

    def test_empty_transcripts_and_clear_session(self):
        for value in (None, "", "  "):
            self.assertIsNone(self.policy.filter_transcript(value))
        self.policy.playback_started(TEXT)
        self.policy.clear_playback()
        self.assertFalse(self.policy.playback_active)
        self.assertEqual(self.policy.filter_transcript(TEXT), TEXT)

    def test_ack_no_overlap_and_no_fake_acceptance_or_completion(self):
        self.assertEqual(self.policy.acceptance_ack("Pesquise a documentação"), "Vou pesquisar.")
        self.assertIsNone(self.policy.acceptance_ack("Pesquise a documentação", playback_active=True))
        for context in ({"accepted": False}, {"completed": True}, {"needs_confirmation": True}):
            self.assertIsNone(self.policy.acceptance_ack("Pesquise a documentação", context=context))
        first = self.policy.playback_started(TEXT)
        second = self.policy.playback_started(TEXT)
        self.policy.playback_finished(first)
        self.assertIsNone(self.policy.acceptance_ack("Pesquise a documentação"))
        self.policy.playback_finished(second)
        self.assertEqual(self.policy.acceptance_ack("Pesquise a documentação"), "Vou pesquisar.")

    def test_installed_voice_discovery_is_explicit_and_can_be_injected(self):
        with patch("voice_integration.discover_piper_voices", return_value=(voice(),)) as discover:
            self.assertIsNone(VoiceSessionPolicy().tts_config())
            discover.assert_not_called()
            self.assertIsNotNone(VoiceSessionPolicy(model_dir="synthetic").tts_config())
            discover.assert_called_once_with("synthetic")

    def test_invalid_language_does_not_change_selection(self):
        with self.assertRaises(ValueError):
            self.policy.set_language("download a model")
        self.assertEqual(self.policy.language_preference, "pt-BR")


class DeviceChoiceTests(unittest.TestCase):
    def test_default_and_named_identity_not_index(self):
        rows = device_choices([DEVICE], IDENTITY)
        self.assertIsNone(rows[0].preference)
        self.assertEqual(rows[1].preference, IDENTITY)
        self.assertTrue(rows[1].available)
        self.assertNotIn("[7]", rows[1].label)

    def test_missing_legacy_and_duplicate_do_not_fall_back(self):
        for current in ({"name": "Missing", "hostapi": "API"}, 0, 5):
            rows = device_choices([], current)
            self.assertEqual(rows[-1].preference, current)
            self.assertFalse(rows[-1].available)
        rows = device_choices([DEVICE, DEVICE], IDENTITY)
        self.assertFalse(rows[-1].available)
        self.assertEqual(len(rows), 2)

    def test_metadata_worker_only_emits_plain_results_and_redacts_errors(self):
        results = queue.Queue()
        stop = threading.Event()
        with patch("voice_integration.device_audio.input_devices", return_value=[DEVICE]), \
             patch("voice_integration.device_audio.output_devices", return_value=[]), \
             patch("voice_integration.discover_piper_voices", return_value=()):
            _enumerate_devices(results, stop, "fake")
        kind, payload = results.get_nowait()
        self.assertEqual(kind, "devices")
        self.assertEqual(payload, ([DEVICE], [], ()))
        with patch("voice_integration.device_audio.input_devices", side_effect=RuntimeError("secret raw error")):
            _enumerate_devices(results, stop, "fake")
        kind, payload = results.get_nowait()
        self.assertEqual(kind, "devices_error")
        self.assertNotIn("secret", payload)

    def test_preview_worker_confirmed_cancellable_receipt_and_redacted_failure(self):
        results, stop = queue.Queue(), threading.Event()
        with patch("voice_integration.device_audio.preview_output", return_value={"frames_written": 8400, "secret": "raw"}) as preview:
            _preview_worker(results, stop, IDENTITY)
            preview.assert_called_once_with(IDENTITY, confirmed=True, stop_event=stop)
        kind, payload = results.get_nowait()
        self.assertEqual(kind, "preview")
        self.assertNotIn("secret", payload)
        with patch("voice_integration.device_audio.preview_output", side_effect=RuntimeError("raw")):
            _preview_worker(results, stop, IDENTITY)
        self.assertEqual(results.get_nowait()[0], "preview_error")
        stop.set()
        with patch("voice_integration.device_audio.preview_output", return_value={}):
            _preview_worker(results, stop, IDENTITY)
        self.assertTrue(results.empty())


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


class OwnerTk:
    def __init__(self, interpreter, owner, errors):
        self.interpreter, self.owner, self.errors = interpreter, owner, errors

    def __getattr__(self, name):
        value = getattr(self.interpreter, name)
        if not callable(value):
            return value
        def checked(*args, **kwargs):
            if threading.get_ident() != self.owner:
                self.errors.append(("worker Tk", name))
                raise AssertionError("Tk access outside owner thread")
            return value(*args, **kwargs)
        return checked


class AudioDialogTests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk unavailable: {error}")
        self.root.withdraw()
        self.root.report_callback_exception = lambda *error: self.errors.append(error)
        self.errors = []
        self.owner = threading.get_ident()
        self.root.tk = OwnerTk(self.root.tk, self.owner, self.errors)
        self.temp = tempfile.TemporaryDirectory()
        self.app = SimpleNamespace(root=self.root, audio_preference=dict(IDENTITY), output_preference=None,
                                   language_preference="pt-BR", piper_model_dir=self.temp.name,
                                   apply_voice_preferences=Mock())
        self.workers = []
        self.pending = []
        self.preview_threads = []
        self.preview_stops = []
        self.thread_patch = patch("voice_integration.threading.Thread", side_effect=self.worker)
        from app_panels import _window
        self.window_factory = _window
        self.window_patch = patch("app_panels._window", side_effect=self.window)
        self.inputs_patch = patch("voice_integration.device_audio.input_devices", return_value=[DEVICE])
        self.outputs_patch = patch("voice_integration.device_audio.output_devices", return_value=[DEVICE])
        self.voices_patch = patch("voice_integration.discover_piper_voices", return_value=(voice(),))
        self.preview_patch = patch("voice_integration.device_audio.preview_output", side_effect=self.preview_audio)
        self.confirm_patch = patch("voice_integration.messagebox.askyesno", return_value=True)
        self.error_patch = patch("voice_integration.messagebox.showerror")
        for item in (self.window_patch, self.thread_patch, self.inputs_patch, self.outputs_patch, self.voices_patch,
                     self.preview_patch, self.confirm_patch, self.error_patch):
            item.start()
            self.addCleanup(item.stop)

    def window(self, *args, **kwargs):
        dialog, frame = self.window_factory(*args, **kwargs)
        self.scheduled = []
        schedule = dialog._jarvis_after
        def record(delay, callback):
            self.scheduled.append(callback)
            return schedule(delay, callback)
        dialog._jarvis_after = record
        return dialog, frame

    def worker(self, *, target, args, **kwargs):
        # Start real workers deterministically, save joins; no hardware is unpatched.
        thread = self.real_thread(target=target, args=args, **kwargs)
        self.workers.append(thread)
        self.pending.append((target, args))
        return thread

    real_thread = threading.Thread

    def preview_audio(self, preference, **kwargs):
        self.preview_threads.append(threading.get_ident())
        self.preview_stops.append(kwargs["stop_event"])
        self.assertNotEqual(threading.get_ident(), self.owner)
        return {"frames_written": 8400, "duration_seconds": .35, "rms": .028}

    def tearDown(self):
        if not hasattr(self, "root"):
            return
        for child in self.root.winfo_children():
            child.destroy()
        for worker in self.workers:
            worker.join(2)
            self.assertFalse(worker.is_alive())
        self.root.update_idletasks()
        self.root.destroy()
        gc.collect()
        self.temp.cleanup()
        self.assertEqual(self.errors, [])

    def loaded_dialog(self):
        dialog = audio_devices_dialog(self.app)
        for worker in self.workers:
            worker.join(2)
        # Invoke the recorded owner callback deterministically, no sleeps.
        self.scheduled[0]()
        self.root.update_idletasks()
        return dialog

    def button(self, dialog, text):
        return next(widget for widget in descendants(dialog) if isinstance(widget, ttk.Button) and widget.cget("text") == text)

    def test_singleton_named_choices_and_saved_values(self):
        dialog = self.loaded_dialog()
        self.assertIs(audio_devices_dialog(self.app), dialog)
        boxes = [widget for widget in descendants(dialog) if isinstance(widget, ttk.Combobox)]
        self.assertIn("Synthetic headset", boxes[0].get())
        self.assertIn("Padrão", boxes[1].get())
        boxes[2].set("en-US")
        self.button(dialog, "Salvar preferências").invoke()
        self.app.apply_voice_preferences.assert_called_once_with(IDENTITY, None, "en-US")
        self.assertIsNone(self.app._audio_devices_dialog)

    def test_preview_requires_confirmation_and_uses_worker(self):
        dialog = self.loaded_dialog()
        with patch("voice_integration.messagebox.askyesno", return_value=False):
            self.button(dialog, "Testar saída…").invoke()
        self.assertEqual(self.preview_threads, [])
        self.button(dialog, "Testar saída…").invoke()
        for worker in self.workers:
            worker.join(2)
        self.assertEqual(len(self.preview_threads), 1)
        self.assertNotEqual(self.preview_threads[0], self.owner)
        dialog.destroy()
        self.assertTrue(self.preview_stops[0].is_set())
        self.app.apply_voice_preferences.assert_not_called()

    def test_unavailable_selection_never_saves_default_implicitly(self):
        self.app.audio_preference = {"name": "Missing", "hostapi": "API"}
        dialog = self.loaded_dialog()
        self.button(dialog, "Salvar preferências").invoke()
        self.app.apply_voice_preferences.assert_not_called()
        self.assertTrue(dialog.winfo_exists())

    def test_close_cleans_timers_variables_and_parent_reference(self):
        dialog = self.loaded_dialog()
        dialog.destroy()
        self.root.update_idletasks()
        self.assertIsNone(self.app._audio_devices_dialog)
        self.assertFalse(self.root.tk.call("after", "info"))

    def test_apply_false_keeps_dialog_and_invalid_iso_never_applies(self):
        dialog = self.loaded_dialog()
        self.app.apply_voice_preferences.return_value = False
        self.button(dialog, "Salvar preferências").invoke()
        self.assertTrue(dialog.winfo_exists())
        self.app.apply_voice_preferences.reset_mock()
        boxes = [widget for widget in descendants(dialog) if isinstance(widget, ttk.Combobox)]
        boxes[2].set("download English")
        self.button(dialog, "Salvar preferências").invoke()
        self.app.apply_voice_preferences.assert_not_called()

    def test_focus_handoff_restores_previous_owner_grab(self):
        owner = tk.Toplevel(self.root)
        owner.update_idletasks()
        owner.grab_set()
        dialog = self.loaded_dialog()
        self.assertIs(self.root.grab_current(), dialog)
        dialog.destroy()
        self.assertIs(self.root.grab_current(), owner)
        owner.destroy()

    def test_small_high_scaling_footer_remains_visible(self):
        self.root.tk.call("tk", "scaling", 2.0)
        dialog = self.loaded_dialog()
        dialog.geometry("640x480")
        dialog.update()
        dialog.update_idletasks()
        footer = dialog._jarvis_footer
        self.assertLessEqual(footer.winfo_y() + footer.winfo_height(), dialog.winfo_height())
        self.assertGreater(footer.winfo_height(), 20)
        canvas = next(widget for widget in descendants(dialog) if isinstance(widget, tk.Canvas))
        region = tuple(float(value) for value in canvas.cget("scrollregion").split())
        self.assertGreater(region[3], canvas.winfo_height())

    def test_legacy_zero_device_is_shown_unavailable(self):
        self.app.audio_preference = 0
        dialog = self.loaded_dialog()
        box = next(widget for widget in descendants(dialog) if isinstance(widget, ttk.Combobox))
        self.assertIn("Indisponível", box.get())
        self.button(dialog, "Salvar preferências").invoke()
        self.app.apply_voice_preferences.assert_not_called()


class PiperLabelTests(unittest.TestCase):
    def test_rotulo_piper_sem_modo_local(self):
        source = (Path(__file__).resolve().parent.parent / "voice_integration.py").read_text(encoding="utf-8")
        self.assertIn('text="Voz Piper (no computador)"', source)
        self.assertNotIn("usada no modo local", source)


if __name__ == "__main__":
    unittest.main()
