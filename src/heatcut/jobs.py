"""Cut jobs: from a simple shape to the four-axis path and the program for the controller.

This is the first small piece of the slicer. It knows three parametric shapes, the foam block
they are cut from, and the lead-in. It does not compensate the kerf yet.

Shapes are described on the two faces of the foam, where they matter. The wire holders stand
further out, so their path is the straight continuation of the wire beyond the foam.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from heatcut.axes import Axis, AxisPosition
from heatcut.backend import Program
from heatcut.config import MachineConfig
from heatcut.limits import check_position

Point = tuple[float, float]
"""x and z in mm on one face of the foam."""

CLEARANCE_MM = 15.0
"""Distance kept from the block while the wire is cold or heating up."""
MIN_WALL_MM = 5.0
"""Foam that must remain around the shape, so that the wire does not break out."""
FIRST_CUT_LINE = 9
"""Line of the program with the first cut, counted from 1."""
_CIRCLE_SEGMENTS = 120
_AIRFOIL_POINTS_PER_SIDE = 60


class JobError(ValueError):
    """The job cannot be cut as described. The message is written for the user."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


Size = Annotated[float, Field(gt=0, le=5000)]


class Rectangle(_Model):
    kind: Literal["rectangle"] = "rectangle"
    length: Size
    height: Size


class Circle(_Model):
    kind: Literal["circle"] = "circle"
    diameter: Size


class Wing(_Model):
    """A straight tapered panel. The trailing edge faces low x."""

    kind: Literal["wing"] = "wing"
    airfoil: Annotated[str, Field(pattern=r"^\d{4}$")] = "0012"
    """NACA four-digit code."""
    left_chord: Size
    right_chord: Size
    sweep: Annotated[float, Field(ge=-2000, le=2000)] = 0
    """How far the right leading edge lies behind the left one, in mm towards low x."""


Shape = Annotated[Rectangle | Circle | Wing, Field(discriminator="kind")]


class Block(_Model):
    """The foam block. It lies on the table, centred along the wire."""

    x: Annotated[float, Field(ge=0, le=5000)]
    """Where the block begins, as distance from the zero of the horizontal travel."""
    length: Size
    """Along the horizontal travel."""
    height: Size
    width: Size
    """Along the wire."""


class JobSpec(_Model):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    shape: Shape
    block: Block
    speed: Annotated[float, Field(gt=0, le=100)]
    """Cutting speed in mm/s, on the foam face where the wire moves faster."""
    power: Annotated[float, Field(gt=0, le=10000)]
    """Wire power in W."""


class Description(Protocol):
    """What a job was made from: a `JobSpec`, or the request to the slicer."""

    @property
    def name(self) -> str: ...
    @property
    def power(self) -> float: ...
    @property
    def block(self) -> Block | None: ...


@dataclass(frozen=True, slots=True)
class CutMove:
    target: AxisPosition
    duration: float
    """Seconds."""
    power: float | None = None
    """W, if it differs from the power of the job."""


@dataclass(frozen=True, slots=True)
class Job:
    spec: Description
    left_face: tuple[Point, ...]
    right_face: tuple[Point, ...]
    """Path of the hot wire on the two foam faces. It starts and ends just before the block."""
    start: AxisPosition
    cuts: tuple[CutMove, ...]
    safe_z: float
    heat_time: float
    program: str | None = None
    """What the user made of the program, already checked. None builds it from the cuts."""
    lines: tuple[int, ...] = ()
    """The line of `program` for each cut, counted from 1."""
    turned_block: Block | None = None
    """The block as it lies on the table, if it is turned for this cut."""

    @property
    def block(self) -> Block:
        if self.turned_block:
            return self.turned_block
        assert self.spec.block, "a job always has its block filled in"
        return self.spec.block

    @property
    def cutting_time(self) -> float:
        return self.heat_time + sum(cut.duration for cut in self.cuts)

    def time_cut(self, line: int, position: AxisPosition) -> float:
        """Seconds of cutting done, when the program is at `line` and the wire at `position`."""
        done = bisect_left(self.lines, line) if self.program else line - FIRST_CUT_LINE
        if done < 0:
            return 0.0
        if done >= len(self.cuts):
            return sum(cut.duration for cut in self.cuts)
        cut = self.cuts[done]
        if self.program and self.lines[done] != line:
            return sum(c.duration for c in self.cuts[:done])
        before = self.cuts[done - 1].target if done else self.start
        axis = max(Axis, key=lambda a: abs(cut.target[a] - before[a]))
        way = cut.target[axis] - before[axis]
        part = (position[axis] - before[axis]) / way if way else 0.0  # it may also just wait
        return sum(c.duration for c in self.cuts[:done]) + cut.duration * min(1.0, max(0.0, part))


def max_wire_power(config: MachineConfig) -> float:
    """Highest power in W that the supply can deliver into the wire."""
    resistance = config.wire.resistance.value
    return min(
        config.heater.max_power.value,
        config.heater.max_voltage.value**2 / resistance,
        config.heater.max_current.value**2 * resistance,
    )


