"""Moves the wire away from the finished surface by half the width of the melted gap.

The gap is measured perpendicular to the wire. Two things make the shift different from place to
place: the wire melts a wider gap where it moves slower, which is the shorter side of a tapered
part, and the surface may lean along the wire, which stretches the gap as seen on the end face.
"""

from __future__ import annotations

import math

import numpy as np
import shapely
from shapely.geometry import LinearRing, Polygon

from heatcut.slicer.contours import Array, RingPair, signed_area
from heatcut.slicer.models import Cutting

SLOWEST_SHARE = 0.15
"""The gap is taken as no wider than at this share of the cutting speed. The slowest places are
short, and nothing is known about them yet."""
_SPEED_WINDOW_MM = 3.0
"""The gap does not follow changes of speed over shorter distances."""
_MITRE_LIMIT = 1.5
_ARC_STEP = math.radians(20)


def kerf_at(cutting: Cutting, share: Array) -> Array:
    """Width of the gap where the wire moves at this share of the cutting speed."""
    return np.asarray(cutting.kerf * np.clip(share, SLOWEST_SHARE, 1.0) ** (-cutting.kerf_exponent))


def _steps(ring: Array) -> Array:
    return np.asarray(np.roll(ring, -1, axis=0) - ring)


def _length(vectors: Array) -> Array:
    return np.asarray(np.hypot(vectors[:, 0], vectors[:, 1]))


def speed_shares(left: Array, right: Array, faster: Array) -> tuple[Array, Array]:
    """Speed on both ends for each step, as a share of the cutting speed, evened out."""
    a, b = _length(_steps(left)), _length(_steps(right))
    return evened(a, faster), evened(b, faster)


def evened(way: Array, faster: Array) -> Array:
    """Share of the full speed for each step, averaged over a short distance.

    `way` is how far one place on the wire moves in each step, `faster` how far the wire would
    move at full speed. The path is taken as closed; at its ends that makes no difference.
    """
    middle = np.cumsum(faster) - faster / 2
    total = float(np.sum(faster))
    if total < 1e-9:
        return np.ones_like(way)
    # Sums over a window around each step, on the closed path.
    ends = np.concatenate([[0.0], np.cumsum(faster)])
    window = min(_SPEED_WINDOW_MM, total / 2)

    sums = np.concatenate([[0.0], np.cumsum(way)])

    def upto(where: Array) -> Array:
        turns = np.floor(where / total)
        return np.asarray(np.interp(where - turns * total, ends, sums) + turns * sums[-1])

    average = (upto(middle + window / 2) - upto(middle - window / 2)) / window
    return np.asarray(np.clip(average, 0, 1))


def _runs(ring: Array) -> list[list[int]]:
    """Groups of neighbouring indices at the same point. The first group may wrap around."""
    same = _length(ring - np.roll(ring, 1, axis=0)) <= 1e-6
    if same.all():
        return [list(range(len(ring)))]
    start = int(np.flatnonzero(~same)[0])
    runs: list[list[int]] = []
    for k in range(len(ring)):
        i = (start + k) % len(ring)
        if same[i]:
            runs[-1].append(i)
        else:
            runs.append([i])
    return runs


def _normal(step: Array) -> Array:
    """To the right of the direction of travel, which is away from the material."""
    return np.array([step[1], -step[0]]) / math.hypot(step[0], step[1])


def _needs_arc(before: Array, after: Array) -> int:
    """Number of points to go around an outer corner, 1 if a sharp one will do."""
    angle = math.atan2(before[0] * after[1] - before[1] * after[0], float(before @ after))
    if angle <= 0 or 1 / max(math.cos(angle / 2), 1e-9) <= _MITRE_LIMIT:
        return 1
    return math.ceil(angle / _ARC_STEP) + 1


def _with_room_for_arcs(left: Array, right: Array) -> tuple[Array, Array]:
    """Repeat points where the wire has to go around a sharp corner."""
    repeats = np.ones(len(left), dtype=int)
    for ring in (left, right):
        runs = _runs(ring)
        for before, run, after in zip(
            runs[-1:] + runs[:-1], runs, runs[1:] + runs[:1], strict=True
        ):
            if len(runs) < 3:
                break
            needed = _needs_arc(
                _normal(ring[run[0]] - ring[before[0]]), _normal(ring[after[0]] - ring[run[0]])
            )
            if needed > len(run):
                repeats[run[0]] = max(repeats[run[0]], needed - len(run) + 1)
    return np.repeat(left, repeats, axis=0), np.repeat(right, repeats, axis=0)


