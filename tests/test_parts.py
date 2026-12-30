"""Several parts in one block, letters and drawings, checked against the simulator."""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import ezdxf.filemanagement
import ezdxf.units
import numpy as np
import pytest
from shapely.geometry import Polygon
from step_parts import PARTS, write

from heatcut.config import MachineConfig
from heatcut.jobs import JobError, build_program
from heatcut.simulator.cutting import FoamBlock, compare
from heatcut.simulator.virtual_cut import cut_program
from heatcut.slicer import SliceRequest, SliceResult, engine, to_job
from heatcut.slicer import arrange as arranging
from heatcut.slicer.contours import RingPair
from heatcut.slicer.drawing import read_drawing
from heatcut.slicer.engine import arrange_parts, slice_part
from heatcut.slicer.models import ArrangeRequest, Placement
from heatcut.slicer.outlines import filled
from heatcut.slicer.step import Solid, read_step

KERF = 0.8
WING = {
    "kind": "wing_panel",
    "left_airfoil": {"kind": "naca", "code": "2412"},
    "left_chord": 220,
    "right_chord": 140,
    "span": 500,
    "sweep": 30,
}
NARROW = {"kind": "wing_panel", "left_chord": 120, "right_chord": 100, "span": 300}
BOX = {"kind": "rectangle", "length": 60, "height": 30}


@pytest.fixture(autouse=True)
def _little_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arranging, "TIME_S", 0.5)


def request(*shapes: dict[str, Any], **changes: Any) -> SliceRequest:
    return SliceRequest.model_validate(
        {
            "name": "Test",
            "shape": shapes[0],
            "others": [{"shape": shape} for shape in shapes[1:]],
            "cutting": {"speed": 2.5, "power": 33, "kerf": KERF, "kerf_exponent": 0},
            **changes,
        }
    )


def arranged(asked: SliceRequest, machine: MachineConfig, files: Path, **how: Any) -> SliceRequest:
    return arrange_parts(ArrangeRequest(request=asked, **how), machine, files).request


def outlines(result: SliceResult, t: float) -> list[Polygon]:
    return [
        Polygon(RingPair(np.array(r.left), np.array(r.right)).at(t)) for r in result.foam_target
    ]


def assert_cut_well(asked: SliceRequest, result: SliceResult, machine: MachineConfig) -> None:
    assert result.ok, result.checks
    program = build_program(to_job(asked, result), machine)
    done = cut_program(program.gcode, machine, FoamBlock(**result.block.model_dump()), kerf=KERF)
    for face, t in (("left", 0.0), ("middle", 0.5), ("right", 1.0)):
        for target in outlines(result, t):
            piece = done.piece_like(face, target)
            assert piece is not None
            possible = target.buffer(KERF / 2).buffer(-KERF / 2)
            assert compare(piece, possible).too_large < 0.12
            assert target.buffer(-0.5).buffer(0.5).difference(piece.buffer(0.08)).area < 0.1


@pytest.mark.parametrize("bow", [0, 5])
def test_arranged_parts_are_cut_free_and_exact(
    bow: float, machine: MachineConfig, tmp_path: Path
) -> None:
    asked = request(WING, WING, NARROW, BOX, corner_bow=bow)
    placed = arranged(asked, machine, tmp_path)
    result = slice_part(placed, machine, tmp_path)
    assert [c for c in result.checks if c.level != "ok"] == []
    for t in (0.0, 0.5, 1.0):
        for a, b in itertools.combinations(outlines(result, t), 2):
            assert a.distance(b) > KERF
    assert_cut_well(placed, result, machine)


def test_tapered_parts_come_out_as_pieces_of_their_own(
    machine: MachineConfig, tmp_path: Path
) -> None:
    """With bows, small round scraps lie in other places on each section."""
    asked = arranged(request(WING, WING, corner_bow=5), machine, tmp_path)
    result = slice_part(asked, machine, tmp_path)
    program = build_program(to_job(asked, result), machine)
    done = cut_program(program.gcode, machine, FoamBlock(**result.block.model_dump()), kerf=KERF)
    free = [piece for piece in done.pieces if not piece.on_table]
    wings = [p for p in free if sum(q.area for q in p.sections[0]) > 1000]
    assert len(wings) == 2
    assert all(len(section) == 1 for wing in wings for section in wing.sections)


def test_arranging_saves_foam(machine: MachineConfig, tmp_path: Path) -> None:
    def foam(*shapes: dict[str, Any], **how: Any) -> float:
        block = arranged(request(*shapes), machine, tmp_path, **how).block
        assert block
        return block.length * block.height

    assert foam(WING, WING, WING, WING) < 0.9 * 4 * foam(WING)


