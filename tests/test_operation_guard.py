"""Regressões offline: nenhum efeito Windows real, rede, modelo ou arquivo de dados."""
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from actions import LocalActions
from operation_guard import OperationCancelled, checkpoint, run_guarded


CANCELLED_MESSAGE = "Operação cancelada ou expirada."


class OperationGuardTests(unittest.TestCase):
    def setUp(self):
        self.cancelled = threading.Event()
        self.actions = LocalActions("unused-audit.jsonl", platform_name="nt")
        self.actions._audit = Mock()

    def guarded(self, function, *args, **kwargs):
        return run_guarded(self.cancelled.is_set, function, *args, **kwargs)

    def assert_cancelled_result(self, result):
        self.assertEqual(result, {"ok": False, "erro": CANCELLED_MESSAGE})

    def cancel_while_waiting(self, callback, operation):
        """Invalida enquanto o worker já entrou num resolver/lookup sem efeito OS."""
        entered, release = threading.Event(), threading.Event()

        def delayed(*args):
            entered.set()
            if not release.wait(3):
                raise AssertionError("O teste não liberou o lookup.")
            return callback(*args)

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.guarded, operation, delayed)
            try:
                self.assertTrue(entered.wait(3), "O worker não entrou no lookup.")
                self.cancelled.set()
            finally:
                release.set()
            return future.result(timeout=3)

    def test_expired_wrapper_never_starts_function_and_restores_context(self):
        self.cancelled.set()
        function = Mock()
        with self.assertRaisesRegex(OperationCancelled, CANCELLED_MESSAGE):
            self.guarded(function)
        function.assert_not_called()
        checkpoint()  # ContextVar não vaza após a exceção.

    def test_wrapper_forwards_args_and_restores_outer_guard(self):
        outer = threading.Event()

        def operation():
            self.assertEqual(run_guarded(lambda: False,
                                         lambda a, *, b: a + b, 2, b=3), 5)
            outer.set()
            checkpoint()

        with self.assertRaises(OperationCancelled):
            run_guarded(outer.is_set, operation)
        checkpoint()

    def test_wrapper_restores_context_after_function_exception(self):
        def fail():
            self.cancelled.set()
            raise RuntimeError("falha simulada")

        with self.assertRaisesRegex(RuntimeError, "falha simulada"):
            self.guarded(fail)
        checkpoint()

    def test_cancel_during_start_menu_lookup_prevents_new_startfile(self):
        def operation(delayed):
            with patch.object(self.actions, "_find_start_menu_shortcut", delayed):
                return self.actions.execute("abrir_aplicativo", {"nome": "Editor Personalizado"})

        with patch("actions.os.startfile", create=True) as startfile:
            result = self.cancel_while_waiting(lambda name: Path("fake.lnk"), operation)
        self.assert_cancelled_result(result)
        startfile.assert_not_called()

    def test_cancel_during_file_resolver_prevents_both_editors(self):
        for editor in ("padrao", "vscode"):
            with self.subTest(editor=editor):
                self.cancelled.clear()

                def operation(delayed):
                    self.actions.file_resolver = delayed
                    return self.actions.execute("abrir_arquivo_autorizado", {
                        "nome": "consulta.sql", "editor": editor})

                with patch("actions.os.startfile", create=True) as startfile, \
                     patch("actions.subprocess.Popen") as popen, \
                     patch.object(self.actions, "_find_vscode") as lookup, \
                     patch.object(Path, "is_file", return_value=True):
                    result = self.cancel_while_waiting(lambda name: Path("consulta.sql"), operation)
                self.assert_cancelled_result(result)
                startfile.assert_not_called()
                popen.assert_not_called()
                lookup.assert_not_called()

    def test_cancel_during_vscode_lookup_prevents_popen(self):
        self.actions.file_resolver = lambda name: Path("consulta.sql")

        def lookup():
            self.cancelled.set()
            return "Code.exe"

        with patch.object(Path, "is_file", return_value=True), \
             patch.object(self.actions, "_find_vscode", side_effect=lookup), \
             patch("actions.subprocess.Popen") as popen:
            result = self.guarded(self.actions.execute, "abrir_arquivo_autorizado", {
                "nome": "consulta.sql", "editor": "vscode"})
        self.assert_cancelled_result(result)
        popen.assert_not_called()

    def test_cancel_during_focus_delay_prevents_typing(self):
        with patch("actions.time.sleep", side_effect=lambda seconds: self.cancelled.set()), \
             patch.object(self.actions, "_type_unicode") as typer:
            result = self.guarded(self.actions.execute, "digitar_texto", {"texto": "teste"})
        self.assert_cancelled_result(result)
        typer.assert_not_called()

    def test_cancel_during_opera_delay_prevents_typing_and_enter(self):
        with patch.object(self.actions, "_focus_window"), \
             patch.object(self.actions, "_send_key_combination"), \
             patch("actions.time.sleep", side_effect=lambda seconds: self.cancelled.set()), \
             patch.object(self.actions, "_type_unicode") as typer, \
             patch.object(self.actions, "_press_key") as enter:
            result = self.guarded(self.actions.execute, "abrir_site", {
                "url": "https://example.com", "navegador": "opera"})
        self.assert_cancelled_result(result)
        typer.assert_not_called()
        enter.assert_not_called()

    def test_cancel_after_validation_blocks_all_exposed_local_tools(self):
        cases = (
            ("abrir_aplicativo", {"nome": "paint"}, "_open_app"),
            ("abrir_pasta", {"nome": "documentos"}, "_open_folder"),
            ("abrir_site", {"url": "https://example.com"}, "_open_site"),
            ("abrir_arquivo_autorizado", {"nome": "consulta.sql"}, "_open_authorized_file"),
            ("ajustar_volume", {"acao": "aumentar"}, "_volume"),
            ("focar_janela", {"titulo": "Editor"}, "_focus_window"),
            ("inspecionar_interface", {}, "_inspect_interface"),
        )
        original_validate = self.actions.validate
        for name, arguments, helper in cases:
            with self.subTest(name=name):
                self.cancelled.clear()

                def validate(action_name, values):
                    validated = original_validate(action_name, values)
                    self.cancelled.set()
                    return validated

                with patch.object(self.actions, "validate", side_effect=validate), \
                     patch.object(self.actions, helper) as effect:
                    result = self.guarded(self.actions.execute, name, arguments)
                self.assert_cancelled_result(result)
                effect.assert_not_called()

    def test_volume_cancellation_preserves_release_and_stops_next_key(self):
        events = []

        def keybd_event(key, scan, flags, extra):
            events.append((key, flags))
            if flags == 0:
                self.cancelled.set()

        user32 = SimpleNamespace(keybd_event=keybd_event)
        with patch("actions.ctypes.windll", SimpleNamespace(user32=user32), create=True):
            result = self.guarded(self.actions.execute, "ajustar_volume", {
                "acao": "aumentar", "passos": 3})
        self.assert_cancelled_result(result)
        self.assertEqual(events, [(0xAF, 0), (0xAF, 0x0002)])

    def test_shortcut_cancellation_releases_already_pressed_modifier(self):
        events = []

        def keybd_event(key, scan, flags, extra):
            events.append((key, flags))
            if flags == 0:
                self.cancelled.set()

        with patch("actions.ctypes.windll", SimpleNamespace(
                user32=SimpleNamespace(keybd_event=keybd_event)), create=True):
            with self.assertRaises(OperationCancelled):
                self.guarded(LocalActions._send_key_combination, (0x11, 0x43))
        self.assertEqual(events, [(0x11, 0), (0x11, 0x0002)])

    def test_cancel_during_window_enumeration_prevents_focus_effects(self):
        user32 = Mock()
        user32.IsWindowVisible.return_value = True
        user32.GetWindowTextLengthW.return_value = 6

        def title(handle, buffer, size):
            buffer.value = "Editor"
            return 6

        def enumerate_windows(callback, extra):
            callback(123, extra)
            self.cancelled.set()

        user32.GetWindowTextW.side_effect = title
        user32.EnumWindows.side_effect = enumerate_windows
        with patch("actions.ctypes.windll", SimpleNamespace(user32=user32), create=True), \
             patch("actions.ctypes.WINFUNCTYPE", return_value=lambda function: function, create=True):
            result = self.guarded(self.actions.execute, "focar_janela", {"titulo": "Editor"})
        self.assert_cancelled_result(result)
        user32.ShowWindow.assert_not_called()
        user32.SetForegroundWindow.assert_not_called()
        user32.keybd_event.assert_not_called()

    def test_cancel_during_interface_lookup_does_not_publish_target(self):
        self.actions._semantic_target = None

        def root():
            self.cancelled.set()
            return None, SimpleNamespace(Name="Editor"), 123

        with patch.object(self.actions, "_automation_root", side_effect=root), \
             patch.object(self.actions, "_walk_controls") as walk:
            result = self.guarded(self.actions.execute, "inspecionar_interface", {})
        self.assert_cancelled_result(result)
        walk.assert_not_called()
        self.assertIsNone(self.actions._semantic_target)


if __name__ == "__main__":
    unittest.main()
