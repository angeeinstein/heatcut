"""Limits on where the wire holders may go.

Besides the travel of each axis, the distance between the towers is limited: the further
they are apart, the longer the wire has to be, and only the spring can supply that length.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig

# Absorbs floating-point noise at the exact limit; far below one motor step.
_TOLERANCE_MM = 1e-6


@dataclass(frozen=True, slots=True)
class LimitViolation:
    message: str
    axis: Axis | None = None
    """The axis outside its travel, or None if the wire would be stretched too far."""


def wire_extension(span: float, position: AxisPosition) -> float:
    """Extra wire length in mm compared with the towers standing square."""
    dx = position.left_x - position.right_x
    dz = position.left_z - position.right_z
    return math.hypot(span, dx, dz) - span


def max_tower_offset(span: float, max_extension: float) -> float:
    """Largest distance in mm between the holders, measured in the x-z plane."""
    return math.sqrt(max_extension * (2 * span + max_extension))


def check_position(config: MachineConfig, position: AxisPosition) -> list[LimitViolation]:
    """Return every limit the position breaks, or an empty list.

    A straight move in all four axes is safe if both of its ends are safe: travel limits and
    wire extension are convex, so neither can be worse in the middle than at the worse end.
    """
    violations = []
    for axis in Axis:
        value = position[axis]
        if not math.isfinite(value):
            violations.append(LimitViolation(f"{axis} position is not a finite number", axis))
            continue
        low = config.axis(axis).min_position.value
        high = config.axis(axis).max_position.value
        if not low - _TOLERANCE_MM <= value <= high + _TOLERANCE_MM:
            violations.append(
                LimitViolation(f"{axis} = {value:.3f} mm is outside {low:g} to {high:g} mm", axis)
            )

    extension = wire_extension(config.wire.span.value, position)
    allowed = config.wire.max_extension.value
    if extension > allowed + _TOLERANCE_MM:
        violations.append(
            LimitViolation(
                f"towers too far apart: wire needs {extension:.1f} mm extra length, "
                f"{allowed:g} mm available"
            )
        )
    return violations
