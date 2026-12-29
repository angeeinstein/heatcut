"""Settings a grblHAL board with HeatCut's plugin needs, from the machine's values.

`python -m heatcut.backend.board` prints them. With `--device` it stores them on the board.
Close HeatCut first: only one program can use the port.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import serial

from heatcut.axes import Axis
from heatcut.backend.grblhal import AXIS_ORDER, PROTOCOL
from heatcut.config import MachineConfig, load_machine_config

JUNCTION_DEVIATION = 0.01
"""mm, as in the simulator."""
WIRE_PWM_HZ = 1000
"""Slow enough for the simple input stages of ready-made MOSFET modules."""

_HOMING_FLAGS = 1 | 4 | 8 | 512
"""On, required before the first move, the switches are at 0, each axis has its own speeds."""


class BoardError(Exception):
    """The board cannot be set up. The message is for the user."""


def board_settings(config: MachineConfig, shunt_milliohm: float = 0.0) -> dict[int, str]:
    """The `$` settings, by number, in the order they have to be sent."""
    axes = {letter: axis for axis, letter in config.gcode_letters.items()}
    for axis in Axis:
        limits = config.axis(axis)
        if limits.min_position.value != 0 or limits.home_position.value != 0:
            raise BoardError("The plugin needs home switches and travel that start at 0.")

    wanted: dict[int, float] = {
        1: 255,  # the motors hold all the time, or the towers could sink
        11: JUNCTION_DEVIATION,
        22: _HOMING_FLAGS,
        # One distance for all axes. The larger one releases every switch.
        27: max(config.axis(axis).homing_backoff.value for axis in Axis),
        30: 1000,  # the wire's output is set in thousandths
        31: 0,
        33: WIRE_PWM_HZ,
        34: 0,
        35: 0,
        36: 100,
        376: 0,  # A is a straight axis like the others
        394: 0,  # no waiting when the wire is switched on and off
        539: 0,
        450: config.heater.link_timeout.value,
        451: config.heater.reheat_time.value,
        452: config.heater.max_power.value,
        453: config.heater.max_stationary_hot.value,
        454: config.heater.pause_power_fraction.value * 100,
        455: config.wire.span.value,
        456: config.wire.max_extension.value,
        457: config.wire.resistance.value,
        458: config.heater.max_voltage.value,
        459: shunt_milliohm,
    }
    for index, letter in enumerate(AXIS_ORDER):
        limits = config.axis(axes[letter])
        wanted[100 + index] = limits.steps_per_mm.value
        wanted[110 + index] = limits.max_speed.value * 60
        wanted[120 + index] = limits.acceleration.value
        wanted[130 + index] = limits.max_position.value
        wanted[180 + index] = limits.homing_latch_speed.value * 60
        wanted[190 + index] = limits.homing_speed.value * 60
    return {number: f"{value:.4f}".rstrip("0").rstrip(".") for number, value in wanted.items()}


class _Board:
    def __init__(self, device: str) -> None:
        # Not the URL's own error, which speaks about files and sockets
        try:
            self._port = serial.serial_for_url(device, baudrate=115200, timeout=0.2)
        except (OSError, ValueError) as error:
            raise BoardError(f"Cannot open {device}: {error}") from error

    def close(self) -> None:
        self._port.close()

    def ask(self, line: str) -> list[str]:
        """Send a line and return what comes before its `ok`."""
        self._port.write(f"{line}\n".encode("ascii"))
        answer: list[str] = []
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            text = self._port.readline().decode("ascii", "replace").strip()
            if text == "ok":
                return answer
            if text.startswith("error:"):
                raise BoardError(f"The board refused {line}: {text} {' '.join(answer[-1:])}")
            if text:
                answer.append(text)
        raise BoardError(f"No answer to {line}.")

    def settle(self) -> None:
        """Get rid of a half line and of everything the board said before."""
        self._port.write(b"$\n")
        quiet = time.monotonic() + 0.5
        while time.monotonic() < quiet:
            self._port.read(4096)


def write_settings(device: str, wanted: dict[int, str]) -> list[str]:
    """Store the settings on the board and check them. Returns a line for each change."""
    board = _Board(device)
    try:
        board.settle()
        if PROTOCOL not in board.ask("$I"):
            raise BoardError("This board has no HeatCut plugin, or another version of it.")
        before = _stored(board)
        missing = [number for number in wanted if number not in before]
        if missing:
            names = ", ".join(f"${number}" for number in missing)
            raise BoardError(f"The board does not know {names}. Is it built with four axes?")
        changes = []
        for number, value in wanted.items():
            if float(before[number]) != float(value):
                board.ask(f"${number}={value}")
                changes.append(f"${number}: {before[number]} -> {value}")
        after = _stored(board)
        for number, value in wanted.items():
            if abs(float(after[number]) - float(value)) > 0.001:
                raise BoardError(f"${number} is {after[number]} on the board instead of {value}.")
        return changes
    finally:
        board.close()


def _stored(board: _Board) -> dict[int, str]:
    lines = (line[1:].split("=", 1) for line in board.ask("$$") if line.startswith("$"))
    return {int(number): value for number, value in lines}


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m heatcut.backend.board",
        description="Settings for a grblHAL board with HeatCut's plugin.",
    )
    parser.add_argument("--device", help="store them on this board, for example /dev/ttyACM0")
    parser.add_argument("--config", type=Path, help="another machine.toml")
    parser.add_argument("--values", type=Path, help="the changes made in HeatCut's settings")
    parser.add_argument(
        "--shunt", type=float, default=0.0, metavar="MILLIOHM", help="of an INA228 current sensor"
    )
    arguments = parser.parse_args()
    try:
        config = load_machine_config(arguments.config, arguments.values)
        wanted = board_settings(config, arguments.shunt)
        if arguments.device:
            changes = write_settings(arguments.device, wanted)
            print("\n".join(changes) or "Everything was already right.")
        else:
            print("\n".join(f"${number}={value}" for number, value in wanted.items()))
    except BoardError as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
