import math
from collections.abc import Sequence

import pytest
from shapely.geometry import Point as ShapelyPoint
from shapely.geometry import Polygon, box

from heatcut.axes import AxisPosition
from heatcut.config import load_machine_config
from heatcut.kerf import KerfModel, load_materials
from heatcut.simulator.cutting import Cutting, FoamBlock, Target, compare
from heatcut.simulator.virtual_cut import CutFailed, CutResult, cut_program

CONFIG = load_machine_config()
BLOCK = FoamBlock(x=100, length=200, height=100, width=600)
SPAN = CONFIG.wire.span.value
MATERIALS = load_materials()


def program(points: Sequence[tuple[float, float]], speed: float = 2.5, power: float = 33.5) -> str:
    """Both towers together along x, z points, the first one outside the foam."""
    (x, z), *rest = points
    lines = [f"G21 G90 G94\nG0 Z150 Y150\nG0 X{x} A{x}\nG0 Z{z} Y{z}\nM3 S{power}\nG4 P5"]
    feed = speed * 60 * math.sqrt(2)
    lines += [f"G1 X{x:.4f} A{x:.4f} Z{z:.4f} Y{z:.4f} F{feed:.4f}" for x, z in rest]
    return "\n".join([*lines, "M5\nM2"])


RECTANGLE: list[tuple[float, float]] = [
    (85, 50),
    (150, 50),
    (150, 80),
    (250, 80),
    (250, 20),
    (150, 20),
    (150, 50),
    (85, 50),
]


def cut(
    points: Sequence[tuple[float, float]], speed: float = 2.5, power: float = 33.5, **options: float
) -> CutResult:
    return cut_program(program(points, speed, power), CONFIG, BLOCK, **options)  # type: ignore[arg-type]


# --- Ideal cutting ---


def test_ideal_cut_frees_a_rectangle_smaller_by_half_the_kerf() -> None:
    result = cut(RECTANGLE, kerf=1.0)
    assert len(result.pieces) == 2
    for polygons in result.sections.values():
        core = min(polygons, key=lambda p: p.area)
        assert core.bounds == pytest.approx((150.5, 20.5, 249.5, 79.5), abs=1e-3)
        assert core.area == pytest.approx(99 * 59, rel=1e-4)
    assert result.largest_lag == 0


def test_a_cut_through_the_block_gives_two_pieces_and_a_slit_one() -> None:
    assert len(cut([(85, 50), (320, 50)], kerf=1.0).pieces) == 2
    slit = cut([(85, 50), (200, 50), (85, 50)], kerf=1.0)
    assert len(slit.pieces) == 1
    removed = BLOCK.length * BLOCK.height - slit.sections["left"][0].area
    assert removed == pytest.approx(100 * 1.0 + math.pi * 0.5**2 / 2, rel=1e-3)


def test_tapered_cut_follows_the_straight_wire() -> None:
    gcode = "G21 G90 G93\nG0 Z40 Y70\nG0 X85 A85\nM3 S33\nG4 P3\nG1 X320 A320 F0.6\nM5\nM2"
    result = cut_program(gcode, CONFIG, BLOCK, kerf=1.0)
    edge = (SPAN - BLOCK.width) / 2 / SPAN
    for face, share in (("left", edge), ("middle", 0.5), ("right", 1 - edge)):
        lower = min(result.sections[face], key=lambda p: p.bounds[1])
        assert lower.bounds[3] == pytest.approx(40 + 30 * share - 0.5, abs=1e-3)
    assert len(result.pieces) == 2


def test_cold_wire_removes_nothing() -> None:
    for kerf in (1.0, None):
        cutting = Cutting(CONFIG, kerf=kerf)
        cutting.place(BLOCK)
        for x in range(90, 121):
            cutting.advance(0.1, AxisPosition.square(x, 50), 0, False)
        assert cutting.pushed_cold
        assert cutting.cross_sections()[0][0].area == BLOCK.length * BLOCK.height


def test_refused_program() -> None:
    with pytest.raises(CutFailed):
        cut_program("G1 X10", CONFIG, BLOCK)


# --- Comparison ---


def test_compare() -> None:
    target = box(0, 0, 100, 50)
    same = compare(target, target)
    assert (same.too_large, same.too_small, same.mean) == pytest.approx((0, 0, 0))
    smaller = compare(box(1, 1, 99, 49), target)
    assert smaller.too_large == 0
    assert smaller.too_small == pytest.approx(math.sqrt(2), abs=0.01)
    assert smaller.mean == pytest.approx(-1, abs=0.01)
    corners = [(0, 0), (100, 0), (100, 50), (45, 50), (45, 53), (40, 53), (40, 50), (0, 50)]
    bump = compare(Polygon(corners), target)
    assert bump.too_large == pytest.approx(3)
    assert bump.too_small == 0


