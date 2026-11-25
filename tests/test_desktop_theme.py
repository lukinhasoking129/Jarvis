"""Owner-thread theme and retained-panel animation contracts, no services."""
import gc
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from desktop_theme import install_theme, style_tree, PANEL
from assistente import App


class DesktopThemeTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.style = ttk.Style(self.root)
        self.style.theme_use('clam')

    def tearDown(self):
        self.root.destroy()
        self.root = None
        gc.collect()

    def test_namespaced_theme_does_not_replace_generic_or_custom_styles(self):
        self.style.configure('TLabel', foreground='#123456')
        self.style.configure('JarvisMemory.TLabel', foreground='#654321')
        original = self.style.lookup('TLabel', 'foreground')
        install_theme(self.root)
        frame = ttk.Frame(self.root)
        normal = ttk.Label(frame, text='Normal')
        custom = ttk.Label(frame, text='Custom', style='JarvisMemory.TLabel')
        style_tree(frame)
        self.assertEqual(self.style.lookup('TLabel', 'foreground'), original)
        self.assertEqual(normal.cget('style'), 'Jarvis.TLabel')
        self.assertEqual(custom.cget('style'), 'JarvisMemory.TLabel')
        self.assertEqual(self.style.lookup('Jarvis.TFrame', 'background'), PANEL)

    def test_panel_animation_retains_items_and_schedules_bounded_cadence(self):
        root = SimpleNamespace(winfo_viewable=lambda: True, after=Mock())
        compact = SimpleNamespace(get=lambda: False)
        reduced = SimpleNamespace(get=lambda: False)
        level = SimpleNamespace(get=lambda: 20)
        state = SimpleNamespace(get=lambda: '', set=Mock())
        app = SimpleNamespace(closed=False, root=root, compact_mode=compact,
                              mic_level=level, workspace=SimpleNamespace(reduced_motion=reduced),
                              live_active=False, recording=False, request_inflight=False,
                              _pipeline_working=False, state_title=state,
                              orb=tk.Canvas(self.root), level_bar=tk.Canvas(self.root),
                              animate_orb=Mock())
        App.animate_orb(app)
        initial = app.orb.find_all(), app.level_bar.find_all()
        for _ in range(20):
            App.animate_orb(app)
        self.assertEqual(initial, (app.orb.find_all(), app.level_bar.find_all()))
        self.assertEqual(len(initial[0]), 4)
        self.assertEqual(root.after.call_args.args[0], 50)
        app._pipeline_working = True
        App.animate_orb(app)
        self.assertEqual(root.after.call_args.args[0], 50)
        reduced.get = lambda: True
        App.animate_orb(app)
        self.assertEqual(root.after.call_args.args[0], 1000)
        root.winfo_viewable = lambda: False
        App.animate_orb(app)
        self.assertEqual(root.after.call_args.args[0], 1000)
        root.after.reset_mock()
        app.closed = True
        App.animate_orb(app)
        root.after.assert_not_called()
        app.orb.destroy()
        app.level_bar.destroy()
