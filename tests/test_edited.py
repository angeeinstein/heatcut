from pathlib import Path

import pytest

from heatcut.config import MachineConfig
from heatcut.edited import ProgramError, read_program, with_program
from heatcut.jobs import Block, Circle, Job, build_program
from heatcut.simulator.gcode import read_program as simulate
from heatcut.slicer import SliceRequest, to_job
from heatcut.slicer.engine import slice_part
from heatcut.slicer.models import Cutting

BLOCK = Block(x=300, length=200, height=80, width=600)
START = "G0 Z95 Y95\nG0 X285 A285\nG0 Z40 Y40\nM3 S33\nG4 P3\n"


def request() -> SliceRequest:
    cutting = Cutting(speed=2.5, power=33, kerf=1, power_follows_speed=0.5)
    return SliceRequest(name="Disc", shape=Circle(diameter=50), block=BLOCK, cutting=cutting)


def test_reads_what_the_slicer_wrote(machine: MachineConfig) -> None:
    sliced = slice_part(request(), machine, Path())
    job = to_job(request(), sliced)
    gcode = build_program(job, machine).gcode
    result = with_program(machine, sliced, gcode)
    assert result.ok
    assert result.cutting_time == pytest.approx(sliced.cutting_time, abs=0.1)
    assert result.times == pytest.approx(sliced.times, abs=0.05)
    for a, b in zip(result.holders, sliced.holders, strict=True):
        assert a == pytest.approx(b, abs=1e-3)


def test_program_for_the_controller_and_progress(machine: MachineConfig) -> None:
    edited = (
        START + "G91 G94 ; relative\nG1 X50 A50 F300\nG4 P2\nX10 A10 S20 (slower)\n"
        "G1 X-60 A-60\nM5\nG90 G0 Z95 Y95\n"
    )
    program = read_program(machine, BLOCK, edited)
    assert [cut.power for cut in program.cuts] == [33, 33, 20, 20]
    # F is the speed along all four axes together.
    assert program.cuts[0].duration == pytest.approx(50 * 2**0.5 / 5)
    assert program.cuts[-1].target.left_x == 285
    items = simulate(machine, program.gcode, program.start)
    assert items[-1].line <= len(program.gcode.splitlines())
    assert program.gcode.splitlines()[-2:] == ["M5", "M2"]

    job = Job(
        spec=request(),
        left_face=(),
        right_face=(),
        start=program.start,
        cuts=program.cuts,
        safe_z=95,
        heat_time=3,
        program=program.gcode,
        lines=program.lines,
    )
    first, wait, third, _ = program.lines
    assert job.time_cut(first - 1, program.start) == 0
    assert job.time_cut(wait, program.cuts[0].target) == pytest.approx(program.cuts[0].duration)
    done = program.cuts[0].duration + 2
    assert job.time_cut(third, program.cuts[1].target) == pytest.approx(done)
    total = sum(cut.duration for cut in program.cuts)
    assert job.time_cut(len(program.gcode.splitlines()), program.start) == pytest.approx(total)
    assert build_program(job, machine).gcode == program.gcode


@pytest.mark.parametrize(
    ("gcode", "message"),
    [
        ("G0 X285 A285", "Line 1: The first move must be a G0 with Z and Y"),
        ("G0 Z50 Y95", "Line 1: Lift the wire above the block"),
        ("G0 Z95 Y95\nM3 S33", "Line 2: Move both ends"),
        ("G0 Z95 Y95\nG0 X285 A900", "Line 2: towers too far apart"),
        ("G0 Z95 Y95\nG0 X350 A350\nG0 Z40 Y40", "Line 3: The cold wire would run"),
        (START + "M5\nG1 X320 A320 F100", "Line 7: The cold wire would run"),
        (START + "G0 X320 A320", "Line 6: G0 is too fast"),
        (START + "G1 X320 A320", "Line 6: G1 needs a feed"),
        (START + "G1 X320 A320 F90000", "Line 6: This is faster"),
        (START + "G1 X2320 A2320 F100", "Line 6: left_x"),
        (START + "G1 X320 A320 F100 S500", "Line 6: The power S"),
        (START + "G1 X320 A320 F100\nG4 P60", "Line 7: The hot wire may stand still"),
        (START + "G2 X320", "Line 6: G2 is not available"),
        (START + "G92 X0", "Line 6: G92 is not available"),
        (START + "HELLO", "Line 6: “HELLO” is not understood"),
        (START, "The hot wire never moves"),
        ("", "never switches the wire on"),
    ],
)
def test_refuses(machine: MachineConfig, gcode: str, message: str) -> None:
    with pytest.raises(ProgramError) as error:
        read_program(machine, BLOCK, gcode)
    assert message in str(error.value)