def test_block_keeps_its_height_and_parts_can_stay(machine: MachineConfig, tmp_path: Path) -> None:
    block = {"x": 200, "length": 260, "height": 80, "width": 500}
    first = arranged(request(WING, block=block), machine, tmp_path, keep_height=True)
    assert first.block and first.block.height == 80 and first.block.x == 200
    before = slice_part(first, machine, tmp_path)

    two = first.model_copy(update={"others": (first.parts[0],)})
    overlapping = slice_part(two, machine, tmp_path)
    assert any(c.id == "parts" and c.level == "error" for c in overlapping.checks)

    both = arranged(two, machine, tmp_path, parts=(1,), keep_height=True)
    after = slice_part(both, machine, tmp_path)
    assert after.ok, after.checks
    assert both.block and both.block.height == 80
    # The first part has not moved on the table.
    assert np.allclose(after.foam_target[0].left, before.foam_target[0].left, atol=0.5)


@pytest.mark.parametrize("bow", [0, 5])
def test_wire_gets_from_a_tapered_part_to_letters_beside_it(
    bow: float, machine: MachineConfig, tmp_path: Path
) -> None:
    """On the left the wing reaches under the letter, on the right it is far away."""
    wing = {
        "kind": "wing_panel",
        "left_airfoil": {"kind": "naca", "code": "4415"},
        "left_chord": 220,
        "right_chord": 80,
        "span": 600,
        "twist": -4,
    }
    text = {"kind": "text", "text": "A\nR", "font": "lora", "height": 40}
    asked = request(
        wing,
        text,
        corner_bow=bow,
        block={"x": 800, "length": 400, "height": 50, "width": 600},
        placement={"x": -83.2, "z": -2, "mirror": True},
    )
    place = Placement(x=74.8, z=0, turn=90, flip=True)
    asked = asked.model_copy(
        update={"others": (asked.others[0].model_copy(update={"placement": place}),)}
    )
    result = slice_part(asked, machine, tmp_path)
    assert result.ok, result.checks
    assert result.expected_deviation is not None and result.expected_deviation < 0.5


def test_copies_can_be_added_until_the_table_is_full(
    machine: MachineConfig, tmp_path: Path
) -> None:
    """In the lowest possible block, where the height for a new part lies between two cells."""
    wing = {**WING, "left_airfoil": {"kind": "naca", "code": "0012"}, "span": 600}
    asked = request(wing, corner_bow=5)
    block = slice_part(asked, machine, tmp_path).smallest_block
    asked = asked.model_copy(update={"block": block})
    for number in range(1, 9):
        more = asked.model_copy(update={"others": (*asked.others, asked.parts[-1])})
        asked = arranged(more, machine, tmp_path, parts=(number,), may_turn=False)
        assert asked.block
        if number in (2, 5, 8):
            result = slice_part(asked, machine, tmp_path)
            assert result.ok, (number, result.checks)
    assert asked.block and asked.block.height > block.height  # a second layer


