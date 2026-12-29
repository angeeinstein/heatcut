"""G-code typed by the user. It is translated into the same checked commands as the buttons.

The controller itself accepts no direct motion (docs/PROTOCOL.md), and nothing typed here can
leave the travel, overstretch the wire or exceed the heater's limit.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from heatcut.axes import Axis
from heatcut.config import MachineConfig

MAX_DWELL_S = 600.0


class GcodeError(ValueError):
    """The line cannot be used. The message is written for the user."""


@dataclass(frozen=True, slots=True)
class MoveTo:
    axes: Mapping[Axis, float]
    relative: bool
    speed: float | None
    """Of the faster tower in mm/s. None means as fast as the axes allow."""


@dataclass(frozen=True, slots=True)
class Heat:
    power: float


@dataclass(frozen=True, slots=True)
class Wait:
    seconds: float


@dataclass(frozen=True, slots=True)
class Home:
    pass


Command = MoveTo | Heat | Wait | Home

_WORD = re.compile(r"([A-Z])\s*([+-]?(?:\d+\.?\d*|\.\d+))")
_ONCE = "G M".split()


@dataclass(slots=True)
class Reader:
    """Remembers G90 or G91 and the feed from one line to the next."""

    config: MachineConfig
    relative: bool = False
    speed: float = 10.0
    """For G1, in mm/s."""

    def read(self, line: str) -> Command | None:
        """Return what the line asks for, or None if it only changes a mode."""
        text = re.sub(r"\([^)]*\)|;.*", "", line).strip().upper()
        if not text:
            return None
        if text == "$H":
            return Home()
        words = _WORD.findall(text)
        if _WORD.sub("", text).strip() or not words:
            raise GcodeError(f"“{line.strip()}” is not understood.")
        codes = [(letter, float(value)) for letter, value in words if letter in _ONCE]
        values = {letter: float(value) for letter, value in words if letter not in _ONCE}
        if len(values) + len(codes) != len(words):
            raise GcodeError("A letter is given twice.")

        modes = [value for letter, value in codes if letter == "G" and value in (21, 90, 91)]
        actions = [code for code in codes if code[0] == "M" or code[1] not in (21, 90, 91)]
        if len(actions) > 1:
            raise GcodeError("Send one command per line.")
        relative = self.relative
        for mode in modes:
            relative = relative if mode == 21 else mode == 91
        command = self._command(actions[0] if actions else None, values, relative)
        self.relative = relative
        return command

    def _command(
        self, code: tuple[str, float] | None, values: dict[str, float], relative: bool
    ) -> Command | None:
        letters = {letter: axis for axis, letter in self.config.gcode_letters.items()}
        allowed: dict[tuple[str, float], set[str]] = {
            ("G", 0): {*letters, "F"},
            ("G", 1): {*letters, "F"},
            ("G", 4): {"P"},
            ("G", 28): set(),
            ("M", 3): {"S"},
            ("M", 5): set(),
        }
        if code is None:
            if values:
                raise GcodeError("Start the line with a command, such as G1.")
            return None
        name = f"{code[0]}{code[1]:g}"
        if code not in allowed:
            raise GcodeError(f"{name} is not available. Use G0, G1, G4, G28, G90, G91, M3 or M5.")
        if wrong := values.keys() - allowed[code]:
            raise GcodeError(f"{name} does not take {', '.join(sorted(wrong))}.")

        if name == "G28":
            return Home()
        if name == "M5":
            return Heat(0)
        if name == "M3":
            if values.get("S", 0) <= 0:
                raise GcodeError("Add the power in W, such as M3 S20.")
            return Heat(values["S"])
        if name == "G4":
            if not 0 < values.get("P", 0) <= MAX_DWELL_S:
                raise GcodeError(f"Add the time in seconds, up to {MAX_DWELL_S:g}, such as G4 P2.")
            return Wait(values["P"])
        if "F" in values:
            if values["F"] <= 0:
                raise GcodeError("The feed F must be above 0. It is in mm per minute.")
            if name == "G1":
                self.speed = values["F"] / 60
        axes = {letters[letter]: value for letter, value in values.items() if letter in letters}
        if not axes:
            if name == "G1" and "F" in values:
                return None
            raise GcodeError(f"Say where to go, such as {name} X300 A300.")
        return MoveTo(axes, relative, self.speed if name == "G1" else None)


def read_lines(config: MachineConfig, lines: Sequence[str]) -> list[Command]:
    """Read a quick action. Every one starts with absolute positions."""
    reader = Reader(config)
    commands = []
    for number, line in enumerate(lines, start=1):
        try:
            command = reader.read(line)
        except GcodeError as error:
            raise GcodeError(f"Line {number}: {error}") from error
        if command:
            commands.append(command)
    if not commands:
        raise GcodeError("The action does nothing yet.")
    return commands