def _rectangle(shape: Rectangle) -> list[Point]:
    x, z = shape.length / 2, shape.height / 2
    return [(-x, 0), (-x, z), (x, z), (x, -z), (-x, -z), (-x, 0)]


def _circle(shape: Circle) -> list[Point]:
    radius = shape.diameter / 2
    points = []
    for i in range(_CIRCLE_SEGMENTS + 1):
        angle = 2 * math.pi * i / _CIRCLE_SEGMENTS
        points.append((-radius * math.cos(angle), radius * math.sin(angle)))
    points[-1] = points[0]
    return points


def naca4(code: str) -> list[Point]:
    """Outline of unit chord: trailing edge at x = 0, over the top to the nose at x = 1, back."""
    camber, camber_at, thickness = int(code[0]) / 100, int(code[1]) / 10, int(code[2:]) / 100
    if thickness == 0:
        raise JobError("The airfoil has no thickness: the last two digits must not be 00.")
    if (camber == 0) != (camber_at == 0):
        raise JobError("The first two digits of the airfoil must both be zero or both not zero.")

    def surface(c: float, side: int) -> Point:
        """c is the chord fraction from the nose. The closed trailing edge form is used."""
        half = (
            5
            * thickness
            * (0.2969 * math.sqrt(c) - 0.1260 * c - 0.3516 * c**2 + 0.2843 * c**3 - 0.1036 * c**4)
        )
        if camber == 0:
            line, slope = 0.0, 0.0
        elif c < camber_at:
            line = camber / camber_at**2 * (2 * camber_at * c - c**2)
            slope = 2 * camber / camber_at**2 * (camber_at - c)
        else:
            behind = (1 - camber_at) ** 2
            line = camber / behind * (1 - 2 * camber_at + 2 * camber_at * c - c**2)
            slope = 2 * camber / behind * (camber_at - c)
        angle = math.atan(slope)
        return 1 - (c - side * half * math.sin(angle)), line + side * half * math.cos(angle)

    n = _AIRFOIL_POINTS_PER_SIDE
    spacing = [(1 + math.cos(math.pi * i / n)) / 2 for i in range(n + 1)]
    upper = [surface(c, 1) for c in spacing]
    lower = [surface(c, -1) for c in reversed(spacing)]
    upper[0] = lower[-1] = (0.0, 0.0)
    return upper + lower[1:]


def _faces(shape: Rectangle | Circle | Wing) -> tuple[list[Point], list[Point]]:
    """Outlines on the left and right foam face, with matching points, around any origin."""
    if isinstance(shape, Wing):
        outline = naca4(shape.airfoil)
        # The nose is the reference for sweep; a swept right side moves towards low x.
        left = [((x - 1) * shape.left_chord, z * shape.left_chord) for x, z in outline]
        right = [
            ((x - 1) * shape.right_chord - shape.sweep, z * shape.right_chord) for x, z in outline
        ]
        return left, right
    outline = _rectangle(shape) if isinstance(shape, Rectangle) else _circle(shape)
    return outline, list(outline)


def _place(spec: JobSpec) -> tuple[list[Point], list[Point]]:
    """Centre the shape in the block and check that it fits."""
    left, right = _faces(spec.shape)
    xs, zs = zip(*left, *right, strict=True)
    block = spec.block
    room_x = block.length - 2 * MIN_WALL_MM
    room_z = block.height - 2 * MIN_WALL_MM
    size_x, size_z = max(xs) - min(xs), max(zs) - min(zs)
    if size_x > room_x + 1e-9:
        raise JobError(
            f"The shape is {size_x:.0f} mm long. "
            f"This block has room for {max(room_x, 0):.0f} mm, with {MIN_WALL_MM:g} mm left around."
        )
    if size_z > room_z + 1e-9:
        raise JobError(
            f"The shape is {size_z:.0f} mm high. "
            f"This block has room for {max(room_z, 0):.0f} mm, with {MIN_WALL_MM:g} mm left around."
        )
    dx = block.x + block.length / 2 - (max(xs) + min(xs)) / 2
    dz = block.height / 2 - (max(zs) + min(zs)) / 2
    return [(x + dx, z + dz) for x, z in left], [(x + dx, z + dz) for x, z in right]


def _holders(config: MachineConfig, width: float, left: Point, right: Point) -> AxisPosition:
    """Continue the wire from the foam faces to the two holders."""
    beyond = (config.wire.span.value - width) / 2 / width
    return AxisPosition(
        left_x=left[0] - (right[0] - left[0]) * beyond,
        left_z=left[1] - (right[1] - left[1]) * beyond,
        right_x=right[0] + (right[0] - left[0]) * beyond,
        right_z=right[1] + (right[1] - left[1]) * beyond,
    )


