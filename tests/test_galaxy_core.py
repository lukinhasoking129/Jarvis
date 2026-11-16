"""Retained Canvas galaxy contracts. No models, audio, timers, files or network."""
from dataclasses import dataclass
import math
import tkinter as tk
import unittest

from galaxy_core import GalaxyCore


class RecordingCanvas:
    def __init__(self):
        self.items = {}
        self.writes = 0
        self.creations = 0
        self.order = []

    def __getattr__(self, name):
        if not name.startswith("create_"):
            raise AttributeError(name)

        def create(*coords, **options):
            self.creations += 1
            key = self.creations
            self.items[key] = [coords, options, name[7:]]
            self.order.append(key)
            return key
        return create

    def coords(self, key, *coords):
        self.items[key][0] = coords
        self.writes += 1

    def itemconfigure(self, key, **options):
        self.items[key][1].update(options)
        self.writes += 1

    def tag_raise(self, key, above=None):
        self.order.remove(key)
        self.order.insert(self.order.index(above) + 1 if above is not None else len(self.order), key)
        self.writes += 1


@dataclass(frozen=True)
class Node:
    key: str
    kind: str = "preferencia"
    node_type: str = "memoria"
    title: str = "Título real"


@dataclass(frozen=True)
class Edge:
    node_key: str
    group_key: str
    value: str


