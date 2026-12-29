"""Coordinated four-axis motion with acceleration limits and look-ahead.

A run of consecutive moves becomes a list of phases with constant acceleration along the
path. They are evaluated analytically, so results do not depend on the time step.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.simulator.gcode import Move, path_length

_EPS = 1e-12


@dataclass(frozen=True, slots=True)
class Phase:
    move: int
    """Index into the moves of the run."""
    distance: float
    """Distance from the start of the move at the beginning of the phase, in mm."""
    speed: float
    acceleration: float
    duration: float

    def distance_at(self, time: float) -> float:
        return self.distance + self.speed * time + self.acceleration * time * time / 2

    def speed_at(self, time: float) -> float:
        return max(0.0, self.speed + self.acceleration * time)


@dataclass(frozen=True, slots=True)
class _Segment:
    length: float
    direction: tuple[float, ...]
    speed: float
    acceleration: float


class Run:
    """Consecutive moves without a stop between them."""

    def __init__(
        self,
        config: MachineConfig,
        moves: Sequence[Move],
        junction_deviation: float,
        override: float = 1.0,
    ) -> None:
        """`override` multiplies the speed of cuts, not of fast moves."""
        self.moves = list(moves)
        self._segments = [self._segment(config, move, override) for move in moves]
        self._corner_speeds = [
            _corner_speed(a, b, junction_deviation)
            for a, b in zip(self._segments, self._segments[1:], strict=False)
        ]

    @staticmethod
    def _segment(config: MachineConfig, move: Move, override: float) -> _Segment:
        length = path_length(move.start, move.end)
        direction = tuple((move.end[axis] - move.start[axis]) / length for axis in Axis)
        shares = [(config.axis(a), abs(d)) for a, d in zip(Axis, direction, strict=True) if d]
        speed = min(axis.max_speed.value / share for axis, share in shares)
        if move.speed is not None:
            speed = min(speed, move.speed * override)
        acceleration = min(axis.acceleration.value / share for axis, share in shares)
        return _Segment(length, direction, speed, acceleration)

    def plan(self, first: int = 0, distance: float = 0.0, speed: float = 0.0) -> list[Phase]:
        """Start with `speed` at a point on the path and stop at the end of the run."""
        segments = self._segments[first:]
        lengths = [segment.length for segment in segments]
        lengths[0] = max(0.0, lengths[0] - distance)

        entry = [min(speed, segments[0].speed), *self._corner_speeds[first:], 0.0]
        for i in range(len(segments) - 1, -1, -1):
            reachable = math.sqrt(entry[i + 1] ** 2 + 2 * segments[i].acceleration * lengths[i])
            entry[i] = min(entry[i], reachable)
        for i, segment in enumerate(segments):
            reachable = math.sqrt(entry[i] ** 2 + 2 * segment.acceleration * lengths[i])
            entry[i + 1] = min(entry[i + 1], reachable)

        phases: list[Phase] = []
        for i, segment in enumerate(segments):
            offset = distance if i == 0 else 0.0
            phases += _trapezoid(first + i, offset, lengths[i], entry[i], entry[i + 1], segment)
        return phases

    def plan_change(self, move: int, distance: float, speed: float) -> list[Phase]:
        """Go on along the path after the speeds of this run were changed."""
        phases: list[Phase] = []
        while speed > self._segments[move].speed + _EPS:
            segment = self._segments[move]
            a = segment.acceleration
            slowing = (speed**2 - segment.speed**2) / (2 * a)
            remaining = max(0.0, segment.length - distance)
            leave = segment.speed
            if slowing > remaining:
                leave = math.sqrt(speed**2 - 2 * a * remaining)
            phases.append(Phase(move, distance, speed, -a, (speed - leave) / a))
            distance, speed = distance + min(slowing, remaining), leave
            if slowing > remaining:
                if move == len(self._segments) - 1:
                    return phases
                move, distance = move + 1, 0.0
        return phases + self.plan(move, distance, speed)

    def plan_stop(self, move: int, distance: float, speed: float) -> list[Phase]:
        """Slow down along the path. Never faster than the original plan at any point."""
        phases: list[Phase] = []
        while speed > _EPS and move < len(self._segments):
            segment = self._segments[move]
            remaining = max(0.0, segment.length - distance)
            a = segment.acceleration
            if speed * speed <= 2 * a * remaining:
                phases.append(Phase(move, distance, speed, -a, speed / a))
                break
            end_speed = math.sqrt(max(0.0, speed * speed - 2 * a * remaining))
            phases.append(Phase(move, distance, speed, -a, (speed - end_speed) / a))
            move, distance, speed = move + 1, 0.0, end_speed
        return phases

    def position(self, move: int, distance: float) -> AxisPosition:
        segment = self._segments[move]
        if distance >= segment.length - 1e-9:
            return self.moves[move].end
        start = self.moves[move].start
        return AxisPosition(
            *(start[a] + d * distance for a, d in zip(Axis, segment.direction, strict=True))
        )


def _corner_speed(a: _Segment, b: _Segment, deviation: float) -> float:
    """Highest speed through a corner, using grbl's junction deviation model."""
    limit = min(a.speed, b.speed)
    cosine = -sum(x * y for x, y in zip(a.direction, b.direction, strict=True))
    if cosine > 1 - 1e-9:
        return 0.0
    half_sine = math.sqrt(max(0.0, (1 - cosine) / 2))
    if half_sine > 1 - 1e-9:
        return limit
    acceleration = min(a.acceleration, b.acceleration)
    return min(limit, math.sqrt(acceleration * deviation * half_sine / (1 - half_sine)))


def _trapezoid(
    move: int, offset: float, length: float, entry: float, leave: float, segment: _Segment
) -> list[Phase]:
    a = segment.acceleration
    peak = min(segment.speed, math.sqrt((2 * a * length + entry**2 + leave**2) / 2))
    peak = max(peak, entry, leave)
    speed_up = (peak**2 - entry**2) / (2 * a)
    slow_down = (peak**2 - leave**2) / (2 * a)
    cruise = length - speed_up - slow_down
    candidates = [
        Phase(move, offset, entry, a, (peak - entry) / a),
        Phase(move, offset + speed_up, peak, 0.0, max(0.0, cruise) / peak if peak else 0.0),
        Phase(move, offset + length - slow_down, peak, -a, (peak - leave) / a),
    ]
    return [phase for phase in candidates if phase.duration > _EPS]
