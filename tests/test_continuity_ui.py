"""Real Tk + temporary synthetic store only. No App/model/network/user data.

All App callbacks, confirmations and external entry points are fake. Tk is
created/destroyed by its main owner. This is not an integration/model restore test.
"""
from __future__ import annotations

import gc
from pathlib import Path
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from continuity_ui import continuity_dialog
from session_continuity import DATABASE_FILE, SessionContinuityStore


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
                self.errors.append(name)
                raise AssertionError('Tk called outside owner')
            return value(*args, **kwargs)
        return checked


class ContinuityUITests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        self.temp = tempfile.TemporaryDirectory(prefix='jarvis-continuity-ui-')
        self.base = Path(self.temp.name) / 'synthetic-authorized-appdata'
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.temp.cleanup()
            self.skipTest(str(exc))
        self.root.withdraw()
        self.owner = threading.get_ident()
        self.errors, self.callback_errors, self.unraisable = [], [], []
        self.root.tk = OwnerTk(self.root.tk, self.owner, self.errors)
        self.root.report_callback_exception = lambda *args: self.callback_errors.append(str(args[1]))
        self.app = SimpleNamespace(root=self.root,
            continuity_store=SessionContinuityStore(self.base),
            set_continuity_enabled=Mock(side_effect=self.enable),
            save_conversation_checkpoint=Mock(side_effect=self.save),
            restore_conversation_checkpoint=Mock(side_effect=self.restore),
            delete_conversation_checkpoint=Mock(side_effect=self.delete))
        self.metadata = {'session_id': 'synthetic-session', 'route': 'local_pipeline',
            'provider': 'llm:synthetic/local', 'privacy_domain': 'local-private',
            'security_snapshot': {'allow_web': False, 'autonomy': False}}
        self.history = [{'role': 'user', 'text': 'SYNTHETIC-PRIVATE-CONTENT'},
                        {'role': 'model', 'text': 'Synthetic reply'}]
        self.confirmations = []
        self.confirm_answer = True
        self.restored = None
        self.dialogs = []
        self.patchers = [
            patch('continuity_ui.messagebox.askyesno', side_effect=self.confirm),
            patch('continuity_ui.messagebox.showerror', side_effect=self.showerror),
            patch('socket.create_connection', side_effect=AssertionError('network forbidden')),
            patch('socket.socket.connect', side_effect=AssertionError('network forbidden')),
            patch('webbrowser.open', side_effect=AssertionError('browser forbidden')),
            patch('subprocess.Popen', side_effect=AssertionError('process forbidden')),
            patch('sys.unraisablehook', side_effect=lambda event: self.unraisable.append(str(event.exc_value))),
        ]
        self.mocks = [patcher.start() for patcher in self.patchers]
        self.error_dialog = self.mocks[1]
        self.baseline_after = self.after_ids()

    def assert_owner(self):
        self.assertEqual(threading.get_ident(), self.owner)

    def enable(self, value):
        self.assert_owner()
        self.assertIs(type(value), bool)
        self.app.continuity_store = SessionContinuityStore(self.base, enabled=value)
        return {'enabled': value}

    def save(self):
        self.assert_owner()
        return self.app.continuity_store.checkpoint(self.history, self.metadata)

    def restore(self, identity):
        self.assert_owner()
        # Fake host illustrates local-only policy validation and no tool replay.
        result = self.app.continuity_store.load(identity, current_metadata=self.metadata)
        self.restored = result['history']
        return result

    def delete(self, identity):
        self.assert_owner()
        return self.app.continuity_store.delete(identity)

    def confirm(self, *args, **kwargs):
        self.assert_owner()
        self.assertTrue(kwargs['parent'].winfo_exists())
        self.confirmations.append(args)
        return self.confirm_answer

    def showerror(self, *args, **kwargs):
        self.assert_owner()
        self.assertTrue(kwargs['parent'].winfo_exists())

    def after_ids(self):
        return set(self.root.tk.splitlist(self.root.tk.call('after', 'info')))

    def open(self):
        dialog = continuity_dialog(self.app)
        if dialog not in self.dialogs:
            self.dialogs.append(dialog)
        self.root.update()
        return dialog

    def widget(self, cls, text=None):
        matches = [widget for widget in descendants(self.app._continuity_dialog)
                   if isinstance(widget, cls) and (text is None or widget.cget('text') == text)]
        self.assertEqual(len(matches), 1)
        return matches[0]

    def click(self, text):
        self.widget(ttk.Button, text).invoke()
        self.root.update()

    def checkbox(self):
        return self.widget(ttk.Checkbutton)

    def enabled(self):
        return bool(self.root.getvar(self.checkbox().cget('variable')))

    def select_first(self):
        tree = self.widget(ttk.Treeview)
        row = tree.get_children()[0]
        tree.selection_set(row)
        self.root.update()
        return row

    def labels(self):
        return '\n'.join(widget.cget('text') for widget in descendants(self.app._continuity_dialog)
                         if isinstance(widget, ttk.Label))

    def turn_on_and_save(self):
        self.open()
        self.checkbox().invoke()
        self.click('Salvar checkpoint')
        self.select_first()

    def tearDown(self):
        try:
            for dialog in self.dialogs:
                if dialog.winfo_exists():
                    dialog.destroy()
            self.root.update()
            self.assertEqual(self.after_ids(), self.baseline_after)
            self.assertFalse(self.errors)
            self.assertFalse(self.callback_errors)
            gc.collect()
            self.assertFalse(self.unraisable)
            self.root.destroy()
            gc.collect()
        finally:
            for patcher in reversed(self.patchers):
                patcher.stop()
            self.temp.cleanup()

    def test_initial_disabled_no_store_read_or_file_and_privacy_notice(self):
        with patch.object(self.app.continuity_store, 'list_sessions', side_effect=AssertionError('disabled read')):
            self.open()
        self.assertFalse(self.enabled())
        self.assertFalse(self.base.exists())
        for text in ('texto simples', 'sem criptografia', 'apagamento seguro',
                     'Não há migração para nuvem', 'não inicia modelo/rede'):
            self.assertIn(text, self.labels())
        self.assertTrue(self.widget(ttk.Button, 'Salvar checkpoint').instate(['disabled']))
        self.app.set_continuity_enabled.assert_not_called()
        self.app.save_conversation_checkpoint.assert_not_called()
        self.app.restore_conversation_checkpoint.assert_not_called()

    def test_singleton_focus_and_reopen_owner_cleanup(self):
        first = self.open()
        self.assertIs(continuity_dialog(self.app), first)
        self.assertEqual(len([w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]), 1)
        first.destroy()
        self.root.update()
        self.assertIsNone(self.app._continuity_dialog)
        self.assertIsNot(self.open(), first)

    def test_small_layout_large_scale_actions_and_focus_handoff(self):
        self.root.tk.call('tk', 'scaling', 2.0)
        settings = tk.Toplevel(self.root)
        settings.geometry('640x480')
        self.root.update()
        settings.grab_set()
        try:
            dialog = self.open()
            dialog.geometry('640x480')
            self.root.update()
            self.assertIs(self.root.grab_current(), dialog)
            footer = dialog._jarvis_footer
            for button in footer.winfo_children():
                if isinstance(button, ttk.Button):
                    self.assertGreater(button.winfo_width(), 1)
                    self.assertGreaterEqual(button.winfo_x(), 0)
                    self.assertLessEqual(button.winfo_x() + button.winfo_width(), footer.winfo_width())
                    self.assertGreaterEqual(button.winfo_y(), 0)
                    self.assertLessEqual(button.winfo_y() + button.winfo_height(), footer.winfo_height())
            dialog.destroy()
            self.root.update()
            self.assertIs(self.root.grab_current(), settings)
        finally:
            settings.destroy()

    def test_enable_only_exact_true_confirmation_no_initial_file(self):
        self.open()
        for answer in (False, None, 1, 'yes'):
            self.confirm_answer = answer
            self.checkbox().invoke()
            self.assertFalse(self.enabled())
            self.app.set_continuity_enabled.assert_not_called()
        self.confirm_answer = True
        self.checkbox().invoke()
        self.assertTrue(self.enabled())
        self.app.set_continuity_enabled.assert_called_once_with(True)
        self.assertFalse(self.base.exists())
        self.assertIn('SEM criptografia', self.confirmations[-1][1])
        self.assertIn('apagamento seguro', self.confirmations[-1][1])

    def test_save_restore_delete_each_fresh_confirmation_no_history_preview(self):
        self.turn_on_and_save()
        self.assertEqual(len(self.confirmations), 2)
        self.assertTrue((self.base / DATABASE_FILE).is_file())
        tree = self.widget(ttk.Treeview)
        self.assertEqual(len(tree.get_children()), 1)
        displayed = str([tree.item(row, 'values') for row in tree.get_children()]) + self.labels()
        self.assertIn('llm:synthetic/local', displayed)
        self.assertNotIn('SYNTHETIC-PRIVATE-CONTENT', displayed)
        self.click('Preparar próximo histórico local')
        self.app.restore_conversation_checkpoint.assert_called_once_with('synthetic-session')
        self.assertEqual(self.restored, self.history)
        self.assertEqual(len(self.confirmations), 3)
        self.assertIn('PRÓXIMO histórico local', self.confirmations[-1][1])
        self.assertIn('Nenhum modelo/rede foi iniciado', self.labels())
        self.select_first()
        self.click('Excluir checkpoint')
        self.app.delete_conversation_checkpoint.assert_called_once_with('synthetic-session')
        self.assertEqual(len(self.confirmations), 4)
        self.assertFalse(tree.get_children())
        self.assertIn('sem garantia de apagamento seguro', self.labels())

    def test_cancelled_save_restore_delete_never_call_host(self):
        self.turn_on_and_save()
        for answer in (False, None, 1, 'yes'):
            self.confirm_answer = answer
            self.click('Salvar checkpoint')
            self.click('Preparar próximo histórico local')
            self.click('Excluir checkpoint')
        self.assertEqual(self.app.save_conversation_checkpoint.call_count, 1)
        self.app.restore_conversation_checkpoint.assert_not_called()
        self.app.delete_conversation_checkpoint.assert_not_called()
        self.assertEqual(len(self.app.continuity_store.list_sessions()), 1)

    def test_disable_preserves_checkpoints_and_does_not_list_until_opt_in(self):
        self.turn_on_and_save()
        old_store = self.app.continuity_store
        self.checkbox().invoke()
        self.assertFalse(self.enabled())
        self.app.set_continuity_enabled.assert_called_with(False)
        self.assertTrue((self.base / DATABASE_FILE).exists())
        with patch.object(self.app.continuity_store, 'list_sessions', side_effect=AssertionError('disabled read')):
            self.click('Atualizar lista')
        self.assertFalse(self.widget(ttk.Treeview).get_children())
        self.assertEqual(len(old_store.list_sessions()), 1)
        self.checkbox().invoke()
        self.assertEqual(len(self.widget(ttk.Treeview).get_children()), 1)

    def test_metadata_bounded_to_fifty_without_revealing_extra_summary(self):
        self.enable(True)
        summaries = [{'session_id': f'synthetic-{index}', 'updated_at': '2026-01-01T00:00:00+00:00',
                      'metadata': self.metadata, 'message_count': 2, 'history': 'PRIVATE-EXTRA'}
                     for index in range(70)]
        with patch.object(self.app.continuity_store, 'list_sessions', return_value=summaries):
            self.open()
        tree = self.widget(ttk.Treeview)
        self.assertEqual(len(tree.get_children()), 50)
        self.assertNotIn('PRIVATE-EXTRA', self.labels() + str([tree.item(row) for row in tree.get_children()]))

    def test_no_selection_restore_delete_disabled(self):
        self.enable(True)
        self.open()
        self.assertTrue(self.widget(ttk.Button, 'Preparar próximo histórico local').instate(['disabled']))
        self.assertTrue(self.widget(ttk.Button, 'Excluir checkpoint').instate(['disabled']))
        self.app.restore_conversation_checkpoint.assert_not_called()
        self.app.delete_conversation_checkpoint.assert_not_called()

    def test_host_failure_sanitized_and_controls_recover(self):
        self.enable(True)
        self.open()
        self.app.save_conversation_checkpoint.side_effect = RuntimeError('PRIVATE-CONTENT-DO-NOT-DISPLAY')
        self.click('Salvar checkpoint')
        self.error_dialog.assert_called_once()
        self.assertNotIn('PRIVATE', str(self.error_dialog.call_args))
        self.assertTrue(self.widget(ttk.Button, 'Salvar checkpoint').instate(['!disabled']))
        self.assertFalse(self.callback_errors)

    def test_host_cancelled_restore_not_reported_success(self):
        self.turn_on_and_save()
        self.app.restore_conversation_checkpoint.side_effect = None
        self.app.restore_conversation_checkpoint.return_value = None
        self.click('Preparar próximo histórico local')
        self.assertIn('nenhum sucesso foi presumido', self.labels())
        self.assertNotIn('Histórico preparado', self.labels())

    def test_store_list_error_sanitized_no_success_or_history(self):
        self.enable(True)
        with patch.object(self.app.continuity_store, 'list_sessions', side_effect=RuntimeError('PRIVATE-DB-DETAIL')):
            self.open()
        self.assertIn('Não foi possível listar', self.labels())
        self.assertNotIn('PRIVATE-DB-DETAIL', self.labels())

    def test_modal_confirmation_closed_dialog_never_mutates_host(self):
        dialog = self.open()
        def close_during_confirmation(*_args, **_kwargs):
            dialog.destroy()
            return True
        self.mocks[0].side_effect = close_during_confirmation
        self.checkbox().invoke()
        self.assertIsNone(self.app._continuity_dialog)
        self.app.set_continuity_enabled.assert_not_called()

    def test_owner_thread_only_before_tk_access(self):
        errors = []
        def work():
            try:
                continuity_dialog(self.app)
            except RuntimeError as exc:
                errors.append(str(exc))
        worker = threading.Thread(target=work)
        worker.start()
        worker.join(timeout=2)
        self.assertEqual(len(errors), 1)
        self.assertFalse(self.errors)
        self.assertFalse(hasattr(self.app, '_continuity_dialog'))


if __name__ == '__main__':
    unittest.main()
