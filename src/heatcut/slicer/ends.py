"""Cuts the slanted ends of a part, before its shape.

The block lies a quarter turn clockwise (seen from above) from where it lies for the shape, so its
left end faces the zero of the travel and the wire runs across the part. For each end the wire
goes down through the foam and up again, both in the end's plane. It stops just above the table:
the thin skin keeps the offcut in place, so the block is still a full block when it is turned back.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.jobs import Block, JobError
from heatcut.limits import check_position, max_tower_offset
from heatcut.slicer.contours import Array
from heatcut.slicer.models import Check, End, SliceRequest, SliceResult
from heatcut.slicer.pins import pins_for, snapped
from heatcut.slicer.plan import plan, travel_start
from heatcut.slicer.ruled import Panel

SKIN_MM = 1.0
"""Foam left between the gap and the table."""
_KEPT_CHECKS = {"block", "height", "power", "kerf", "foam"}
"""Of the cut of the shape: what is true for the block however it lies."""


def _way(
    end: End, side: int, upright: Block, block: Block, kerf: float, floor: float, safe_z: float
) -> Array:
    """Down and up again for one end (left -1, right 1). Columns: x near, x far, z."""
    # The near face of the turned block is the side of the upright one that is far from zero.
    x = np.array([upright.x + upright.length, upright.x])
    stretch = math.sqrt(1 + end.by_x**2 + end.by_z**2)

    def at(z: float, away: float) -> list[float]:
        """`away` is the distance from the end into the waste."""
        along = end.offset + end.by_x * x + end.by_z * z + side * away * stretch
        return [*(block.x + along).tolist(), z]

    lowest = floor
    if end.by_z * side < 0:  # going down, the wire may leave through the end of the block
        outside = block.x - kerf if side < 0 else block.x + block.length + kerf
        leaves = [(outside - place) / end.by_z for place in at(0, kerf / 2)[:2]]
        lowest = min(max(floor, min(leaves)), safe_z)
    # Up again a little further out, so that the wire melts only waste for a second time.
    return np.array(
        [at(safe_z, kerf / 2), at(lowest, kerf / 2), at(lowest, kerf), at(safe_z, kerf)]
    )


def plan_ends(request: SliceRequest, panels: Sequence[Panel], config: MachineConfig) -> SliceResult:
    shape = plan(request.model_copy(update={"cut": "shape"}), panels, config)
    found = [(side, end) for side, end in zip((-1, 1), shape.ends, strict=True) if end]
    if not found:
        raise JobError("This block has no slanted ends.")
    upright, cutting = shape.upright_block, request.cutting
    middle = (config.horizontal.min_position.value + config.horizontal.max_position.value) / 2
    x = max(math.ceil(travel_start(config)), round(middle - upright.width / 2))
    block = Block(
        x=snapped(config, x, travel_start(config)),
        length=upright.width,
        width=upright.length,
        height=upright.height,
    )
    checks = [c for c in shape.checks if c.id in _KEPT_CHECKS]

    def check(id: str, bad: bool, text: str, fine: str) -> None:
        checks.append(Check(id=id, level="error" if bad else "ok", text=text if bad else fine))

    widest = config.wire.cutting_length.value
    if block.width > widest:
        check(
            "width",
            True,
            f"The turned block is {block.width:.0f} mm wide. The wire can cut up to {widest:.0f}.",
            "",
        )
    if block.x + block.length > config.horizontal.max_position.value:
        check("travel", True, "The turned block is longer than the travel.", "")
    pins = pins_for(config, block)
    if config.table.pin_spacing.value and not pins:
        checks.append(Check(id="pins", level="warning", text="No row of pins fits this block."))

    floor = config.vertical.min_position.value + SKIN_MM + cutting.kerf / 2
    ways = [
        _way(end, side, upright, block, cutting.kerf, floor, shape.safe_z) for side, end in found
    ]
    path = np.vstack(ways)
    faces = path[:, [0, 2]], path[:, [1, 2]]
    beyond = (config.wire.span.value - block.width) / 2 / block.width
    outward = (faces[1] - faces[0]) * beyond
    holders = np.hstack([faces[0] - outward, faces[1] + outward])

    positions = [AxisPosition(*map(float, holder)) for holder in holders]
    problems = [v for p in positions for v in check_position(config, p)]
    span = config.wire.span.value
    most = math.degrees(math.atan(max_tower_offset(span, config.wire.max_extension.value) / span))
    slanted = max(math.degrees(math.atan(abs(end.by_x))) for _, end in found)
    check(
        "reach",
        bool(problems),
        f"Seen from above, an end is slanted by {slanted:.0f} degrees. The wire can be turned by "
        f"up to {most:.0f} degrees."
        if any(v.axis is None for v in problems)
        else "The wire holders would have to leave their travel.",
        "The towers reach the whole path.",
    )

    fastest = np.array([config.axis(a).max_speed.value for a in Axis])
    lengths = np.max([np.hypot(*np.diff(face, axis=0).T) for face in faces], axis=0)
    durations = np.maximum(
        lengths / cutting.speed, np.max(np.abs(np.diff(holders, axis=0)) / fastest, axis=1)
    )
    if len(ways) > 1:  # from one end to the other, above the block
        across = np.max(np.abs(holders[4] - holders[3]) / fastest)
        durations[3] = across
    clock = np.concatenate([[0.0], np.cumsum(durations)])

    def points(face: Array) -> tuple[tuple[float, float], ...]:
        return tuple((round(float(a), 5), round(float(b), 5)) for a, b in face)

    left, right = points(faces[0]), points(faces[1])
    order = {"error": 0, "warning": 1, "ok": 2}
    return shape.model_copy(
        update={
            "checks": tuple(sorted(checks, key=lambda c: order[c.level])),
            "block": block,
            "pins": pins,
            "foam_target": (),
            "entry": (left[0], right[0]),
            "slits": (),
            "path_left": left,
            "path_right": right,
            "holders": tuple(tuple(round(v, 5) for v in holder) for holder in holders.tolist()),
            "times": tuple(clock.tolist()),
            "powers": (cutting.power,) * len(clock),
            "cutting_time": shape.heat_time + float(clock[-1]),
            "cut_length": float(np.sum(lengths)),
            "expected_deviation": None,
        }
    )
