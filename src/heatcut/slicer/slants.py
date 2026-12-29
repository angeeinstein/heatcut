"""Ends of a part that are flat but not square to the wire.

The shape is cut as if the part went on to a square end. The slanted end itself is cut with the
block turned a quarter turn, so that the wire can lie in it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np
import shapely
from shapely.geometry import Polygon

from heatcut.slicer.contours import Array, Indices, RingPair

SQUARE_MM = 0.3
"""An end that is off by less than this over the whole part counts as square."""
_ON_PLANE_MM = 0.02
_STEEPEST = math.cos(math.radians(75))
_FAR = 1e5


@dataclass(frozen=True, slots=True)
class Slant:
    """The end lies at y = offset + by_x * x + by_z * z, from the left end of the whole part."""

    offset: float
    by_x: float
    by_z: float

    def y(self, points: Array) -> Array:
        """For x and z in the last column."""
        return np.asarray(self.offset + points[..., 0] * self.by_x + points[..., 1] * self.by_z)

    @property
    def stretch(self) -> float:
        """Distance along the wire for 1 mm at a right angle to the end."""
        return math.sqrt(1 + self.by_x**2 + self.by_z**2)

    @property
    def angle(self) -> float:
        """Degrees from a square end."""
        return math.degrees(math.acos(1 / self.stretch))

    def moved(self, x: float, z: float) -> Slant:
        """The same end after the part was moved."""
        return replace(self, offset=self.offset - self.by_x * x - self.by_z * z)


def find_slant(points: Array, triangles: Indices, side: int) -> tuple[Slant, float] | None:
    """The slanted end on the left (-1) or right (1), and where the part has its full outline."""
    outward = points * [1, side, 1]
    end = float(outward[:, 1].max())
    corners = points[triangles]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    size = np.linalg.norm(normals, axis=1)
    touching = np.flatnonzero(
        (outward[triangles][:, :, 1].max(axis=1) > end - 1e-3)
        & (size > 1e-6)
        & (np.abs(normals[:, 1]) > _STEEPEST * size)
    )
    best: tuple[float, Slant, float] | None = None
    for index in touching[np.argsort(-size[touching])][:20]:
        normal = normals[index] / size[index]
        normal = normal * side * math.copysign(1, normal[1])
        level = float(normal @ corners[index][0])
        if np.any(points @ normal > level + _ON_PLANE_MM):
            continue  # part of the body lies beyond, so a straight cut would go through it
        flat = np.all(np.abs(corners @ normal - level) < _ON_PLANE_MM, axis=1)
        area = float(np.sum(size[flat])) / 2
        if best and area <= best[0]:
            continue
        # All points of the face together give the plane more exactly than one triangle.
        face = corners[flat].reshape(-1, 3)
        columns = np.column_stack([np.ones(len(face)), face[:, 0], face[:, 2]])
        offset, by_x, by_z = np.linalg.lstsq(columns, face[:, 1], rcond=None)[0]
        full = float((face[:, 1] * side).min()) * side
        best = area, Slant(float(offset), float(by_x), float(by_z)), full
    if best is None or abs(best[2] - end * side) < SQUARE_MM:
        return None
    return best[1], best[2]


def still_there(slant: Slant, side: int, y: float) -> Polygon:
    """The area of a cross-section that the slanted end leaves over."""
    slope = np.array([slant.by_x, slant.by_z])
    steepness = float(np.linalg.norm(slope))
    middle = slope * (y - slant.offset) / steepness**2
    # On the left the material lies where the end is lower than y, on the right where it is higher.
    inward = slope / steepness * side * _FAR
    along = np.array([-slope[1], slope[0]]) / steepness * _FAR
    return Polygon(
        [middle - along, middle + along, middle + along + inward, middle - along + inward]
    )


def region(rings: list[tuple[Array, bool]]) -> shapely.geometry.base.BaseGeometry:
    whole: shapely.geometry.base.BaseGeometry = Polygon()
    for ring, _ in rings:
        whole = whole.symmetric_difference(Polygon(ring).buffer(0))
    return whole


def longer(rings: list[RingPair], before: float, after: float) -> list[RingPair]:
    """Continue the straight lines, by shares of the length."""
    return [RingPair(r.at(-before), r.at(1 + after), r.hole) for r in rings]
