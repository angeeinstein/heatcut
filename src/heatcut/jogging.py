"""How far the wire holders can move by hand before they reach a limit."""

from __future__ import annotations

import math
from collections.abc import Mapping

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.limits import wire_extension


def longest_holder_move(distance: Mapping[Axis, float]) -> float:
    """Distance in mm covered by the holder that moves further."""
    return max(
        math.hypot(distance.get(Axis.LEFT_X, 0), distance.get(Axis.LEFT_Z, 0)),
        math.hypot(distance.get(Axis.RIGHT_X, 0), distance.get(Axis.RIGHT_Z, 0)),
    )


def allowed_speed(config: MachineConfig, distance: Mapping[Axis, float], speed: float) -> float:
    """Reduce `speed` (of the faster holder) until no axis exceeds its maximum."""
    longest = longest_holder_move(distance)
    for axis, value in distance.items():
        if value:
            speed = min(speed, config.axis(axis).max_speed.value * longest / abs(value))
    return speed


def allowed_fraction(
    config: MachineConfig, position: AxisPosition, distance: Mapping[Axis, float]
) -> float:
    """Part of the move, from 0 to 1, that stays within all limits.

    If a limit is already exceeded, moves that do not make it worse are still allowed.
    """
    fraction = 1.0
    for axis, value in distance.items():
        here = position[axis]
        if value > 0:
            room = max(config.axis(axis).max_position.value - here, 0)
        else:
            room = max(here - config.axis(axis).min_position.value, 0)
        if abs(value) > room:
            fraction = min(fraction, room / abs(value))

    def extension(t: float) -> float:
        moved = {a: position[a] + t * distance.get(a, 0) for a in Axis}
        return wire_extension(config.wire.span.value, AxisPosition(**moved))

    allowed = max(config.wire.max_extension.value, extension(0)) + 1e-9
    if extension(fraction) <= allowed:
        return fraction
    low, high = 0.0, fraction
    for _ in range(50):  # the extension is convex, so there is one crossing
        middle = (low + high) / 2
        if extension(middle) <= allowed:
            low = middle
        else:
            high = middle
    return low
