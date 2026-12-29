"""Makes up for the lag of the wire.

The foam holds the wire back, so its middle trails behind the holders by a distance that grows
with the speed. The wire then follows the holders like a delay: at any moment it moves towards
them with (distance / delay). For the wire to be at a point p with the velocity v, the holders
must therefore be ahead, at p + delay * v. On a straight line that changes nothing but the time;
in curves the holders swing out, and at a corner they run past it and jump over to the new
direction while the wire hardly moves.

Holders at the ends can only move a straight wire. The bow is deepest in the middle of the foam
and shallower at its faces, so the correction is right for the mean of both, and a part of the
lag remains, more in a wide block.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from heatcut.config import MachineConfig
from heatcut.lag import bow_at, bow_in_block
from heatcut.slicer.contours import CORNER_ANGLE, Array, Indices
from heatcut.slicer.models import Cutting

Flags = npt.NDArray[np.bool_]

_FREE_DELAY_S = 0.02
"""Where there is no fresh foam, the wire swings back at once."""
_STEP_MM = 0.25


@dataclass(frozen=True, slots=True)
class Lag:
    delay: float
    """Seconds the middle of the wire is behind the holders."""
    at_ends: float
    """Delay at the ends of the part, as a share of the one in the middle."""

    @staticmethod
    def of(config: MachineConfig, cutting: Cutting, block: float, part: float) -> Lag:
        """`block` and `part` are widths along the wire."""
        span = config.wire.span.value
        return Lag(
            cutting.lag * bow_in_block(span, block) / cutting.speed,
            bow_at(span, block, min(part, block) / 2),
        )

    @property
    def corrected(self) -> float:
        """Seconds the holders are ahead of where the wire shall be."""
        return self.delay * (1 + self.at_ends) / 2

    def share_at(self, t: float) -> float:
        """Between the left end of the part, 0, and the right one, 1."""
        return self.at_ends + (1 - self.at_ends) * 4 * t * (1 - t)


@dataclass(frozen=True, slots=True)
class Lead:
    index: Indices
    """Which point of the path each new point belongs to. Corners appear twice."""
    ahead: Array
    """How far the holders are ahead of each new point, in x and z."""
    durations: Array
    free: Flags


def retraced(path: Array) -> Flags:
    """Steps that go back through a slot that was cut before."""
    seen: set[tuple[float, ...]] = set()
    found = np.zeros(len(path) - 1, dtype=bool)
    points = [tuple(p) for p in np.round(path, 6).tolist()]
    for i, (a, b) in enumerate(zip(points, points[1:], strict=False)):
        found[i] = b + a in seen or a + b in seen
        seen.add(a + b)
    return found


def lead(
    config: MachineConfig,
    lag: Lag,
    middle: Array,
    durations: Array,
    free: Flags,
    without: Flags,
) -> Lead:
    """Where the holders must be ahead, for the path that the middle of the wire shall take.

    `free` marks steps without fresh foam, where the wire does not lag, and `without` others
    that shall not be corrected.
    """
    ahead = np.diff(middle, axis=0) / durations[:, None] * lag.corrected
    ahead[free | without] = 0
    index, moves, times, open_way = [0], [np.zeros(2)], [], []
    for i, duration in enumerate(durations):
        times.append(float(duration))
        open_way.append(bool(free[i]))
        index.append(i + 1)
        if i == len(durations) - 1:
            moves.append(np.zeros(2))
            break
        a, b = ahead[i], ahead[i + 1]
        turn = math.atan2(a[0] * b[1] - a[1] * b[0], float(a @ b))
        if a.any() and b.any() and abs(turn) < CORNER_ANGLE:
            moves.append((a + b) / 2)
            continue
        moves.append(a)
        if math.dist(a, b) > 1e-6:
            index.append(i + 1)
            moves.append(b)
            times.append(_jump_time(config, b - a))
            open_way.append(False)
    return Lead(np.array(index), np.array(moves), np.array(times), np.array(open_way))


def _jump_time(config: MachineConfig, way: Array) -> float:
    """As fast as both axes can, from one stop to the next."""
    axes = zip(np.abs(way), (config.horizontal, config.vertical), strict=True)
    return max(
        max(d / axis.max_speed.value, 2 * math.sqrt(d / axis.acceleration.value))
        for d, axis in axes
    )


def trailing(
    lag: Lag, holders_middle: Array, durations: Array, free: Flags
) -> tuple[Array, Array, Array]:
    """The bow in the middle of the wire while the holders move.

    Returns at which step (with fraction) and after which time each value applies, and the bow.
    """
    bow = np.zeros(2)
    where, passed, bows = [0.0], [0.0], [bow]
    clock = 0.0
    way = np.diff(holders_middle, axis=0)
    for i, duration in enumerate(durations):
        delay = _FREE_DELAY_S if free[i] else max(lag.delay, _FREE_DELAY_S)
        steady = way[i] / duration * delay
        n = max(
            1, math.ceil(math.hypot(*way[i]) / _STEP_MM), min(8, math.ceil(4 * duration / delay))
        )
        part = np.arange(1, n + 1) / n
        fade = np.exp(-part * duration / delay)[:, None]
        course = steady + (bow - steady) * fade
        where += (i + part).tolist()
        passed += (clock + part * duration).tolist()
        bows += list(course)
        bow = course[-1]
        clock += float(duration)
    return np.array(where), np.array(passed), np.array(bows)
