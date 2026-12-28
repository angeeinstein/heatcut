import math
from typing import Any

import pytest

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.jobs import (
    JobError,
    JobSpec,
    blocked_approach,
    build_program,
    max_wire_power,
    naca4,
    plan_job,
)
from heatcut.limits import check_position


def spec(shape: dict[str, Any], **changes: Any) -> JobSpec:
    block = {"x": 300, "length": 400, "height": 100, "width": 600, **changes.pop("block", {})}
    values = {"name": "Test", "shape": shape, "block": block, "speed": 2.5, "power": 33, **changes}
    return JobSpec.model_validate(values)


WING = {"kind": "wing", "airfoil": "2412", "left_chord": 250, "right_chord": 150, "sweep": 40}
SHAPES = [
    {"kind": "rectangle", "length": 200, "height": 50},
    {"kind": "circle", "diameter": 80},
    WING,
]


@pytest.mark.parametrize("shape", SHAPES)
def test_job_stays_in_limits_and_returns_to_its_start(
    machine: MachineConfig, shape: dict[str, Any]
) -> None:
    job = plan_job(spec(shape), machine)
    for cut in job.cuts:
        assert check_position(machine, cut.target) == []
        assert cut.duration > 0
    end = job.cuts[-1].target
    for axis in Axis:
        assert end[axis] == pytest.approx(job.start[axis])
    for x, z in (*job.left_face[1:-1], *job.right_face[1:-1]):
        assert 305 - 1e-6 <= x <= 695 + 1e-6
        assert 5 - 1e-6 <= z <= 95 + 1e-6


def test_wire_passes_through_the_shape_on_both_foam_faces(machine: MachineConfig) -> None:
    job = plan_job(spec(WING), machine)
    span, width = machine.wire.span.value, job.spec.block.width
    near = (span - width) / 2 / span
    holders = [job.start, *(cut.target for cut in job.cuts)]
    # Moves of zero length are left out, so compare the ends and the longest list of matches.
    faces = list(zip(job.left_face, job.right_face, strict=True))
    index = 0
    for holder in holders:
        left = (
            holder.left_x + near * (holder.right_x - holder.left_x),
            holder.left_z + near * (holder.right_z - holder.left_z),
        )
        right = (
            holder.right_x - near * (holder.right_x - holder.left_x),
            holder.right_z - near * (holder.right_z - holder.left_z),
        )
        while math.dist(left, faces[index][0]) > 1e-6 or math.dist(right, faces[index][1]) > 1e-6:
            index += 1  # fails with an IndexError if the wire is anywhere else
    assert index == len(faces) - 1


def test_faster_foam_face_moves_at_the_cutting_speed(machine: MachineConfig) -> None:
    job = plan_job(spec(WING), machine)
    path = sum(
        max(
            math.dist(job.left_face[i - 1], job.left_face[i]),
            math.dist(job.right_face[i - 1], job.right_face[i]),
        )
        for i in range(1, len(job.left_face))
    )
    assert sum(cut.duration for cut in job.cuts) == pytest.approx(path / 2.5)


def test_airfoil_matches_published_naca_values() -> None:
    # NACA 0012: half thickness 6.002 % at 30 % chord. x runs from the trailing edge here.
    upper = naca4("0012")[:61]
    assert max(z for _, z in upper) == pytest.approx(0.0600, abs=1e-4)
    x_at_max = max(upper, key=lambda p: p[1])[0]
    assert 1 - x_at_max == pytest.approx(0.30, abs=0.03)
    # NACA 2412: highest point 7.88 %, lowest -4.23 % of the chord.
    cambered = naca4("2412")
    assert max(z for _, z in cambered) == pytest.approx(0.0788, abs=5e-4)
    assert min(z for _, z in cambered) == pytest.approx(-0.0423, abs=5e-4)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"shape": {"kind": "circle", "diameter": 95}}, "95 mm high"),
        ({"shape": {"kind": "rectangle", "length": 395, "height": 20}}, "395 mm long"),
        ({"block": {"width": 1050}}, "1000 mm"),
        ({"block": {"x": 5}}, "at least"),
        ({"block": {"x": 1700}}, "ends at"),
        ({"block": {"height": 490}}, "too high"),
        ({"power": 80}, "supply allows"),
        ({"shape": {**WING, "airfoil": "0000"}}, "no thickness"),
        (
            {
                "shape": {**WING, "left_chord": 350, "right_chord": 50, "sweep": 0},
                "block": {"x": 800, "width": 200, "length": 800},
            },
            "too far apart",
        ),
    ],
)
def test_impossible_jobs_are_refused_with_a_reason(
    machine: MachineConfig, changes: dict[str, Any], message: str
) -> None:
    changes = {"shape": SHAPES[1], **changes}
    with pytest.raises(JobError, match=message):
        plan_job(spec(**changes), machine)


def test_power_limit_follows_the_wire(machine: MachineConfig) -> None:
    assert max_wire_power(machine) == 50


def test_program_heats_only_from_the_start_point_to_the_end_of_the_cut(
    machine: MachineConfig,
) -> None:
    job = plan_job(spec(SHAPES[0]), machine)
    lines = build_program(job, machine).gcode.splitlines()
    on, off = lines.index("M3 S33.0"), len(lines) - 1 - lines[::-1].index("M5")
    assert all(line.startswith("G0") for line in lines[2:on])
    assert all(line.startswith("G1") for line in lines[on + 3 : off - 1])
    assert lines[off + 1] == "G0 Z115.0000 Y115.0000"
    assert lines[-1] == "M2"
    # 15 mm lead-in and 100 mm of foam before the rectangle, at 2.5 mm/s
    assert lines[on + 3].endswith(f"F{60 / (115 / 2.5):.5f}")


def test_start_is_refused_from_inside_the_block_area(machine: MachineConfig) -> None:
    job = plan_job(spec(SHAPES[0]), machine)
    assert blocked_approach(job, AxisPosition.square(500, 50))
    assert blocked_approach(job, AxisPosition(250, 50, 350, 50))
    assert blocked_approach(job, AxisPosition(250, 50, 750, 50))
    for x, z in ((100, 0), (500, 120), (800, 10)):
        assert blocked_approach(job, AxisPosition.square(x, z)) is None
