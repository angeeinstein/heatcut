import pytest

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.jogging import allowed_fraction, allowed_speed
from heatcut.limits import wire_extension

BOTH_X = {Axis.LEFT_X: 100.0, Axis.RIGHT_X: 100.0}


def test_moves_are_shortened_at_the_end_of_the_travel(machine: MachineConfig) -> None:
    assert allowed_fraction(machine, AxisPosition.square(1950, 0), BOTH_X) == pytest.approx(0.5)
    assert allowed_fraction(machine, AxisPosition.square(2000, 0), BOTH_X) == 0
    assert allowed_fraction(machine, AxisPosition.square(1000, 0), BOTH_X) == 1


def test_single_tower_stops_before_the_wire_is_overstretched(machine: MachineConfig) -> None:
    here = AxisPosition.square(500, 0)
    fraction = allowed_fraction(machine, here, {Axis.LEFT_X: 1000.0})
    moved = AxisPosition(500 + 1000 * fraction, 0, 500, 0)
    assert wire_extension(1080, moved) == pytest.approx(40, abs=1e-3)


def test_moves_back_into_the_limits_are_allowed(machine: MachineConfig) -> None:
    apart = AxisPosition(1000, 0, 500, 0)
    assert allowed_fraction(machine, apart, {Axis.LEFT_X: -100.0}) == 1
    assert allowed_fraction(machine, apart, {Axis.LEFT_X: 100.0}) == pytest.approx(0, abs=1e-6)
    outside = AxisPosition.square(-2, 0)
    assert allowed_fraction(machine, outside, BOTH_X) == 1


def test_speed_respects_the_slower_axis(machine: MachineConfig) -> None:
    assert allowed_speed(machine, BOTH_X, 100) == 30
    assert allowed_speed(machine, {Axis.LEFT_Z: 5.0}, 100) == 15
    assert allowed_speed(machine, BOTH_X, 5) == 5
