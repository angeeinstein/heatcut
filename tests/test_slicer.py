"""The slicer, checked against the simulator: slice, cut, compare with the original."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import shapely
from shapely.geometry import Polygon
from step_parts import PARTS, write

from heatcut.config import MachineConfig
from heatcut.jobs import FIRST_CUT_LINE, JobError, build_program
from heatcut.limits import check_position
from heatcut.simulator.cutting import FoamBlock, compare
from heatcut.simulator.virtual_cut import CutResult, cut_program
from heatcut.slicer import SliceRequest, SliceResult, SlicerService, parse_airfoil, to_job
from heatcut.slicer.contours import RingPair, pair_rings
from heatcut.slicer.engine import inspect_step, slice_part
from heatcut.slicer.route import Outside, plan_route

KERF = 0.8


@pytest.fixture(scope="session")
def files(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("step")
    for name, part in PARTS.items():
        write(folder / f"{name}.step", part())
    write(folder / "two_bodies.step", PARTS["box"](), PARTS["letter"]())
    (folder / "broken.step").write_text("this is not a STEP file")
    return folder


def request(shape: dict[str, Any], **changes: Any) -> SliceRequest:
    # The simulator's ideal mode cuts the same gap everywhere, whatever the speed.
    cutting = {"speed": 2.5, "power": 33, "kerf": KERF, "kerf_exponent": 0}
    cutting |= changes.pop("cutting", {})
    return SliceRequest.model_validate(
        {"name": "Test", "shape": shape, "cutting": cutting, **changes}
    )


def step(name: str, **changes: Any) -> dict[str, Any]:
    return {"kind": "step", "file": f"{name}.step", **changes}


def cut(asked: SliceRequest, result: SliceResult, machine: MachineConfig, **how: Any) -> CutResult:
    program = build_program(to_job(asked, result), machine)
    return cut_program(program.gcode, machine, FoamBlock(**result.block.model_dump()), **how)


def worst(piece: Polygon, target: Polygon) -> float:
    found = compare(piece, target)
    return max(found.too_large, found.too_small)


def wanted(result: SliceResult, t: float) -> Any:
    region: Any = Polygon()
    for ring in result.foam_target:
        outline = Polygon(RingPair(np.array(ring.left), np.array(ring.right)).at(t))
        region = region.symmetric_difference(outline)
    return region


WING = {
    "kind": "wing_panel",
    "left_airfoil": {"kind": "naca", "code": "4412"},
    "right_airfoil": {"kind": "naca", "code": "0010"},
    "left_chord": 240,
    "right_chord": 150,
    "span": 500,
    "sweep": 40,
    "twist": -3,
}


@pytest.mark.parametrize(
    "shape",
    [
        WING,
        step("box"),
        step("straight_wing"),
        step("tapered_wing"),
        step("mixed_wing"),
        step("kinked_wing"),
        step("square_to_round"),
        step("cone"),
        step("letter", wire_axis=(0, 1, 0)),
    ],
    ids=lambda shape: shape.get("file", shape["kind"]),
)
def test_simulated_cut_matches_the_original(
    shape: dict[str, Any], machine: MachineConfig, files: Path
) -> None:
    asked = request(shape)
    result = slice_part(asked, machine, files)
    assert result.ok, result.checks
    done = cut(asked, result, machine, kerf=KERF)
    for face, t in (("left", 0.0), ("middle", 0.5), ("right", 1.0)):
        target = wanted(result, t)
        # A round gap cannot make inner corners sharper than itself, nor keep the last
        # tenths of a millimetre of a sharp trailing edge.
        possible = target.buffer(KERF / 2).buffer(-KERF / 2)
        piece = done.piece_like(face, target)
        assert piece is not None
        found = compare(piece, possible)
        assert found.too_large < 0.1
        assert abs(found.mean) < 0.04
        blunt = target.buffer(-0.5).buffer(0.5)
        assert blunt.difference(piece.buffer(0.06)).area < 0.05


def test_without_compensation_the_part_is_too_small(machine: MachineConfig, files: Path) -> None:
    asked = request(step("box"), cutting={"kerf": 0})
    result = slice_part(asked, machine, files)
    assert any(c.id == "kerf" and c.level == "warning" for c in result.checks)
    piece = cut(asked, result, machine, kerf=KERF).piece_like("left", wanted(result, 0))
    assert piece is not None
    assert compare(piece, wanted(result, 0)).mean == pytest.approx(-KERF / 2, abs=0.05)


def test_holes_are_cut_through_a_slit(machine: MachineConfig, files: Path) -> None:
    asked = request(step("drilled_wing"))
    result = slice_part(asked, machine, files)
    assert [ring.hole for ring in result.foam_target].count(True) == 1
    assert any(c.id == "slits" for c in result.checks)
    done = cut(asked, result, machine, kerf=KERF)
    hole = next(r for r in result.foam_target if r.hole)
    for face, side in (("left", hole.left), ("right", hole.right)):
        # The core comes out as a piece of its own, smaller by the gap on every side.
        core = done.piece_like(face, Polygon(side).buffer(-KERF))
        assert core is not None
        assert worst(core.buffer(KERF), Polygon(side)) < 0.15


def middle_of_left_end(result: SliceResult) -> Any:
    points = np.vstack([ring.left for ring in result.target])
    return (points.min(axis=0) + points.max(axis=0)) / 2


@pytest.mark.parametrize(
    ("entry", "side"),
    [((-120, 0), "front"), ((120, 0), "back"), ((0, 15), "top")],
)
def test_the_wire_enters_where_asked(
    entry: tuple[float, float], side: str, machine: MachineConfig, files: Path
) -> None:
    asked = request(step("drilled_wing"), entry=entry)
    result = slice_part(asked, machine, files)
    assert result.ok, result.checks
    block = result.block
    x, z = result.path_left[0]
    assert (x, z) == result.path_left[-1]
    assert (x < block.x) == (side == "front")
    assert (x > block.x + block.length) == (side == "back")
    assert (z > block.height) == (side == "top")
    assert math.dist(result.entry[0], middle_of_left_end(result) + entry) < 8
    done = cut(asked, result, machine, kerf=KERF)
    for face, t in (("left", 0.0), ("right", 1.0)):
        wing = Polygon(result.foam_target[0].left if t == 0 else result.foam_target[0].right)
        piece = done.piece_like(face, wing)
        assert piece is not None
        assert wing.buffer(-0.5).buffer(0.5).difference(piece.convex_hull.buffer(0.06)).area < 0.1


@pytest.mark.parametrize("above", [True, False])
def test_the_slit_to_a_hole_begins_where_asked(
    above: bool, machine: MachineConfig, files: Path
) -> None:
    start = (50.0, 15.0 if above else -15.0)
    asked = request(step("drilled_wing"), hole_entries=[{"hole": 1, "start": start}])
    result = slice_part(asked, machine, files)
    assert result.ok, result.checks
    (slit,) = result.slits
    assert slit.hole == 1 and result.target[1].hole
    centre = np.mean(result.target[1].left, axis=0)
    assert (slit.left[0][1] > centre[1]) == above
    assert (slit.right[0][1] > centre[1]) == above
    assert math.dist(slit.left[0], middle_of_left_end(result) + start) < 6
    done = cut(asked, result, machine, kerf=KERF)
    core = done.piece_like("left", Polygon(result.foam_target[1].left).buffer(-KERF))
    assert core is not None

    # The point belongs to the part, so another block changes nothing.
    block = {"x": 500, "length": 400, "height": 90, "width": 600}
    moved = slice_part(
        request(asked.shape.model_dump(), hole_entries=asked.hole_entries, block=block),
        machine,
        files,
    )
    shift = np.array(moved.target[0].left[0]) - result.target[0].left[0]
    assert np.allclose(np.array(moved.slits[0].left) - shift, slit.left, atol=0.01)


@pytest.mark.parametrize("name", ["box", "tapered_wing", "letter"])
def test_bows_keep_corners_sharp(name: str, machine: MachineConfig, files: Path) -> None:
    def corner_error(bow: float) -> float:
        asked = request(step(name, wire_axis=(0, 1, 0)), corner_bow=bow, cutting={"kerf": 0.72})
        result = slice_part(asked, machine, files)
        assert result.ok and not any(c.id == "corners" for c in result.checks)
        for path in (result.path_left, result.path_right):
            assert min(z for _, z in path) > 0
            assert max(z for _, z in path) < result.block.height
        target = wanted(result, 0)
        piece = cut(asked, result, machine, material="xps").piece_like("left", target)
        assert piece is not None
        tips = shapely.points(shapely.get_coordinates(target.simplify(3)))
        return float(np.max(shapely.distance(tips, piece)))

    follows, bows = corner_error(0), corner_error(5)
    assert follows > 0.06
    assert bows < 0.03


def test_bows_stay_out_of_the_part_and_in_the_block(machine: MachineConfig, files: Path) -> None:
    shape = step("letter", wire_axis=(0, 1, 0))
    tight = {"x": 300, "length": 111, "height": 91, "width": 200}
    result = slice_part(request(shape, corner_bow=20, block=tight), machine, files)
    assert result.ok
    assert any(c.id == "corners" and c.level == "warning" for c in result.checks)
    # Between the bars of the H there is little room, so the bows there get smaller.
    result = slice_part(request(shape, corner_bow=20), machine, files)
    assert result.ok, result.checks
    path = shapely.LineString(result.path_left)
    assert path.distance(wanted(result, 0)) > 0.45 * KERF
    assert cut(request(shape), result, machine, kerf=KERF).piece_like("left", wanted(result, 0))


def test_bows_with_holes_and_chosen_entries(machine: MachineConfig, files: Path) -> None:
    ways = {"entry": (0, 15), "hole_entries": [{"hole": 1, "start": (50, -15)}]}
    result = slice_part(request(step("drilled_wing"), corner_bow=5, **ways), machine, files)
    assert result.ok, result.checks
    assert len(result.slits) == 1
    assert result.expected_deviation is not None and result.expected_deviation < 0.3


def test_entries_that_do_not_work(machine: MachineConfig, files: Path) -> None:
    def square(x: float, half: float) -> list[tuple[float, float]]:
        return [(x - half, -half), (x + half, -half), (x + half, half), (x - half, half)]

    shape = {"kind": "outline", "rings": [square(0, 40), square(-20, 8), square(10, 8)]}
    block = {"x": 300, "length": 200, "height": 100, "width": 500}

    def route_error(**changes: Any) -> bool:
        result = slice_part(request(shape, block=block, **changes), machine, files)
        return any(c.id == "route" and c.level == "error" for c in result.checks)

    assert not route_error()
    # From one hole to the next is fine, both waiting for each other is not.
    assert not route_error(hole_entries=[{"hole": 1, "start": (2, 0)}])
    assert route_error(hole_entries=[{"hole": 1, "start": (2, 0)}, {"hole": 2, "start": (-12, 0)}])
    assert route_error(entry=(-12, 0))  # inside a hole
    assert not route_error(hole_entries=[{"hole": 7, "start": (0, 0)}])


def test_several_outlines_in_one_cut(machine: MachineConfig, files: Path) -> None:
    def square(x: float, z: float, half: float) -> list[tuple[float, float]]:
        return [
            (x - half, z - half),
            (x + half, z - half),
            (x + half, z + half),
            (x - half, z + half),
        ]

    # A frame with a square inside its opening, and another square behind it.
    shape = {
        "kind": "outline",
        "rings": [square(0, 0, 40), square(0, 0, 25), square(0, 0, 10), square(80, 5, 20)],
    }
    asked = request(shape, block={"x": 300, "length": 200, "height": 100, "width": 500})
    result = slice_part(asked, machine, files)
    assert result.ok, result.checks
    done = cut(asked, result, machine, kerf=KERF)
    for ring in (result.foam_target[2], result.foam_target[3]):
        target = Polygon(ring.left)
        piece = done.piece_like("left", target)
        assert piece is not None
        assert worst(piece, target) < 0.05


def test_wider_gap_at_the_slower_end(machine: MachineConfig, files: Path) -> None:
    even = slice_part(request(step("tapered_wing")), machine, files)
    real = slice_part(
        request(step("tapered_wing"), cutting={"kerf_exponent": 0.78}), machine, files
    )

    def height(path: tuple[tuple[float, float], ...]) -> float:
        return max(z for _, z in path) - min(z for _, z in path)

    # The part is as wide as the block here. The right end is shorter, so it moves slower.
    assert height(real.path_left) == pytest.approx(height(even.path_left), abs=0.02)
    slower = 150 / 240
    assert height(real.path_right) - height(even.path_right) == pytest.approx(
        KERF * (slower**-0.78 - 1), abs=0.05
    )
    assert real.expected_deviation is not None and real.expected_deviation < 0.3


def test_physics_of_the_simulator(machine: MachineConfig, files: Path) -> None:
    """Not calibrated, but the slicer's assumptions must fit it, apart from the wire's lag."""
    from heatcut.kerf import KerfModel, load_materials

    materials = load_materials()
    model = KerfModel(
        materials.materials["xps"],
        materials.wire,
        machine.wire.span.value,
        machine.wire.diameter.value,
    )
    kerf = model.kerf(33, 2.5)
    asked = request(step("tapered_wing"), cutting={"kerf": kerf, "kerf_exponent": 0.78})
    result = slice_part(asked, machine, files)
    done = cut(asked, result, machine, material="xps")
    for face, t in (("left", 0.0), ("middle", 0.5), ("right", 1.0)):
        piece = done.piece_like(face, wanted(result, t))
        assert piece is not None
        assert abs(compare(piece, wanted(result, t)).mean) < 0.1


@pytest.mark.parametrize("name", list(PARTS))
def test_directions_that_can_be_cut(name: str, files: Path) -> None:
    body = inspect_step(files / f"{name}.step").bodies[0]
    along = {d.wire_axis: d for d in body.directions}[(0.0, 1.0, 0.0)]
    expected = {"sphere": 0, "kinked_wing": 2, "curved_wing": 8}.get(name, 1)
    assert along.cuttable == (expected > 0)
    assert len(along.panels) == expected or name == "curved_wing" and len(along.panels) > 1
    assert bool(along.reason) != along.cuttable
    assert all(panel.deviation <= 0.2 for panel in along.panels)
    # The boxes with slanted ends can lie on their side, where no end needs a cut of its own.
    if name not in ("box", "letter", "sphere", "slanted_box", "steep_box"):
        assert body.directions[0] == along
    assert max(body.mesh.indices) < len(body.mesh.positions) // 3


def test_panels_of_a_kinked_wing(machine: MachineConfig, files: Path) -> None:
    results = [slice_part(request(step("kinked_wing"), panel=i), machine, files) for i in (0, 1)]
    assert [round(p.starts_at) for p in results[0].panels] == [0, 350]
    assert results[1].part_width == pytest.approx(350, abs=0.1)
    with pytest.raises(JobError, match="only 2 panels"):
        slice_part(request(step("kinked_wing"), panel=2), machine, files)


def test_wing_lies_flat_and_the_right_way_up(machine: MachineConfig, files: Path) -> None:
    result = slice_part(request(step("tapered_wing")), machine, files)
    ring = np.array(result.target[0].left)
    assert np.ptp(ring[:, 0]) == pytest.approx(240, abs=0.5)
    tail = ring[np.argmin(ring[:, 0])]
    assert ring[:, 1].max() - tail[1] > tail[1] - ring[:, 1].min()  # the camber points up
    swapped = slice_part(request(step("tapered_wing", swap_ends=True)), machine, files)
    assert np.ptp(np.array(swapped.target[0].left)[:, 0]) == pytest.approx(150, abs=0.5)


def test_silhouette(machine: MachineConfig, files: Path) -> None:
    result = slice_part(
        request(step("sphere", silhouette=True, wire_axis=(0, 1, 0))), machine, files
    )
    assert Polygon(result.target[0].left).area == pytest.approx(math.pi * 80**2, rel=0.001)


def test_result_is_consistent(machine: MachineConfig, files: Path) -> None:
    asked = request(WING, block={"x": 400, "length": 300, "height": 80, "width": 600})
    result = slice_part(asked, machine, files)
    assert result.ok, result.checks
    n = len(result.holders)
    assert len(result.times) == len(result.powers) == n
    assert len(result.path_left) == len(result.path_right) == n
    assert all(b > a for a, b in zip(result.times, result.times[1:], strict=False))
    assert result.part_left_y == 50 and result.part_width == 500
    job = to_job(asked, result)
    assert all(check_position(machine, c.target) == [] for c in job.cuts)
    lines = build_program(job, machine).gcode.splitlines()
    cuts = lines[FIRST_CUT_LINE - 1 : FIRST_CUT_LINE - 1 + len(job.cuts)]
    assert all(line.startswith("G1 ") for line in cuts)
    assert SliceResult.model_validate_json(result.model_dump_json()) == result
    speeds = np.maximum(
        *(np.hypot(*np.diff(np.array(p), axis=0).T) for p in (result.path_left, result.path_right))
    ) / np.diff(result.times)
    assert np.all(speeds < 2.5 * 1.02)
    assert np.median(speeds) == pytest.approx(2.5, rel=0.02)


def test_power_can_follow_the_speed(machine: MachineConfig, files: Path) -> None:
    asked = request(WING, cutting={"power_follows_speed": 0.5})
    result = slice_part(asked, machine, files)
    assert min(result.powers) < 32 and max(result.powers) <= 33
    program = build_program(to_job(asked, result), machine).gcode
    assert " S" in program.split("G93", 1)[1]
    assert cut(asked, result, machine, kerf=KERF).pieces


@pytest.mark.parametrize(
    ("changes", "check"),
    [
        ({"block": {"x": 300, "length": 200, "height": 80, "width": 600}}, "block"),
        ({"block": {"x": 300, "length": 400, "height": 80, "width": 400}}, "block"),
        ({"block": {"x": 0, "length": 400, "height": 80, "width": 600}}, "travel"),
        ({"block": {"x": 300, "length": 400, "height": 495, "width": 600}}, "height"),
        ({"cutting": {"power": 500}}, "power"),
        ({"placement": {"z": 30}}, "block"),
        ({"shape": {**WING, "sweep": 250}}, "reach"),
    ],
)
def test_problems_are_explained(
    changes: dict[str, Any], check: str, machine: MachineConfig, files: Path
) -> None:
    asked = request(changes.pop("shape", WING), **changes)
    result = slice_part(asked, machine, files)
    assert check in [c.id for c in result.checks if c.level == "error"]
    assert not result.ok
    with pytest.raises(JobError):
        to_job(asked, result)


def test_narrow_openings_are_reported(machine: MachineConfig, files: Path) -> None:
    rings = [
        [(0, 0), (80, 0), (80, 40), (0, 40)],
        [(20, 20), (60, 20), (60, 20.5), (20, 20.5)],
    ]
    block = {"x": 300, "length": 200, "height": 100, "width": 500}
    result = slice_part(request({"kind": "outline", "rings": rings}, block=block), machine, files)
    assert any(c.id == "details" for c in result.checks)


def test_outlines_must_not_cross(machine: MachineConfig, files: Path) -> None:
    block = {"x": 300, "length": 200, "height": 100, "width": 500}
    bow = [(0, 0), (40, 40), (40, 0), (0, 40.5)]
    overlapping = [[(0, 0), (40, 0), (40, 40)], [(20, 10), (60, 10), (60, 40)]]
    for rings in ([bow], overlapping):
        shape = {"kind": "outline", "rings": rings}
        with pytest.raises(JobError, match="cross"):
            slice_part(request(shape, block=block), machine, files)


def test_route_crosses_no_outline() -> None:
    def ring(x: float, z: float, r: float, hole: bool = False) -> RingPair:
        a = np.linspace(0, 2 * math.pi, 60, endpoint=False)
        points = np.column_stack([x + r * np.cos(a), z + r * np.sin(a)])
        return RingPair(points, points, hole)

    rings = [ring(0, 0, 20), ring(0, 0, 12, True), ring(50, 10, 20), ring(100, -5, 20)]
    route = plan_route(rings, Outside(-40, 140, 60))
    assert route.slits == 1
    assert np.allclose(route.left[0], (-40, route.left[2][1])) and np.allclose(
        route.left[0], route.left[-1]
    )
    path = shapely.LineString(route.left)
    for r in (rings[0], rings[2], rings[3]):
        inside = path.intersection(Polygon(r.left).buffer(-0.05)).length
        # Only the first outline is cut into, for its hole: 8 mm there and back.
        assert inside < (2 * math.pi * 12 + 17 if r is rings[0] else 0.01)


def test_pairing_follows_a_known_surface() -> None:
    a = np.linspace(0, 2 * math.pi, 200, endpoint=False)
    round_end = 40 * np.column_stack([np.cos(a), np.sin(a)])
    square = np.array([(-50.0, -50.0), (50, -50), (50, 50), (-50, 50)])
    # Corners stand above the middles of the four arcs, as a CAD program would do it.
    share = np.linspace(0, 1, 50, endpoint=False)
    left = np.vstack(
        [square[k] + share[:, None] * (square[(k + 1) % 4] - square[k]) for k in range(4)]
    )
    angles = np.concatenate([(-3 + 2 * k + 2 * share) * math.pi / 4 for k in range(4)])
    right = 40 * np.column_stack([np.cos(angles), np.sin(angles)])
    between = [(t, left * (1 - t) + right * t) for t in (0.25, 0.5, 0.75)]
    _, _, error = pair_rings(square, round_end, between)
    assert error < 0.1


SELIG = "TEST FOIL\n1.0 0.0\n0.5 0.06\n0.1 0.04\n0.0 0.0\n0.1 -0.03\n0.5 -0.02\n1.0 0.0\n"
LEDNICER = (
    "TEST FOIL\n 4. 4.\n\n0.0 0.0\n0.1 0.04\n0.5 0.06\n1.0 0.0\n\n"
    "0.0 0.0\n0.1 -0.03\n0.5 -0.02\n1.0 0.0\n"
)


def test_airfoil_files(machine: MachineConfig, files: Path) -> None:
    selig, lednicer = parse_airfoil(SELIG), parse_airfoil(LEDNICER)
    assert selig == lednicer
    assert selig.name == "TEST FOIL"
    shape = {**WING, "left_airfoil": selig.model_dump(), "right_airfoil": None, "twist": 0}
    assert slice_part(request(shape), machine, files).ok
    for bad in ("", "just a text", "1 2\n3 4"):
        with pytest.raises(JobError):
            parse_airfoil(bad)


async def test_service(machine: MachineConfig, files: Path) -> None:
    service = SlicerService(files)
    try:
        found = await service.inspect_step("two_bodies.step")
        assert len(found.bodies) == 2
        result = await service.slice(request(step("two_bodies", body=1)), machine)
        assert result.ok
        with pytest.raises(JobError, match="could not be read"):
            await service.inspect_step("broken.step")
        with pytest.raises(JobError, match="missing"):
            await service.slice(request(step("nothing")), machine)
        with pytest.raises(JobError, match="straight wire cannot"):
            await service.slice(request(step("sphere")), machine)
    finally:
        service.close()


async def test_service_survives_a_crash_and_a_hang(files: Path) -> None:
    import os
    import time

    service = SlicerService(files, timeout=8)
    try:
        with pytest.raises(JobError, match="crashed"):
            await service._run(os._exit, 1)
        with pytest.raises(JobError, match="could not work"):
            await service._run(int, "x")
        service._timeout = 0.3
        with pytest.raises(JobError, match="too complex"):
            await service._run(time.sleep, 30)
        service._timeout = 30
        assert (await service.inspect_step("box.step")).bodies
    finally:
        service.close()


def middle_path(result: SliceResult) -> Any:
    return (np.array(result.path_left) + np.array(result.path_right)) / 2


def first_side_of(result: SliceResult, center: tuple[float, float]) -> str:
    """Which side of the point the wire passes first."""
    path = middle_path(result)
    crossing = np.flatnonzero(np.diff(np.sign(path[:, 0] - center[0])))
    near = [i for i in crossing if abs(path[i, 1] - center[1]) < 40]
    return "top" if path[near[0], 1] > center[1] else "underside"


@pytest.mark.parametrize("asked", ["auto", "top", "underside"])
def test_order_of_the_sides(asked: str, machine: MachineConfig, files: Path) -> None:
    question = request(step("drilled_wing"), first_side=asked)
    result = slice_part(question, machine, files)
    assert result.ok
    x, z = Polygon(
        RingPair(np.array(result.foam_target[0].left), np.array(result.foam_target[0].right)).at(
            0.5
        )
    ).centroid.coords[0]
    assert first_side_of(result, (x - 40, z)) == ("underside" if asked == "underside" else "top")
    piece = cut(question, result, machine, kerf=KERF).piece_like("left", wanted(result, 0))
    assert piece
    # The slit to the hole is wider than any other difference.
    assert wanted(result, 0).buffer(-0.15).difference(piece).area < 8 * KERF * 1.3
    assert piece.difference(wanted(result, 0).buffer(0.15)).area < 0.1


def test_order_is_chosen_for_each_outline(machine: MachineConfig, files: Path) -> None:
    boxes = [[[x, 0], [x + 40, 0], [x + 40, 20], [x, 20]] for x in (0, 60)]
    for asked in ("top", "underside"):
        result = slice_part(
            request({"kind": "outline", "rings": boxes}, first_side=asked,
                    block={"x": 300, "length": 160, "height": 60, "width": 300}),
            machine, files,
        )  # fmt: skip
        assert result.ok
        for ring in result.foam_target:
            center = np.mean(ring.left, axis=0)
            assert first_side_of(result, (center[0], center[1])) == asked


ROOMY = {"x": 300, "length": 160, "height": 60, "width": 300}


def test_the_wire_comes_in_at_the_thin_end(machine: MachineConfig, files: Path) -> None:
    wedge = [[0, 0], [100, 9], [100, 11], [0, 20]]
    for turned in (False, True):
        ring = [[100 - x, z] for x, z in wedge] if turned else wedge
        result = slice_part(
            request({"kind": "outline", "rings": [ring]}, block=ROOMY), machine, files
        )
        assert result.ok
        x = np.array(result.target[0].left)[:, 0]
        thin_end = x.min() if turned else x.max()
        assert abs(result.entry[0][0] - thin_end) < 2


GENTLE = {"power": 26.4, "kerf": 0.487, "kerf_exponent": 0.78, "less_power_if_thin": 0.3}


def test_less_power_where_the_part_is_thin(machine: MachineConfig, files: Path) -> None:
    question = request(step("straight_wing"), cutting=GENTLE)
    result = slice_part(question, machine, files)
    assert result.ok
    path, powers = middle_path(result), np.array(result.powers)
    tail = min(p[0] for p in result.target[0].left)
    in_part = path[:, 0] > tail - 0.2
    assert powers[in_part & (path[:, 0] < tail + 8)].max() < 0.9 * 26.4
    # Enough is left for the wire to melt its way.
    assert powers.min() > 0.8 * 26.4
    thick = (path[:, 0] > tail + 100) & (path[:, 0] < tail + 130)
    assert thick.any() and powers[thick].min() == pytest.approx(26.4)
    assert powers[0] == 26.4
    # The path allows for the narrower gap, so the part keeps its shape.
    done = cut(question, result, machine, material="xps")
    for face, t in (("left", 0.0), ("right", 1.0)):
        target = wanted(result, t)
        piece = done.piece_like(face, target)
        assert piece
        assert abs(compare(piece, target).mean) < 0.03


def test_same_power_without_the_option_and_in_thick_parts(
    machine: MachineConfig, files: Path
) -> None:
    plain = slice_part(request(step("straight_wing")), machine, files)
    assert set(plain.powers) == {33}
    thick = slice_part(request(step("box"), cutting=GENTLE), machine, files)
    assert set(thick.powers) == {26.4}


def test_warning_for_thin_foam(machine: MachineConfig, files: Path) -> None:
    def warned(shape: dict[str, Any]) -> bool:
        asked = request(shape, block=ROOMY if shape["kind"] in ("outline", "rectangle") else None)
        return any(c.id == "thin" for c in slice_part(asked, machine, files).checks)

    assert warned({"kind": "rectangle", "length": 60, "height": 1.2})
    fin = [[0, 0], [60, 0], [60, 30], [30, 30], [30, 1.2], [0, 1.2]]
    assert warned({"kind": "outline", "rings": [fin]})
    # The end of a usual trailing edge is not worth a warning.
    assert not warned(WING)
    assert not warned(step("straight_wing"))
    assert not warned({"kind": "rectangle", "length": 60, "height": 5})
