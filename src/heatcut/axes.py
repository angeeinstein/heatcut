"""The four machine axes and positions on them."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Axis(StrEnum):
    LEFT_X = "left_x"
    LEFT_Z = "left_z"
    RIGHT_X = "right_x"
    RIGHT_Z = "right_z"

    @property
    def is_horizontal(self) -> bool:
        return self in (Axis.LEFT_X, Axis.RIGHT_X)


@dataclass(frozen=True, slots=True)
class AxisPosition:
    """Position of both wire holders in mm (x horizontal travel, z up from the table)."""

    left_x: float
    left_z: float
    right_x: float
    right_z: float

    def __getitem__(self, axis: Axis) -> float:
        return float(getattr(self, axis.value))

    @classmethod
    def square(cls, x: float, z: float) -> AxisPosition:
        """Both towers at the same place, so the wire is square to the table."""
        return cls(left_x=x, left_z=z, right_x=x, right_z=z)
