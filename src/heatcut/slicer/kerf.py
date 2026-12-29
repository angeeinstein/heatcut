"""Moves the wire away from the finished surface by half the width of the melted gap.

The gap is measured perpendicular to the wire. Two things make the shift different from place to
place: the wire melts a wider gap where it moves slower, which is the shorter side of a tapered
part, and the surface may lean along the wire, which stretches the gap as seen on the end face.
"""

from __future__ import annotations

import math

import numpy as np
import numpy.typing as npt
import shapely
from shapely.geometry import LinearRing, Polygon

from heatcut.slicer.contours import CORNER_ANGLE, Array, Indices, RingPair, dense, signed_area
from heatcut.slicer.corners import BOW_POINTS, SHARP, Bows, Corner, fitting_bow
from heatcut.slicer.models import Cutting
from heatcut.slicer.thin import GentleHeat

SLOWEST_SHARE = 0.15
"""The gap is taken as no wider than at this share of the cutting speed. The slowest places are
short, and nothing is known about them yet."""
_SPEED_WINDOW_MM = 3.0
"""The gap does not follow changes of speed over shorter distances."""
_HEAT_SPACING_MM = 2.0
"""The power can change after this distance."""
_COLDEST_GAP = 1.4
"""Less heat may narrow the gap to this many wire diameters. In the simulator's uncalibrated
physics the wire gets stuck at about one."""
_MITRE_LIMIT = 1.5
_ARC_STEP = math.radians(20)


def kerf_at(cutting: Cutting, share: Array, heat: Array | None = None) -> Array:
    """Width of the gap where the wire moves at this share of the cutting speed, with this share
    of the power."""
    gap = cutting.kerf * np.clip(share, SLOWEST_SHARE, 1.0) ** (-cutting.kerf_exponent)
    return np.asarray(gap if heat is None else gap * heat**cutting.kerf_power_exponent)


def least_heat(cutting: Cutting, diameter: float) -> float:
    """Share of the power for the thinnest places, with enough left for the wire to melt its way."""
    narrowest = _COLDEST_GAP * diameter
    if not cutting.less_power_if_thin or cutting.kerf <= narrowest:
        return 1.0
    exponent = cutting.kerf_power_exponent
    coldest = (narrowest / cutting.kerf) ** (1 / exponent) if exponent else 0.0
    return max(1 - cutting.less_power_if_thin, coldest)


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


def _sharp_corners(left: Array, right: Array) -> npt.NDArray[np.bool_]:
    """Points where the part has a sharp outer corner at both ends."""
    sharp = np.ones(len(left), dtype=bool)
    for ring in (left, right):
        steps = _steps(ring)
        before = np.roll(steps, 1, axis=0)
        cross = before[:, 0] * steps[:, 1] - before[:, 1] * steps[:, 0]
        sharp &= np.arctan2(cross, np.sum(before * steps, axis=1)) > SHARP
        sharp &= (_length(steps) > 1e-6) & (_length(before) > 1e-6)
    return sharp


def _with_room_for_arcs(left: Array, right: Array) -> Indices:
    """Indices with repeats where the wire has to go around a sharp corner."""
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
    return np.repeat(np.arange(len(left)), repeats)