def test_files_of_a_full_block_are_read_only_once(
    machine: MachineConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[Path] = []

    def read(path: Path) -> list[Solid]:
        reads.append(path)
        return read_step(path)

    monkeypatch.setattr(engine, "read_step", read)
    name = next(iter(PARTS))
    files = [f"{i}.step" for i in range(8)]
    for file in files:
        write(tmp_path / file, PARTS[name]())
    asked = request(*({"kind": "step", "file": file} for file in files))
    asked = arranged(asked, machine, tmp_path)
    assert slice_part(asked, machine, tmp_path).ok
    assert len(reads) == len(files)


def test_block_fits_around_parts_as_they_lie(machine: MachineConfig, tmp_path: Path) -> None:
    block = {"x": 200, "length": 900, "height": 300, "width": 500}
    asked = request(WING, BOX, block=block, placement={"x": -50, "z": 20})
    other = asked.others[0].model_copy(update={"placement": Placement(x=200, z=-30)})
    asked = asked.model_copy(update={"others": (other,)})
    fitted = arranged(asked, machine, tmp_path, parts=())
    assert fitted.block and fitted.block.length < 500 and fitted.block.height < 150
    a, b = fitted.parts
    assert b.placement.x - a.placement.x == pytest.approx(250, abs=0.02)
    assert b.placement.z - a.placement.z == pytest.approx(-50, abs=0.02)
    result = slice_part(fitted, machine, tmp_path)
    assert result.ok, result.checks


def test_too_many_parts_for_the_table(machine: MachineConfig, tmp_path: Path) -> None:
    long = {"kind": "rectangle", "length": 900, "height": 200}
    block = {"x": 200, "length": 950, "height": 220, "width": 500}
    with pytest.raises(JobError, match="no room"):
        arranged(request(long, long, long, block=block), machine, tmp_path, keep_height=True)


def test_parts_without_room_are_left_out(machine: MachineConfig, tmp_path: Path) -> None:
    long = {"kind": "rectangle", "length": 900, "height": 200}
    endless = {"kind": "rectangle", "length": 4000, "height": 50}
    block = {"x": 200, "length": 950, "height": 220, "width": 500}
    asked = ArrangeRequest(
        request=request(endless, long, long, long, BOX, block=block),
        keep_height=True,
        leave_out=True,
    )
    done = arrange_parts(asked, machine, tmp_path)
    assert done.left_out == (0, 3)
    assert [p.shape for p in done.request.parts] == [
        asked.request.parts[i].shape for i in (1, 2, 4)
    ]
    assert slice_part(done.request, machine, tmp_path).ok


def test_new_parts_do_not_push_out_old_ones(machine: MachineConfig, tmp_path: Path) -> None:
    long = {"kind": "rectangle", "length": 900, "height": 200}
    wide = {**WING, "span": 900}
    endless = {**WING, "left_chord": 4000, "right_chord": 4000, "span": 1000}
    block = {"x": 200, "length": 950, "height": 220, "width": 500}
    asked = ArrangeRequest(
        request=request(long, endless, wide, block=block), parts=(1, 2), leave_out=True
    )
    done = arrange_parts(asked, machine, tmp_path)
    assert done.left_out == (1,)
    assert done.request.block and done.request.block.width == 900  # not that of the endless one
    assert slice_part(done.request, machine, tmp_path).ok

    alone = asked.model_copy(update={"request": request(long, endless, block=block), "parts": (1,)})
    assert arrange_parts(alone, machine, tmp_path).request == request(long, block=block)


def test_narrow_part_keeps_its_own_ends(machine: MachineConfig, tmp_path: Path) -> None:
    placed = arranged(request(WING, NARROW), machine, tmp_path, may_turn=False)
    result = slice_part(placed, machine, tmp_path)
    wide, narrow = result.parts
    assert (wide.left_y, wide.width) == (0, 500)
    assert (narrow.left_y, narrow.width) == (100, 300)
    chords = [
        np.ptp(np.array(side)[:, 0]) for side in (narrow.rings[0].left, narrow.rings[0].right)
    ]
    assert chords == pytest.approx([120, 100], abs=0.5)


def test_mirrored_and_turned_parts(machine: MachineConfig, tmp_path: Path) -> None:
    def ends(**placement: Any) -> list[Any]:
        part = slice_part(request(WING, placement=placement), machine, tmp_path).parts[0]
        points = [np.array(side) for side in (part.rings[0].left, part.rings[0].right)]
        middle = (np.vstack(points).min(axis=0) + np.vstack(points).max(axis=0)) / 2
        return [Polygon(side - middle) for side in points]

    def same(a: list[Any], b: list[Any], turn: Any) -> bool:
        return all(
            p.symmetric_difference(Polygon(np.array(q.exterior.coords) @ turn)).area < 0.05
            for p, q in zip(a, b, strict=True)
        )

    plain = ends()
    assert same(ends(mirror=True), plain, np.diag([-1, 1]))
    assert same(ends(flip=True), plain[::-1], np.diag([-1, 1]))
    assert same(ends(mirror=True, flip=True), plain[::-1], np.eye(2))
    # Counter-clockwise from the left: what pointed to high x now points up.
    assert same(ends(turn=90), plain, np.array([[0, 1], [-1, 0]]))


def test_step_parts_with_holes_next_to_others(machine: MachineConfig, tmp_path: Path) -> None:
    write(tmp_path / "drilled.step", PARTS["drilled_wing"]())
    drilled = {"kind": "step", "file": "drilled.step"}
    placed = arranged(request(drilled, drilled), machine, tmp_path)
    result = slice_part(placed, machine, tmp_path)
    assert result.ok, result.checks
    assert [r.hole for r in result.target] == [False, True, False, True]
    assert {slit.hole for slit in result.slits} == {1, 3}


@pytest.mark.parametrize("font", ["roboto", "fredoka", "anton", "lora", "pacifico"])
def test_letters(font: str, machine: MachineConfig, tmp_path: Path) -> None:
    text = {"kind": "text", "text": "HÖ8", "font": font, "height": 80, "spacing": 4}
    asked = request(text, block={"x": 300, "length": 400, "height": 160, "width": 50})
    result = slice_part(asked, machine, tmp_path)
    assert result.ok, result.checks
    # The joined letters have a loop in the H.
    assert sum(r.hole for r in result.target) == (4 if font == "pacifico" else 3)
    letter = Polygon(max(result.target, key=lambda r: Polygon(r.left).area).left)
    assert 70 < letter.bounds[3] - letter.bounds[1] < 110


def test_letters_have_the_wanted_height_and_shape(machine: MachineConfig, tmp_path: Path) -> None:
    text = {"kind": "text", "text": "HO", "height": 100, "spacing": 10}
    asked = request(text, block={"x": 300, "length": 260, "height": 130, "width": 50})
    result = slice_part(asked, machine, tmp_path)
    h = min((Polygon(r.left) for r in result.target if not r.hole), key=lambda p: p.bounds[0])
    assert h.bounds[3] - h.bounds[1] == pytest.approx(100, abs=0.1)
    solid = [r for r in result.foam_target if not r.hole]
    program = build_program(to_job(asked, result), machine)
    done = cut_program(program.gcode, machine, FoamBlock(**result.block.model_dump()), kerf=KERF)
    piece = done.piece_like("left", h)
    assert len(solid) == 2 and piece is not None
    assert compare(piece, h.buffer(KERF / 2).buffer(-KERF / 2)).too_large < 0.1


def test_unknown_characters_and_empty_text(machine: MachineConfig, tmp_path: Path) -> None:
    block = {"x": 300, "length": 260, "height": 130, "width": 50}
    with pytest.raises(JobError, match="漢"):
        slice_part(request({"kind": "text", "text": "漢"}, block=block), machine, tmp_path)
    with pytest.raises(JobError, match="Enter the text"):
        slice_part(request({"kind": "text", "text": "  "}, block=block), machine, tmp_path)


def area(rings: Any) -> float:
    return float(filled(np.array(ring) for ring in rings).area)


def test_dxf_in_inches_with_loose_lines(tmp_path: Path) -> None:
    document = ezdxf.filemanagement.new(units=ezdxf.units.IN)
    space = document.modelspace()
    # An outline of single lines in any order and direction, closed by an arc
    space.add_line((0, 0), (4, 0))
    space.add_line((0, 2), (0, 0))
    space.add_line((0, 2), (4, 2))
    space.add_arc((4, 1), 1, -90, 90)
    space.add_circle((2, 1), 0.5)
    space.add_line((6, 0), (7, 0))
    space.add_text("Note")
    document.saveas(tmp_path / "plate.dxf")
    found = read_drawing(tmp_path / "plate.dxf", "plate.dxf")
    assert found.size == pytest.approx((5 * 25.4, 2 * 25.4), abs=0.05)
    assert len(found.shape.rings) == 2
    expected = (4 * 2 + np.pi / 2 - np.pi / 4) * 25.4**2
    assert area(found.shape.rings) == pytest.approx(expected, rel=1e-3)
    assert found.ignored == "1 open line and text that is not outlines"


def test_svg_with_units_and_transforms(tmp_path: Path) -> None:
    (tmp_path / "logo.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 200 100">'
        '<g transform="translate(20 10)"><rect width="100" height="60"/>'
        '<circle cx="50" cy="30" r="10"/></g>'
        '<path d="M150 20 h20 v20 h-20 z"/><rect x="0" y="0" width="5" height="5" display="none"/>'
        "</svg>"
    )
    found = read_drawing(tmp_path / "logo.svg", "logo.svg")
    assert found.size == pytest.approx((75, 30), abs=0.02)
    assert area(found.shape.rings) == pytest.approx(50 * 30 - np.pi * 25 + 100, rel=1e-3)
    # z points up: the small square lies at the top of the drawing.
    small = min(found.shape.rings, key=lambda ring: np.ptp(np.array(ring)[:, 0]) + ring[0][0] * -1)
    assert np.mean(np.array(small)[:, 1]) > 0


@pytest.mark.parametrize("name", ["broken.dxf", "broken.svg"])
def test_damaged_drawings_are_reported(name: str, tmp_path: Path) -> None:
    (tmp_path / name).write_text("this is not a drawing")
    with pytest.raises(JobError):
        read_drawing(tmp_path / name, name)


def test_drawing_can_be_scaled(machine: MachineConfig, tmp_path: Path) -> None:
    square = [(0, 0), (10, 0), (10, 10), (0, 10)]
    shape = {"kind": "outline", "rings": [square], "scale": 5}
    asked = request(shape, block={"x": 300, "length": 100, "height": 80, "width": 50})
    result = slice_part(asked, machine, tmp_path)
    assert Polygon(result.target[0].left).area == pytest.approx(2500)
