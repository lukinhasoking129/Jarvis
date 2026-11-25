import os
from pathlib import Path
import tempfile
import unittest
from collections import deque
import queue
from types import SimpleNamespace
from unittest.mock import Mock, patch

import desktop
from desktop import GlobalHotkey, StartupManager


class FakeStop:
    """Deterministic worker ticks: never sleep or install real OS hotkeys."""
    def __init__(self, after_wait=None):
        self.stopped = False
        self.waits = []
        self.after_wait = after_wait

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def clear(self):
        self.stopped = False

    def wait(self, timeout):
        self.waits.append(timeout)
        if self.after_wait:
            self.after_wait(len(self.waits))
        else:
            self.set()
        if len(self.waits) > 20:
            raise AssertionError("Unbounded hotkey worker")
        return self.stopped


class FakeWindows:
    def __init__(self, messages=(), keys=(), denied=()):
        self.messages = deque(messages)
        self.keys = set(keys)
        self.user32 = SimpleNamespace(
            RegisterHotKey=Mock(side_effect=lambda hwnd, ident, modifiers, key: ident not in denied),
            UnregisterHotKey=Mock(return_value=1),
            PeekMessageW=Mock(side_effect=self.peek),
            GetAsyncKeyState=Mock(side_effect=lambda key: 0x8000 if key in self.keys else 0))
        self.kernel32 = SimpleNamespace(GetCurrentThreadId=Mock(return_value=123))

    def peek(self, pointer, hwnd, first, last, remove):
        if not self.messages:
            return 0
        message, identifier = self.messages.popleft()
        pointer._obj.message = message
        pointer._obj.wParam = identifier
        return 1

    def run(self, hotkey):
        with patch.object(desktop.ctypes, "windll", self, create=True):
            hotkey._work()


def drain(events):
    result = []
    while not events.empty():
        result.append(events.get_nowait())
    return result


