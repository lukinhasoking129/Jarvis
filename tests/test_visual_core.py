"""Pure retained Canvas contract; no Tk mapping, audio, models or hardware."""
import unittest

from visual_core import OrbitalCore


class RecordingCanvas:
    def __init__(self):
        self.items = {}
        self.writes = 0
        self.written_items = []

    def __getattr__(self, name):
        if not name.startswith("create_"):
            raise AttributeError(name)

        def create(*coords, **options):
            key = len(self.items) + 1
            self.items[key] = [coords, options]
            return key
        return create

    def coords(self, key, *coords):
        self.items[key][0] = coords
        self.writes += 1
        self.written_items.append(key)

    def itemconfigure(self, key, **options):
        self.items[key][1].update(options)
        self.writes += 1
        self.written_items.append(key)


class OrbitalCoreTests(unittest.TestCase):
    def setUp(self):
        self.canvas = RecordingCanvas()
        self.core = OrbitalCore(self.canvas)
        self.core.resize(850, 400)

    def test_retained_ids_and_bounded_scene_survive_active_frames_and_resize(self):
        ids = self.core.item_ids
        self.assertLessEqual(len(ids), 64)
        before = self.canvas.items[self.core.meridians[0]][0]
        for _ in range(100):
            self.core.render(.05, active=True, state="PROCESSANDO")
        self.assertNotEqual(self.canvas.items[self.core.meridians[0]][0], before)
        self.core.resize(600, 220)
        self.assertEqual(self.core.item_ids, ids)
        self.assertEqual(tuple(self.canvas.items), ids)
        self.assertEqual(self.core.frame_count, 100)

    def test_idle_motion_updates_only_dynamic_geometry_with_bounded_writes(self):
        static_ids = set(self.core.stars + self.core.horizon + self.core.halo +
                         self.core.latitudes + self.core.orbits + [self.core.spark, self.core.mark])
        self.core.render(.05)
        self.canvas.written_items.clear()
        before = self.core.phase
        self.core.render(.05)
        self.assertGreater(self.core.phase, before)
        self.assertTrue(static_ids.isdisjoint(self.canvas.written_items))
        self.assertEqual(len(self.canvas.written_items), 16)
        self.assertEqual(self.core.frame_count, 2)

    def test_hidden_frame_has_no_canvas_writes_or_phase_progress(self):
        before, phase = self.canvas.writes, self.core.phase
        self.assertFalse(self.core.render(10, active=True, visible=False, state="AO VIVO"))
        self.assertEqual(self.canvas.writes, before)
        self.assertEqual(self.core.phase, phase)
        self.assertEqual(self.core.frame_count, 0)

    def test_reduced_motion_only_writes_changed_truthful_state(self):
        phase = self.core.phase
        self.assertTrue(self.core.render(10, reduced=True, active=True, state="OUVINDO"))
        before = self.canvas.writes
        self.assertFalse(self.core.render(10, reduced=True, active=True, state="OUVINDO"))
        self.assertEqual(self.canvas.writes, before)
        self.assertEqual(self.core.phase, phase)
        self.assertEqual(self.core.frame_count, 0)
        self.assertEqual(self.canvas.items[self.core.status][1]["text"], "OUVINDO")

    def test_elapsed_is_bounded_and_resize_is_idempotent(self):
        self.core.render(1000, active=True)
        self.assertEqual(self.core.phase, 3.75)
        before = self.canvas.writes
        self.assertFalse(self.core.resize(850, 400))
        self.assertEqual(self.canvas.writes, before)
        self.core.render(-10)
        self.assertEqual(self.core.phase, 3.75)


if __name__ == "__main__":
    unittest.main()
