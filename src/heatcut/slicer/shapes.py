"""Shapes that are described by a few numbers, and airfoil files."""

from __future__ import annotations

import itertools
import math

import numpy as np
from shapely.geometry import LinearRing

from heatcut.jobs import Circle, JobError, Rectangle, naca4
from heatcut.slicer.contours import Array, RingPair, nested, signed_area, without_repeats
from heatcut.slicer.models import (
    Airfoil,
    AirfoilPoints,
    NacaAirfoil,
    Outline,
    Text,
    WingPanel,
)
from heatcut.slicer.text import text_outlines

_POINTS_PER_SIDE = 80
_CIRCLE_POINTS = 180


def parse_airfoil(text: str) -> AirfoilPoints:
    """Read a .dat file in one of the two usual formats (Selig or Lednicer)."""
    name, points = "", []
    for line in text.replace(",", " ").splitlines():
        words = line.split()
        try:
            values = [float(word) for word in words[:2]]
        except ValueError:
            values = []
        if len(values) == 2 and all(map(math.isfinite, values)):
            points.append((values[0], values[1]))
        elif words and not points:
            name = name or line.strip()
    if points and points[0][0] > 1.5 and points[0][1] > 1.5:
        # Lednicer: the number of points above and below, then both sides from the nose back.
        above, below = round(points[0][0]), round(points[0][1])
        if len(points) != above + below + 1:
            raise JobError("This airfoil file is not complete.")
        top, bottom = points[above:0:-1], points[above + 1 :]
        points = top + (bottom[1:] if bottom[0] == top[-1] else bottom)  # the nose is in both
    if len(points) < 6:
        raise JobError("No airfoil coordinates were found in this file.")
    if max(abs(x) for x, _ in points) > 2:
        points = [(x / 100, z / 100) for x, z in points]
    if max(max(abs(x), abs(z)) for x, z in points) > 2:
        raise JobError("The airfoil coordinates must be given for a chord of 1 or 100.")
    if len(points) > 2000:
        raise JobError("This airfoil file has too many points.")
    return AirfoilPoints(name=name[:80], points=tuple(points))


def _airfoil(airfoil: Airfoil) -> Array:
    """Unit outline: trailing edge at x = 0, over the top to the nose at x = 1, and back.

    Points at equal indices belong together for all airfoils, also of different kinds.
    """
    if isinstance(airfoil, NacaAirfoil):
        source = np.array(naca4(airfoil.code))
    else:
        source = np.array(airfoil.points)
        source[:, 0] = 1 - source[:, 0]
        if signed_area(source) > 0:
            source = source[::-1]  # this file starts below
    nose = int(np.argmax(source[:, 0]))
    if not 2 <= nose <= len(source) - 3:
        raise JobError("The airfoil must run from the trailing edge around the nose and back.")
    spacing = (1 - np.cos(np.linspace(0, math.pi, _POINTS_PER_SIDE + 1))) / 2

    def side(points: Array) -> Array:
        """By distance along the surface, which also works at the steep nose."""
        points = points[np.concatenate([[True], np.hypot(*np.diff(points, axis=0).T) > 1e-9])]
        at = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(points, axis=0).T))])
        return np.column_stack([np.interp(spacing * at[-1], at, points[:, k]) for k in (0, 1)])

    above, below = side(source[: nose + 1]), side(source[nose:])
    ring = np.vstack([above, below[1:]])
    if np.hypot(*(ring[0] - ring[-1])) < 1e-6:
        ring = ring[:-1]
    return ring


def _wing(shape: WingPanel) -> list[RingPair]:
    left = _airfoil(shape.left_airfoil)
    right = _airfoil(shape.right_airfoil or shape.left_airfoil)
    if len(left) != len(right):  # one of them has a blunt trailing edge
        left, right = (
            np.vstack([ring, ring[:1]]) if len(ring) == min(len(left), len(right)) else ring
            for ring in (left, right)
        )
    left = (left - [1, 0]) * shape.left_chord
    right = (right - [1, 0]) * shape.right_chord
    # Nose up around a quarter of the chord; the nose is at high x.
    angle, pivot = math.radians(shape.twist), np.array([-shape.right_chord / 4, 0.0])
    turn = np.array([[math.cos(angle), math.sin(angle)], [-math.sin(angle), math.cos(angle)]])
    right = (right - pivot) @ turn + pivot + [-shape.sweep, shape.rise]
    return [RingPair(left, right)]


def flat_outline(shape: Outline | Text | Rectangle | Circle) -> list[RingPair]:
    if isinstance(shape, Rectangle):
        x, z = shape.length / 2, shape.height / 2
        rings = [np.array([(-x, -z), (x, -z), (x, z), (-x, z)])]
    elif isinstance(shape, Circle):
        angles = np.linspace(0, 2 * math.pi, _CIRCLE_POINTS, endpoint=False)
        rings = [shape.diameter / 2 * np.column_stack([np.cos(angles), np.sin(angles)])]
    else:
        if isinstance(shape, Text):
            rings = text_outlines(shape)
        else:
            rings = [without_repeats(np.array(ring) * shape.scale) for ring in shape.rings]
        if any(len(ring) < 3 or abs(signed_area(ring)) < 1e-6 for ring in rings):
            raise JobError("Every outline must enclose an area.")
        lines = [LinearRing(ring) for ring in rings]
        if not all(line.is_simple for line in lines) or any(
            a.intersects(b) for a, b in itertools.combinations(lines, 2)
        ):
            raise JobError("The outlines must not cross or touch themselves or each other.")
    return [RingPair(ring, ring, hole) for ring, hole in nested(rings)]


def parametric(shape: WingPanel | Outline | Text | Rectangle | Circle) -> list[RingPair]:
    return _wing(shape) if isinstance(shape, WingPanel) else flat_outline(shape)
