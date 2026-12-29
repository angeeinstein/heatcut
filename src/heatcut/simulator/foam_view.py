"""Turns cut foam into simple solids that the 3D page can draw."""

from __future__ import annotations

import bisect
import math
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from shapely.geometry import LinearRing, Polygon
from shapely.geometry.polygon import orient

from heatcut.simulator.cutting import Cutting, FoamBlock, Piece, Point, measure

_SIMPLIFY = 0.03
Rings = list[list[Point]]


def describe(cutting: Cutting) -> dict[str, Any]:
    block = cutting.block
    if block is None:
        return {
            "changes": cutting.changes,
            "block": None,
            "pieces": [],
            "deviations": None,
            "measured": None,
        }
    deviations = cutting.deviations()
    measured = measure(cutting.cross_sections())
    return {
        "changes": cutting.changes,
        "block": block.model_dump(),
        "pieces": [
            {"on_table": piece.on_table, "solids": _solids(piece, cutting.section_places, block)}
            for piece in cutting.pieces()
        ],
        "deviations": deviations
        and {
            face: {key: round(value, 3) for key, value in asdict(deviation).items()}
            for face, deviation in deviations.items()
        },
        "measured": {
            "pieces": [
                {
                    "at": [round(value, 1) for value in piece.middle],
                    "height": round(piece.height, 1),
                }
                for piece in measured.pieces
            ],
            "slits": [[round(slit.side, 1), round(slit.middle, 1)] for slit in measured.slits],
        },
    }


def _solids(piece: Piece, places: Sequence[float], block: FoamBlock) -> list[dict[str, Any]]:
    """Join matching cross-sections. Where they do not match, each one is drawn on its own."""
    sections = [[_simple(polygon) for polygon in polygons] for polygons in piece.sections]
    single = all(len(polygons) == 1 for polygons in sections)
    if single and len({len(polygons[0].interiors) for polygons in sections}) == 1:
        solids = []
        for i in range(len(sections) - 1):
            rings = [
                _matched(a, b, block)
                for a, b in zip(_rings(sections[i][0]), _rings(sections[i + 1][0]), strict=True)
            ]
            solids.append(
                _solid(places[i], places[i + 1], [a for a, _ in rings], [b for _, b in rings])
            )
        return solids
    middles = [(a + b) / 2 for a, b in zip(places, places[1:], strict=False)]
    edges = [places[0], *middles, places[-1]]
    return [
        _solid(edges[i], edges[i + 1], outline, outline)
        for i, polygons in enumerate(sections)
        for polygon in polygons
        for outline in [[_points(ring) for ring in _rings(polygon)]]
    ]


def _solid(y0: float, y1: float, a: Rings, b: Rings) -> dict[str, Any]:
    def rounded(rings: Rings) -> Rings:
        return [[(round(x, 3), round(z, 3)) for x, z in ring] for ring in rings]

    return {"y0": y0, "y1": y1, "a": rounded(a), "b": rounded(b)}


def _simple(polygon: Polygon) -> Polygon:
    simple = polygon.simplify(_SIMPLIFY)
    return orient(simple if isinstance(simple, Polygon) and not simple.is_empty else polygon)


def _points(ring: LinearRing) -> list[Point]:
    return [(float(x), float(z)) for x, z in ring.coords][:-1]


def _rings(polygon: Polygon) -> list[LinearRing]:
    return [polygon.exterior, *polygon.interiors]


def _matched(a: LinearRing, b: LinearRing, block: FoamBlock) -> tuple[list[Point], list[Point]]:
    """Give both rings the same number of points, so that they can be joined by a surface.

    Points match by their share of the way around, counted between corners of the block.
    """
    first, second = _Around(a, block), _Around(b, block)
    if first.corners != second.corners:
        first, second = _Around(a, None), _Around(b, None)
    places = sorted({*first.places, *second.places})
    merged = [place for i, place in enumerate(places) if i == 0 or place - places[i - 1] > 1e-7]
    return [first.at(place) for place in merged], [second.at(place) for place in merged]


class _Around:
    """A closed ring, addressed by section number plus share of the way through the section."""

    def __init__(self, ring: LinearRing, block: FoamBlock | None) -> None:
        points = _points(ring)
        corners = []
        if block:
            x0, x1, top = block.x, block.x + block.length, block.height
            corners = [(x0, 0.0), (x1, 0.0), (x1, top), (x0, top)]
        start = min(
            range(len(points)),
            key=lambda i: (_corner(points[i], corners) is None, points[i]),
        )
        points = points[start:] + points[: start + 1]
        self.corners = [_corner(point, corners) for point in points[:-1]]
        anchors = [i for i, c in enumerate(self.corners) if i == 0 or c is not None]
        anchors.append(len(points) - 1)
        self.corners = [c for c in self.corners if c is not None]
        self.points = points
        self.places = [0.0]
        for number, (i, j) in enumerate(zip(anchors, anchors[1:], strict=False)):
            steps = [math.dist(points[k], points[k + 1]) for k in range(i, j)]
            total, done = sum(steps), 0.0
            for step in steps:
                done += step
                self.places.append(number + done / total)
            self.places[-1] = number + 1.0

    def at(self, place: float) -> Point:
        i = min(bisect.bisect_right(self.places, place), len(self.places) - 1)
        low, high = self.places[i - 1], self.places[i]
        share = min(1.0, (place - low) / (high - low)) if high > low else 0.0
        (x0, z0), (x1, z1) = self.points[i - 1], self.points[i]
        return x0 + (x1 - x0) * share, z0 + (z1 - z0) * share


def _corner(point: Point, corners: Sequence[Point]) -> int | None:
    for i, (x, z) in enumerate(corners):
        if abs(point[0] - x) < 1e-6 and abs(point[1] - z) < 1e-6:
            return i
    return None