def _shift(
    ring: Array, other: Array, sign: float, width: float, radius: Array
) -> tuple[Array, Array]:
    """New points on one end, and the distance each should have from the finished surface.

    `radius` is half the gap for each step.
    """
    runs = _runs(ring)
    lean = (other - ring) * sign / width
    result, distance = ring.copy(), np.zeros(len(ring))
    n = len(runs)
    normals, shifts = [], []
    for k in range(n):
        i, j = runs[k][-1], runs[(k + 1) % n][0]
        normal = _normal(ring[j] - ring[i])
        slope = float((lean[i] + lean[j]) @ normal) / 2
        normals.append(normal)
        shifts.append(float(radius[i]) * math.sqrt(1 + slope**2))
    for k, run in enumerate(runs):
        n1, n2, d1, d2 = normals[k - 1], normals[k], shifts[k - 1], shifts[k]
        cross = float(n1[0] * n2[1] - n1[1] * n2[0])
        angle = math.atan2(cross, float(n1 @ n2))
        distance[run] = min(d1, d2)
        if _needs_arc(n1, n2) > 1:
            start = math.atan2(n1[1], n1[0])
            for m, i in enumerate(run):
                part = m / (len(run) - 1) if len(run) > 1 else 0.5
                direction = start + angle * part
                size = d1 + (d2 - d1) * part
                result[i] = ring[i] + size * np.array([math.cos(direction), math.sin(direction)])
        elif abs(cross) < 0.02:
            mean = n1 + n2
            size = (d1 + d2) / 2 / max(math.cos(angle / 2), 0.05)
            result[run] = ring[run] + mean / max(math.hypot(*mean), 1e-9) * size
        else:
            # Where the two shifted edges meet.
            move = np.array([d1 * n2[1] - d2 * n1[1], d2 * n1[0] - d1 * n2[0]]) / cross
            limit = 20 * max(d1, d2, 1e-9)
            size = math.hypot(*move)
            result[run] = ring[run] + move * min(1.0, limit / max(size, 1e-12))
    return result, distance


def compensate(pair: RingPair, width: float, cutting: Cutting) -> RingPair | None:
    """Path of the wire around one outline. None if the gap is wider than a whole hole."""
    left, right = pair.left, pair.right
    middle = pair.at(0.5)
    # The material must be to the left of the direction of travel.
    if (signed_area(middle) < 0) != pair.hole:
        left, right = left[::-1], right[::-1]
    moving = (_length(_steps(left)) > 1e-6) | (_length(_steps(right)) > 1e-6)
    left, right = left[moving], right[moving]
    if cutting.kerf == 0 or len(left) < 3:
        return RingPair(left, right, pair.hole)
    left, right = _with_room_for_arcs(left, right)
    faster = np.maximum(_length(_steps(left)), _length(_steps(right)))
    share_left, share_right = speed_shares(left, right, faster)
    radii = [kerf_at(cutting, share) / 2 for share in (share_left, share_right)]
    new_left, from_left = _shift(left, right, 1, width, radii[0])
    new_right, from_right = _shift(right, left, -1, width, radii[1])

    # In inner corners and narrow places the shifted path runs back over itself. Those points
    # come too close to the finished surface and are left out.
    keep = np.ones(len(left), dtype=bool)
    for ring, new, wanted in ((left, new_left, from_left), (right, new_right, from_right)):
        polygon = Polygon(ring).buffer(0)
        points = shapely.points(new)
        distance = np.asarray(shapely.distance(points, LinearRing(ring)))
        inside = np.asarray(shapely.contains(polygon, points))
        keep &= distance >= wanted * 0.97 - 2e-3
        keep &= inside if pair.hole else ~inside
    if keep.sum() < 3:
        return None
    return RingPair(new_left[keep], new_right[keep], pair.hole)
