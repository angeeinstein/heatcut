"""Programs that the user edited.

They get the same guarantees as the ones HeatCut makes: every position is within the travel and
the wire's stretch, the power within the supply, a cold wire never runs into the foam, and a hot
one does not stand still in it. What the controller receives is written again from what was read,
so it cannot understand a line differently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Annotated

import numpy as np
from pydantic import Field
from shapely import MultiPoint, box

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.jobs import Block, CutMove, Job, max_wire_power, words
from heatcut.limits import check_position
from heatcut.slicer.models import Check, SliceRequest, SliceResult

MAX_PROGRAM_LENGTH = 1_000_000
MAX_PREHEAT_S = 60.0
_STEPS = 20
"""Pieces a cold move is split into to see whether it touches the foam."""
_FEED_TOLERANCE = 1.01
"""Written feeds are rounded."""
_KEPT_CHECKS = {"block", "width", "travel", "height"}
"""About the block. All others are about the path that the slicer found."""

_WORD = re.compile(r"([A-Z])\s*([+-]?(?:\d+\.?\d*|\.\d+))")
_MODES = (21.0, 90.0, 91.0, 93.0, 94.0)
_VERTICAL = {a for a in Axis if not a.is_horizontal}
_HORIZONTAL = {a for a in Axis if a.is_horizontal}


class CutRequest(SliceRequest):
    gcode: Annotated[str, Field(max_length=MAX_PROGRAM_LENGTH)] | None = None
    """The program as the user changed it. None cuts what the slicer makes of the shape."""


class ProgramError(ValueError):
    """The program cannot be used. The message is written for the user."""


@dataclass(frozen=True, slots=True)
class EditedProgram:
    gcode: str
    """For the controller, in absolute positions and inverse-time feed."""
    start: AxisPosition
    """Where the wire is switched on for the first time."""
    heat_time: float
    power: float
    cuts: tuple[CutMove, ...]
    """All moves and stops from there until the wire is switched off for the last time."""
    lines: tuple[int, ...]
    """The line of `gcode` for each of them, counted from 1."""


@dataclass(slots=True)
class _Reader:
    config: MachineConfig
    block: Block
    known: dict[Axis, float] = field(default_factory=dict)
    motion: float | None = None
    relative: bool = False
    inverse_time: bool = False
    feed: float | None = None
    power: float = 0.0
    start: AxisPosition | None = None
    first_power: float = 0.0
    heat_time: float | None = None
    cuts: list[CutMove] = field(default_factory=list)
    at: list[int] = field(default_factory=list)
    out: list[str] = field(default_factory=lambda: ["G21 G90 G93", "M5"])

    def read(self, text: str) -> bool:
        """Read one line. Returns False at the end of the program."""
        line = re.sub(r"\([^)]*\)|;.*", "", text).strip().upper()
        if not line or line == "%":
            return True
        found = _WORD.findall(line)
        if _WORD.sub("", line).strip() or not found:
            raise ProgramError(f"“{text.strip()[:40]}” is not understood.")
        letters = {letter: axis for axis, letter in self.config.gcode_letters.items()}
        g_codes: list[float] = []
        m_code: float | None = None
        values: dict[str, float] = {}
        for letter, number in found:
            value = float(number)
            if letter == "G":
                if value not in (0, 1, 4, *_MODES):
                    raise ProgramError(f"G{value:g} is not available in a cut.")
                g_codes.append(value)
            elif letter == "M":
                if value not in (2, 3, 5, 30):
                    raise ProgramError(f"M{value:g} is not available in a cut.")
                if m_code is not None:
                    raise ProgramError("Only one M command fits on a line.")
                m_code = value
            elif letter not in letters and letter not in "FSPN":
                raise ProgramError(f"{letter} has no meaning here.")
            elif letter in values:
                raise ProgramError(f"{letter} is given twice.")
            else:
                values[letter] = value
        for group in ((0, 1, 4), (90, 91), (93, 94)):
            if sum(code in group for code in g_codes) > 1:
                raise ProgramError("Two commands on this line contradict each other.")

        axes = {letters[letter]: value for letter, value in values.items() if letter in letters}
        self._modes(g_codes)
        if "F" in values and values["F"] <= 0:
            raise ProgramError("The feed F must be above 0.")
        if "F" in values and not self.inverse_time:
            self.feed = values["F"]
        if "P" in values and 4 not in g_codes:
            raise ProgramError("P belongs to G4.")
        if m_code is not None:
            if axes or 4 in g_codes:
                raise ProgramError("Give M commands a line of their own.")
            return self._m_command(m_code, values.get("S"))
        if "S" in values:
            if not self.power:
                raise ProgramError("Switch the wire on with M3 before changing its power.")
            self.power = self._checked_power(values["S"])
        if 4 in g_codes:
            if axes:
                raise ProgramError("G4 waits and cannot move.")
            self._wait(values.get("P"))
        elif axes:
            self._move(axes, values.get("F"))
        elif "S" in values:
            self.out.append(f"M3 S{self.power:.1f}")
        return True

    def _modes(self, codes: list[float]) -> None:
        for code in codes:
            if code in (0, 1):
                self.motion = code
            elif code in (90, 91):
                self.relative = code == 91
            elif code in (93, 94):
                if self.inverse_time != (code == 93):
                    self.feed = None
                self.inverse_time = code == 93

    def _checked_power(self, power: float) -> float:
        limit = max_wire_power(self.config)
        if not 0 < power <= limit:
            raise ProgramError(f"The power S must be above 0 and up to {limit:.0f} W.")
        return power

    def _m_command(self, code: float, power: float | None) -> bool:
        if code in (2, 30):
            return False
        if code == 5:
            self.power = 0
            self.out.append("M5")
            return True
        if power is None:
            raise ProgramError("Add the power in W, such as M3 S33.")
        self.power = self._checked_power(power)
        if self.start is None:
            self.start = self._position()
            self.first_power = self.power
        self.out.append(f"M3 S{self.power:.1f}")
        return True

    def _position(self) -> AxisPosition:
        if len(self.known) < len(Axis):
            raise ProgramError("Move both ends to the start of the cut before heating the wire.")
        return AxisPosition(**{a.value: self.known[a] for a in Axis})

    def _wait(self, seconds: float | None) -> None:
        if seconds is None or seconds <= 0:
            raise ProgramError("Add the time in seconds, such as G4 P2.")
        if self.power:
            here = self._position()
            limit = self.config.heater.max_stationary_hot.value
            if self.cuts or self._touches(here, here):
                if seconds > limit:
                    raise ProgramError(f"The hot wire may stand still for {limit:g} s at most.")
            elif seconds > MAX_PREHEAT_S:
                raise ProgramError(f"Heating may take {MAX_PREHEAT_S:g} s at most.")
            if self.heat_time is None and not self.cuts:
                self.heat_time = seconds
                self.out.append(f"G4 P{seconds:g}")
                return
        self.out.append(f"G4 P{seconds:g}")
        if self.start:
            self._add(self._position(), seconds)

    def _add(self, target: AxisPosition, duration: float) -> None:
        self.cuts.append(CutMove(target, duration, self.power))
        self.at.append(len(self.out))

    def _move(self, axes: dict[Axis, float], feed_word: float | None) -> None:
        if self.motion is None:
            raise ProgramError("Start the first move with G0 or G1.")
        if len(self.known) < len(Axis):
            self._approach(axes)
            return
        before = self._position()
        for axis, value in axes.items():
            self.known[axis] = value + (self.known[axis] if self.relative else 0)
        after = self._position()
        if violations := check_position(self.config, after):
            raise ProgramError(f"{violations[0].message}.")
        distance = np.array([after[a] - before[a] for a in Axis])
        if np.max(np.abs(distance)) < 1e-6:
            return
        fastest = np.array([self.config.axis(a).max_speed.value for a in Axis])
        shortest = float(np.max(np.abs(distance) / fastest))
        touches = self._touches(before, after)
        if touches and not self.power:
            raise ProgramError("The cold wire would run into the foam.")
        if self.motion == 0:
            if touches:
                raise ProgramError("G0 is too fast for the foam. Use G1 with a feed F.")
            self.out.append(f"G0 {words(self.config, after, list(Axis))}")
            duration = shortest
        else:
            feed = feed_word if self.inverse_time else self.feed
            if feed is None:
                raise ProgramError("G1 needs a feed F.")
            length = float(np.linalg.norm(distance))
            duration = 60 / feed if self.inverse_time else 60 * length / feed
            if duration * _FEED_TOLERANCE < shortest:
                most = 60 / shortest if self.inverse_time else 60 * length / shortest
                raise ProgramError(f"This is faster than the towers can move. F can be {most:.0f}.")
            duration = max(duration, shortest)
            line = f"G1 {words(self.config, after, list(Axis))} F{60 / duration:.5f}"
            self.out.append(line + (f" S{self.power:.1f}" if self.power else ""))
        if self.start:
            self._add(after, duration)

    def _approach(self, axes: dict[Axis, float]) -> None:
        """The first two moves. Nobody knows yet where the wire will be when the cut starts."""
        config, height = self.config, self.block.height
        wanted = _HORIZONTAL if self.known else _VERTICAL
        names = " and ".join(config.gcode_letters[a] for a in Axis if a in wanted)
        if self.motion != 0 or self.relative or set(axes) != wanted:
            raise ProgramError(
                f"The {'second' if self.known else 'first'} move must be a G0 with {names}, "
                + ("to go to the start." if self.known else "to lift the wire above the block.")
            )
        if not self.known and min(axes.values()) < height:
            raise ProgramError(f"Lift the wire above the block first, to {height:g} mm or more.")
        for axis, value in axes.items():
            low, high = config.axis(axis).min_position.value, config.axis(axis).max_position.value
            if not low <= value <= high:
                raise ProgramError(
                    f"{config.gcode_letters[axis]} must be between {low:g} and {high:g} mm."
                )
        self.known |= axes
        if self.known.keys() >= set(Axis) and (
            violations := check_position(config, self._position())
        ):
            raise ProgramError(f"{violations[0].message}.")
        order = [a for a in Axis if a in wanted]
        full = AxisPosition(**{a.value: self.known.get(a, 0.0) for a in Axis})
        self.out.append(f"G0 {words(config, full, order)}")

    def _touches(self, before: AxisPosition, after: AxisPosition) -> bool:
        block = self.block
        foam = box(block.x, -1.0, block.x + block.length, block.height).buffer(-1e-3)
        faces = [np.array(on_faces(self.config, block, p)) for p in (before, after)]
        way = [faces[0] + (faces[1] - faces[0]) * i / _STEPS for i in range(_STEPS + 1)]
        return any(
            MultiPoint(np.vstack([a, b])).convex_hull.intersects(foam)
            for a, b in zip(way, way[1:], strict=False)
        )


def on_faces(
    config: MachineConfig, block: Block, p: AxisPosition
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Where the wire passes the left and the right face of the foam."""
    beyond = (1 - block.width / config.wire.span.value) / 2

    def at(part: float) -> tuple[float, float]:
        x = p.left_x + (p.right_x - p.left_x) * part
        z = p.left_z + (p.right_z - p.left_z) * part
        return round(x, 5), round(z, 5)

    return at(beyond), at(1 - beyond)


