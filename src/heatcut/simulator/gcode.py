"""Reads G-code jobs and jog commands into straight four-axis moves.

Everything is checked here, before any motion: syntax, limits, heater power, hot dwells.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.limits import check_position
from heatcut.simulator.errors import CommandError, ErrorCode

CONTROLLER_LETTERS = "XYZA"
"""Axis order of the controller, used in status reports and bit masks."""


@dataclass(frozen=True, slots=True)
class Move:
    line: int
    start: AxisPosition
    end: AxisPosition
    speed: float | None
    """Speed along the four-axis path in mm/s. None means as fast as the axes allow."""
    power: float
    """Heater power in W during the move."""


@dataclass(frozen=True, slots=True)
class Dwell:
    line: int
    duration: float


@dataclass(frozen=True, slots=True)
class SetHeater:
    line: int
    power: float


Item = Move | Dwell | SetHeater

_COMMENT = re.compile(r"\([^()]*\)|;.*$")
_WORD = re.compile(r"([A-Z])\s*([+-]?(?:\d+\.?\d*|\.\d+))\s*")
_MOTION_CODES = {0.0, 1.0}
_G_CODES = {0.0, 1.0, 4.0, 21.0, 90.0, 91.0, 92.0, 92.1, 93.0, 94.0}
_M_CODES = {2.0, 3.0, 5.0, 30.0}
_G_GROUPS = ({0.0, 1.0, 4.0, 92.0, 92.1}, {90.0, 91.0}, {93.0, 94.0})


def split_words(text: str, line: int | None = None) -> list[tuple[str, float]]:
    text = _COMMENT.sub("", text).strip().upper()
    words = []
    position = 0
    while position < len(text):
        match = _WORD.match(text, position)
        if match is None:
            raise CommandError(ErrorCode.MALFORMED, f"cannot read '{text[position:]}'", line)
        words.append((match[1], float(match[2])))
        position = match.end()
    return words


def path_length(start: AxisPosition, end: AxisPosition) -> float:
    return math.hypot(*(end[axis] - start[axis] for axis in Axis))


def check_target(config: MachineConfig, target: AxisPosition, line: int | None = None) -> None:
    violations = check_position(config, target)
    if violations:
        text = "; ".join(violation.message for violation in violations)
        raise CommandError(ErrorCode.OUT_OF_LIMITS, text, line)


def check_power(config: MachineConfig, power: float, line: int | None = None) -> None:
    limit = config.heater.max_power.value
    if not 0 <= power <= limit:
        raise CommandError(
            ErrorCode.OUT_OF_RANGE, f"heater power {power:g} W is not within 0 to {limit:g} W", line
        )


def letters_to_axes(config: MachineConfig) -> dict[str, Axis]:
    mapping = {letter: axis for axis, letter in config.gcode_letters.items()}
    if set(mapping) != set(CONTROLLER_LETTERS):
        raise ValueError(f"the controller needs the axis letters {', '.join(CONTROLLER_LETTERS)}")
    return mapping


class _Reader:
    """Modal state while reading one job."""

    def __init__(self, config: MachineConfig, start: AxisPosition) -> None:
        self.config = config
        self.axes = letters_to_axes(config)
        self.position = {axis: start[axis] for axis in Axis}
        self.offset = dict.fromkeys(Axis, 0.0)
        self.motion = 0.0
        self.relative = False
        self.inverse_time = False
        self.feed: float | None = None
        self.power_word = 0.0
        self.heater_on = False
        self.power = 0.0
        self.has_cut = False
        self.items: list[Item] = []

    def read_line(self, text: str, line: int) -> bool:
        """Read one line. Returns False once the program has ended."""
        if text.strip() == "%":
            return True
        g_codes: list[float] = []
        m_codes: list[float] = []
        values: dict[str, float] = {}
        for letter, value in split_words(text, line):
            if letter == "G":
                if value not in _G_CODES:
                    raise CommandError(
                        ErrorCode.UNSUPPORTED_GCODE, f"G{value:g} is not supported", line
                    )
                g_codes.append(value)
            elif letter == "M":
                if value not in _M_CODES:
                    raise CommandError(
                        ErrorCode.UNSUPPORTED_GCODE, f"M{value:g} is not supported", line
                    )
                m_codes.append(value)
            elif letter in self.axes or letter in "FSPN":
                if letter in values:
                    raise CommandError(ErrorCode.MALFORMED, f"{letter} given twice", line)
                values[letter] = value
            else:
                raise CommandError(ErrorCode.UNSUPPORTED_GCODE, f"unknown word {letter}", line)
        if len(m_codes) > 1 or any(len(group & set(g_codes)) > 1 for group in _G_GROUPS):
            raise CommandError(ErrorCode.MALFORMED, "codes contradict each other", line)

        self._modes(g_codes, values)
        if "S" in values:
            check_power(self.config, values["S"], line)
            self.power_word = values["S"]
        targets = {self.axes[key]: value for key, value in values.items() if key in self.axes}
        m_code = m_codes[0] if m_codes else None
        if m_code is not None and targets:
            raise CommandError(ErrorCode.MALFORMED, "M codes need a line of their own", line)
        if "P" in values and 4.0 not in g_codes:
            raise CommandError(ErrorCode.MALFORMED, "P is only allowed with G4", line)

        if m_code in (2.0, 30.0):
            return False
        if m_code in (3.0, 5.0):
            self.heater_on = m_code == 3.0
            self.power = self.power_word if self.heater_on else 0.0
            self.items.append(SetHeater(line, self.power))
        elif self.heater_on:
            self.power = self.power_word

        if 4.0 in g_codes:
            self._dwell(values, targets, line)
        elif 92.0 in g_codes:
            if not targets:
                raise CommandError(ErrorCode.MALFORMED, "G92 needs an axis", line)
            for axis, value in targets.items():
                self.offset[axis] = self.position[axis] - value
        elif 92.1 in g_codes:
            if targets:
                raise CommandError(ErrorCode.MALFORMED, "G92.1 takes no axes", line)
            self.offset = dict.fromkeys(Axis, 0.0)
        elif targets:
            self._move(targets, values.get("F"), line)
        elif "S" in values and self.heater_on and m_code is None:
            self.items.append(SetHeater(line, self.power))
        return True

    def _modes(self, g_codes: list[float], values: dict[str, float]) -> None:
        for code in g_codes:
            if code in _MOTION_CODES:
                self.motion = code
            elif code in (90.0, 91.0):
                self.relative = code == 91.0
            elif code in (93.0, 94.0):
                if self.inverse_time != (code == 93.0):
                    self.feed = None
                self.inverse_time = code == 93.0
        if not self.inverse_time and "F" in values:
            self.feed = values["F"]

    def _dwell(self, values: dict[str, float], targets: dict[Axis, float], line: int) -> None:
        duration = values.get("P")
        if duration is None or targets:
            raise CommandError(ErrorCode.MALFORMED, "G4 needs P and no axes", line)
        if duration < 0:
            raise CommandError(ErrorCode.OUT_OF_RANGE, "G4 needs a positive time", line)
        limit = self.config.heater.max_stationary_hot.value
        if self.power > 0 and self.has_cut and duration > limit:
            raise CommandError(
                ErrorCode.OUT_OF_RANGE,
                f"the hot wire would stand still for {duration:g} s, at most {limit:g} s allowed",
                line,
            )
        self.items.append(Dwell(line, duration))

    def _move(self, targets: dict[Axis, float], feed_word: float | None, line: int) -> None:
        start = AxisPosition(**{axis.value: self.position[axis] for axis in Axis})
        for axis, value in targets.items():
            base = self.position[axis] if self.relative else self.offset[axis]
            self.position[axis] = base + value
        end = AxisPosition(**{axis.value: self.position[axis] for axis in Axis})
        check_target(self.config, end, line)
        length = path_length(start, end)

        speed = None
        if self.motion == 1.0:
            feed = feed_word if self.inverse_time else self.feed
            if feed is None:
                raise CommandError(ErrorCode.FEED_MISSING, "G1 needs a feed (F)", line)
            if feed <= 0:
                raise CommandError(ErrorCode.OUT_OF_RANGE, "the feed must be above 0", line)
            speed = (length * feed if self.inverse_time else feed) / 60
            self.has_cut = True
        if length > 1e-9:
            self.items.append(Move(line, start, end, speed, self.power))


def read_program(config: MachineConfig, gcode: str, start: AxisPosition) -> list[Item]:
    """Read and check a whole job that starts at `start`."""
    reader = _Reader(config, start)
    for number, text in enumerate(gcode.splitlines(), start=1):
        if not reader.read_line(text, number):
            break
    return reader.items


def read_jog(
    config: MachineConfig, text: str, start: AxisPosition, homed: bool = True
) -> Move | None:
    """Read what follows `$J=`. Returns None if there is nothing to move.

    Before homing, the positions mean nothing, so limits cannot be checked. Both towers must then
    move together, which cannot stretch the wire.
    """
    axes = letters_to_axes(config)
    relative = False
    feed = None
    target = {axis: start[axis] for axis in Axis}
    distances: dict[Axis, float] = {}
    for letter, value in split_words(text):
        if letter == "G" and value in (21.0, 90.0, 91.0):
            relative = value == 91.0 or (relative and value == 21.0)
        elif letter == "F":
            feed = value
        elif letter in axes and axes[letter] not in distances:
            distances[axes[letter]] = value
        else:
            raise CommandError(ErrorCode.MALFORMED, f"{letter}{value:g} is not allowed in a jog")
    if feed is None:
        raise CommandError(ErrorCode.FEED_MISSING, "a jog needs a feed (F)")
    if feed <= 0:
        raise CommandError(ErrorCode.OUT_OF_RANGE, "the feed must be above 0")
    for axis, value in distances.items():
        target[axis] = value + (start[axis] if relative else 0.0)
    end = AxisPosition(**{axis.value: target[axis] for axis in Axis})
    if homed:
        check_target(config, end)
    elif (
        not relative
        or abs(distances.get(Axis.LEFT_X, 0) - distances.get(Axis.RIGHT_X, 0)) > 1e-9
        or abs(distances.get(Axis.LEFT_Z, 0) - distances.get(Axis.RIGHT_Z, 0)) > 1e-9
    ):
        raise CommandError(ErrorCode.HOMING_REQUIRED, "home the machine first")
    if path_length(start, end) <= 1e-9:
        return None
    return Move(0, start, end, feed / 60, 0.0)
