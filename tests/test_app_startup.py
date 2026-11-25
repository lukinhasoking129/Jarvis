"""Real App/Tk construction with isolated stores; no model, audio or network."""
import gc
import json
from contextlib import ExitStack
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

import assistente


class AppStartupTests(unittest.TestCase):
    def construct(self, settings=None, *, write_file=True):
        with tempfile.TemporaryDirectory(prefix="jarvis-startup-test-") as directory, ExitStack() as stack:
            folder = Path(directory)
            target = folder / "audio.json"
            if write_file:
                target.write_text(json.dumps(settings), encoding="utf-8")
            stack.enter_context(patch.object(assistente, "DATA_DIR", folder))
            # Disable hardware/OS entrypoints, not the actual App constructor/UI.
            for name in ("ensure_tray", "refresh_wake_listener", "_start_background_warmup"):
                stack.enter_context(patch.object(assistente.App, name))
            stack.enter_context(patch.object(assistente.GlobalHotkey, "start"))
            stack.enter_context(patch.object(assistente.GlobalHotkey, "stop"))
            root = tk.Tk()
            root.withdraw()
            app = assistente.App.__new__(assistente.App)
            initialized = False
            try:
                app.__init__(root)
                initialized = True
                root.withdraw()
                self.assertTrue(app.chat.winfo_exists())
                self.assertTrue(app.prompt.winfo_exists())
                self.assertEqual(app.memory.path.parent, folder)
                value = app.autonomous_mode.get()
                saved = app.saved_autonomous_mode
                app.save_audio_preferences()
                stored = json.loads(target.read_text(encoding="utf-8"))["autonomous_mode"]
                return value, saved, stored
            finally:
                if initialized:
                    workspace = app.workspace
                    app.close()
                    for worker in (workspace._reader, workspace._detail_reader):
                        if worker is not None:
                            worker.join(timeout=3)
                            self.assertFalse(worker.is_alive())
                    self.assertFalse(app.jobs._thread.is_alive())
                else:
                    # Failure before make_ui must not leave a supervisor alive.
                    if hasattr(app, "jobs"):
                        app.jobs.close()
                    for callback_id in root.tk.splitlist(root.tk.call("after", "info")):
                        root.after_cancel(callback_id)
                    root.destroy()
                del app
                del root
                gc.collect()  # Test fixture releases Tcl objects on their owner.

    def test_first_start_without_preferences(self):
        self.assertEqual(self.construct(write_file=False), (False, False, False))

    def test_legacy_preferences_without_autonomy(self):
        self.assertEqual(self.construct({"memory_enabled": True}), (False, False, False))

    def test_legacy_device_only_preferences(self):
        self.assertEqual(self.construct({"name": "Teste", "hostapi": "MME"}), (False, False, False))

    def test_autonomy_persistence_true_and_false(self):
        for value in (True, False):
            with self.subTest(value=value):
                self.assertEqual(self.construct({"autonomous_mode": value}), (value, value, value))

    def test_invalid_autonomy_is_not_coerced_to_true(self):
        self.assertEqual(self.construct({"autonomous_mode": "false"}), (False, False, False))


if __name__ == "__main__":
    unittest.main()