class GalaxyCoreTests(unittest.TestCase):
    def setUp(self):
        self.canvas = RecordingCanvas()
        self.core = GalaxyCore(self.canvas)
        self.core.resize(900, 520)

    def graph(self, count=150):
        nodes = tuple(Node(f"memoria:{index}", kind=f"tipo{index % 9}") for index in range(count))
        edges = tuple(Edge(node.key, f"grupo:kind:{node.kind}", node.kind) for node in nodes)
        return nodes, edges

    def test_fixed_pool_bounded_with_150_nodes_and_many_frames(self):
        ids = self.core.item_ids
        self.assertLessEqual(len(ids), 700)
        self.assertEqual(len(ids), len(set(ids)))
        nodes, edges = self.graph()
        self.core.set_graph(nodes, edges, nodes[30].key)
        self.assertEqual(len(self.core.node_items), 150)
        before = self.canvas.items[self.core.particles[50]][0]
        for _ in range(80):
            self.core.render(.05, active=True)
        self.assertNotEqual(self.canvas.items[self.core.particles[50]][0], before)
        self.core.resize(500, 300)
        self.assertEqual(self.core.item_ids, ids)
        self.assertEqual(tuple(self.canvas.items), ids)
        self.assertEqual(self.canvas.creations, len(ids))
        self.assertEqual(self.core.frame_count, 80)

    def test_empty_decorative_scene_is_truthful_and_non_selectable(self):
        self.assertEqual(self.core.node_items, {})
        self.assertIn("SEM REGISTROS", self.canvas.items[self.core.caption][1]["text"])
        self.assertIn("DECORATIVA", self.canvas.items[self.core.caption][1]["text"])
        self.assertTrue(all(self.canvas.items[item][1]["state"] == "hidden" for item in self.core.nodes))
        self.assertEqual(len(self.core.particles), 176)
        self.assertTrue(all(self.canvas.items[item][2] == "oval" for item in self.core.particles))

    def test_actual_record_hit_targets_have_only_memory_graph_tags(self):
        nodes, edges = self.graph(3)
        self.core.set_graph(nodes, edges)
        self.assertEqual(set(self.core.node_items.values()), {node.key for node in nodes})
        for item in self.core.node_items:
            self.assertIn("memory_graph", self.canvas.items[item][1]["tags"])
        for item in self.core.particles + self.core.nucleus:
            self.assertIn("galaxy", self.canvas.items[item][1]["tags"])
            self.assertNotIn(item, self.core.node_items)
        self.assertTrue(set(self.core.group_items).isdisjoint(self.core.node_items))

    def test_record_layout_and_ids_stay_stable_on_reordering_and_reselection(self):
        nodes, edges = self.graph(12)
        self.core.set_graph(nodes, edges)
        positions = dict(self.core.node_positions)
        mapping = dict(self.core.node_items)
        self.core.set_graph(tuple(reversed(nodes)), tuple(reversed(edges)), nodes[4].key)
        self.assertEqual(self.core.node_positions, positions)
        self.assertEqual(self.core.node_items, mapping)
        self.assertEqual(self.canvas.items[self.core.detail][1]["text"], nodes[4].title)
        self.assertIn(nodes[4].kind, self.canvas.items[self.core.group_caption][1]["text"])
        self.assertEqual(self.canvas.items[self.core.selection_halo][1]["state"], "normal")

    def test_stable_layout_across_separate_instances(self):
        nodes, edges = self.graph(10)
        other = GalaxyCore(RecordingCanvas())
        other.resize(900, 520)
        self.core.set_graph(nodes, edges)
        other.set_graph(nodes, edges)
        self.assertEqual(self.core.node_positions, other.node_positions)

    def test_literal_edges_use_supplied_groups_not_similarity(self):
        nodes = (Node("a", title="same"), Node("b", title="same"), Node("c"))
        edges = (Edge("a", "grupo:source:literal", "literal"), Edge("missing", "bad", "bad"),
                 Edge("a", "grupo:source:literal", "literal"), Edge("b", "", "bad"))
        self.core.set_graph(nodes, edges, "a")
        visible = [item for item in self.core.edge_items if self.canvas.items[item][1]["state"] == "normal"]
        self.assertEqual(len(visible), 1)
        self.assertEqual(set(self.core.group_positions), {"grupo:source:literal"})
        ax, ay, _, _ = self.core.node_positions["a"]
        gx, gy, _, _ = self.core.group_positions["grupo:source:literal"]
        self.assertEqual(self.canvas.items[visible[0]][0], (ax, ay, gx, gy))
        self.core.set_graph(nodes, (), "b")
        self.assertEqual(self.core.group_items, {})
        self.assertIn("SEM ASSOCIAÇÃO", self.canvas.items[self.core.group_caption][1]["text"])

    def test_graph_clear_removes_hit_targets_selection_and_edges_without_deleting(self):
        ids = self.core.item_ids
        nodes, edges = self.graph(8)
        self.core.set_graph(nodes, edges, nodes[0].key)
        self.core.set_graph((), (), nodes[0].key)
        self.assertEqual(self.core.node_items, {})
        self.assertEqual(self.core.node_positions, {})
        self.assertEqual(self.core.group_items, {})
        self.assertEqual(self.core.item_ids, ids)
        for item in self.core.nodes + self.core.edge_items + self.core.group_markers + [self.core.selection_halo]:
            self.assertEqual(self.canvas.items[item][1]["state"], "hidden")
        self.assertEqual(self.canvas.items[self.core.detail][1]["text"], "")

    def test_snapshot_does_not_retain_mutable_records(self):
        class Mutable:
            key, kind, node_type, title = "key", "kind", "memoria", "before"
        node = Mutable()
        self.core.set_graph([node], [], "key")
        node.title = "after"
        self.core.render(.1)
        self.assertEqual(self.canvas.items[self.core.detail][1]["text"], "before")

    def test_unique_groups_and_overflow_are_bounded(self):
        nodes = tuple(Node(str(i)) for i in range(200))
        edges = tuple(Edge(str(i), f"group{i}", f"literal{i}") for i in range(200))
        self.core.set_graph(nodes, edges)
        self.assertEqual(len(self.core.node_items), 150)
        self.assertEqual(len(self.core.group_items), 150)
        self.assertEqual(len(self.core._edges), 150)
        self.assertLessEqual(len(self.canvas.items), 700)

    def test_no_edges_are_invented_when_only_records_exist(self):
        nodes, _ = self.graph(10)
        self.core.set_graph(nodes, ())
        self.assertEqual(self.core.group_items, {})
        self.assertTrue(all(self.canvas.items[item][1]["state"] == "hidden" for item in self.core.edge_items))

    def test_hidden_frame_performs_no_canvas_writes_or_phase_progress(self):
        before, phase = self.canvas.writes, self.core.phase
        self.assertFalse(self.core.render(10, active=True, state="OUVINDO", visible=False))
        self.assertEqual(self.canvas.writes, before)
        self.assertEqual(self.core.phase, phase)
        self.assertEqual(self.core.frame_count, 0)

    def test_reduced_motion_only_changes_status_until_interaction(self):
        nodes, edges = self.graph(5)
        self.core.set_graph(nodes, edges)
        phase = self.core.phase
        self.assertTrue(self.core.render(10, reduced=True, active=True, state="OUVINDO"))
        writes = self.canvas.writes
        self.assertFalse(self.core.render(10, reduced=True, active=True, state="OUVINDO"))
        self.assertEqual(self.canvas.writes, writes)
        self.assertEqual(self.core.phase, phase)
        self.assertEqual(self.core.frame_count, 0)
        before = dict(self.core.node_positions)
        self.assertTrue(self.core.orbit(40, 15))
        self.assertNotEqual(self.core.node_positions, before)
        before = dict(self.core.node_positions)
        self.assertTrue(self.core.zoom(1.2))
        self.assertNotEqual(self.core.node_positions, before)
        self.assertEqual(self.core.phase, phase)
        self.assertEqual(self.core.frame_count, 0)

    def test_elapsed_is_finite_bounded_and_negative_time_does_not_reverse(self):
        self.core.render(1000, active=True)
        self.assertEqual(self.core.phase, .25 * 4.5)
        for elapsed in (-10, float("nan"), float("inf"), "bad", None):
            self.core.render(elapsed)
            self.assertEqual(self.core.phase, .25 * 4.5)

    def test_resize_idempotent_and_tiny_invalid_sizes_remain_finite(self):
        writes = self.canvas.writes
        self.assertFalse(self.core.resize(900, 520))
        self.assertEqual(self.canvas.writes, writes)
        for width, height in ((1, 1), (0, -3), (float("nan"), float("inf")), (300, 110)):
            self.core.resize(width, height)
            for coords, _, _ in self.canvas.items.values():
                self.assertTrue(all(math.isfinite(value) for value in coords))
        self.assertEqual(len(self.core.item_ids), self.canvas.creations)

    def test_zoom_is_bounded_and_invalid_factors_are_ignored(self):
        self.assertTrue(self.core.zoom(10 ** 20))
        self.assertEqual(self.core.zoom_level, self.core.MAX_ZOOM)
        self.assertFalse(self.core.zoom(2))
        self.assertTrue(self.core.zoom(.00001))
        self.assertEqual(self.core.zoom_level, self.core.MIN_ZOOM)
        for value in (-1, 0, float("nan"), float("inf"), "bad"):
            self.assertFalse(self.core.zoom(value))
        self.core.orbit(1e9, 1e9)
        self.assertLessEqual(self.core._tilt, 1.42)
        self.core.orbit(-1e9, -1e9)
        self.assertGreaterEqual(self.core._tilt, .22)

    def test_perspective_changes_scale_with_depth_and_dust_has_four_spiral_arms(self):
        near = self.core._project((0, -1, 0))
        far = self.core._project((0, 1, 0))
        self.assertGreater(near[3], far[3])
        for arm in range(4):
            xs, ys, zs = zip(*self.core._particle_points[arm::4])
            self.assertGreater(max(xs) - min(xs), .5)
            self.assertGreater(max(ys) - min(ys), .5)
            self.assertLess(max(zs) - min(zs), .12)


class RealTkGalaxyCoreTests(unittest.TestCase):
    def test_real_tk_canvas_contract_without_models_or_timers(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        try:
            root.withdraw()
            canvas = tk.Canvas(root, width=800, height=480, bg="#080d15")
            core = GalaxyCore(canvas)
            core.resize(800, 480)
            nodes = tuple(Node(str(i), node_type="proposta" if i % 5 == 0 else "memoria") for i in range(150))
            edges = tuple(Edge(node.key, f"grupo:kind:{i % 9}", f"tipo {i % 9}") for i, node in enumerate(nodes))
            core.set_graph(nodes, edges, "5")
            original = canvas.find_all()
            for _ in range(5):
                core.render(.05, active=True)
            core.orbit(32, -16)
            core.zoom(1.2)
            core.resize(480, 250)
            core.render(10, reduced=True, state="PRONTO")
            self.assertEqual(canvas.find_withtag("memory_graph"), tuple(core.nodes))
            self.assertEqual(set(canvas.find_all()), set(original))
            self.assertLessEqual(len(original), 700)
            self.assertEqual(len(core.node_items), 150)
            self.assertEqual(root.tk.call("after", "info"), "")
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
