"""Several parts in one block.

A part is described on its own two ends. Parts in the same block can have different widths, so
their outlines are continued to the two foam faces, where the wire cuts all of them. What sticks
out beyond the ends of a narrower part is cut off by hand.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from heatcut.jobs import Circle, Rectangle
from heatcut.slicer.contours import Array, RingPair
from heatcut.slicer.models import CutPart, Outline, PanelInfo, Placement, Ring, SliceShape, Text
from heatcut.slicer.ruled import Panel
from heatcut.slicer.slants import Slant

CLOSEST_MM = 0.5
"""Foam that must remain between the melted gaps of two parts."""


def is_flat(shape: SliceShape) -> bool:
    """Whether the shape has no width of its own and fills that of the block."""
    return isinstance(shape, Outline | Text | Rectangle | Circle)


def region(rings: Sequence[Array]) -> BaseGeometry:
    """The material, given all outlines. Material may lie inside a hole again."""
    result: BaseGeometry = Polygon()
    for ring in sorted((Polygon(r).buffer(0) for r in rings), key=lambda p: -p.area):
        result = result.symmetric_difference(ring)
    return result


def turned_panel(panel: Panel, placement: Placement) -> Panel:
    """Mirrored, turned around on the table and turned around the wire, in this order."""
    if not (placement.mirror or placement.flip or placement.turn):
        return panel
    angle = math.radians(placement.turn)
    turn = np.array([[math.cos(angle), math.sin(angle)], [-math.sin(angle), math.cos(angle)]])
    if placement.mirror != placement.flip:
        turn = np.diag([-1.0, 1.0]) @ turn
    rings = []
    for ring in panel.rings:
        left, right = (ring.right, ring.left) if placement.flip else (ring.left, ring.right)
        rings.append(RingPair(left @ turn, right @ turn, ring.hole))
    first, last = panel.left_slant, panel.right_slant
    if placement.flip:
        first, last = last, first

    def turned(slant: Slant | None) -> Slant | None:
        if slant is None:
            return None
        by_x, by_z = turn.T @ [slant.by_x, slant.by_z]
        if placement.flip:
            return Slant(2 * panel.start + panel.width - slant.offset, -by_x, -by_z)
        return Slant(slant.offset, by_x, by_z)

    return Panel(panel.start, panel.width, rings, panel.deviation, turned(first), turned(last))


def panel_infos(panels: Sequence[Panel]) -> tuple[PanelInfo, ...]:
    return tuple(PanelInfo(width=p.width, starts_at=p.start, deviation=p.deviation) for p in panels)


def middle_of(rings: Sequence[RingPair]) -> Array:
    """Middle of the box around both ends."""
    points = np.vstack([side for ring in rings for side in (ring.left, ring.right)])
    return np.asarray((points.min(axis=0) + points.max(axis=0)) / 2)


@dataclass(frozen=True, slots=True)
class PlacedPart:
    panel: Panel
    """The one to cut, mirrored and turned as asked, but not moved."""
    placement: Placement
    panels: Sequence[Panel]
    """All panels of this shape."""

    def moved(self) -> list[RingPair]:
        """On its own ends, measured from the middle of the block."""
        move = np.array([self.placement.x, self.placement.z]) - middle_of(self.panel.rings)
        return [RingPair(r.left + move, r.right + move, r.hole) for r in self.panel.rings]

    def on_foam(self, width: float) -> list[RingPair]:
        """The same, continued to the faces of a block of this width."""
        beyond = (width - self.panel.width) / 2 / self.panel.width
        return [RingPair(r.at(-beyond), r.at(1 + beyond), r.hole) for r in self.moved()]


@dataclass(frozen=True, slots=True)
class Together:
    """All parts of a block as one. Places are measured from the middle of the block."""

    panel: Panel
    """All outlines on the foam faces."""
    widest: float
    problem: str
    """Why the parts cannot be cut together, for the user."""
    parts: Sequence[PlacedPart]
    width: float

    def cut_parts(self, shift: Array) -> tuple[CutPart, ...]:
        def points(side: Array) -> tuple[tuple[float, float], ...]:
            return tuple((round(float(x), 5), round(float(z), 5)) for x, z in side + shift)

        return tuple(
            CutPart(
                left_y=(self.width - part.panel.width) / 2,
                width=part.panel.width,
                rings=tuple(
                    Ring(left=points(r.left), right=points(r.right), hole=r.hole)
                    for r in part.moved()
                ),
                panels=panel_infos(part.panels),
            )
            for part in self.parts
        )


def put_together(parts: Sequence[PlacedPart], width: float, kerf: float) -> Together:
    on_foam = [part.on_foam(width) for part in parts]
    sections = [[region([r.at(t) for r in rings]) for t in (0.0, 0.5, 1.0)] for rings in on_foam]
    needed = kerf + CLOSEST_MM
    close = [
        (i + 1, k + 1)
        for (i, a), (k, b) in itertools.combinations(enumerate(sections), 2)
        if any(p.distance(q) < needed for p, q in zip(a, b, strict=True))
    ]
    problem = ""
    if close:
        a, b = close[0]
        more = f" So are {len(close) - 1} other pairs." if len(close) > 1 else ""
        problem = (
            f"Parts {a} and {b} overlap or are less than {needed:.1f} mm apart.{more} "
            "Move them or arrange all parts again."
        )
    together = Panel(
        0,
        width,
        [ring for rings in on_foam for ring in rings],
        max(part.panel.deviation for part in parts),
    )
    return Together(together, max(p.panel.width for p in parts), problem, parts, width)
