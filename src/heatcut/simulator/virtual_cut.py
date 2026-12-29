"""Cut a virtual foam block with a finished program, without network and faster than real time."""

from __future__ import annotations

import zlib
from dataclasses import dataclass

from shapely.geometry import Polygon

from heatcut.config import MachineConfig
from heatcut.kerf import Materials
from heatcut.simulator.controller import Controller, State
from heatcut.simulator.cutting import (
    DEFAULT_MATERIAL,
    FACES,
    Cutting,
    FoamBlock,
    Piece,
    matching_piece,
)
from heatcut.simulator.settings import SimulatorSettings

_HEARTBEAT = b"\xc0"
_STEP = 0.5


class CutFailed(Exception):
    """The program was refused or ended in an alarm."""


@dataclass(frozen=True, slots=True)
class CutResult:
    sections: dict[str, list[Polygon]]
    """Foam left on the faces `left`, `middle` and `right`; x and z in mm as on the machine."""
    pieces: list[Piece]
    duration: float
    """Machine time of the job in s."""
    largest_lag: float
    """Largest distance in mm of the wire's middle from the straight line."""
    pushed_cold: bool

    def piece_like(self, face: str, target: Polygon) -> Polygon | None:
        """The piece that was cut free on this face and resembles the target."""
        return matching_piece(self.sections[face], target)


def cut_program(
    gcode: str,
    config: MachineConfig,
    block: FoamBlock,
    *,
    kerf: float | None = None,
    material: str = DEFAULT_MATERIAL,
    materials: Materials | None = None,
) -> CutResult:
    """Home a perfect virtual machine and run the program on a fresh block.

    With `kerf` in mm the cut is ideal: a straight wire and a slot of that width. Without it the
    uncalibrated wire physics applies.
    """
    settings = SimulatorSettings(switch_noise=0, start_misalignment=0)
    controller = Controller(config, settings)
    if materials:
        controller.cutting = Cutting(config, materials)
    cutting = controller.cutting
    cutting.kerf = kerf

    def command(line: str) -> None:
        controller.receive(line.encode() + b"\n")

    def run_until_idle() -> None:
        lag = 0.0
        while controller.state not in (State.IDLE, State.ALARM):
            controller.receive(_HEARTBEAT)
            controller.advance(_STEP)
            lag = max(lag, sum(part**2 for part in cutting.bow) ** 0.5)
        messages = controller.take_output()
        if controller.state is State.ALARM:
            raise CutFailed("; ".join(m for m in messages if m.startswith("[MSG:Err")))
        lags.append(lag)

    lags: list[float] = []
    command("$H")
    run_until_idle()
    cutting.place(block, material)
    lines = gcode.rstrip("\n").split("\n")
    check = zlib.crc32("".join(f"{line}\n" for line in lines).encode())
    command(f"$HCU=job,{len(lines)},{check:08x}")
    for line in lines:
        command(line)
    controller.receive(_HEARTBEAT)
    command("$F=job")
    messages = controller.take_output()
    if messages[-1] != "ok":
        raise CutFailed(" ".join(messages[-2:]))
    start = controller.time
    run_until_idle()
    return CutResult(
        sections=dict(zip(FACES, cutting.cross_sections(), strict=True)),
        pieces=cutting.pieces(),
        duration=controller.time - start,
        largest_lag=lags[-1],
        pushed_cold=cutting.pushed_cold,
    )
