"""Flat areas and their outlines, for letters and drawings."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import numpy as np
import shapely
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from heatcut.slicer.contours import Array


def areas(shape: BaseGeometry) -> list[Polygon]:
    """The polygons in it, without lines and points."""
    found: list[Polygon] = []
    for part in shapely.get_parts(shape).tolist():
        if isinstance(part, Polygon):
            found += [] if part.is_empty else [part]
        elif part.geom_type.startswith(("Multi", "Geometry")):
            found += areas(part)
    return found


def filled(rings: Iterable[Array]) -> BaseGeometry:
    """The area that closed lines describe: inside another one is a hole, crossing ones add up."""
    pieces = [p for ring in rings for p in areas(shapely.make_valid(Polygon(ring)))]
    region: BaseGeometry = Polygon()
    for piece in sorted(pieces, key=lambda p: -p.area):
        if piece.boundary.intersects(region.boundary):
            region = region.union(piece)
        else:
            region = region.symmetric_difference(piece)
    return region


def rings_of(region: BaseGeometry, tolerance: float, smallest_area: float = 0) -> list[Array]:
    """All outlines, with as few points as the tolerance in mm allows."""
    region = region.simplify(tolerance)
    return [
        np.array(ring.coords)[:-1]
        for polygon in areas(region)
        if polygon.area > smallest_area
        for ring in (polygon.exterior, *polygon.interiors)
        if Polygon(ring).area > smallest_area
    ]


def distances(points: Any, lines: BaseGeometry) -> Array:
    """Distance from each point to the nearest of the lines, fast also for long outlines."""
    pieces = [
        np.stack([coords[:-1], coords[1:]], axis=1)
        for line in shapely.get_parts(shapely.get_parts(lines))
        for coords in (shapely.get_coordinates(line),)
    ]
    segments: Any = shapely.linestrings(np.vstack(pieces))
    tree = shapely.STRtree(segments)
    index, distance = tree.query_nearest(points, return_distance=True, all_matches=False)
    result = np.zeros(len(points))
    result[index[0]] = distance
    return result
