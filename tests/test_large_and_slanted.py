"""Parts that need several blocks, and ends that are not square."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import shapely
from shapely.geometry import Polygon
from step_parts import PARTS, write

from heatcut.config import MachineConfig, with_values
from heatcut.jobs import JobError, build_program
from heatcut.simulator.cutting import FoamBlock
from heatcut.simulator.virtual_cut import CutResult, cut_program
from heatcut.slicer import SliceRequest, SliceResult, to_job
from heatcut.slicer.engine import _panels, inspect_step, slice_part
from heatcut.slicer.models import Placement, StepPart
from heatcut.slicer.parts import turned_panel
from heatcut.slicer.ruled import Panel
from heatcut.slicer.slants import Slant

KERF = 0.8
SHEET = {"length": 1250, "width": 600, "height": 100}


@pytest.fixture(scope="module")
def files(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("step")
    for name in ("slanted_box", "slanted_wing", "steep_box", "long_wing", "long_slanted_wing"):
        write(folder / f"{name}.step", PARTS[name]())
    return folder


def request(part: str | dict[str, Any], **changes: Any) -> SliceRequest:
    if isinstance(part, str):
        part = {"kind": "step", "file": f"{part}.step", "wire_axis": (0, 1, 0)}
    cutting = {"speed": 2.5, "power": 33, "kerf": KERF, "kerf_exponent": 0}
    return SliceRequest.model_validate(
        {"name": "Test", "shape": part, "cutting": cutting, **changes}
    )


def cut(asked: SliceRequest, result: SliceResult, machine: MachineConfig) -> CutResult:
    program = build_program(to_job(asked, result), machine)
    block = FoamBlock(**result.block.model_dump())
    return cut_program(program.gcode, machine, block, kerf=KERF)


WING = {"kind": "wing_panel", "left_chord": 240, "right_chord": 150, "span": 2400}


@pytest.mark.parametrize("part", ["long_wing", WING], ids=["step", "wing"])
def test_long_parts_are_split_for_the_wire(part: Any, machine: MachineConfig, files: Path) -> None:
    results = [slice_part(request(part, panel=i), machine, files) for i in range(3)]
    assert [p.width for p in results[0].panels] == pytest.approx([800] * 3)
    assert [p.starts_at for p in results[0].panels] == pytest.approx([0, 800, 1600])
    for one, following in zip(results, results[1:], strict=False):
        # What meets has the same shape. Each block places its part on its own.
        a, b = (np.array(r) for r in (one.target[0].right, following.target[0].left))
        assert np.ptp(a, axis=0) == pytest.approx(np.ptp(b, axis=0), abs=1e-3)
    assert all(r.ok for r in results)


def test_blocks_fit_the_foam(machine: MachineConfig, files: Path) -> None:
    # The chord fits the short side of the sheet, so the long side can lie along the wire.
    result = slice_part(request("long_wing", foam=SHEET), machine, files)
    assert len(result.panels) == 3
    small = {"length": 500, "width": 300, "height": 100}
    result = slice_part(request("long_wing", foam=small), machine, files)
    assert len(result.panels) == 5
    for panel in result.panels:
        assert panel.block and panel.block.width <= 500 and panel.block.length <= 300
    assert not any(c.id == "foam" for c in result.checks)
    thin = slice_part(request("long_wing", foam={**small, "height": 20}), machine, files)
    assert any(c.id == "foam" and "high" in c.text for c in thin.checks)


def test_slanted_ends_are_found(machine: MachineConfig, files: Path) -> None:
    for name, left, right in (
        ("slanted_box", math.atan(0.2), math.atan(0.6)),
        ("slanted_wing", 0, math.atan(math.hypot(0.15, 0.3))),
        ("steep_box", math.pi / 4, 0),
    ):
        (panel,) = slice_part(request(name), machine, files).panels
        assert panel.left_slant == pytest.approx(math.degrees(left), abs=0.02)
        assert panel.right_slant == pytest.approx(math.degrees(right), abs=0.02)
    # Lying on its side, the slanted ends of the box are part of the outline.
    body = inspect_step(files / "slanted_box.step").bodies[0]
    assert body.directions[0].wire_axis != (0, 1, 0)


@pytest.mark.parametrize("name", ["slanted_box", "slanted_wing"])
@pytest.mark.parametrize("wider", [0, 60])
def test_simulated_end_lies_in_the_plane(
    name: str, wider: float, machine: MachineConfig, files: Path
) -> None:
    asked = request(name)
    shape = slice_part(asked, machine, files)
    assert shape.ok, shape.checks
    block = shape.block.model_copy(update={"width": shape.block.width + wider})
    block = slice_part(request(name, block=block), machine, files).smallest_block
    asked = asked.model_copy(update={"cut": "ends", "block": block})
    result = slice_part(asked, machine, files)
    assert result.ok, result.checks
    assert (result.block.length, result.block.width) == (block.width, block.length)
    assert to_job(asked, result).spec.block == block
    done = cut(asked, result, machine)
    turned, low = result.block, 3.0
    for face, x in (
        ("left", block.x + block.length),
        ("middle", block.x + block.length / 2),
        ("right", block.x),
    ):
        # The good part of the foam on this side of the turned block, by the plane alone.
        edges = []
        for end, square in zip(result.ends, (0.0, block.width), strict=True):
            edges.append(
                [
                    turned.x + (end.offset + end.by_x * x + end.by_z * z if end else square)
                    for z in (low, block.height)
                ]
            )
        good = Polygon(
            [
                (edges[0][0], low),
                (edges[1][0], low),
                (edges[1][1], block.height),
                (edges[0][1], block.height),
            ]
        ).intersection(shapely.box(turned.x, 0, turned.x + turned.length, block.height))
        left_over = shapely.union_all(done.sections[face])
        assert good.difference(left_over).buffer(-0.03).is_empty
        for end, side in zip(result.ends, (-1, 1), strict=True):
            if end is None:
                continue
            for z in np.linspace(low, block.height - 1, 15):
                away = side * 0.1 * math.sqrt(1 + end.by_x**2 + end.by_z**2)
                u = turned.x + end.offset + end.by_x * x + end.by_z * z + away
                assert not left_over.contains(shapely.Point(u, z))


def test_the_plane_of_the_end_is_the_one_of_the_part(machine: MachineConfig, files: Path) -> None:
    """In the simulated shape, the slanted end cuts off what the original does not have."""
    result = slice_part(request("slanted_box"), machine, files)
    left, right = result.ends
    assert left and right
    ring = np.array(result.target[0].left)
    at = left.offset + left.by_x * ring[:, 0] + left.by_z * ring[:, 1]
    assert at.min() == pytest.approx(0, abs=0.02)
    assert at.max() == pytest.approx(0.2 * 200, abs=0.02)
    ring = np.array(result.target[0].right)
    at = right.offset + right.by_x * ring[:, 0] + right.by_z * ring[:, 1]
    assert at.max() == pytest.approx(600, abs=0.02)
    assert at.min() == pytest.approx(600 - 0.6 * 60, abs=0.02)


def test_too_much_slant_is_refused(machine: MachineConfig, files: Path) -> None:
    asked = request("steep_box", cut="ends")
    result = slice_part(asked, machine, files)
    assert any(c.level == "error" and "45 degrees" in c.text for c in result.checks)
    with pytest.raises(JobError):
        to_job(asked, result)
    with pytest.raises(JobError, match="no slanted ends"):
        slice_part(request(WING, cut="ends"), machine, files)


def test_only_the_outer_block_has_the_slanted_end(machine: MachineConfig, files: Path) -> None:
    result = slice_part(request("long_slanted_wing", panel=2), machine, files)
    assert [p.right_slant > 0 for p in result.panels] == [False, False, True]
    assert slice_part(request("long_slanted_wing", panel=2, cut="ends"), machine, files).ok


def test_blocks_rest_against_pins(machine: MachineConfig, files: Path) -> None:
    pinned = with_values(machine, {"table.pin_spacing": 50})
    for what in ("shape", "ends"):
        asked = request("slanted_box", cut=what)
        assert slice_part(asked, machine, files).pins == ()
        result = slice_part(asked, pinned, files)
        near, far = result.pins
        assert near.x == far.x == result.block.x - 4
        start = (pinned.wire.span.value - result.block.width) / 2
        assert start + 4 <= near.y < far.y <= start + result.block.width - 4
        assert near.x == 50 + (near.row - 1) * 50
        assert near.y == 90 + (near.hole - 1) * 50
    beside = result.upright_block.model_copy(update={"x": 333})
    result = slice_part(request("slanted_box", block=beside), pinned, files)
    assert result.pins == ()
    assert any(c.id == "pins" and "354 mm" in c.text for c in result.checks)


@pytest.mark.parametrize("flip", [False, True])
def test_slanted_ends_turn_with_the_part(flip: bool, machine: MachineConfig, files: Path) -> None:
    axis = StepPart(kind="step", file="slanted_wing.step", wire_axis=(0, 1, 0))
    (panel,) = _panels(axis, files, None)
    turned = turned_panel(panel, Placement(turn=35, flip=flip, mirror=True))

    def meets(p: Panel, slant: Slant | None) -> Any:
        """The share of the width at which the lines of the outline meet the end."""
        assert slant
        left, right = p.rings[0].left, p.rings[0].right
        gap = slant.y(left) - p.start
        return gap / (p.width - (slant.y(right) - slant.y(left)))

    before = meets(panel, panel.right_slant)
    after = meets(turned, turned.left_slant if flip else turned.right_slant)
    assert after == pytest.approx(1 - before if flip else before)
    assert (turned.right_slant if flip else turned.left_slant) is None

    result = slice_part(
        request("slanted_wing", placement={"flip": flip, "mirror": True}, cut="ends"),
        machine,
        files,
    )
    assert [end is None for end in result.ends] == [not flip, flip]


def test_several_parts_with_pieces_and_slanted_ends(machine: MachineConfig, files: Path) -> None:
    low, high = {"x": 0, "z": -40}, {"x": 0, "z": 40}
    other = {"shape": WING, "panel": 2, "placement": high}
    block = {"x": 500, "length": 400, "width": 800, "height": 180}
    asked = request(WING, placement=low, others=[other], block=block)
    result = slice_part(asked, machine, files)
    assert result.ok, result.checks
    assert [len(part.panels) for part in result.parts] == [3, 3]
    with pytest.raises(JobError, match="only 3 panels"):
        slice_part(request(WING, others=[{**other, "panel": 3}], block=block), machine, files)

    asked = request("slanted_wing", placement=low, others=[other], block=block)
    assert any(c.id == "ends" for c in slice_part(asked, machine, files).checks)
    with pytest.raises(JobError, match="block of its own"):
        slice_part(asked.model_copy(update={"cut": "ends"}), machine, files)
