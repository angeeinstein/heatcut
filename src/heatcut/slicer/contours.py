"""Closed outlines and how two of them belong together.

A straight wire cuts a surface that connects two outlines, one at each end of the part, with
straight lines. Which point on one outline belongs to which point on the other decides what the
surface between them looks like, so finding the right pairs is the heart of this module.

Outlines are arrays of shape (n, 2) with x and z in mm. The last point is not a repeat of the
first.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt
import shapely
from shapely.geometry import LinearRing, Polygon

Array = npt.NDArray[np.float64]
Indices = npt.NDArray[np.int64]

CORNER_ANGLE = math.radians(25)
"""A sharper turn than this counts as a corner."""
_MATCH_POINTS = 240


@dataclass(frozen=True, slots=True)
class RingPair:
    """One outline on both ends of the part, with matching points at equal indices."""

    left: Array
    right: Array
    hole: bool = False
    bow: npt.NDArray[np.bool_] | None = None
    """For a path of the wire: the points that turn in the waste beyond a sharp corner."""
    heat: Array | None = None
    """For a path of the wire: share of the wire power at each point. None is all of it."""

    @property
    def beside_part(self) -> Indices:
        """Indices of the points that are not part of such a bow."""
        if self.bow is None:
            return np.arange(len(self.left))
        return np.flatnonzero(~self.bow)

    def at(self, t: float) -> Array:
        """The outline between the two ends: 0 is left, 1 is right."""
        return self.left + (self.right - self.left) * t


def dense(ring: RingPair, spacing: float) -> RingPair:
    """Add points on long steps, so that something can change or begin on a straight edge."""
    ends = [np.vstack([side, side[:1]]) for side in (ring.left, ring.right)]
    way = np.maximum(*(np.hypot(*np.diff(side, axis=0).T) for side in ends))
    index = np.concatenate(
        [i + np.arange(n) / n for i, n in enumerate(np.ceil(way / spacing).clip(1).astype(int))]
    )
    whole = np.arange(len(way) + 1)
    left, right = (
        np.column_stack([np.interp(index, whole, side[:, k]) for k in (0, 1)]) for side in ends
    )
    bow, heat = None, None
    if ring.bow is not None:
        # Between two points of a bow there is only bow.
        before = np.floor(index).astype(int)
        whole_bow = np.append(ring.bow, ring.bow[0])
        bow = whole_bow[before] | ((index > before) & whole_bow[before + 1])
    if ring.heat is not None:
        heat = np.interp(index, whole, np.append(ring.heat, ring.heat[0]))
    return RingPair(left, right, ring.hole, bow, heat)


def signed_area(ring: Array) -> float:
    x, z = ring[:, 0], ring[:, 1]
    return float(np.sum(x * np.roll(z, -1) - np.roll(x, -1) * z) / 2)


def without_repeats(ring: Array, distance: float = 1e-6) -> Array:
    """Drop points that lie on their predecessor."""
    keep = np.hypot(*(ring - np.roll(ring, 1, axis=0)).T) > distance
    return ring[keep] if keep.any() else ring[:1]


def corners(ring: Array) -> list[int]:
    before = ring - np.roll(ring, 1, axis=0)
    after = np.roll(ring, -1, axis=0) - ring
    turn = np.arctan2(
        before[:, 0] * after[:, 1] - before[:, 1] * after[:, 0], np.sum(before * after, axis=1)
    )
    return [int(i) for i in np.flatnonzero(np.abs(turn) > CORNER_ANGLE)]


def _positions(ring: Array) -> Array:
    """Distance along the ring to each point, with the full length added at the end."""
    steps = np.hypot(*(np.roll(ring, -1, axis=0) - ring).T)
    return np.concatenate([[0.0], np.cumsum(steps)])


def _points_at(ring: Array, positions: Array, where: Array) -> Array:
    closed = np.vstack([ring, ring[:1]])
    where = np.clip(where, 0, positions[-1])
    return np.column_stack([np.interp(where, positions, closed[:, k]) for k in (0, 1)])


def _normalised(ring: Array) -> Array:
    low, high = ring.min(axis=0), ring.max(axis=0)
    size = max(float(np.max(high - low)), 1e-9)
    return np.asarray((ring - (low + high) / 2) / size)


def _pair_by_length(
    left: Array, right: Array, left_marks: list[int], right_marks: list[int]
) -> tuple[Array, Array]:
    """Pair equal fractions of the length between corresponding marks."""
    left = np.roll(left, -left_marks[0], axis=0)
    right = np.roll(right, -right_marks[0], axis=0)
    a = [m - left_marks[0] for m in left_marks] + [len(left)]
    b = [(m - right_marks[0]) % len(right) for m in right_marks] + [len(right)]
    pos_a, pos_b = _positions(left), _positions(right)
    where_a, where_b = [], []
    for i in range(len(a) - 1):
        from_a, to_a = pos_a[a[i]], pos_a[a[i + 1]]
        from_b, to_b = pos_b[b[i]], pos_b[b[i + 1]]
        part_a = (pos_a[a[i] : a[i + 1]] - from_a) / max(to_a - from_a, 1e-12)
        part_b = (pos_b[b[i] : b[i + 1]] - from_b) / max(to_b - from_b, 1e-12)
        both = np.sort(np.concatenate([part_a, part_b]))
        both = both[np.concatenate([[True], np.diff(both) > 1e-9])]
        where_a.append(from_a + both * (to_a - from_a))
        where_b.append(from_b + both * (to_b - from_b))
    return (
        _points_at(left, pos_a, np.concatenate(where_a)),
        _points_at(right, pos_b, np.concatenate(where_b)),
    )


def _pair_by_corners(left: Array, right: Array) -> tuple[Array, Array]:
    """Corner to corner. Without equal numbers of corners, start both at their lowest x."""
    a, b = corners(left), corners(right)
    if not a or len(a) != len(b):
        return _pair_by_length(
            left, right, [int(np.argmin(left[:, 0]))], [int(np.argmin(right[:, 0]))]
        )
    from_a, from_b = _normalised(left)[a], _normalised(right)[b]
    shift = min(
        range(len(b)), key=lambda s: float(np.sum((from_a - np.roll(from_b, -s, axis=0)) ** 2))
    )
    return _pair_by_length(left, right, a, b[shift:] + b[:shift])


def _pair_by_surface(
    left: Array, right: Array, between: Sequence[tuple[float, Array]]
) -> tuple[Array, Array, Array, Array]:
    """Find the pairs whose connecting lines lie on the known outlines in between.

    This is the general case, for example a square end that turns into a round one. The best
    order-preserving pairing is found with dynamic programming. Returns both rings, starting at
    the first pair, and the matching fractions of their lengths.
    """

    def sampled(ring: Array) -> tuple[Array, Array]:
        marks = corners(ring)
        ring = np.roll(ring, -(marks[0] if marks else int(np.argmin(ring[:, 0]))), axis=0)
        pos = _positions(ring)
        even = np.linspace(0, pos[-1], _MATCH_POINTS, endpoint=False)
        where = np.unique(np.concatenate([even, pos[corners(ring)]]))
        return _points_at(ring, pos, where), where / pos[-1]

    a, at_a = sampled(left)
    b, _ = sampled(right)
    rings = [(t, LinearRing(ring)) for t, ring in between]

    def cost(p: Array, q: Array) -> Array:
        total = np.zeros((len(p), len(q)))
        for t, ring in rings:
            points = p[:, None, :] * (1 - t) + q[None, :, :] * t
            total += np.asarray(shapely.distance(shapely.points(points), ring)) ** 2
        return total

    start = cost(a[:1], b)[0] + 1e-3 * np.sum((_normalised(b) - _normalised(a)[0]) ** 2, axis=1)
    b = np.roll(b, -int(np.argmin(start)), axis=0)
    at_b = _positions(b)[:-1] / _positions(b)[-1]
    # Close both rings, so that the pairing also ends where it began.
    a, b = np.vstack([a, a[:1]]), np.vstack([b, b[:1]])
    at_a, at_b = np.append(at_a, 1.0), np.append(at_b, 1.0)
    # On flat areas every pairing is right. Equal fractions of the length then win.
    local = (cost(a, b) + 1e-3 * (at_a[:, None] - at_b[None, :]) ** 2).tolist()
    n, m = len(a), len(b)
    best = [[0.0] * m for _ in range(n)]
    for i in range(n):
        for j in range(m):
            if i and j:
                before = min(best[i - 1][j - 1] + local[i][j], best[i - 1][j], best[i][j - 1])
            elif i:
                before = best[i - 1][0]
            elif j:
                before = best[0][j - 1]
            else:
                before = 0.0
            best[i][j] = before + local[i][j]
    i, j = n - 1, m - 1
    pairs = [(i, j)]
    while i or j:
        options = []
        if i and j:
            options.append((best[i - 1][j - 1] + local[i][j], i - 1, j - 1))
        if i:
            options.append((best[i - 1][j], i - 1, j))
        if j:
            options.append((best[i][j - 1], i, j - 1))
        _, i, j = min(options)
        pairs.append((i, j))
    pairs.reverse()
    index = np.array(pairs[:-1])
    return a[:-1], b[:-1], at_a[index[:, 0]], at_b[index[:, 1]]


def _smoothed(
    pairing: tuple[Array, Array], left: Array, right: Array, window: int
) -> tuple[Array, Array]:
    """Even out the steps that come from pairing sampled points.

    `pairing` holds matching fractions of the length of both rings. Smoothing their difference
    against their sum keeps the order.
    """
    u, v = pairing
    total = np.append(u + v, 2.0)
    difference = np.append(u - v, u[0] - v[0])
    count = 2 * _MATCH_POINTS
    even = np.linspace(0, 2, count, endpoint=False)
    around = np.interp(even, total, difference)
    around = np.concatenate([around[-window:], around, around[:window]])
    smooth = np.convolve(around, np.ones(2 * window + 1) / (2 * window + 1), "valid")
    pos_a, pos_b = _positions(left), _positions(right)

    # Corners must be hit exactly, on whichever side they are.
    u, v = (even + smooth) / 2, (even - smooth) / 2
    at = [even]
    for ring, pos, values in ((left, pos_a, u), (right, pos_b, v)):
        marks = pos[corners(ring)] / pos[-1]
        for turn in (-1.0, 0.0, 1.0):
            inside = (marks + turn >= values[0]) & (marks + turn <= values[-1])
            at.append(np.interp(marks[inside] + turn, values, even))
    where = np.unique(np.concatenate(at))
    u, v = np.interp(where, even, u) % 1.0, np.interp(where, even, v) % 1.0
    return _points_at(left, pos_a, u * pos_a[-1]), _points_at(right, pos_b, v * pos_b[-1])


def deviation(ring: Array, other: Array) -> float:
    """Largest distance between two outlines, in both directions."""

    def one_way(a: Array, b: Array) -> float:
        line = LinearRing(a)
        dense = shapely.segmentize(line, 1.0)
        return float(np.max(shapely.distance(shapely.points(dense.coords), LinearRing(b))))

    return max(one_way(ring, other), one_way(other, ring))


def pair_rings(
    left: Array,
    right: Array,
    between: Sequence[tuple[float, Array]] = (),
    tolerance: float = 0.1,
) -> tuple[Array, Array, float]:
    """Matching points on both outlines, and how far the wire is then from the real surface.

    `between` holds known outlines at fractions of the way from left to right.
    """
    if signed_area(left) < 0:
        left = left[::-1]
    if signed_area(right) < 0:
        right = right[::-1]
    left, right = without_repeats(left), without_repeats(right)

    def error(pair: tuple[Array, Array]) -> float:
        worst = 0.0
        for t, ring in between:
            worst = max(worst, deviation(without_repeats(pair[0] * (1 - t) + pair[1] * t), ring))
        return worst

    first = _pair_by_corners(left, right)
    found = error(first)
    if found <= tolerance:
        return *first, found
    a, b, u, v = _pair_by_surface(left, right, between)
    # The smoothest pairing that is good enough gives the most even speed.
    for window in (24, 10, 4, 1):
        pair = _smoothed((u, v), a, b, window)
        error_now = error(pair)
        if error_now < found:
            found, first = error_now, pair
        if found <= tolerance:
            break
    return *first, found


def nested(rings: Sequence[Array]) -> list[tuple[Array, bool]]:
    """Sort out which rings are holes: those inside an odd number of others."""
    polygons = [Polygon(ring) for ring in rings]
    inside = [sum(other.contains(p) for other in polygons if other is not p) for p in polygons]
    return [(ring, depth % 2 == 1) for ring, depth in zip(rings, inside, strict=True)]