def test_deviations_need_a_piece_that_is_cut_free() -> None:
    outline = [(150.0, 20.0), (250.0, 20.0), (250.0, 80.0), (150.0, 80.0)]
    cutting = Cutting(CONFIG, kerf=1.0)
    cutting.place(BLOCK, target=Target(left=outline, right=outline))
    assert cutting.deviations() is None
    path = [(x, z) for x, z in RECTANGLE]
    for x, z in path:
        cutting.advance(1, AxisPosition.square(x, z), 33 if x > 85 else 0, False)
    deviations = cutting.deviations()
    assert deviations
    assert deviations["middle"].mean == pytest.approx(-0.5, abs=0.01)


# --- Physics ---


@pytest.mark.parametrize(("power", "speed"), [(33.5, 2.5), (33.5, 1.5), (45, 5), (25, 1)])
@pytest.mark.parametrize("material", ["xps", "eps"])
def test_steady_kerf_matches_the_formula(power: float, speed: float, material: str) -> None:
    result = cut_program(
        program([(85, 50), (320, 50)], speed, power), CONFIG, BLOCK, material=material
    )
    model = KerfModel(MATERIALS.materials[material], MATERIALS.wire, SPAN, 0.25)
    window = box(200, 0, 280, 100)
    left = sum(p.intersection(window).area for p in result.sections["middle"])
    assert (80 * 100 - left) / 80 == pytest.approx(model.kerf(power, speed), rel=0.04)


def test_slower_face_gets_a_wider_kerf() -> None:
    gcode = "G21 G90 G93\nG0 Z50 Y50\nG0 X85 A85\nM3 S33\nG4 P3\nG1 X320 A170 F0.8\nM5\nM2"
    result = cut_program(gcode, CONFIG, BLOCK)
    window = box(110, 0, 150, 100)
    left, right = (
        40 * 100 - sum(p.intersection(window).area for p in result.sections[face])
        for face in ("left", "right")
    )
    assert 0 < left < right


def test_standing_still_widens_the_slot() -> None:
    path = program([(85, 50), (200, 50), (85, 50)])
    lines = path.split("\n")
    lines.insert(-3, "G4 P5")
    held = cut_program("\n".join(lines), CONFIG, BLOCK)
    plain = cut_program(path, CONFIG, BLOCK)
    hole = box(195, 40, 205, 60)

    def missing(result: CutResult) -> float:
        return hole.area - sum(p.intersection(hole).area for p in result.sections["middle"])

    assert missing(held) > missing(plain) + 0.5


def test_wire_lags_and_rounds_corners() -> None:
    slow, fast = cut(RECTANGLE, speed=1.5), cut(RECTANGLE, speed=5)
    assert 0 < slow.largest_lag < fast.largest_lag < 5
    assert not fast.pushed_cold


def test_faster_than_the_foam_melts() -> None:
    model = KerfModel(MATERIALS.materials["xps"], MATERIALS.wire, SPAN, 0.25)
    result = cut([(85, 50), (320, 50)], speed=model.max_speed(25) * 1.5, power=25)
    assert result.largest_lag > 20


def test_time_step_hardly_matters() -> None:
    def run(step: float) -> float:
        cutting = Cutting(CONFIG)
        cutting.place(BLOCK)
        cutting.advance(5, AxisPosition.square(85, 50), 33.5, False)
        x = 85.0
        while x < 320:
            x += 2.5 * step
            cutting.advance(step, AxisPosition.square(x, 50), 33.5, False)
        return sum(p.area for p in cutting.cross_sections()[1])

    removed = [BLOCK.length * BLOCK.height - run(step) for step in (0.005, 0.02, 0.5)]
    assert max(removed) / min(removed) < 1.02


def test_wire_heats_up_and_cools_down() -> None:
    cutting = Cutting(CONFIG)
    position = AxisPosition.square(0, 50)
    cutting.advance(20, position, 33.5, False)
    model = KerfModel(MATERIALS.materials["xps"], MATERIALS.wire, SPAN, 0.25)
    assert cutting.wire_temperature == pytest.approx(model.air_temperature(33.5), abs=1)
    cutting.advance(30, position, 0, False)
    assert cutting.wire_temperature == pytest.approx(20, abs=1)


def test_unknown_material_uses_the_default() -> None:
    cutting = Cutting(CONFIG)
    cutting.place(BLOCK, "balsa")
    assert cutting.material == "xps"


def test_circle_matches_its_target_with_a_compensated_path() -> None:
    kerf = 0.8
    radius = 30 + kerf / 2
    points = [(85.0, 50.0)]
    for i in range(181):
        angle = math.pi - 2 * math.pi * i / 180
        points.append((200 + radius * math.cos(angle), 50 + radius * math.sin(angle)))
    points.append((85.0, 50.0))
    result = cut(points, kerf=kerf)
    target = Polygon(ShapelyPoint(200, 50).buffer(30, quad_segs=90))
    piece = result.piece_like("left", target)
    assert piece
    deviation = compare(piece, target)
    assert deviation.too_large < 0.02
    assert deviation.too_small < 0.02
