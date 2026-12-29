"""The path of the test cut that shows how a new foam behaves.

Flat strips are cut into the front of the block, and into the back if it is long enough. Each is
cut in one go at its own speed and power: in, down and out again. So the block stays in one piece,
nothing sinks onto the wire, and a strip is thinner than the distance between its two cuts by just
the melted gap. A slit that ends in the foam keeps the bow of the wire at its end.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from heatcut.axes import AxisPosition
from heatcut.config import MachineConfig
from heatcut.jobs import CLEARANCE_MM, MIN_WALL_MM, Block, max_wire_power
from heatcut.limits import check_position
from heatcut.slicer.models import (
    Check,
    CutPart,
    FoamTest,
    PanelInfo,
    Point,
    Ring,
    SliceRequest,
    SliceResult,
)
from heatcut.slicer.pins import pins_for

THICKNESS_MM = 10.0
THIN_MM = 5.0
"""For foam of less than `_THIN_FOAM_MM`."""
_THIN_FOAM_MM = 50.0
DEPTH_MM = 60.0
_BETWEEN_MM = 20.0
"""Foam between the strips from the front and from the back."""
_SETTLE_S = 4.0
"""In the air, for the wire to take on the next temperature."""


@dataclass(frozen=True, slots=True)
class Place:
    top: float
    back: bool


def thickness(block: Block) -> float:
    return THICKNESS_MM if block.height >= _THIN_FOAM_MM else THIN_MM


def places(block: Block) -> list[Place]:
    """Where strips can be, in the order they are cut: from top to bottom, first in front."""
    each = thickness(block) + MIN_WALL_MM
    rows = math.floor((block.height - MIN_WALL_MM) / each + 1e-9)
    if block.length < DEPTH_MM + _BETWEEN_MM:
        return []
    sides = [False, True] if block.length >= 2 * DEPTH_MM + _BETWEEN_MM else [False]
    return [Place(block.height - MIN_WALL_MM - row * each, s) for s in sides for row in range(rows)]


class _Path:
    def __init__(self, block: Block, config: MachineConfig) -> None:
        self.block = block
        self.points: list[Point] = []
        self.durations: list[float] = []
        self.powers: list[float] = []
        self._fastest = (config.horizontal.max_speed.value, config.vertical.max_speed.value)

    def to(self, x: float, z: float, speed: float, power: float, at_least: float = 0) -> None:
        if self.points:
            before = self.points[-1]
            distance = math.dist(before, (x, z))
            if distance < 1e-6:
                return
            possible = max(
                abs(x - before[0]) / self._fastest[0], abs(z - before[1]) / self._fastest[1]
            )
            self.durations.append(max(distance / speed, possible, at_least))
            self.powers.append(power)
        self.points.append((round(x, 5), round(z, 5)))

    def outside(self, back: bool) -> float:
        b = self.block
        return b.x + b.length + CLEARANCE_MM if back else b.x - CLEARANCE_MM

    def go_to(self, place: Place, z: float, power: float) -> None:
        """Through the air, over the block if the place is on the other side."""
        x, air = self.outside(place.back), min(self._fastest) / 2
        if self.points and self.points[-1][0] != x:
            top = self.block.height + CLEARANCE_MM
            self.to(self.points[-1][0], top, air, power)
            self.to(x, top, air, power)
        self.to(x, z, air, power, _SETTLE_S)


def plan_foam_test(request: SliceRequest, test: FoamTest, config: MachineConfig) -> SliceResult:
    assert request.block, "the engine asks for a block"
    block = request.block
    found = places(block)
    needed = len(test.strips) + (test.slit is not None)
    strips = list(zip(test.strips, found, strict=False))
    path = _Path(block, config)
    targets = []
    for strip, place in strips:
        x = path.outside(place.back)
        end = block.x + block.length - DEPTH_MM if place.back else block.x + DEPTH_MM
        path.go_to(place, place.top, strip.power)
        low = place.top - test.thickness
        for point in ((end, place.top), (end, low), (x, low)):
            path.to(*point, strip.speed, strip.power)
        face = block.x + block.length if place.back else block.x
        targets.append(((face, place.top), (end, place.top), (end, low), (face, low)))
    if test.slit and len(found) >= needed:
        place, slit = found[needed - 1], test.slit
        z = place.top - test.thickness / 2
        x = path.outside(place.back)
        end = block.x + block.length - DEPTH_MM if place.back else block.x + DEPTH_MM
        path.go_to(place, z, slit.power)
        path.to(end, z, slit.speed, slit.power)
        # Quickly back, before the middle of the wire catches up.
        path.to(x, z, config.horizontal.max_speed.value, slit.power)

    safe_z = block.height + CLEARANCE_MM
    holders = [AxisPosition.square(x, z) for x, z in path.points]
    checks = _checks(request, test, config, needed <= len(found), holders)
    clock = np.concatenate([[0.0], np.cumsum(path.durations)])
    heat_time = config.heater.reheat_time.value
    each = test.thickness + MIN_WALL_MM
    rows = math.ceil(needed / 2) if block.length >= 2 * DEPTH_MM + _BETWEEN_MM else needed
    points = tuple(path.points)
    lengths = [math.dist(a, b) for a, b in zip(points, points[1:], strict=False)]
    rings = tuple(Ring(left=t, right=t, hole=False) for t in targets)
    start = points[1] if len(points) > 1 else (block.x, block.height)
    panels = (PanelInfo(width=block.width, starts_at=0, deviation=0),)
    return SliceResult(
        checks=checks,
        panels=panels,
        panel=0,
        block=block,
        upright_block=block,
        pins=pins_for(config, block),
        smallest_block=block.model_copy(
            update={
                "length": min(block.length, 2 * DEPTH_MM + _BETWEEN_MM),
                "height": max(
                    rows * each + MIN_WALL_MM, 0 if test.thickness < THICKNESS_MM else 50
                ),
            }
        ),
        part_left_y=0,
        part_width=block.width,
        target=rings,
        parts=(CutPart(left_y=0, width=block.width, rings=rings, panels=panels),),
        foam_target=rings,
        entry=(start, start),
        slits=(),
        path_left=points,
        path_right=points,
        holders=tuple((h.left_x, h.left_z, h.right_x, h.right_z) for h in holders),
        times=tuple(clock.tolist()),
        powers=(path.powers[0] if path.powers else request.power, *path.powers),
        safe_z=safe_z,
        heat_time=heat_time,
        cutting_time=heat_time + float(clock[-1]),
        cut_length=sum(lengths),
        expected_deviation=None,
    )


def _checks(
    request: SliceRequest,
    test: FoamTest,
    config: MachineConfig,
    fits: bool,
    holders: list[AxisPosition],
) -> tuple[Check, ...]:
    block = request.block
    assert block
    limit = max_wire_power(config)
    all_cuts = [*test.strips, *([test.slit] if test.slit else [])]
    problems = [v.message for h in holders for v in check_position(config, h)]
    highest = config.vertical.max_position.value - CLEARANCE_MM
    travel = config.horizontal
    first = travel.min_position.value + CLEARANCE_MM
    bad = [
        ("block", not fits, "This block is too small for the test. Start a new test for it."),
        (
            "width",
            block.width > config.wire.cutting_length.value,
            f"The wire can cut up to {config.wire.cutting_length.value:.0f} mm. "
            "The block is wider.",
        ),
        (
            "travel",
            block.x < first or block.x + block.length + CLEARANCE_MM > travel.max_position.value,
            f"The block must lie between {first:.0f} and "
            f"{travel.max_position.value - CLEARANCE_MM:.0f} mm along the table.",
        ),
        ("height", block.height > highest, f"The block can be up to {highest:.0f} mm high."),
        (
            "power",
            max(cut.power for cut in all_cuts) > limit,
            f"The wire supply allows only {limit:.0f} W. Start a new test.",
        ),
        ("reach", bool(problems), f"{problems[0]}." if problems else ""),
    ]
    errors = [Check(id=id, level="error", text=text) for id, wrong, text in bad if wrong]
    if errors:
        return tuple(errors)
    return (
        Check(id="block", level="ok", text="The test fits in the block."),
        Check(id="reach", level="ok", text="The towers reach the whole path."),
    )
