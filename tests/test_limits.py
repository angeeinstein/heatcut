import math
import random

import pytest

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig, load_machine_config
from heatcut.limits import check_position, max_tower_offset, wire_extension


@pytest.fixture(scope="module")
def config() -> MachineConfig:
    return load_machine_config()


def test_square_wire_needs_no_extra_length() -> None:
    assert wire_extension(1080, AxisPosition.square(500, 200)) == 0


def test_wire_extension_matches_hand_calculation() -> None:
    # 1080, 300, 400 -> sqrt(1166400 + 90000 + 160000)
    position = AxisPosition(left_x=300, left_z=0, right_x=0, right_z=400)
    assert wire_extension(1080, position) == pytest.approx(math.sqrt(1416400) - 1080)


def test_max_offset_is_the_inverse_of_extension(config: MachineConfig) -> None:
    span, allowed = config.wire.span.value, config.wire.max_extension.value
    offset = max_tower_offset(span, allowed)
    assert offset == pytest.approx(296.6, abs=0.1)
    assert wire_extension(span, AxisPosition(offset, 0, 0, 0)) == pytest.approx(allowed)
    assert check_position(config, AxisPosition(offset, 0, 0, 0)) == []
    assert check_position(config, AxisPosition(offset + 0.1, 0, 0, 0)) != []


def test_corners_of_the_travel_are_allowed(config: MachineConfig) -> None:
    for x in (0, 2000):
        for z in (0, 500):
            assert check_position(config, AxisPosition.square(x, z)) == []


@pytest.mark.parametrize("axis", list(Axis))
@pytest.mark.parametrize("value", [-1.0, 2001.0, math.nan, math.inf])
def test_each_axis_is_checked(config: MachineConfig, axis: Axis, value: float) -> None:
    values = {a.value: 0.0 for a in Axis}
    values[axis.value] = value
    violations = check_position(config, AxisPosition(**values))
    assert axis in [violation.axis for violation in violations]


def test_offset_is_rejected_although_each_axis_is_in_range(config: MachineConfig) -> None:
    violations = check_position(config, AxisPosition(1000, 0, 500, 0))
    assert [violation.axis for violation in violations] == [None]


def test_straight_moves_between_allowed_positions_stay_allowed(config: MachineConfig) -> None:
    rng = random.Random(1)
    allowed: list[AxisPosition] = []
    while len(allowed) < 200:
        x, z = rng.uniform(0, 2000), rng.uniform(0, 500)
        candidate = AxisPosition(x, z, x + rng.uniform(-300, 300), z + rng.uniform(-300, 300))
        if not check_position(config, candidate):
            allowed.append(candidate)
    for start, end in zip(allowed[::2], allowed[1::2], strict=True):
        for step in range(11):
            t = step / 10
            point = AxisPosition(*(start[a] + t * (end[a] - start[a]) for a in Axis))
            assert check_position(config, point) == []
