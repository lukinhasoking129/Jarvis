"""Original retained-mode vector observatory. No images, models or UI timers.

The orbital lattice is decorative, not telemetry or a semantic memory graph.
The owner decides whether a frame is visible/reduced and owns its one timer.
"""
from __future__ import annotations

import math

BG = "#080d15"
CYAN = "#78e8dc"
FG = "#e7f0f7"
MUTED = "#9aacbd"
AMBER = "#dfae73"


class OrbitalCore:
    """Bounded Canvas scene: create once, reposition/configure thereafter."""

    TAG = "observatory"

    def __init__(self, canvas):
        self.canvas = canvas
        self.phase = 0.0
        self.frame_count = 0
        self._size = None
        self._status = None
        self._items = []
        self.stars = [self._create("oval", fill="#243748", outline="") for _ in range(18)]
        self.horizon = [self._create("line", fill="#172738") for _ in range(3)]
        self.halo = [self._create("oval", outline=color, width=1)
                     for color in ("#111e2b", "#182f3a", "#1c3f49")]
        self.latitudes = [self._create("line", fill="#24505a", width=1, smooth=True)
                          for _ in range(5)]
        self.meridians = [self._create("line", fill="#35636a", width=1, smooth=True)
                          for _ in range(9)]
        self.orbits = [self._create("line", fill=color, width=width, smooth=True)
                       for color, width in (("#416c74", 1), ("#78e8dc", 1), ("#547781", 1))]
        self.arcs = [self._create("arc", style="arc", extent=length, outline=color, width=width)
                     for length, color, width in ((58, CYAN, 2), (24, AMBER, 2),
                                                  (94, "#3c777e", 1), (35, "#b7dcd9", 1))]
        self.satellites = [self._create("oval", fill=color, outline=BG, width=2)
                           for color in (CYAN, AMBER, "#b9d9e4")]
        self.spark = self._create("oval", fill="#c8fff4", outline="")
        self.mark = self._create("text", text="J A R V I S", fill=FG,
                                 font=("Segoe UI Semibold", 13))
        self.status = self._create("text", text="PRONTO", fill=MUTED,
                                   font=("Consolas", 8))
        self.caption = self._create("text", text="NÚCLEO ORBITAL  /  VISUALIZAÇÃO", fill="#6f899d",
                                    font=("Consolas", 7))

    def _create(self, kind, **options):
        # Non-degenerate seed geometry is accepted by both real Tk and test canvases.
        coords = (0, 0) if kind == "text" else (0, 0, 1, 1)
        item = getattr(self.canvas, "create_" + kind)(*coords, tags=(self.TAG,), **options)
        self._items.append(item)
        return item

    @property
    def item_ids(self):
        return tuple(self._items)

    def resize(self, width, height):
        size = (max(1, width), max(1, height))
        if self._size == size:
            return False
        self._size = size
        width, height = size
        self.cx, self.cy = width * .5, height * .47
        self.radius = max(8, min(136, width * .205, height * .365))
        cx, cy, radius = self.cx, self.cy, self.radius
        for index, item in enumerate(self.stars):
            x = width * (((index * 37 + 11) % 101) / 101)
            y = height * (((index * 23 + 7) % 89) / 89)
            self.canvas.coords(item, x, y, x + (2 if index % 5 == 0 else 1), y + 1)
        for index, item in enumerate(self.horizon):
            y = cy + radius * (1.27 + index * .14)
            self.canvas.coords(item, width * .18, y, width * .82, y)
        for item, scale in zip(self.halo, (1.33, 1.17, 1.03)):
            r = radius * scale
            self.canvas.coords(item, cx - r, cy - r, cx + r, cy + r)
        for index, item in enumerate(self.arcs):
            r = radius * (1.12 + index * .07)
            self.canvas.coords(item, cx - r, cy - r, cx + r, cy + r)
        self.canvas.coords(self.mark, cx, cy - 6)
        self.canvas.coords(self.status, cx, cy + 16)
        self.canvas.coords(self.caption, cx, min(height - 12, cy + radius * 1.62))
        compact = radius < 62
        self.canvas.itemconfigure(self.mark, font=("Segoe UI Semibold", 9 if compact else 13))
        self.canvas.itemconfigure(self.caption, state="hidden" if radius < 45 else "normal")
        self._geometry(static=True)
        return True

    def _project(self, x, y, z):
        # Orthographic oblique projection: original spherical lattice, never a face.
        tilt = .34
        return (self.cx + self.radius * (x * .94 + z * .24),
                self.cy + self.radius * (y * math.cos(tilt) - z * math.sin(tilt)))

    def _static_geometry(self):
        """Recompute projection-invariant curves only when the canvas resizes."""
        steps = 48
        for index, item in enumerate(self.latitudes):
            latitude = (index - 2) * .38
            ring = math.sqrt(1 - latitude * latitude)
            points = []
            for step in range(steps + 1):
                angle = step * math.tau / steps
                points.extend(self._project(ring * math.cos(angle), latitude,
                                            ring * math.sin(angle)))
            self.canvas.coords(item, *points)
        for index, item in enumerate(self.orbits):
            points = []
            tilt = (-.43, .5, -.1)[index]
            r = self.radius * (1.35 + index * .1)
            for step in range(steps + 1):
                angle = step * math.tau / steps
                x, y = r * math.cos(angle), r * .34 * math.sin(angle)
                points.extend((self.cx + x * math.cos(tilt) - y * math.sin(tilt),
                               self.cy + x * math.sin(tilt) + y * math.cos(tilt)))
            self.canvas.coords(item, *points)
        self.canvas.coords(self.spark, self.cx - 2, self.cy - self.radius - 2,
                           self.cx + 2, self.cy - self.radius + 2)

    def _geometry(self, *, static=False):
        if static:
            self._static_geometry()
        phase = math.radians(self.phase)
        steps = 48
        for index, item in enumerate(self.meridians):
            longitude = index * math.pi / len(self.meridians) + phase
            points = []
            for step in range(steps + 1):
                angle = step * math.tau / steps
                points.extend(self._project(math.cos(longitude) * math.cos(angle),
                                            math.sin(angle), math.sin(longitude) * math.cos(angle)))
            self.canvas.coords(item, *points)
        for index in range(len(self.orbits)):
            tilt = (-.43, .5, -.1)[index]
            r = self.radius * (1.35 + index * .1)
            angle = phase * (1 if index % 2 else -1) + index * 2.1
            x, y = r * math.cos(angle), r * .34 * math.sin(angle)
            x, y = (self.cx + x * math.cos(tilt) - y * math.sin(tilt),
                    self.cy + x * math.sin(tilt) + y * math.cos(tilt))
            self.canvas.coords(self.satellites[index], x - 3, y - 3, x + 3, y + 3)
        for index, item in enumerate(self.arcs):
            self.canvas.itemconfigure(item, start=index * 89 + self.phase * (1 if index % 2 else -1))

    def render(self, elapsed, *, active=False, state="PRONTO", reduced=False, visible=True):
        """No hidden/reduced motion; no scheduling, item creation or destruction."""
        if not visible:
            return False
        status = (state, active)
        changed = status != self._status
        if changed:
            self.canvas.itemconfigure(self.status, text=state, fill=AMBER if active else MUTED)
            self._status = status
        if reduced:
            return changed
        self.phase = (self.phase + min(.25, max(0, elapsed)) * (15 if active else 5)) % 360
        self._geometry()
        self.frame_count += 1
        return True
