"""The wire's lag: its shape, and how the slicer makes up for it."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
import shapely

from heatcut.config import MachineConfig
from heatcut.jobs import build_program
from heatcut.kerf import KerfModel, Materials, load_materials
from heatcut.lag import bow_at, bow_in_block
from heatcut.limits import check_position
from heatcut.simulator.cutting import FoamBlock
from heatcut.simulator.virtual_cut import cut_program
from heatcut.slicer import SliceRequest, SliceResult, to_job
from heatcut.slicer.contours import RingPair
from heatcut.slicer.engine import slice_part

SPAN = 1080.0
BLOCK = {"x": 900, "length": 200, "height": 100, "width": 600}
RECTANGLE = {"kind": "rectangle", "length": 150, "height": 50}
WING = {
    "kind": "wing_panel",
    "left_airfoil": {"kind": "naca", "code": "2412"},
    "left_chord": 170,
    "right_chord": 120,
    "span": 600,
}


def test_shape_of_the_bow() -> None:
    assert bow_in_block(SPAN, SPAN) == 1
    assert bow_in_block(SPAN, 300) < bow_in_block(SPAN, 600) < 1
    for width in (100, 600, SPAN):
        assert bow_at(SPAN, width, 0) == 1
        assert bow_at(SPAN, width, SPAN / 2) == pytest.approx(0)
        # No jump at the face of the foam.
        beside = bow_at(SPAN, width, width / 2 - 1e-6), bow_at(SPAN, width, width / 2 + 1e-6)
        assert beside[0] == pytest.approx(beside[1], abs=1e-6)


def draggy(drag: float) -> tuple[Materials, float, float]:
    """Foam that holds the wire back more. Also returns the kerf and lag in a steady cut."""
    known = load_materials()
    data = known.model_dump()
    data["materials"]["xps"]["drag"]["value"] = drag
    model = KerfModel(known.materials["xps"], known.wire, SPAN, 0.25)
    kerf = model.kerf(33, 2.5)
    lag = drag * SPAN**2 / (8 * known.wire.tension.value) / ((kerf / 0.25) ** 2 - 1)
    return Materials.model_validate(data), kerf, lag


def sliced(
    shape: dict[str, Any], kerf: float, lag: float, machine: MachineConfig, **changes: Any
) -> tuple[SliceRequest, SliceResult]:
    asked = SliceRequest.model_validate(
        {
            "name": "Test",
            "shape": shape,
            "block": BLOCK,
            "cutting": {"speed": 2.5, "power": 33, "kerf": kerf, "lag": lag},
            **changes,
        }
    )
    from pathlib import Path

    return asked, slice_part(asked, machine, Path())


@pytest.mark.parametrize("shape", [RECTANGLE, WING], ids=lambda s: s["kind"])
def test_correction_keeps_the_shape(shape: dict[str, Any], machine: MachineConfig) -> None:
    materials, kerf, lag = draggy(1e-3)
    assert 1.5 < lag < 2.5

    def cut_into(corrected: float) -> tuple[float, float]:
        asked, result = sliced(shape, kerf, corrected, machine)
        assert result.ok, result.checks
        program = build_program(to_job(asked, result), machine).gcode
        done = cut_program(program, machine, FoamBlock(**BLOCK), materials=materials)
        errors = []
        for face, t in (("left", 0.0), ("middle", 0.5)):
            ring = result.foam_target[0]
            target = shapely.Polygon(RingPair(np.array(ring.left), np.array(ring.right)).at(t))
            piece = done.piece_like(face, target)
            assert piece is not None
            # Blunt, because no hot wire keeps the last tenths of a sharp trailing edge.
            border = shapely.segmentize(target.buffer(-0.3).buffer(0.3).exterior, 0.5)
            points = shapely.points(shapely.get_coordinates(border))
            missing = np.asarray(points)[~shapely.contains(piece, points)]
            errors.append(float(np.max(shapely.distance(missing, piece), initial=0)))
        return errors[0], errors[1]

    assert max(cut_into(0)) > 0.18
    assert max(cut_into(lag)) < 0.12


def test_without_lag_nothing_changes(machine: MachineConfig) -> None:
    _, plain = sliced(RECTANGLE, 0.8, 0, machine)
    _, ahead = sliced(RECTANGLE, 0.8, 2, machine)
    assert not any(c.id == "lag" for c in plain.checks)
    assert any(c.id == "lag" and c.level == "ok" for c in ahead.checks)
    # The path of the wire is the same, only the towers move differently.
    assert set(plain.path_left) == set(ahead.path_left)
    assert set(plain.holders) != set(ahead.holders)
    assert ahead.times[-1] < plain.times[-1] * 1.02


def test_a_large_lag_is_a_warning(machine: MachineConfig) -> None:
    small = {"kind": "rectangle", "length": 20, "height": 10}
    _, result = sliced(small, 0.8, 12, machine)
    assert any(c.id == "lag" and c.level == "warning" for c in result.checks)


def test_the_correction_stays_within_the_travel(machine: MachineConfig) -> None:
    low = {"kind": "rectangle", "length": 150, "height": 88}
    _, result = sliced(low, 0.8, 30, machine)
    assert not any(c.id == "reach" and c.level == "error" for c in result.checks)
    for holder in result.holders:
        assert min(holder[1], holder[3]) >= 0
    _, bows = sliced(low, 0.8, 5, machine, corner_bow=3)
    asked, _ = sliced(low, 0.8, 5, machine, corner_bow=3)
    assert all(check_position(machine, c.target) == [] for c in to_job(asked, bows).cuts)
