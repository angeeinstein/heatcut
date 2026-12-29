"""Keeps sharp outer corners sharp.

The wire bends behind while it cuts, and it melts more foam where it stands still or turns. At
a sharp corner both round the part. So the wire runs straight on into the waste, turns there in
a small bow, and comes back in line with the next edge. It passes the corner itself at full
speed, straight, on both edges.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from heatcut.slicer.contours import Array

SHARP = math.radians(45)
"""A smaller turn needs no bow."""
BOW_POINTS = 24
"""Points for one corner, with both places where the path leaves and rejoins the part."""


@dataclass(frozen=True, slots=True)
class Corner:
    """One end of the wire at a corner of the part. The material is to the left."""

    point: Array
    before: Array
    after: Array
    """Unit normals of both edges, away from the material."""
    gap_before: float
    gap_after: float
    """Distance of the wire from the surface."""


Fits = Callable[[Array, Array], bool]
"""Whether the wire can take this way, given for the left and the right end."""


@dataclass(frozen=True, slots=True)
class Bows:
    size: float
    """How far the wire runs past a corner, in mm."""
    fits: Fits


def bow(corner: Corner, size: float) -> Array:
    """From the end of the first edge around to the start of the second one."""
    n1, n2 = corner.before, corner.after
    along1, along2 = np.array([-n1[1], n1[0]]), np.array([-n2[1], n2[0]])
    leave = corner.point + n1 * corner.gap_before
    rejoin = corner.point + n2 * corner.gap_after
    a, b = leave + along1 * size, rejoin - along2 * size
    outwards = along1 - along2
    outwards = outwards / math.hypot(*outwards)
    half = math.dist(a, b) / 2
    turn = math.acos(float(np.clip(n1 @ n2, -1, 1)))
    # The circle that touches both edges, unless the corner is so sharp that it gets tiny.
    beyond = size - corner.gap_before * math.tan(min(turn, 3.1) / 2)
    radius = max(half, 0.35 * size, beyond / math.tan(turn / 2))
    centre = (a + b) / 2 + outwards * math.sqrt(radius**2 - half**2)
    start = math.atan2(a[1] - centre[1], a[0] - centre[0])
    end = math.atan2(b[1] - centre[1], b[0] - centre[0])
    angles = start - np.linspace(0, (start - end) % (2 * math.pi), BOW_POINTS - 2)
    circle = centre + radius * np.column_stack([np.cos(angles), np.sin(angles)])
    return np.vstack([leave, circle, rejoin])


def fitting_bow(left: Corner, right: Corner, bows: Bows) -> tuple[Array, Array] | None:
    """The largest bow there is room for, or None."""
    for size in (bows.size, bows.size / 2, bows.size / 4):
        ends = bow(left, size), bow(right, size)
        if size >= 0.5 and bows.fits(*ends):
            return ends
    return None
