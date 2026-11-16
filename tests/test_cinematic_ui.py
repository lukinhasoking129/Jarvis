"""Testes headless de composição; não constrói App/modelo/áudio/hardware."""
import gc
import threading
import weakref
import tempfile
import tkinter as tk
from tkinter import ttk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cinematic_ui import (CinematicWorkspace, MAX_RECORDS, PAGE_SIZE, graph_page,
                          make_nodes)
from galaxy_core import GalaxyCore
from learning import LearningInbox
from memory import MemoryStore
from tools.validate_cinematic import measure_layout


class GraphTests(unittest.TestCase):
    def records(self, amount):
        return [{"id": index, "kind": "sql_relacao" if index % 2 else "projeto",
                 "title": f"Item {index}", "content": "Tabela cliente liga projeto",
                 "source": "manual" if index % 3 else "reviewed_local:2"}
                for index in range(amount)]

    def test_pagination_has_hard_150_node_limit(self):
        nodes = make_nodes(self.records(351))
        first = graph_page(nodes)
        second = graph_page(nodes, page=1)
        last = graph_page(nodes, page=99)
        self.assertEqual(PAGE_SIZE, 150)
        self.assertEqual((len(first.nodes), len(second.nodes), len(last.nodes)), (150, 150, 51))
        self.assertEqual((first.total, first.pages, last.page), (351, 3, 2))
        self.assertFalse({node.key for node in first.nodes} & {node.key for node in second.nodes})
        self.assertEqual(graph_page(nodes, page=-9).page, 0)

    def test_filters_precede_pagination_and_include_evidence(self):
        nodes = make_nodes(self.records(351), [{"id": 1, "kind": "preferencia",
                           "title": "Tema", "content": "Ciano", "source": "user_local",
                           "evidence": "Prefiro uma interface escura."}])
        filtered = graph_page(nodes, kind="projeto", source="manual", query="CLIENTE")
        self.assertEqual(filtered.total, 117)
        evidence = graph_page(nodes, query="interface escura")
        self.assertEqual(len(evidence.nodes), 1)
        self.assertEqual(evidence.nodes[0].node_type, "proposta")
        self.assertEqual(graph_page(nodes, query="inexistente").pages, 1)

    def test_edges_are_only_literal_membership_never_semantic(self):
        nodes = make_nodes(self.records(200))
        for grouping in ("kind", "source"):
            page = graph_page(nodes, group_by=grouping)
            by_key = {node.key: node for node in page.nodes}
            groups = dict(page.groups)
            self.assertEqual(len(page.edges), 150)
            for edge in page.edges:
                self.assertEqual(edge.basis, grouping)
                self.assertIn(edge.group_key, groups)
                self.assertNotIn(edge.group_key, by_key)
                self.assertEqual(edge.value, getattr(by_key[edge.node_key], grouping))
                self.assertEqual(groups[edge.group_key], edge.value)
        with self.assertRaises(ValueError):
            graph_page(nodes, group_by="semantic")

    def test_snapshot_caps_records_and_proposals_without_mutating_rows(self):
        records = self.records(MAX_RECORDS + 2)
        original = dict(records[0])
        proposals = self.records(110)
        snapshot = make_nodes(records, proposals)
        self.assertEqual(len(snapshot), MAX_RECORDS + 100)
        self.assertEqual(records[0], original)
        self.assertNotEqual(snapshot[0].key, snapshot[MAX_RECORDS].key)


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except tk.TclError as exc:
            raise unittest.SkipTest(f"Tk indisponível: {exc}")

    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.geometry("640x680+34+45")
        self.root.overrideredirect(True)
        self.interior = tk.Frame(self.root)
        self.interior.pack(fill="both", expand=True)
        self.header = tk.Frame(self.interior, height=52)
        self.header.pack(fill="x")
        self.header.pack_propagate(False)
        self.body = tk.Frame(self.interior)
        self.body.pack(fill="both", expand=True)
        self.chat = tk.Text(self.body, width=25, height=3)
        self.chat.insert("1.0", "Histórico já existente")
        self.chat.pack(fill="both", expand=True)
        self.prompt = tk.Text(self.body, height=2)
        self.prompt.insert("1.0", "rascunho não enviado")
        self.prompt.pack()
        self.temp = tempfile.TemporaryDirectory()
        self.memory = MemoryStore(Path(self.temp.name) / "memory.sqlite3")
        self.learning = LearningInbox(self.memory)
        self.memory.upsert("projeto", "Jarvis", "Interface local", source="manual")
        self.learning.propose({"tipo": "preferencia", "titulo": "Tema", "conteudo": "Escuro",
                               "evidencia": "Prefiro o tema escuro."}, "Prefiro o tema escuro.")
        self.app = SimpleNamespace(root=self.root, chat=self.chat, prompt=self.prompt,
                                   history=[{"role": "user", "text": "sessão existente"}],
                                   runtime=object(), memory=self.memory, learning=self.learning,
                                   busy=False, recording=False, live_active=False,
                                   request_inflight=False, closed=False,
                                   compact_mode=tk.BooleanVar(master=self.root, value=False),
                                   compact_button=tk.Button(self.header),
                                   reduced_motion=tk.BooleanVar(master=self.root, value=False),
                                   configure_memory=Mock(), configure_learning=Mock(),
                                   configure_personality=Mock(), open_analysis=Mock(),
                                   open_jobs=Mock(), configure_phone=Mock())
        self.root.update_idletasks()
        self.workspace = CinematicWorkspace(self.app, self.interior, self.body, self.header)
        self.finish_snapshot()

    def finish_snapshot(self):
        worker = self.workspace._reader
        if worker is not None:
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive(), "Leitura local excedeu tempo do teste")
        self.workspace.animate()

    def tearDown(self):
        self.workspace.close()
        for worker in (self.workspace._reader, self.workspace._detail_reader):
            if worker is not None:
                worker.join(timeout=3)
        self.root.destroy()
        self.temp.cleanup()

    def test_default_panel_and_all_modes_keep_same_session_widgets_and_parent(self):
        workspace = self.workspace
        history, runtime = self.app.history, self.app.runtime
        original_geometry = self.root.geometry()
        self.assertEqual(workspace.mode, "painel")
        self.assertFalse(bool(self.root.attributes("-fullscreen")))
        self.assertEqual(workspace.central.winfo_manager(), "")
        for mode in ("central", "compacto", "painel", "compacto", "central", "painel"):
            workspace.set_mode(mode)
            self.root.update_idletasks()
            self.assertIs(self.app.history, history)
            self.assertIs(self.app.runtime, runtime)
            self.assertIs(self.app.chat, self.chat)
            self.assertIs(self.app.prompt, self.prompt)
            self.assertIs(self.body.master, self.interior)
            self.assertEqual(self.chat.get("1.0", "end-1c"), "Histórico já existente")
            self.assertEqual(self.prompt.get("1.0", "end-1c"), "rascunho não enviado")
            self.assertEqual(self.app.compact_mode.get(), mode == "compacto")
            if mode == "compacto":
                self.assertEqual(self.body.winfo_manager(), "")
                self.assertEqual(workspace.central.winfo_manager(), "")
        self.assertEqual(self.root.geometry(), original_geometry)
        self.assertTrue(self.root.overrideredirect())
        self.assertEqual(len(self.root.winfo_children()), 1)

    def test_escape_exits_only_central_and_restores_geometry(self):
        geometry = self.root.geometry()
        self.workspace.toggle_central()
        self.assertEqual(self.workspace._escape(), "break")
        self.root.update_idletasks()
        self.assertEqual(self.workspace.mode, "painel")
        self.assertEqual(self.root.geometry(), geometry)
        self.assertIsNone(self.workspace._escape())
        with self.assertRaises(ValueError):
            self.workspace.set_mode("unknown")

    def test_fullscreen_fallback_restores_borderless_panel(self):
        attributes = self.root.attributes

        def unsupported(*args):
            if args == ("-fullscreen", True):
                raise tk.TclError("fullscreen not supported with override-redirect")
            return attributes(*args)

        with patch.object(self.root, "attributes", side_effect=unsupported), patch.object(
                self.root, "state", return_value="normal"):
            self.workspace.set_mode("central")
            self.assertFalse(self.workspace._native_fullscreen)
            self.assertTrue(self.root.overrideredirect())
            self.workspace.set_mode("painel")
        self.assertTrue(self.root.overrideredirect())

    def assert_inside_ancestors(self, widget):
        self.assertGreater(widget.winfo_width(), 1, str(widget))
        self.assertGreater(widget.winfo_height(), 1, str(widget))
        x, y = widget.winfo_rootx(), widget.winfo_rooty()
        width, height = widget.winfo_width(), widget.winfo_height()
        parent = widget.master
        while parent is not None:
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            self.assertGreaterEqual(x, px, str(widget))
            self.assertGreaterEqual(y, py, str(widget))
            self.assertLessEqual(x + width, px + parent.winfo_width(), str(widget))
            self.assertLessEqual(y + height, py + parent.winfo_height(), str(widget))
            parent = parent.master

    def test_central_layout_preserves_controls_when_canvas_shrinks_at_three_tk_scales(self):
        # Tk font scaling only, not Windows DPI. Tk/Win32 computes actual child
        # geometry only after mapping: alpha=0 keeps this fixture invisible.
        # No screenshots, hardware or normal App constructor are involved.
        identities = tuple(id(item) for item in (self.chat, self.prompt,
                                                self.app.history, self.app.runtime))
        original_scaling = float(self.root.tk.call("tk", "scaling"))
        heights = []
        try:
            for percent in (100, 125, 150):
                with self.subTest(tk_scaling_percent=percent):
                    self.root.withdraw()
                    self.workspace.close()
                    self.root.tk.call("tk", "scaling", (96 / 72) * percent / 100)
                    self.root.geometry("468x736+16+16")
                    self.root.update_idletasks()
                    self.workspace = CinematicWorkspace(self.app, self.interior,
                                                        self.body, self.header)
                    self.finish_snapshot()
                    with patch.object(self.root, "winfo_screenwidth", return_value=1366), patch.object(
                            self.root, "winfo_screenheight", return_value=768):
                        self.workspace.set_mode("central")
                    self.root.attributes("-alpha", 0.0)
                    self.root.deiconify()
                    self.root.update()
                    self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), (1366, 768))
                    pending = [self.workspace.central]
                    while pending:
                        widget = pending.pop()
                        pending.extend(widget.winfo_children())
                        self.assert_inside_ancestors(widget)
                        if widget.winfo_class() in ("Button", "Checkbutton", "Label", "TCombobox"):
                            self.assertGreaterEqual(widget.winfo_width() + 1, widget.winfo_reqwidth(),
                                                    str(widget))
                            self.assertGreaterEqual(widget.winfo_height() + 1, widget.winfo_reqheight(),
                                                    str(widget))
                    self.assertEqual(int(self.workspace.detail.cget("height")), 3)
                    self.assertGreaterEqual(self.workspace.canvas.winfo_height(), 68)
                    heights.append(self.workspace.canvas.winfo_height())
                    self.workspace._draw_graph()
                    self.assertEqual(self.workspace._last_size, (self.workspace.canvas.winfo_width(),
                                                                self.workspace.canvas.winfo_height()))
                    self.assertEqual(tuple(id(item) for item in (self.chat, self.prompt,
                                                                self.app.history, self.app.runtime)),
                                     identities)
                    self.workspace.set_mode("painel")
            self.assertGreater(heights[0], heights[-1], "Canvas must absorb larger font height")
        finally:
            self.root.tk.call("tk", "scaling", original_scaling)

    def test_compact_height_uses_requested_controls_and_shell_insets_at_three_tk_scales(self):
        original_scaling = float(self.root.tk.call("tk", "scaling"))
        heights = []
        try:
            for percent in (100, 125, 150):
                with self.subTest(tk_scaling_percent=percent):
                    self.root.withdraw()
                    self.workspace.close()
                    self.root.tk.call("tk", "scaling", (96 / 72) * percent / 100)
                    self.interior.configure(padx=1, pady=1)
                    self.root.geometry("468x736+16+16")
                    self.root.update_idletasks()
                    self.workspace = CinematicWorkspace(self.app, self.interior,
                                                        self.body, self.header)
                    self.finish_snapshot()
                    self.root.attributes("-alpha", 0.0)
                    self.root.deiconify()
                    self.root.update()
                    self.workspace.set_mode("compacto")
                    self.root.update()
                    heights.append(self.root.winfo_height())
                    for button in self.workspace.mode_buttons.values():
                        self.assert_inside_ancestors(button)
                        self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
                        self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                    self.assertEqual(self.body.winfo_manager(), "")
                    self.assertEqual(self.workspace.central.winfo_manager(), "")
                    self.workspace.set_mode("painel")
                    self.root.update_idletasks()
                    self.assertEqual(self.root.geometry(), "468x736+16+16")
            self.assertLess(heights[0], heights[-1], "Compact height must grow with font scaling")
        finally:
            self.root.tk.call("tk", "scaling", original_scaling)

    def test_header_brand_labels_are_measured_and_dynamic_height_fits_all_tk_scales(self):
        original_scaling = float(self.root.tk.call("tk", "scaling"))
        heights = []
        try:
            for percent in (100, 125, 150):
                with self.subTest(tk_scaling_percent=percent):
                    self.root.withdraw()
                    self.workspace.close()
                    for child in self.header.winfo_children():
                        child.destroy()
                    self.root.tk.call("tk", "scaling", (96 / 72) * percent / 100)
                    self.header.configure(height=52)
                    brand = tk.Frame(self.header)
                    brand.pack(side="left", padx=14)
                    title = tk.Label(brand, text="JARVIS", font=("Segoe UI Semibold", 14))
                    title.pack(anchor="w")
                    subtitle = tk.Label(brand, text="ASSISTENTE  •  0.15.2", font=("Segoe UI", 7))
                    subtitle.pack(anchor="w")
                    buttons = []
                    for text in ("◇", "×", "—", "◫"):
                        button = tk.Button(self.header, text=text, width=3, bd=0,
                                           font=("Segoe UI Symbol", 12))
                        button.pack(side="right")
                        buttons.append(button)
                    self.app.compact_button = buttons[-1]
                    self.root.geometry("468x736+16+16")
                    self.root.update_idletasks()
                    requested_height = max(52, brand.winfo_reqheight() + 8,
                                           max(button.winfo_reqheight() for button in buttons) + 8)
                    self.header.configure(height=requested_height)
                    heights.append(requested_height)
                    self.workspace = CinematicWorkspace(self.app, self.interior,
                                                        self.body, self.header)
                    self.finish_snapshot()
                    self.root.attributes("-alpha", 0.0)
                    self.root.deiconify()
                    self.root.update()
                    self.workspace.set_mode("compacto")
                    self.root.update()
                    self.app.workspace = self.workspace
                    measurement = measure_layout(self.app, "compacto")
                    labels = [item for item in measurement["controls"]
                              if item["name"].startswith("header_label_")]
                    self.assertEqual(len(labels), 2, "Measure all nested header labels")
                    self.assertEqual(measurement["issues"], [])
                    for label in (title, subtitle):
                        self.assert_inside_ancestors(label)
                        self.assertGreaterEqual(label.winfo_width(), label.winfo_reqwidth())
                        self.assertGreaterEqual(label.winfo_height(), label.winfo_reqheight())
                    # Negative control: keep the previous fixed 52px header.
                    # This must flag the real 150% subtitle regression, not just
                    # prove that a matching fixture and assertion agree.
                    if percent == 150:
                        self.header.configure(height=52)
                        self.root.update()
                        clipped = measure_layout(self.app, "compacto")
                        self.assertTrue(any(item["control"].startswith("header_label_")
                                            for item in clipped["issues"]))
                        self.header.configure(height=requested_height)
                        self.root.update()
                        self.assertEqual(measure_layout(self.app, "compacto")["issues"], [])
                    self.workspace.set_mode("painel")
            self.assertGreater(heights[-1], heights[0], "Brand height must grow with Tk fonts")
        finally:
            self.root.tk.call("tk", "scaling", original_scaling)

    def test_read_snapshot_busy_readonly_and_callback_guards(self):
        workspace = self.workspace
        self.assertEqual(workspace.current_page.total, 2)
        self.app.busy = True
        workspace.animate()
        self.assertTrue(all(button.cget("state") == "disabled" for button in workspace._idle_buttons))
        workspace._invoke("configure_memory")
        self.app.configure_memory.assert_not_called()
        workspace._show_node(workspace.current_page.nodes[0])
        self.assertIn("ORIGEM:", workspace.detail.get("1.0", "end"))
        workspace.refresh_nodes()
        self.finish_snapshot()
        self.assertEqual(workspace.current_page.total, 2)
        self.app.busy = False
        workspace.animate()
        workspace._invoke("configure_memory")
        workspace._invoke("configure_learning")
        self.app.configure_memory.assert_called_once_with()
        self.app.configure_learning.assert_called_once_with()
        self.assertEqual(len(self.memory.records()), 1)
        self.assertEqual(len(self.learning.pending()), 1)

    def test_navigation_invokes_parent_callbacks_only(self):
        for name in ("configure_personality", "open_analysis", "open_jobs", "configure_phone"):
            self.workspace._invoke(name)
            getattr(self.app, name).assert_called_once_with()

    def test_worker_only_reads_and_tk_updates_happen_on_owner_thread(self):
        main_thread = threading.get_ident()
        observed = []
        real_records = self.memory.records
        original_after = self.root.after

        def records():
            observed.append(threading.get_ident())
            return real_records()

        def guarded_after(*args, **kwargs):
            self.assertEqual(threading.get_ident(), main_thread)
            return original_after(*args, **kwargs)

        with patch.object(self.memory, "records", side_effect=records), patch.object(
                self.root, "after", side_effect=guarded_after):
            self.workspace.refresh_nodes()
            self.finish_snapshot()
        self.assertEqual(len(observed), 1)
        self.assertNotEqual(observed[0], main_thread)
        errors = []

        def wrong_thread():
            try:
                self.workspace.refresh_nodes()
            except RuntimeError as exc:
                errors.append(str(exc))

        thread = threading.Thread(target=wrong_thread)
        thread.start()
        thread.join(timeout=2)
        self.assertEqual(errors, ["CinematicWorkspace só aceita chamadas na thread Tk."])

    def test_detail_callback_reads_worker_and_reports_evidence_history(self):
        threads = []

        def details(record):
            threads.append(threading.get_ident())
            self.assertEqual(record["_node_type"], "memoria")
            return {"source": "reviewed_local:1", "evidence": "Interface local",
                    "history": "Aprovado manualmente; sem alteração de pesos."}

        self.app.cinematic_node_details = details
        self.workspace._show_node(self.workspace.current_page.nodes[0])
        self.workspace._detail_reader.join(timeout=3)
        self.workspace.animate()
        text = self.workspace.detail.get("1.0", "end")
        self.assertIn("Aprovado manualmente", text)
        self.assertIn("EVIDÊNCIA:\nInterface local", text)
        self.assertNotEqual(threads[0], threading.get_ident())

    def test_detail_callback_accepts_bounded_public_revision_list(self):
        self.app.cinematic_node_details = lambda record: [
            {"reviewed_at": "2026-11-05T09:00:00", "source": "user_local",
             "previous_content": "Claro", "new_content": "Escuro",
             "evidence": "Prefiro o tema escuro."}]
        self.workspace._show_node(self.workspace.current_page.nodes[0])
        self.workspace._detail_reader.join(timeout=3)
        self.workspace.animate()
        text = self.workspace.detail.get("1.0", "end")
        self.assertIn("Antes: Claro", text)
        self.assertIn("Depois: Escuro", text)
        self.assertIn("EVIDÊNCIA:\nPrefiro o tema escuro.", text)

    def test_animate_never_schedules_duplicate_after_and_close_cancels_chain(self):
        after_id = self.workspace._after_id
        initial = self.root.tk.call("after", "info")
        for _ in range(10):
            self.assertEqual(self.workspace.animate(), 1000)
        self.assertEqual(initial, self.root.tk.call("after", "info"))
        self.assertEqual(after_id, self.workspace._after_id)
        self.workspace.close()
        self.workspace.close()
        self.assertNotIn(after_id, self.root.tk.call("after", "info"))
        self.assertEqual(self.workspace.animate(), 1000)
        self.assertTrue(self.chat.winfo_exists())
        self.assertEqual(self.body.winfo_manager(), "pack")

    def test_close_removes_traces_and_releases_owned_tkvars_on_owner(self):
        workspace = self.workspace
        variables = [workspace.search, workspace.kind_filter, workspace.source_filter,
                     workspace.group_filter, workspace.page_label, workspace.read_status]
        refs = [weakref.ref(variable) for variable in variables]
        for variable in variables[:4]:
            self.assertTrue(variable.trace_info())
        workspace.close()
        for variable in variables:
            self.assertEqual(variable.trace_info(), [])
        self.assertEqual(workspace._traces, [])
        self.assertIsNone(workspace.reduced_motion)
        self.assertIsInstance(self.app.reduced_motion, tk.BooleanVar)
        del variable, variables
        gc.collect()
        self.assertTrue(all(ref() is None for ref in refs))

    def test_close_remains_effective_after_timer_tclerror(self):
        workspace = self.workspace
        after_id = workspace._after_id
        self.root.after_cancel(after_id)
        with patch.object(workspace, "animate", side_effect=tk.TclError("destroyed")):
            workspace._tick()
        self.assertTrue(workspace._closed)
        workspace.close()
        self.assertTrue(workspace._cleanup_done)
        self.assertEqual(workspace._traces, [])
        self.assertFalse(workspace.central.winfo_exists())

    def test_retained_scene_idle_active_caps_even_when_dirty_and_keyboard_access(self):
        workspace = self.workspace
        workspace.set_mode("central")
        with patch.object(workspace, "_visible", return_value=True), patch(
                "cinematic_ui.time.monotonic", return_value=10):
            workspace._last_frame = 0
            self.assertEqual(workspace.animate(), 50)
        ids = workspace.canvas.find_all()
        core_ids = workspace._core.item_ids
        frames = workspace._core.frame_count
        with patch.object(workspace, "_visible", return_value=True), patch(
                "cinematic_ui.time.monotonic", return_value=10.02):
            workspace._mark_dirty()
            self.assertEqual(workspace.animate(), 50)
        self.assertEqual(workspace._core.frame_count, frames)
        with patch.object(workspace, "_visible", return_value=True), patch(
                "cinematic_ui.time.monotonic", return_value=10.06):
            workspace.animate()
        # Depth sorting may reorder the retained items without allocating them.
        self.assertEqual(set(workspace.canvas.find_all()), set(ids))
        self.assertEqual(workspace._core.frame_count, frames + 1)
        workspace._select_relative(1)
        self.assertEqual(workspace._selected_key, workspace.current_page.nodes[0].key)
        workspace._select_relative(1)
        self.assertEqual(workspace._selected_key, workspace.current_page.nodes[1].key)
        workspace._draw_graph()
        self.assertEqual(workspace._core.item_ids, core_ids)
        self.app.busy = True
        with patch.object(workspace, "_visible", return_value=True), patch(
                "cinematic_ui.time.monotonic", return_value=10.08):
            self.assertEqual(workspace.animate(), 50)
        self.assertEqual(workspace._core.frame_count, frames + 1)

    def test_central_uses_native_galaxy_not_old_orbital_core(self):
        self.assertIsInstance(self.workspace._core, GalaxyCore)
        self.assertEqual(self.workspace.central_title.cget('text'), 'G A L Á X I A  V I V A')
        self.workspace.set_mode('central')
        self.workspace._draw_graph()
        labels = [self.workspace.canvas.itemcget(item, 'text')
                  for item in self.workspace.canvas.find_all()
                  if self.workspace.canvas.type(item) == 'text']
        self.assertFalse(any('NÚCLEO ORBITAL' in label for label in labels))
        self.assertFalse(self.workspace.canvas.find_withtag('observatory'))
        self.assertTrue(self.workspace.canvas.find_withtag('galaxy'))
        self.assertEqual(set(self.workspace._node_items.values()),
                         {node.key for node in self.workspace.current_page.nodes})

    def test_galaxy_drag_and_zoom_preserve_chat_and_selection(self):
        workspace = self.workspace
        workspace._draw_graph()
        history = self.app.history
        core = workspace._core
        with patch.object(core, 'orbit', wraps=core.orbit) as orbit, patch.object(
                core, 'zoom', wraps=core.zoom) as zoom, patch.object(workspace, '_canvas_click') as click:
            workspace._galaxy_press(SimpleNamespace(x=40, y=40))
            workspace._galaxy_drag(SimpleNamespace(x=60, y=48))
            workspace._galaxy_release(SimpleNamespace(x=60, y=48))
            orbit.assert_called_once_with(20, 8)
            click.assert_not_called()
            workspace._galaxy_wheel(SimpleNamespace(delta=120))
            zoom.assert_called_once_with(1.12)
            workspace._galaxy_press(SimpleNamespace(x=40, y=40))
            workspace._galaxy_release(SimpleNamespace(x=41, y=40))
            click.assert_called_once()
        self.assertIs(self.app.history, history)
        self.assertEqual(self.chat.get('1.0', 'end-1c'), 'Histórico já existente')

    def test_observatory_filters_use_shared_dark_namespaced_styles(self):
        self.assertEqual(str(self.workspace.kind_box.cget("style")), "Jarvis.TCombobox")
        self.assertEqual(str(self.workspace.source_box.cget("style")), "Jarvis.TCombobox")
        boxes = [widget for widget in self.workspace.central.winfo_children()
                 for widget in widget.winfo_children() if isinstance(widget, ttk.Combobox)]
        self.assertEqual(len(boxes), 3)
        self.assertTrue(all(str(widget.cget("style")) == "Jarvis.TCombobox" for widget in boxes))

    def test_150_unique_source_groups_remain_bounded(self):
        workspace = self.workspace
        workspace._nodes = make_nodes([{"id": i, "kind": "projeto", "title": str(i),
                                        "source": f"literal:{i}"} for i in range(150)])
        workspace.group_filter.set("Origem")
        workspace._draw_graph()
        self.assertEqual(len(workspace.current_page.groups), 150)
        self.assertEqual(len(workspace.current_page.edges), 150)
        self.assertEqual(len(workspace._node_items), 150)
        self.assertLessEqual(len(workspace.canvas.find_all()), 700)

    def test_service_only_detail_reader_is_preferred_without_app_callback(self):
        self.app.cinematic_node_details = Mock(side_effect=AssertionError("bound app callback"))
        self.app.cinematic_detail_reader = lambda record: {"history": "service-only history"}
        self.workspace._show_node(self.workspace.current_page.nodes[0])
        self.workspace._detail_reader.join(timeout=3)
        self.workspace.animate()
        self.assertIn("service-only history", self.workspace.detail.get("1.0", "end"))
        self.app.cinematic_node_details.assert_not_called()

    def test_canvas_is_bounded_and_motion_pauses_hidden_or_reduced(self):
        workspace = self.workspace
        workspace._nodes = make_nodes([{"id": i, "kind": "projeto", "title": f"Projeto {i}",
                                        "content": "local", "source": "manual"} for i in range(350)])
        workspace._rebuild_page()
        workspace.set_mode("central")
        with patch.object(workspace, "_visible", return_value=True):
            workspace._last_frame = 0
            self.assertEqual(workspace.animate(), 50)
            self.assertEqual(len(workspace._node_items), 150)
            self.assertLessEqual(len(workspace.canvas.find_all()), 700)
            self.app.busy = True
            workspace._last_frame = 0
            self.assertEqual(workspace.animate(), 50)
            workspace.reduced_motion.set(True)
            phase = workspace._phase
            workspace._last_frame = 0
            self.assertEqual(workspace.animate(), 1000)
            self.assertEqual(workspace._phase, phase)
        with patch.object(workspace, "_visible", return_value=False):
            phase = workspace._phase
            self.assertEqual(workspace.animate(), 1000)
            self.assertEqual(workspace._phase, phase)
        self.app.closed = True
        self.assertEqual(workspace.animate(), 1000)
        # Simulate the owned timer firing, rather than manually orphaning its
        # registered Tcl callback by invoking _tick while it is still pending.
        self.root.after_cancel(workspace._after_id)
        workspace._tick()
        self.assertIsNone(workspace._after_id)


if __name__ == "__main__":
    unittest.main()