class GlobalHotkeyTests(unittest.TestCase):
    def make_hotkey(self):
        hotkey = GlobalHotkey(queue.Queue())
        hotkey._stop = FakeStop()
        return hotkey

    def test_existing_open_and_vision_shortcuts_keep_distinct_events(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0312, hotkey.OPEN_HOTKEY_ID),
                               (0x0312, hotkey.VISION_HOTKEY_ID), (0x0312, 999)])
        windows.run(hotkey)
        self.assertEqual(drain(hotkey.events), [("hotkey", None), ("hotkey_vision", None)])
        self.assertEqual(windows.user32.RegisterHotKey.call_args_list[0].args,
                         (None, hotkey.OPEN_HOTKEY_ID, 0x4003, ord("J")))
        self.assertEqual(windows.user32.RegisterHotKey.call_args_list[1].args,
                         (None, hotkey.VISION_HOTKEY_ID, 0x4003, ord("V")))
        self.assertEqual(windows.user32.RegisterHotKey.call_args_list[2].args,
                         (None, hotkey.PTT_HOTKEY_ID, 0x4002, 0x20))

    def test_ptt_press_repeat_release_without_keyup_message(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0312, hotkey.PTT_HOTKEY_ID)] * 3, keys=(0x11, 0x20))
        def tick(count):
            if count == 1:
                windows.keys.remove(0x20)
            else:
                hotkey._stop.set()
        hotkey._stop.after_wait = tick
        windows.run(hotkey)
        self.assertEqual(drain(hotkey.events), [("ptt_down", None), ("ptt_up", None)])
        self.assertEqual(hotkey._stop.waits,
                         [hotkey.ACTIVE_POLL_SECONDS, hotkey.IDLE_POLL_SECONDS])

    def test_releasing_control_also_finishes_hold(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0312, hotkey.PTT_HOTKEY_ID)], keys=(0x11, 0x20))
        hotkey._stop.after_wait = lambda count: (windows.keys.discard(0x11)
                                               if count == 1 else hotkey._stop.set())
        windows.run(hotkey)
        self.assertEqual(drain(hotkey.events), [("ptt_down", None), ("ptt_up", None)])

    def test_only_exact_current_chord_starts_ptt(self):
        for keys in ((), (0x11,), (0x20,), (0x11, 0x20, 0x10),
                     (0x11, 0x20, 0x12), (0x11, 0x20, 0x5B), (0x11, 0x20, 0x5C)):
            with self.subTest(keys=keys):
                hotkey = self.make_hotkey()
                windows = FakeWindows([(0x0312, hotkey.PTT_HOTKEY_ID)], keys=keys)
                windows.run(hotkey)
                self.assertEqual(drain(hotkey.events), [])

    def test_two_separate_holds_have_two_balanced_transitions(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0312, hotkey.PTT_HOTKEY_ID)], keys=(0x11, 0x20))
        def tick(count):
            if count == 1:
                windows.keys.clear()
            elif count == 2:
                windows.keys.update((0x11, 0x20))
                windows.messages.append((0x0312, hotkey.PTT_HOTKEY_ID))
            else:
                hotkey._stop.set()
        hotkey._stop.after_wait = tick
        windows.run(hotkey)
        self.assertEqual(drain(hotkey.events),
                         [("ptt_down", None), ("ptt_up", None)] * 2)

    def test_extra_modifier_during_hold_releases_without_automatic_restart(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0312, hotkey.PTT_HOTKEY_ID)], keys=(0x11, 0x20))
        def tick(count):
            if count == 1:
                windows.keys.add(0x12)
            elif count == 2:
                windows.keys.remove(0x12)
            else:
                hotkey._stop.set()
        hotkey._stop.after_wait = tick
        windows.run(hotkey)
        self.assertEqual(drain(hotkey.events), [("ptt_down", None), ("ptt_up", None)])

    def test_api_pointer_sized_message_and_signed_key_state(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows()
        windows.run(hotkey)
        self.assertIs(windows.user32.PeekMessageW.argtypes[0],
                      desktop.ctypes.POINTER(desktop._WindowsMessage))
        self.assertEqual(dict(desktop._WindowsMessage._fields_)["wParam"], desktop.ctypes.c_size_t)
        self.assertEqual(dict(desktop._WindowsMessage._fields_)["lParam"], desktop.ctypes.c_ssize_t)
        self.assertIs(windows.user32.GetAsyncKeyState.restype, desktop.ctypes.c_short)

    def test_partial_registration_exception_cleans_registered_ids(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows()
        windows.user32.RegisterHotKey.side_effect = [True, OSError("private")]
        windows.run(hotkey)
        windows.user32.UnregisterHotKey.assert_called_once_with(None, hotkey.OPEN_HOTKEY_ID)
        events = drain(hotkey.events)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], "hotkey_error")
        self.assertNotIn("private", events[0][1])

    def test_stop_during_initial_registration_cleans_up_without_polling(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows()
        def register(*args):
            hotkey.stop()
            return True
        windows.user32.RegisterHotKey.side_effect = register
        windows.run(hotkey)
        windows.user32.RegisterHotKey.assert_called_once()
        windows.user32.UnregisterHotKey.assert_called_once_with(None, hotkey.OPEN_HOTKEY_ID)
        windows.user32.PeekMessageW.assert_not_called()
        self.assertEqual(drain(hotkey.events), [])

    def test_non_ptt_messages_do_not_poll_keys_or_log_input(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0100, 65), (0x0312, 999)], keys=(65,))
        windows.run(hotkey)
        windows.user32.GetAsyncKeyState.assert_not_called()
        self.assertEqual(drain(hotkey.events), [])

    def test_low_async_bit_is_not_currently_held(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0312, hotkey.PTT_HOTKEY_ID)])
        windows.user32.GetAsyncKeyState.side_effect = lambda key: 1
        windows.run(hotkey)
        self.assertEqual(drain(hotkey.events), [])

    def test_held_keys_without_registered_message_do_not_activate(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows(keys=(0x11, 0x20))
        windows.run(hotkey)
        windows.user32.GetAsyncKeyState.assert_not_called()
        self.assertEqual(drain(hotkey.events), [])

    def test_stop_is_nonblocking_balanced_and_idempotent(self):
        hotkey = self.make_hotkey()
        hotkey.thread = Mock()
        hotkey._set_ptt(True)
        hotkey.stop()
        hotkey.stop()
        hotkey._set_ptt(True)
        hotkey.thread.join.assert_not_called()
        self.assertEqual(drain(hotkey.events), [("ptt_down", None), ("ptt_up", None)])

    def test_quit_releases_and_unregisters_all_shortcuts(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0312, hotkey.PTT_HOTKEY_ID), (0x0012, 0)],
                              keys=(0x11, 0x20))
        windows.run(hotkey)
        self.assertEqual(drain(hotkey.events), [("ptt_down", None), ("ptt_up", None)])
        self.assertEqual([call.args[1] for call in windows.user32.UnregisterHotKey.call_args_list],
                         [hotkey.OPEN_HOTKEY_ID, hotkey.VISION_HOTKEY_ID, hotkey.PTT_HOTKEY_ID])
        self.assertFalse(hotkey.registered)
        self.assertFalse(hotkey.ptt_registered)
        self.assertIsNone(hotkey.thread_id)

    def test_poll_failure_releases_without_leaking_raw_error(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0312, hotkey.PTT_HOTKEY_ID)], keys=(0x11, 0x20))
        def fail_after_first_tick(count):
            windows.user32.GetAsyncKeyState.side_effect = OSError("private input")
        hotkey._stop.after_wait = fail_after_first_tick
        windows.run(hotkey)
        events = drain(hotkey.events)
        self.assertEqual(events[0], ("ptt_down", None))
        self.assertEqual(events[-1], ("ptt_up", None))
        self.assertEqual(events[1][0], "hotkey_error")
        self.assertNotIn("private input", str(events))
        self.assertEqual(windows.user32.UnregisterHotKey.call_count, 3)

    def test_ptt_conflict_preserves_other_shortcuts(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0312, hotkey.OPEN_HOTKEY_ID),
                               (0x0312, hotkey.VISION_HOTKEY_ID),
                               (0x0312, hotkey.PTT_HOTKEY_ID)],
                              keys=(0x11, 0x20), denied=(hotkey.PTT_HOTKEY_ID,))
        windows.run(hotkey)
        events = drain(hotkey.events)
        self.assertEqual(events[0][0], "hotkey_error")
        self.assertIn("Ctrl+Espaço", events[0][1])
        self.assertEqual(events[1:], [("hotkey", None), ("hotkey_vision", None)])
        self.assertEqual(windows.user32.UnregisterHotKey.call_count, 2)
        windows.user32.GetAsyncKeyState.assert_not_called()

    def test_all_conflicts_return_without_polling(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows(denied=(hotkey.OPEN_HOTKEY_ID, hotkey.VISION_HOTKEY_ID,
                                      hotkey.PTT_HOTKEY_ID))
        windows.run(hotkey)
        self.assertEqual([event[0] for event in drain(hotkey.events)], ["hotkey_error"] * 3)
        windows.user32.PeekMessageW.assert_not_called()
        windows.user32.UnregisterHotKey.assert_not_called()

    def test_stop_before_registration_never_installs_shortcuts(self):
        hotkey = self.make_hotkey()
        hotkey.stop()
        windows = FakeWindows()
        windows.run(hotkey)
        windows.user32.RegisterHotKey.assert_not_called()
        self.assertEqual(drain(hotkey.events), [])

    def test_message_flood_does_not_starve_stop_or_release(self):
        hotkey = self.make_hotkey()
        windows = FakeWindows([(0x0312, hotkey.PTT_HOTKEY_ID)] + [(0x0100, 65)] * 1000,
                              keys=(0x11, 0x20))
        windows.run(hotkey)
        self.assertEqual(windows.user32.PeekMessageW.call_count, hotkey.MAX_MESSAGES_PER_TICK)
        self.assertEqual(drain(hotkey.events), [("ptt_down", None), ("ptt_up", None)])
        inspected = {call.args[0] for call in windows.user32.GetAsyncKeyState.call_args_list}
        self.assertEqual(inspected, {0x11, 0x20, 0x10, 0x12, 0x5B, 0x5C})

    def test_start_uses_worker_and_ignores_duplicate_start(self):
        hotkey = self.make_hotkey()
        with patch.object(desktop.os, "name", "nt"), patch.object(desktop.threading, "Thread") as thread:
            thread.return_value.is_alive.return_value = True
            self.assertTrue(hotkey.start())
            thread.assert_called_once_with(target=hotkey._work, daemon=True)
            thread.return_value.start.assert_called_once_with()
            self.assertFalse(hotkey.start())

    def test_non_windows_start_is_inert(self):
        hotkey = self.make_hotkey()
        with patch.object(desktop.os, "name", "posix"), patch.object(desktop.threading, "Thread") as thread:
            self.assertFalse(hotkey.start())
            thread.assert_not_called()


class DesktopTests(unittest.TestCase):
    def test_startup_entry_is_explicit_and_removable(self):
        base_dir = Path(__file__).resolve().parent.parent / "reports" / "tmp-tests"
        base_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=str(base_dir)) as temporary:
            base = Path(temporary)
            app = base / "assistente.py"
            app.write_text("# test", encoding="utf-8")
            with patch.dict(os.environ, {"APPDATA": str(base)}):
                startup = StartupManager(app)
                self.assertTrue(startup.set_enabled(True))
                content = startup.path.read_bytes().decode("utf-8")
                self.assertEqual("REM criado-pelo-assistente", content.split("\r\n")[1])
                self.assertIn(str(app.resolve()), content)
                self.assertTrue(startup.enabled())
                self.assertFalse(startup.set_enabled(False))
                self.assertFalse(startup.enabled())


if __name__ == "__main__":
    unittest.main()