def read_program(config: MachineConfig, block: Block, gcode: str) -> EditedProgram:
    reader = _Reader(config, block)
    for number, line in enumerate(gcode.splitlines(), start=1):
        try:
            if not reader.read(line):
                break
        except ProgramError as error:
            raise ProgramError(f"Line {number}: {error}") from error
    if reader.start is None:
        raise ProgramError("The program never switches the wire on with M3.")
    cuts, lines = reader.cuts, reader.at
    while cuts and not cuts[-1].power:
        cuts.pop()
        lines.pop()
    if not cuts:
        raise ProgramError("The hot wire never moves.")
    return EditedProgram(
        gcode="\n".join([*reader.out, "G94", "M5", "M2"]) + "\n",
        start=reader.start,
        heat_time=reader.heat_time or 0.0,
        power=reader.first_power,
        cuts=tuple(cuts),
        lines=tuple(lines),
    )


def with_program(config: MachineConfig, result: SliceResult, gcode: str) -> SliceResult:
    """The result of the slicer with the edited program instead of its own."""
    checks = [check for check in result.checks if check.id in _KEPT_CHECKS]
    nothing: dict[str, object] = dict.fromkeys(
        ("path_left", "path_right", "holders", "times", "powers"), ()
    )
    try:
        program = read_program(config, result.block, gcode)
    except ProgramError as error:
        checks.insert(0, Check(id="gcode", level="error", text=str(error)))
        change = {**nothing, "cutting_time": 0.0, "heat_time": 0.0, "cut_length": 0.0}
    else:
        checks.append(Check(id="gcode", level="ok", text="The edited G-code is within all limits."))
        positions = [program.start, *(cut.target for cut in program.cuts)]
        faces = [on_faces(config, result.block, p) for p in positions]
        clock = np.concatenate([[0.0], np.cumsum([cut.duration for cut in program.cuts])])
        paths = np.array(faces)
        moved = np.linalg.norm(np.diff(paths, axis=0), axis=2)
        change = {
            "path_left": tuple(left for left, _ in faces),
            "path_right": tuple(right for _, right in faces),
            "holders": tuple((p.left_x, p.left_z, p.right_x, p.right_z) for p in positions),
            "times": tuple(clock.tolist()),
            "powers": (program.power, *(cut.power for cut in program.cuts)),
            "heat_time": program.heat_time,
            "cutting_time": program.heat_time + float(clock[-1]),
            "cut_length": float(np.sum(np.max(moved, axis=1))),
        }
    return result.model_copy(
        update={**change, "checks": tuple(checks), "slits": (), "expected_deviation": None}
    )


def edited_job(request: CutRequest, result: SliceResult, config: MachineConfig) -> Job:
    """For a result without errors."""
    assert request.gcode is not None
    program = read_program(config, result.block, request.gcode)
    return Job(
        spec=request.model_copy(update={"block": result.upright_block}),
        left_face=result.path_left,
        right_face=result.path_right,
        start=program.start,
        cuts=program.cuts,
        safe_z=result.safe_z,
        heat_time=program.heat_time,
        program=program.gcode,
        lines=program.lines,
        turned_block=result.block if request.cut == "ends" else None,
    )