def _shift(
    ring: Array, other: Array, sign: float, width: float, radius: Array
) -> tuple[Array, Array, dict[int, Corner]]:
    """New points on one end, and the distance each should have from the finished surface.

    `radius` is half the gap for each step. Also returns every corner, by its first index.
    """
    runs = _runs(ring)
    lean = (other - ring) * sign / width
    result, distance = ring.copy(), np.zeros(len(ring))
    n = len(runs)
    normals, shifts = [], []
    corners = {}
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
        corners[run[0]] = Corner(ring[run[0]], n1, n2, d1, d2)
        if _needs_arc(n1, n2) > 1:
            start = math.atan2(n1[1], n1[0])
            for m, i in enumerate(run):
                part = m / (len(run) - 1) if len(run) > 1 else 0.5
                direction = start + angle * part
                size = d1 + (d2 - d1) * part
                result[i] = ring[i] + size * np.array([math.cos(direction), math.sin(direction)])
        elif abs(cross) < 0.02 or abs(angle) < CORNER_ANGLE:
            # Part of a smooth curve. Where the gap changes along it, the shifted edges would
            # meet far away.
            mean = n1 + n2
            size = (d1 + d2) / 2 / max(math.cos(angle / 2), 0.05)
            result[run] = ring[run] + mean / max(math.hypot(*mean), 1e-9) * size
        else:
            # Where the two shifted edges meet.
            move = np.array([d1 * n2[1] - d2 * n1[1], d2 * n1[0] - d1 * n2[0]]) / cross
            limit = 20 * max(d1, d2, 1e-9)
            size = math.hypot(*move)
            result[run] = ring[run] + move * min(1.0, limit / max(size, 1e-12))
    return result, distance, corners


def with_material_left(pair: RingPair) -> RingPair:
    """The same outline, so that the material is to the left of the direction of travel."""
    if (signed_area(pair.at(0.5)) < 0) == pair.hole:
        return pair
    return RingPair(pair.left[::-1], pair.right[::-1], pair.hole)


def compensate(
    pair: RingPair,
    width: float,
    cutting: Cutting,
    bows: Bows | None = None,
    gentle: GentleHeat | None = None,
) -> tuple[RingPair | None, int]:
    """Path of the wire around one outline, None if the gap is wider than a whole hole.

    Also returns the number of sharp corners without room for a bow.
    """
    pair = with_material_left(pair)
    left, right = pair.left, pair.right
    moving = (_length(_steps(left)) > 1e-6) | (_length(_steps(right)) > 1e-6)
    left, right = left[moving], right[moving]
    if cutting.kerf == 0 or len(left) < 3:
        return RingPair(left, right, pair.hole), 0
    heat = np.ones(len(left))
    if gentle and gentle.least < 1:
        finer = dense(RingPair(left, right, pair.hole), _HEAT_SPACING_MM)
        left, right = finer.left, finer.right
        way = np.maximum(_length(_steps(left)), _length(_steps(right)))
        steps = evened(gentle.shares(finer) * way, way)
        heat = (steps + np.roll(steps, 1)) / 2
    sharp = _sharp_corners(left, right) if bows else np.zeros(len(left), dtype=bool)
    index = np.repeat(np.arange(len(left)), np.where(sharp, BOW_POINTS, 1))
    left, right, sharp, heat = left[index], right[index], sharp[index], heat[index]
    index = _with_room_for_arcs(left, right)
    left, right, sharp, heat = left[index], right[index], sharp[index], heat[index]
    faster = np.maximum(_length(_steps(left)), _length(_steps(right)))
    share_left, share_right = speed_shares(left, right, faster)
    step_heat = (heat + np.roll(heat, -1)) / 2
    radii = [kerf_at(cutting, share, step_heat) / 2 for share in (share_left, share_right)]
    new_left, from_left, corners_left = _shift(left, right, 1, width, radii[0])
    new_right, from_right, corners_right = _shift(right, left, -1, width, radii[1])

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

    in_bow = np.zeros(len(left), dtype=bool)
    without = 0
    for i in sorted(corners_left.keys() & corners_right.keys()) if bows else ():
        run = slice(i, i + BOW_POINTS)
        if not sharp[i]:
            continue
        ends = fitting_bow(corners_left[i], corners_right[i], bows) if bows else None
        if ends is None:
            without += 1
            continue
        new_left[run], new_right[run] = ends
        keep[run] = True
        in_bow[i + 1 : i + BOW_POINTS - 1] = True
    if (keep & ~in_bow).sum() < 3:
        return None, without
    return (
        RingPair(new_left[keep], new_right[keep], pair.hole, in_bow[keep], heat[keep]),
        without,
    )
