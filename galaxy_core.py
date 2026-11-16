"""Retained Tk Canvas spiral galaxy; local geometry, not inferred memory semantics.

The owner supplies actual record/group snapshots, calls render, and owns scheduling.
Dust and the warm nucleus are decorative. Only supplied nodes are selectable records;
only supplied node -> literal-group edges are drawn. No Tk root, timers or I/O here.
"""
from __future__ import annotations

import hashlib
import math

BG = "#080d15"
CYAN = "#7df8ec"
AMBER = "#efbd85"
MUTED = "#8ba5ba"


def _unit(value, salt=0):
    """Stable across processes, unlike Python's salted hash()."""
    raw = hashlib.sha256(f"{salt}:{value}".encode("utf-8", "replace")).digest()
    return int.from_bytes(raw[:8], "big") / (2 ** 64 - 1)


def _finite(value, default=0.0):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return value if math.isfinite(value) else default


def _color(rgb, brightness):
    brightness = max(0.0, min(1.0, brightness))
    base = (8, 13, 21)
    return "#" + "".join(f"{round(b + (c - b) * brightness):02x}"
                         for b, c in zip(base, rgb))


class GalaxyCore:
    """A bounded, retained 3-D disk projected onto an ordinary Tk Canvas.

    At most 150 records, 150 explicit associations and 150 literal group anchors
    are displayed. All 676 Canvas objects are allocated once, including hidden
    pool slots. set_graph/resize/orbit/zoom redraw synchronously, even when the
    owner's animation is reduced. Hidden render calls perform no Canvas work.
    Angles exposed as phase use degrees; orbit takes pointer deltas in pixels.
    """

    TAG = "galaxy"
    MAX_NODES = 150
    MAX_EDGES = 150
    MAX_GROUPS = 150
    MIN_ZOOM = .55
    MAX_ZOOM = 1.7
    PARTICLES = 176
    PALETTE = ((99, 232, 226), (106, 193, 246), (172, 130, 245), (88, 218, 185))

    def __init__(self, canvas):
        self.canvas = canvas
        self.phase = 0.0
        self.frame_count = 0
        self._items = []
        self._options = {}
        self._record_points = {}
        self._group_points = {}
        self._node_colors = {}
        self._size = None
        self._status = None
        self._active = False
        self._dirty = True
        self._yaw = -.20
        self._tilt = .98
        self._zoom = 1.0
        self._nodes = ()
        self._edges = ()
        self._groups = ()
        self._selected_key = None
        self.node_items = {}
        self.group_items = {}
        self.node_positions = {}
        self.group_positions = {}
        self._particle_points = tuple(self._dust_point(i) for i in range(self.PARTICLES))
        self.stars = [self._create("oval", fill="#233546", outline="") for _ in range(12)]
        self.edge_items = [self._create("line", fill="#173c49", width=1,
                                       state="hidden", tags=("galaxy", "memory_groups"))
                           for _ in range(self.MAX_EDGES)]
        self.nucleus = [self._create("oval", fill=color, outline="") for color in
                        ("#101b29", "#16202d", "#26272f", "#47382f",
                         "#77543a", "#bd8b56", "#efc78a", "#fff0c7")]
        self.dust_glows = [self._create("oval", fill="#102e38", outline="") for _ in range(24)]
        self.particles = [self._create("oval", fill="#488c95", outline="")
                          for _ in range(self.PARTICLES)]
        self.group_markers = [self._create("oval", fill=BG, outline="#36525c", width=1,
                                          state="hidden", tags=("galaxy", "memory_groups"))
                              for _ in range(self.MAX_GROUPS)]
        self.selection_halo = self._create("oval", fill="", outline="#456d70", width=2,
                                           state="hidden")
        self.nodes = [self._create("oval", fill=CYAN, outline="#235355", width=2,
                                  state="hidden", tags=("memory_graph", "galaxy_record"))
                      for _ in range(self.MAX_NODES)]
        self.heading = self._create("text", text="GALÁXIA DE MEMÓRIAS", anchor="nw",
                                    fill="#91bdc6", font=("Consolas", 9))
        self.status = self._create("text", text="PRONTO", anchor="ne",
                                   fill=MUTED, font=("Consolas", 9))
        self.caption = self._create("text", text="", fill="#8098ac", font=("Consolas", 8))
        self.detail = self._create("text", text="", fill="#d5e7ef", font=("Segoe UI", 9))
        self.group_caption = self._create("text", text="", fill="#9c9dbd", font=("Consolas", 8))
        self.resize(640, 400)

    def _create(self, kind, **options):
        options.setdefault("tags", (self.TAG,))
        coords = (0, 0) if kind == "text" else (0, 0, 1, 1)
        item = getattr(self.canvas, "create_" + kind)(*coords, **options)
        self._items.append(item)
        self._options[item] = dict(options)
        return item

    def _configure(self, item, **options):
        """Skip identical retained options, particularly unused pool slots."""
        previous = self._options[item]
        changed = {key: value for key, value in options.items() if previous.get(key) != value}
        if changed:
            self.canvas.itemconfigure(item, **changed)
            previous.update(changed)

    @property
    def item_ids(self):
        return tuple(self._items)

    @property
    def zoom_level(self):
        return self._zoom

    def resize(self, width, height):
        size = (max(1.0, _finite(width, 1)), max(1.0, _finite(height, 1)))
        if size == self._size:
            return False
        self._size = size
        width, height = size
        self.cx, self.cy = width * .5, height * .46
        self.radius = max(.2, min(width * .405, height * .46))
        for index, item in enumerate(self.stars):
            x, y = _unit(index, 41) * width, _unit(index, 42) * height
            self.canvas.coords(item, x, y, x + 1, y + 1)
        self.canvas.coords(self.heading, 16, 14)
        self.canvas.coords(self.status, max(16, width - 16), 14)
        self.canvas.coords(self.caption, self.cx, max(1, height - 16))
        self.canvas.coords(self.detail, self.cx, max(1, height - 55))
        self.canvas.coords(self.group_caption, self.cx, max(1, height - 36))
        for item in (self.caption, self.detail, self.group_caption):
            self._configure(item, width=max(1, width - 28))
        self._configure(self.heading, state="normal" if width >= 360 else "hidden")
        self._draw()
        return True

    @staticmethod
    def _spiral(radius, arm, spread, height):
        angle = arm * math.tau / 4 + radius * 5.3 + spread
        return radius * math.cos(angle), radius * math.sin(angle), height

    def _dust_point(self, index):
        arm = index % 4
        progress = (index // 4 + .5) / (self.PARTICLES / 4)
        radius = .08 + .92 * progress ** .8
        return self._spiral(radius, arm, (_unit(index, 1) - .5) * .43,
                            (_unit(index, 2) - .5) * .10 * (1.1 - radius))

    def _record_point(self, key):
        radius = .19 + .79 * _unit(key, 3) ** .65
        arm = int(_unit(key, 4) * 4) % 4
        return self._spiral(radius, arm, (_unit(key, 5) - .5) * .48,
                            (_unit(key, 6) - .5) * .14)

    def _group_point(self, key):
        radius = .24 + .58 * _unit(key, 17)
        return self._spiral(radius, int(_unit(key, 18) * 4) % 4,
                            (_unit(key, 19) - .5) * .5, .045)

    def _project(self, point):
        x, y, z = point
        angle = self._yaw + math.radians(self.phase)
        x, y = x * math.cos(angle) - y * math.sin(angle), x * math.sin(angle) + y * math.cos(angle)
        y, depth = y * math.cos(self._tilt) - z * math.sin(self._tilt), y * math.sin(self._tilt) + z * math.cos(self._tilt)
        perspective = 3.6 / (3.6 + depth)
        scale = self.radius * self._zoom * perspective
        return self.cx + x * scale, self.cy + y * scale, depth, perspective

    def set_graph(self, nodes, edges, selected_key=None):
        """Snapshot actual nodes and explicit literal-group edges (no inference).

        Reordering the same records does not change their positions or item IDs.
        Duplicate keys/associations, dangling edges and overflow are ignored.
        Nodes need key/kind/node_type/title attributes; edges node_key/group_key/value.
        """
        records = {}
        for index, node in enumerate(nodes):
            # Bound even malformed/repeating input, not just unique accepted keys.
            if index >= self.MAX_NODES:
                break
            key = str(getattr(node, "key", ""))
            if key and key not in records:
                records[key] = (key, str(getattr(node, "kind", "")),
                                str(getattr(node, "node_type", "")),
                                str(getattr(node, "title", "Sem título"))[:180])
        self._nodes = tuple(records[key] for key in sorted(records))
        self._record_points = {key: self._record_point(key) for key in records}
        self._node_colors = {key: ((245, 191, 127) if node_type == "proposta" else
                                  self.PALETTE[int(_unit(kind, 20) * 4) % 4])
                             for key, kind, node_type, _ in self._nodes}
        associations, group_values = {}, {}
        for index, edge in enumerate(edges):
            if index >= self.MAX_EDGES:
                break
            key, group = str(getattr(edge, "node_key", "")), str(getattr(edge, "group_key", ""))
            if key not in records or not group or (key, group) in associations:
                continue
            value = str(getattr(edge, "value", group))[:140]
            associations[(key, group)] = (key, group, value)
            group_values[group] = value
        self._edges = tuple(associations[key] for key in sorted(associations))
        self._groups = tuple((key, group_values[key]) for key in sorted(group_values))
        self._group_points = {key: self._group_point(key) for key in group_values}
        self._selected_key = str(selected_key) if selected_key is not None and str(selected_key) in records else None
        self.node_items.clear()
        self.node_items.update((item, row[0]) for item, row in zip(self.nodes, self._nodes))
        self.group_items.clear()
        self.group_items.update((item, row[0]) for item, row in zip(self.group_markers, self._groups))
        self._draw()

    def orbit(self, dx, dy):
        """Apply drag deltas in pixels and redraw; no inertial timer is started."""
        dx, dy = _finite(dx), _finite(dy)
        yaw = (self._yaw + dx * .008) % math.tau
        tilt = max(.22, min(1.42, self._tilt + dy * .008))
        if yaw == self._yaw and tilt == self._tilt:
            return False
        self._yaw, self._tilt = yaw, tilt
        self._draw()
        return True

    def zoom(self, factor):
        """Multiply view scale, clamped to [.55, 1.7]; ignore invalid factors."""
        factor = _finite(factor, 1)
        if factor <= 0:
            return False
        value = max(self.MIN_ZOOM, min(self.MAX_ZOOM, self._zoom * factor))
        if value == self._zoom:
            return False
        self._zoom = value
        self._draw()
        return True

    def _oval(self, item, x, y, rx, ry=None):
        ry = rx if ry is None else ry
        self.canvas.coords(item, x - rx, y - ry, x + rx, y + ry)

    def _draw(self):
        if self._size is None:
            return
        self._dirty = False
        pulse = 1 + (.075 if self._active else .025) * math.sin(math.radians(self.phase) * 8)
        for item, scale in zip(self.nucleus, (.31, .24, .18, .125, .085, .052, .028, .012)):
            radius = max(.5, self.radius * self._zoom * scale * pulse)
            self._oval(item, self.cx, self.cy, radius, max(.5, radius * .65))
        # Far dust is drawn first; depth also changes perspective, size and light.
        projected = [(self._project(point), index) for index, point in enumerate(self._particle_points)]
        raise_item = getattr(self.canvas, "tag_raise", None)
        for (x, y, depth, perspective), index in sorted(projected, key=lambda row: -row[0][2]):
            item = self.particles[index]
            radius = (.65 + _unit(index, 10) * .95) * perspective * self._zoom
            self._oval(item, x, y, max(.5, radius))
            shimmer = .78 + .12 * math.sin(index * .7 + math.radians(self.phase) * 3)
            light = max(.23, min(.95, (.7 - depth * .29) * shimmer))
            self._configure(item, fill=_color(self.PALETTE[index % 4], light))
            if raise_item is not None:
                raise_item(item)
        for index, item in enumerate(self.dust_glows):
            point, particle_index = projected[(index * 7 + 3) % len(projected)]
            x, y, depth, perspective = point
            self._oval(item, x, y, (2.2 + perspective) * self._zoom)
            self._configure(item, fill=_color(self.PALETTE[particle_index % 4], .12))
            # Dust halos stay behind the bright points rather than covering them.
            if raise_item is not None:
                raise_item(self.particles[particle_index], item)
        self.node_positions = {key: self._project(point) for key, point in self._record_points.items()}
        self.group_positions = {key: self._project(point) for key, point in self._group_points.items()}
        selected_groups = {group for node, group, _ in self._edges if node == self._selected_key}
        for index, item in enumerate(self.edge_items):
            if index >= len(self._edges):
                self._configure(item, state="hidden")
                continue
            key, group, _ = self._edges[index]
            x, y, _, _ = self.node_positions[key]
            gx, gy, _, _ = self.group_positions[group]
            selected = key == self._selected_key
            self.canvas.coords(item, x, y, gx, gy)
            self._configure(item, state="normal", fill="#629c9d" if selected else "#193945",
                                      width=1.5 if selected else 1)
        for index, item in enumerate(self.group_markers):
            if index >= len(self._groups):
                self._configure(item, state="hidden")
                continue
            group = self._groups[index][0]
            x, y, _, perspective = self.group_positions[group]
            self._oval(item, x, y, max(1.5, 2.5 * perspective * self._zoom))
            self._configure(item, state="normal", outline=AMBER if group in selected_groups else "#3b5860")
            if raise_item is not None:
                raise_item(item)
        for index, item in enumerate(self.nodes):
            if index >= len(self._nodes):
                self._configure(item, state="hidden")
                continue
            key, kind, node_type, _ = self._nodes[index]
            x, y, depth, perspective = self.node_positions[key]
            selected = key == self._selected_key
            radius = (4.5 if selected else 2.8) * perspective * self._zoom
            rgb = self._node_colors[key]
            self._oval(item, x, y, max(2, radius))
            self._configure(item, state="normal", fill="#f5fff9" if selected else _color(rgb, .84 - depth * .12),
                                      outline=AMBER if selected else _color(rgb, .32), width=2)
            if raise_item is not None:
                raise_item(item)
        if self._selected_key is None:
            self._configure(self.selection_halo, state="hidden")
            self._configure(self.detail, text="")
            self._configure(self.group_caption, text="")
        else:
            x, y, _, perspective = self.node_positions[self._selected_key]
            self._oval(self.selection_halo, x, y, max(8, 9 * perspective * self._zoom))
            self._configure(self.selection_halo, state="normal")
            selected = next(row for row in self._nodes if row[0] == self._selected_key)
            self._configure(self.detail, text=selected[3])
            values = [value for key, _, value in self._edges if key == self._selected_key]
            self._configure(self.group_caption, text="GRUPO LITERAL: " + " / ".join(values) if values else "SEM ASSOCIAÇÃO LITERAL NESTA PÁGINA")
            if raise_item is not None:
                raise_item(self.selection_halo)
        count = len(self._nodes)
        caption = (f"{count} REGISTROS NESTA PÁGINA · {len(self._groups)} GRUPOS LITERAIS · POEIRA DECORATIVA"
                   if count else "SEM REGISTROS NESTA PÁGINA · GALÁXIA DECORATIVA")
        self._configure(self.caption, text=caption)
        if raise_item is not None:
            for item in (self.heading, self.status, self.caption, self.detail, self.group_caption):
                raise_item(item)

    def render(self, elapsed, *, active=False, state="PRONTO", reduced=False, visible=True):
        """Draw one bounded frame; hidden/reduced frames never advance motion."""
        if not visible:
            return False
        status = (str(state)[:100], bool(active))
        changed = status != self._status
        if changed:
            self._configure(self.status, text=status[0], fill=AMBER if active else MUTED)
            self._status = status
            self._active = bool(active)
        if reduced:
            return changed
        self.phase = (self.phase + min(.25, max(0, _finite(elapsed))) * (4.5 if active else 1.6)) % 360
        self._draw()
        self.frame_count += 1
        return True
