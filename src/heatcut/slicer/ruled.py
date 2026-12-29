"""Finds out whether and how a straight wire can cut a body.

The body is turned so that the wire runs along y. A straight wire can cut a stretch of it if
every cross-section in between lies on the straight lines that connect the two end sections.
Parts with kinks, such as a wing with two different tapers, are split at the kinks. Curved ones
are split into as many straight panels as the tolerance asks for.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, replace

import numpy as np
import shapely
from shapely.geometry import LinearRing, Polygon

from heatcut.slicer.contours import Array, Indices, RingPair, nested, pair_rings
from heatcut.slicer.models import Vector
from heatcut.slicer.slants import Slant, find_slant, longer, region, still_there
from heatcut.slicer.step import Solid

TOLERANCE_MM = 0.2
"""Largest distance between the straight wire and the surface that still counts as straight."""
MIN_PANEL_MM = 10.0
_INSET_MM = 0.01
"""Sections are taken just inside the ends, because the end faces themselves are flat."""
_BETWEEN = (0.25, 0.5, 0.75)


class NotCuttable(ValueError):
    """The message is written for the user."""


@dataclass(frozen=True, slots=True)
class Panel:
    start: float
    """y of the left end, from the left end of the part."""
    width: float
    rings: list[RingPair]
    """With slanted ends, the shape goes on to where a square end would be."""
    deviation: float
    left_slant: Slant | None = None
    right_slant: Slant | None = None


def turned(solid: Solid, axis: Vector, roll: float, swap_ends: bool) -> tuple[Array, Array]:
    """Mesh points and corners with the wire along y, flat on the table, starting at y = 0."""
    along = np.array(axis, dtype=float)
    along /= np.linalg.norm(along)
    helper = np.eye(3)[int(np.argmin(np.abs(along)))]
    side = np.cross(along, helper)
    side /= np.linalg.norm(side)
    base = np.array([side, along, np.cross(side, along)])
    points = solid.points @ base.T

    # Flat position: the direction with the smallest height, longest along the travel.
    hull = shapely.MultiPoint(points[:, [0, 2]]).convex_hull
    edges = np.diff(shapely.get_coordinates(hull), axis=0)

    def height(angle: float) -> float:
        z = points[:, 0] * math.sin(angle) + points[:, 2] * math.cos(angle)
        return float(z.max() - z.min())

    # Already level in the file is preferred over a tiny gain from tilting an airfoil.
    square = [k * math.pi / 2 for k in range(4)]
    up = base @ (np.eye(3)[2] if abs(along[2]) < 0.9 else np.eye(3)[1])
    axes = np.array(
        [-math.atan2(base[0] @ e, base[2] @ e) for e in np.eye(3) if abs(along @ e) < 0.999]
    )
    level = [float(a) + s for a in axes for s in square]
    tilted = [-math.atan2(z, x) for x, z in edges if math.hypot(x, z) > 1e-6]
    # What is up in the file stays up if both ways are equally flat.
    best = min(
        level,
        key=lambda a: (
            round(height(a), 2),
            -round(up[0] * math.sin(a) + up[2] * math.cos(a), 3),
            round(up[0] * math.cos(a) - up[2] * math.sin(a), 3),
        ),
    )
    lowest = min(tilted, key=height, default=best)
    if height(lowest) < 0.8 * height(best):
        best = lowest
    angle = best + math.radians(roll)
    turn = np.array(
        [[math.cos(angle), 0, -math.sin(angle)], [0, 1, 0], [math.sin(angle), 0, math.cos(angle)]]
    )
    if swap_ends:
        turn = np.diag([-1.0, -1.0, 1.0]) @ turn
    whole = turn @ base
    result = solid.points @ whole.T
    low = result.min(axis=0)
    return result - low, solid.vertices @ whole.T - low


def section(points: Array, triangles: Indices, y: float) -> list[Array]:
    """Closed outlines where the plane at y cuts the mesh."""
    above = points[:, 1] >= y
    code = above[triangles]
    cut = triangles[code.any(axis=1) & ~code.all(axis=1)]
    neighbours: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for a, b, c in cut.tolist():
        crossed = [
            (min(p, q), max(p, q)) for p, q in ((a, b), (b, c), (c, a)) if above[p] != above[q]
        ]
        neighbours.setdefault(crossed[0], []).append(crossed[1])
        neighbours.setdefault(crossed[1], []).append(crossed[0])
    if any(len(n) != 2 for n in neighbours.values()):
        raise NotCuttable(
            "The surface of this body has gaps or touches itself. Repair it in the CAD program."
        )
    rings = []
    while neighbours:
        start, (step, _) = next(iter(neighbours.items()))
        chain, previous = [start], start
        while step != start:
            chain.append(step)
            pair = neighbours[step]
            previous, step = step, pair[1] if pair[0] == previous else pair[0]
        for edge in chain:
            del neighbours[edge]
        edges = np.array(chain)
        p, q = points[edges[:, 0]], points[edges[:, 1]]
        part = (y - p[:, 1]) / (q[:, 1] - p[:, 1])
        ring = (p + (q - p) * part[:, None])[:, [0, 2]]
        ring = ring[np.hypot(*(ring - np.roll(ring, 1, axis=0)).T) > 1e-4]
        if len(ring) >= 3:  # far more points than the shape needs would only cost time
            simple = shapely.simplify(shapely.linearrings(ring), 0.005)
            ring = shapely.get_coordinates(simple)[:-1]
        if len(ring) >= 3 and Polygon(ring).area > 0.05:
            rings.append(ring)
    return rings


def _curved(distance: float) -> str:
    if distance > 20:
        return "Its surface is curved along the wire."
    return (
        f"Its surface is curved along the wire, up to {distance:.1f} mm away from a straight line."
    )


def _bulge(
    left: list[tuple[Array, bool]],
    middle: list[tuple[Array, bool]],
    right: list[tuple[Array, bool]],
    t: float,
) -> float:
    """How far the middle sticks out beyond all straight lines between the ends. A quick test."""
    angles = np.linspace(0, 2 * math.pi, 24, endpoint=False)
    directions = np.stack([np.cos(angles), np.sin(angles)])
    a, m, b = (
        np.max(np.vstack([ring for ring, _ in rings]) @ directions, axis=0)
        for rings in (left, middle, right)
    )
    return float(np.max(m - (a * (1 - t) + b * t)))


class _Body:
    def __init__(self, points: Array, triangles: Indices, tolerance: float) -> None:
        self.points, self.triangles, self.tolerance = points, triangles, tolerance
        self.width = float(points[:, 1].max())
        self._sections: dict[float, list[tuple[Array, bool]]] = {}
        self._panels: dict[tuple[float, float], Panel | str] = {}

    def section(self, y: float) -> list[tuple[Array, bool]]:
        if y not in self._sections:
            self._sections[y] = nested(section(self.points, self.triangles, y))
        return self._sections[y]

    def panel(self, start: float, end: float) -> Panel | str:
        """The straight panel between two places, or why there is none."""
        key = (start, end)
        if key not in self._panels:
            self._panels[key] = self._try(start, end)
        return self._panels[key]

    def _try(self, start: float, end: float) -> Panel | str:
        inset = min(_INSET_MM, (end - start) / 100)
        left, right = self.section(start + inset), self.section(end - inset)
        between = [(t, self.section(start + (end - start) * t)) for t in _BETWEEN]
        for rings in (right, *(rings for _, rings in between)):
            if len(rings) != len(left) or sum(h for _, h in rings) != sum(h for _, h in left):
                return "Its outline changes on the way, for example at a pocket or a rounded end."
        if not left:
            return "It is empty in between."
        bulge = max(_bulge(left, rings, right, t) for t, rings in between)
        if bulge > self.tolerance:
            return _curved(bulge)

        def order(rings: list[tuple[Array, bool]]) -> list[tuple[Array, bool]]:
            """The same order as on the left, by position and size."""
            if len(rings) < 2:
                return rings

            def describe(items: list[tuple[Array, bool]]) -> Array:
                everything = np.vstack([r for r, _ in items])
                low = everything.min(axis=0)
                size = max(float(np.ptp(everything, axis=0).max()), 1e-9)
                return np.array(
                    [
                        [*((r.min(axis=0) - low) / size), *((r.max(axis=0) - low) / size), 9.0 * h]
                        for r, h in items
                    ]
                )

            wanted, given = describe(left), describe(rings)
            distance = np.linalg.norm(wanted[:, None] - given[None], axis=2)
            if len(rings) <= 6:
                best = min(
                    itertools.permutations(range(len(rings))),
                    key=lambda p: float(sum(distance[i, k] for i, k in enumerate(p))),
                )
                return [rings[k] for k in best]
            free, chosen = set(range(len(rings))), []
            for row in distance:
                chosen.append(min(free, key=lambda k: float(row[k])))
                free.remove(chosen[-1])
            return [rings[k] for k in chosen]

        right = order(right)
        middles = [(t, order(rings)) for t, rings in between]
        pairs, worst = [], 0.0
        for i, (ring, hole) in enumerate(left):
            a, b, error = pair_rings(
                ring, right[i][0], [(t, rings[i][0]) for t, rings in middles], self.tolerance / 2
            )
            worst = max(worst, error)
            if worst > self.tolerance:
                return _curved(worst)
            pairs.append(RingPair(a, b, hole))
        return Panel(start, end - start, pairs, worst)


def find_panels(
    solid: Solid,
    axis: Vector,
    roll: float = 0,
    swap_ends: bool = False,
    max_panels: int = 12,
    tolerance: float = TOLERANCE_MM,
) -> list[Panel]:
    """Straight panels from the left end to the right one. Raises `NotCuttable`."""
    points, corners = turned(solid, axis, roll, swap_ends)
    body = _Body(points, solid.triangles, tolerance)
    slants = [find_slant(points, solid.triangles, side) for side in (-1, 1)]
    if any(slants):
        return _with_slants(body, corners, max_panels, slants[0], slants[1])
    return _between(body, corners, 0, body.width, max_panels)


def _with_slants(
    body: _Body,
    corners: Array,
    max_panels: int,
    left: tuple[Slant, float] | None,
    right: tuple[Slant, float] | None,
) -> list[Panel]:
    """Split the stretch with the full outline, then continue it to both ends."""
    start, end = left[1] if left else 0.0, right[1] if right else body.width
    if end - start < MIN_PANEL_MM:
        raise NotCuttable("Its ends are slanted so much that no full cross-section is left.")
    panels = _between(body, corners, start, end, max_panels)
    if left:
        first = panels[0]
        panels[0] = Panel(
            0,
            first.start + first.width,
            longer(first.rings, start / first.width, 0),
            first.deviation,
            left_slant=left[0],
        )
    if right:
        last = panels[-1]
        panels[-1] = replace(
            last,
            width=body.width - last.start,
            rings=longer(last.rings, 0, (body.width - end) / last.width),
            right_slant=right[0],
        )
    for slant, side, panel, begin in ((left, -1, panels[0], 0.0), (right, 1, panels[-1], end)):
        if slant is None:
            continue
        length = start if side < 0 else body.width - end
        for share in _BETWEEN:
            y = begin + share * length
            rings = [(r.at((y - panel.start) / panel.width), r.hole) for r in panel.rings]
            wanted = region(rings).intersection(still_there(slant[0], side, y))
            wrong = wanted.symmetric_difference(region(body.section(y)))
            if not wrong.buffer(-max(body.tolerance, TOLERANCE_MM)).is_empty:
                raise NotCuttable("Its shape changes near a slanted end.")
    return panels


def _between(
    body: _Body, corners: Array, first: float, last: float, max_panels: int
) -> list[Panel]:
    """Straight panels from one place to another."""
    whole = body.panel(first, last)
    if isinstance(whole, Panel):
        return [whole]
    if max_panels == 1:
        raise NotCuttable(whole)

    # Places where the shape may change direction.
    marks = [first]
    for y in sorted(set(np.round(corners[:, 1], 3).tolist())):
        if marks[-1] + MIN_PANEL_MM <= y <= last - MIN_PANEL_MM:
            marks.append(y)
    marks.append(last)
    if len(marks) > 40:
        marks = [first, last]

    panels: list[Panel] = []

    def halve(start: float, end: float) -> None:
        found = body.panel(start, end)
        if isinstance(found, Panel):
            panels.append(found)
        elif len(panels) >= max_panels:
            raise NotCuttable(
                f"More than {max_panels} straight panels would be needed to follow its shape. "
                "Allow more panels or a larger deviation."
            )
        elif end - start < 2 * MIN_PANEL_MM:
            raise NotCuttable(whole)
        else:
            halve(start, (start + end) / 2)
            halve((start + end) / 2, end)

    i = 0
    while i < len(marks) - 1:
        for j in range(len(marks) - 1, i, -1):
            found = body.panel(marks[i], marks[j])
            if isinstance(found, Panel):
                panels.append(found)
                i = j
                break
        else:
            halve(marks[i], marks[i + 1])
            i += 1
    if len(panels) > max_panels:
        raise NotCuttable(
            f"It would take {len(panels)} straight panels to follow its shape, "
            f"and the limit is {max_panels}."
        )
    return panels


def _flat(ring: LinearRing, hole: bool = False) -> RingPair:
    points = np.array(ring.coords)[:-1]
    return RingPair(points, points, hole)


def silhouette(solid: Solid, axis: Vector, roll: float = 0, swap_ends: bool = False) -> Panel:
    """The outline seen along the wire, the same at both ends."""
    points, _ = turned(solid, axis, roll, swap_ends)
    corners = points[solid.triangles][:, :, [0, 2]]
    a, b = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]
    seen = corners[np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]) > 1e-6]
    # Growing and shrinking closes hairlines between neighbouring triangles.
    shape = shapely.union_all(shapely.polygons(seen)).buffer(0.01).buffer(-0.01).simplify(0.01)
    rings = []
    for part in shapely.get_parts(shape):
        if not isinstance(part, Polygon) or part.area < 0.05:
            continue
        rings.append(_flat(part.exterior))
        for hole in part.interiors:
            if Polygon(hole).area > 0.05:
                rings.append(_flat(hole, True))
    return Panel(0, float(points[:, 1].max()), rings, 0)


def candidate_axes(solid: Solid) -> list[Vector]:
    """Directions worth trying: those of the file, and those of its largest flat faces."""
    axes = [np.array(a, dtype=float) for a in ((0, 1, 0), (1, 0, 0), (0, 0, 1))]
    for normal in solid.normals[:12]:
        if all(abs(float(normal @ a)) < 0.9999 for a in axes):
            axes.append(normal)
        if len(axes) >= 6:
            break
    return [(float(a[0]), float(a[1]), float(a[2])) for a in axes]