def _duration(
    config: MachineConfig,
    speed: float,
    faces: tuple[Point, Point, Point, Point],
    before: AxisPosition,
    after: AxisPosition,
) -> float:
    """Time for one cut: the faster foam face moves at `speed`, unless an axis is too slow."""
    left_from, left_to, right_from, right_to = faces
    wanted = max(math.dist(left_from, left_to), math.dist(right_from, right_to)) / speed
    possible = max(abs(after[a] - before[a]) / config.axis(a).max_speed.value for a in Axis)
    return max(wanted, possible)


def plan_job(spec: JobSpec, config: MachineConfig) -> Job:
    """Turn the description into a checked path. Raises `JobError` if it cannot be cut."""
    block = spec.block
    if block.width > config.wire.cutting_length.value:
        raise JobError(
            f"The block is {block.width:.0f} mm wide. "
            f"The wire can cut up to {config.wire.cutting_length.value:.0f} mm."
        )
    if block.x < CLEARANCE_MM + config.horizontal.min_position.value:
        raise JobError(f"The block must start at least {CLEARANCE_MM:g} mm from the zero position.")
    if block.x + block.length > config.horizontal.max_position.value:
        raise JobError(
            f"The block ends at {block.x + block.length:.0f} mm. "
            f"The towers travel to {config.horizontal.max_position.value:.0f} mm."
        )
    safe_z = block.height + CLEARANCE_MM
    if safe_z > config.vertical.max_position.value:
        raise JobError(
            f"The block is too high. The wire must pass {CLEARANCE_MM:g} mm above it, "
            f"so it can be up to {config.vertical.max_position.value - CLEARANCE_MM:.0f} mm high."
        )
    limit = max_wire_power(config)
    if spec.power > limit:
        raise JobError(f"{spec.power:g} W is too much. The wire supply allows {limit:.0f} W.")

    left, right = _place(spec)
    # Enter and leave along the same cut, so the shape is the only other cut in the block.
    entry_x = block.x - CLEARANCE_MM
    left = [(entry_x, left[0][1]), *left, (entry_x, left[-1][1])]
    right = [(entry_x, right[0][1]), *right, (entry_x, right[-1][1])]

    holders = [_holders(config, block.width, a, b) for a, b in zip(left, right, strict=True)]
    for position in holders:
        if violations := check_position(config, position):
            raise JobError(f"The machine cannot reach this shape: {violations[0].message}.")

    cuts = []
    for i in range(1, len(holders)):
        faces = (left[i - 1], left[i], right[i - 1], right[i])
        duration = _duration(config, spec.speed, faces, holders[i - 1], holders[i])
        if duration > 0:
            cuts.append(CutMove(holders[i], duration))
    return Job(
        spec=spec,
        left_face=tuple(left),
        right_face=tuple(right),
        start=holders[0],
        cuts=tuple(cuts),
        safe_z=safe_z,
        heat_time=config.heater.reheat_time.value,
    )


def blocked_approach(job: Job, position: AxisPosition) -> str | None:
    """Why the job cannot start from here: lifting the cold wire would hit the block."""
    block = job.block
    above = min(position.left_z, position.right_z) >= block.height
    low, high = sorted((position.left_x, position.right_x))
    clear = high <= block.x or low >= block.x + block.length
    if above or clear:
        return None
    return "The wire is in the area of the block. Move it above or beside the block first."


def words(config: MachineConfig, position: AxisPosition, axes: Sequence[Axis]) -> str:
    return " ".join(f"{config.gcode_letters[a]}{position[a]:.4f}" for a in axes)


def build_program(job: Job, config: MachineConfig) -> Program:
    """Write the program for the controller.

    Cuts use inverse-time feed (G93: F is one divided by the minutes the move takes), because
    the meaning of a plain feed with four moving axes differs between controllers.
    """
    if job.program:
        return Program(name=job.spec.name, gcode=job.program)
    horizontal = [a for a in Axis if a.is_horizontal]
    vertical = [a for a in Axis if not a.is_horizontal]
    lift = AxisPosition(job.start.left_x, job.safe_z, job.start.right_x, job.safe_z)
    lines = [
        "G21 G90 G94",
        "M5",
        f"G0 {words(config, lift, vertical)}",
        f"G0 {words(config, lift, horizontal)}",
        f"G0 {words(config, job.start, vertical)}",
        f"M3 S{job.spec.power:.1f}",
        f"G4 P{job.heat_time:g}",
        "G93",
    ]
    assert len(lines) == FIRST_CUT_LINE - 1
    power = f"{job.spec.power:.1f}"
    for cut in job.cuts:
        line = f"G1 {words(config, cut.target, list(Axis))} F{60 / cut.duration:.5f}"
        wanted = f"{job.spec.power if cut.power is None else cut.power:.1f}"
        if wanted != power:
            line += f" S{wanted}"
            power = wanted
        lines.append(line)
    lines += ["G94", "M5", f"G0 {words(config, lift, vertical)}", "M2"]
    return Program(name=job.spec.name, gcode="\n".join(lines) + "\n")
