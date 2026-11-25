"""Seletor de recuperação: o motivo de uma falha precisa ficar visível para a pessoa."""
from types import SimpleNamespace
import tkinter as tk
import unittest
from unittest.mock import Mock

import desktop_surface


def _labels(widget):
    for child in widget.winfo_children():
        if child.winfo_class() == 'Label':
            yield child
        yield from _labels(child)


class RecoveryStatusTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f'Tk indisponível: {exc}')
        self.root.withdraw()
        self.app = SimpleNamespace(
            root=self.root, closed=False, status=tk.StringVar(self.root, value=''),
            configure_web_mode=Mock(), open_desktop_controls=Mock(),
            exit_app=Mock(), hide_window=Mock())

    def tearDown(self):
        self.root.destroy()

    def test_failure_reason_is_shown_and_follows_status(self):
        failure = 'Não foi possível abrir a janela nativa do Jarvis.'
        self.app.status.set(failure)
        window = desktop_surface.show_recovery(self.app)
        self.root.update_idletasks()
        self.assertIn(failure, [label.cget('text') for label in _labels(window)])
        # Um novo clique que falhe de outro jeito atualiza o mesmo seletor.
        self.app.status.set('Outro motivo.')
        self.root.update_idletasks()
        self.assertIn('Outro motivo.', [label.cget('text') for label in _labels(window)])


if __name__ == '__main__':
    unittest.main()
