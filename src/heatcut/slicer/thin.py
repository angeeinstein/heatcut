"""Where the part is thin, and how much less heat it gets there.

Thin foam cannot carry the heat of the wire away and has little to hold it straight, so it melts
and warps first. How much less heat is right has not been tested. The numbers here are reasoned
defaults, and the simulator cannot check them, because it knows neither warping nor sagging.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

from heatcut.slicer.contours import Array, RingPair

FULL_HEAT_MM = 10.0
"""Parts at least this thick get the full heat."""
LEAST_HEAT_MM = 3.0
"""Parts up to this thick get the least."""
TOO_THIN_MM = 1.5
"""Thinner foam probably melts through or warps."""
TOO_THIN_LENGTH_MM = 10.0
"""Every sharp edge is thin at its end, so only a longer thin area is worth a warning."""
_PLACES = (0.0, 0.5, 1.0)


@dataclass(frozen=True, slots=True)
class Thickness:
    """Measures the finished part, given its cross-section at the left end, middle and right."""

    sections: Sequence[BaseGeometry]

    def beside(self, ring: RingPair) -> Array:
        """How thick the part is along each step of an outline, at its thinnest place along the
        wire. The part must lie to the left of the direction of travel."""
        thinnest = np.full(len(ring.left), np.inf)
        for t, section in zip(_PLACES, self.sections, strict=True):
            points = ring.at(t)
            steps = np.roll(points, -1, axis=0) - points
            length = np.hypot(*steps.T)
            moves = length > 1e-6
            if section.is_empty or not moves.any():
                continue
            inward = np.column_stack([-steps[moves, 1], steps[moves, 0]]) / length[moves, None]
            start = points[moves] + steps[moves] / 2 + inward * 1e-3
            rays = shapely.linestrings(np.stack([start, start + inward * FULL_HEAT_MM], axis=1))
            hits = shapely.intersection(rays, section.boundary)
            distance = shapely.distance(shapely.points(start), hits)
            distance = np.where(np.isnan(distance), np.inf, distance)
            thinnest[moves] = np.minimum(thinnest[moves], distance)
        return np.asarray(thinnest)


@dataclass(frozen=True, slots=True)
class GentleHeat:
    thickness: Thickness
    least: float
    """Share of the wire power that is left in the thinnest places."""

    def shares(self, ring: RingPair) -> Array:
        """Share of the wire power for each step of an outline."""
        thick = (self.thickness.beside(ring) - LEAST_HEAT_MM) / (FULL_HEAT_MM - LEAST_HEAT_MM)
        return np.asarray(self.least + (1 - self.least) * np.clip(thick, 0, 1))


def too_thin(ring: RingPair, thickness: Thickness) -> float:
    """Size of the largest area along an outline that is probably too thin, in mm."""
    thin = thickness.beside(ring) < TOO_THIN_MM
    if not thin.any():
        return 0.0
    middle = ring.at(0.5)
    n = len(thin)
    first = 0 if thin.all() else int(np.flatnonzero(~thin)[0])
    order = (first + np.arange(n)) % n
    ends = np.flatnonzero(np.diff(np.concatenate([[0], thin[order].astype(int), [0]])))
    largest = 0.0
    for a, b in ends.reshape(-1, 2):
        points = middle[order[np.arange(a, b + 1) % n]]
        largest = max(largest, float(np.hypot(*np.ptp(points, axis=0))))
    return largest
