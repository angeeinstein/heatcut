import csv
from pathlib import Path

import pytest

from heatcut.calibration import TestCut, fit, read_cuts
from heatcut.config import iter_params, load_machine_config
from heatcut.kerf import AMBIENT_C, KerfModel, load_materials

MATERIALS = load_materials()
XPS = MATERIALS.materials["xps"]
MODEL = KerfModel(XPS, MATERIALS.wire, 1080, 0.25)


def test_nothing_is_presented_as_calibrated() -> None:
    documented = (Path(__file__).parents[1] / "docs/OPEN_QUESTIONS.md").read_text(encoding="utf-8")
    params = [("wire." + path, p) for path, p in iter_params(MATERIALS.wire)]
    for key, foam in MATERIALS.materials.items():
        params += [(f"materials.{key}.{path}", p) for path, p in iter_params(foam)]
    for path, param in params:
        assert param.confidence.is_open
        assert f"`{path}`" in documented


@pytest.mark.parametrize("power", [25, 33.5, 50])
@pytest.mark.parametrize("speed", [0.5, 1.0, 2.5])
def test_heat_balance_closes(power: float, speed: float) -> None:
    kerf = MODEL.kerf(power, speed)
    temperature = MODEL.wire_temperature(power, speed)
    melting = speed * kerf * MODEL.melt_energy
    loss = MODEL.air_loss * (temperature - AMBIENT_C)
    assert (melting + loss) * MODEL.span == pytest.approx(power)
    assert MODEL.gap_conductance / kerf * (temperature - MODEL.melt_temperature) == pytest.approx(
        melting
    )
    assert MODEL.power_for(kerf, speed) == pytest.approx(power)


def test_kerf_shrinks_with_speed_and_grows_with_power() -> None:
    by_speed = [MODEL.kerf(33.5, v) for v in (0.5, 1, 2, 4, 8)]
    assert by_speed == sorted(by_speed, reverse=True)
    by_power = [MODEL.kerf(p, 2.5) for p in (20, 30, 40, 50)]
    assert by_power == sorted(by_power)


def test_limits_of_cutting() -> None:
    fastest = MODEL.max_speed(33.5)
    assert MODEL.kerf(33.5, fastest * 0.999) == pytest.approx(0.25, rel=0.01)
    assert MODEL.kerf(33.5, fastest * 2) == 0.25
    assert MODEL.max_speed(MODEL.lowest_power * 0.99) == 0
    with pytest.raises(ValueError):
        MODEL.kerf(33.5, 0)


def _made_up_cuts(points: list[tuple[float, float]]) -> tuple[KerfModel, list[TestCut]]:
    truth = KerfModel(XPS, MATERIALS.wire, 1080, 0.25)
    truth.air_loss *= 1.3
    truth.melt_energy *= 0.6
    truth.gap_conductance *= 1.8
    return truth, [TestCut(p, v, truth.kerf(p, v)) for p, v in points]


def test_fit_finds_the_values_behind_made_up_cuts() -> None:
    truth, cuts = _made_up_cuts([(p, v) for p in (28, 35, 45) for v in (1, 2.5, 4, 6)])
    result = fit(cuts, XPS, MATERIALS.wire, 1080, 0.25)
    assert result.largest_error < 0.02
    assert result.air_loss == pytest.approx(truth.air_loss, rel=0.05)
    assert result.melt_energy == pytest.approx(truth.melt_energy, rel=0.05)


def test_fit_works_with_a_single_cut_and_predicts_others_better_than_before() -> None:
    truth, [cut, other] = _made_up_cuts([(33.5, 2.5), (33.5, 4)])
    result = fit([cut], XPS, MATERIALS.wire, 1080, 0.25)
    assert result.largest_error < 0.05
    foam, wire = result.apply(XPS, MATERIALS.wire)
    fitted = KerfModel(foam, wire, 1080, 0.25)
    before = abs(MODEL.kerf(other.power, other.speed) - other.kerf)
    assert abs(fitted.kerf(other.power, other.speed) - other.kerf) < before / 2


def test_reading_test_cuts(tmp_path: Path) -> None:
    path = tmp_path / "cuts.csv"
    with path.open("w", newline="") as file:
        csv.writer(file).writerows([["power_w", "speed_mm_s", "kerf_mm"], [33.5, 2.5, 0.8]])
    assert read_cuts(path) == [TestCut(33.5, 2.5, 0.8)]
    path.write_text("power_w,speed_mm_s\n1,2\n")
    with pytest.raises(ValueError, match="cannot read"):
        read_cuts(path)
    with pytest.raises(ValueError, match="narrower"):
        fit([TestCut(30, 2, 0.1)], XPS, MATERIALS.wire, 1080, 0.25)


def test_span_and_diameter_come_from_the_machine() -> None:
    wire = load_machine_config().wire
    assert (wire.span.value, wire.diameter.value) == (1080, 0.25)
