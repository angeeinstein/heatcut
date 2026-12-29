"""The guided test cut, tried on foam whose true behaviour is known."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from heatcut.config import MachineConfig
from heatcut.foam import Setting, Slit, StripResult, design, evaluate, neighbours
from heatcut.jobs import Block, JobError, build_program
from heatcut.kerf import KerfModel, Materials, load_materials
from heatcut.simulator.cutting import FoamBlock, measure
from heatcut.simulator.virtual_cut import cut_program
from heatcut.slicer import FoamTest, SliceRequest, to_job
from heatcut.slicer.engine import slice_part

BLOCK = Block(x=300, length=140, height=100, width=600)


@dataclass(frozen=True)
class Done:
    test: FoamTest
    strips: list[float]
    slit: Slit | None


def changed(melting: float, drag: float) -> Materials:
    """XPS that needs more or less heat and holds the wire back more."""
    data = load_materials().model_dump()
    data["materials"]["xps"]["melt_energy"]["value"] *= melting
    data["materials"]["xps"]["drag"]["value"] *= drag
    return Materials.model_validate(data)


def requested(test: FoamTest, block: Block) -> SliceRequest:
    first = test.strips[0]
    return SliceRequest.model_validate(
        {
            "name": "Test",
            "shape": test.model_dump(),
            "block": block.model_dump(),
            "cutting": {"speed": first.speed, "power": first.power, "kerf": 0},
        }
    )


def carried_out(machine: MachineConfig, block: Block, materials: Materials) -> Done:
    """Cut the test in the simulator and measure as the user would."""
    test = design("xps", "Blue foam", block, machine)
    asked = requested(test, block)
    result = slice_part(asked, machine, Path())
    assert result.ok, result.checks
    done = cut_program(
        build_program(to_job(asked, result), machine).gcode,
        machine,
        FoamBlock(**block.model_dump()),
        materials=materials,
    )
    assert not done.pushed_cold
    found = measure(list(done.sections.values()))
    slit = None
    if test.slit:
        (measured,) = found.slits
        slit = Slit(side=round(measured.side, 1), middle=round(measured.middle, 1))
    else:
        assert not found.slits
    return Done(test, [piece.height for piece in found.pieces], slit)


@pytest.mark.parametrize(
    ("length", "height", "width", "strips"),
    [(140, 100, 900, 6), (300, 50, 600, 5), (90, 100, 300, 6), (140, 25, 500, 3)],
)
def test_the_test_finds_out_how_foam_behaves(
    length: float, height: float, width: float, strips: int, machine: MachineConfig
) -> None:
    block = Block(x=300, length=length, height=height, width=width)
    foam = changed(1.25, 10)
    done = carried_out(machine, block, foam)
    assert len(done.strips) == len(done.test.strips) == strips
    assert (done.slit is not None) == (width >= 400)
    results = [StripResult(thickness=round(t, 1)) for t in done.strips]
    found = evaluate(done.test, width, results, done.slit, machine)
    assert not found.warning
    assert found.careful.speed < found.normal.speed < found.fast.speed
    assert found.careful.power < found.normal.power < found.fast.power
    truth = KerfModel(foam.materials["xps"], foam.wire, machine.wire.span.value, 0.25)
    for setting in (found.careful, found.normal, found.fast):
        # The strips are measured to 0.1 mm.
        assert truth.kerf(setting.power, setting.speed) == pytest.approx(setting.kerf, abs=0.1)
    assert found.lag_known == (done.slit is not None)
    if width > 800:
        pull = foam.materials["xps"].drag.value * machine.wire.span.value**2 / 80
        expected = pull / ((found.normal.kerf / 0.25) ** 2 - 1)
        assert found.normal.lag == pytest.approx(expected, rel=0.3)


def test_strips_that_failed(machine: MachineConfig) -> None:
    test = design("xps", "Foam", BLOCK, machine)
    good = [StripResult(thickness=t) for t in (9.2, 9.4, 9.2, 9.45)]
    lost = StripResult(clean=False)
    found = evaluate(test, 600, [*good, lost, lost], None, machine)
    assert found.fast.speed == 2.5 and found.careful.speed == 1.5
    assert found.normal.lag == 0 and not found.lag_known
    only = evaluate(test, 600, [*good[:2], lost, lost, lost, lost], None, machine)
    assert only.careful.speed < only.normal.speed < only.fast.speed == 1.5
    for bad, text in (
        ([lost] * 6, "clean"),
        ([*good[:1], *[lost] * 5], "at least two"),
        ([StripResult(thickness=10.5)] * 6, "Strip 1"),
        (good, "each strip"),
    ):
        with pytest.raises(JobError, match=text):
            evaluate(test, 600, bad, None, machine)
    odd = [StripResult(thickness=t) for t in (9.7, 8.5, 9.7, 8.5, 9.7, 8.5)]
    assert evaluate(test, 600, odd, None, machine).warning
    with pytest.raises(JobError, match="deeper"):
        evaluate(test, 600, [*good, lost, lost], Slit(side=50, middle=60), machine)


def test_blocks_that_are_too_small(machine: MachineConfig) -> None:
    for change in ({"height": 15}, {"length": 60}):
        with pytest.raises(JobError, match="too thin or too short"):
            design("xps", "Foam", BLOCK.model_copy(update=change), machine)
    test = design("xps", "Foam", BLOCK, machine)
    smaller = BLOCK.model_copy(update={"height": 30})
    result = slice_part(requested(test, smaller), machine, Path())
    assert [c.id for c in result.checks if c.level == "error"] == ["block"]


def test_careful_and_fast_go_with_the_normal_setting(machine: MachineConfig) -> None:
    normal = Setting(speed=2.5, power=33, kerf=0.7, lag=1)
    careful, fast = neighbours(normal, "xps", machine)
    assert (careful.speed, fast.speed) == (1.5, 4)
    assert careful.power < 33 < fast.power <= 50
    assert careful.kerf == pytest.approx(0.7, abs=0.02)
    # The supply is too weak for the same gap at this speed.
    assert fast.kerf <= 0.7 and fast.lag >= 1
