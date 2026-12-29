"""Fit the kerf model to real test cuts.

    python -m heatcut.calibration cuts.csv --material xps

The CSV file has the columns power_w, speed_mm_s and kerf_mm, one row per test cut. Cut with
both towers moving together, so that the speed is the same along the wire, and measure the full
width of the slot.

With few cuts the result stays close to the starting values; each further cut at a different
speed or power narrows it down. Melting temperature is not fitted, because it cannot be told
apart from the loss to air with kerf measurements alone.
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from heatcut.config import load_machine_config
from heatcut.kerf import Foam, KerfModel, WirePhysics, load_materials

_KERF_ERROR = 0.05
"""Assumed relative measuring error of a kerf."""
_PRIOR = np.array([0.4, 0.5, 1.0])
"""How far the starting values may be off, as standard deviation of the logarithm: air loss,
melting energy, gap conductance."""


@dataclass(frozen=True, slots=True)
class TestCut:
    __test__ = False  # not a pytest class

    power: float
    speed: float
    kerf: float


@dataclass(frozen=True, slots=True)
class Fit:
    air_loss: float
    melt_energy: float
    gap_conductance: float
    predictions: tuple[float, ...]
    """Kerf in mm for each test cut with the fitted values."""
    largest_error: float
    """Largest relative difference between prediction and measurement."""

    def apply(self, foam: Foam, wire: WirePhysics) -> tuple[Foam, WirePhysics]:
        fitted = {"confidence": "measured", "note": "Fitted to test cuts"}

        def changed(value: float) -> dict[str, object]:
            return {"value": value, **fitted}

        foam_data, wire_data = foam.model_dump(), wire.model_dump()
        foam_data["melt_energy"] |= changed(self.melt_energy)
        foam_data["gap_conductance"] |= changed(self.gap_conductance)
        wire_data["air_loss"] |= changed(self.air_loss)
        return Foam.model_validate(foam_data), WirePhysics.model_validate(wire_data)


def fit(
    cuts: Sequence[TestCut], foam: Foam, wire: WirePhysics, span: float, diameter: float
) -> Fit:
    """Least squares on relative kerf errors, held near the starting values where data is thin."""
    if not cuts:
        raise ValueError("at least one test cut is needed")
    if any(min(cut.power, cut.speed, cut.kerf) <= 0 for cut in cuts):
        raise ValueError("power, speed and kerf must all be above 0")
    if any(cut.kerf < diameter for cut in cuts):
        raise ValueError(f"a kerf cannot be narrower than the wire ({diameter:g} mm)")
    model = KerfModel(foam, wire, span, diameter)
    names = ("air_loss", "melt_energy", "gap_conductance")
    start = np.array([getattr(model, name) for name in names])

    def predict(logs: NDArray[np.float64]) -> list[float]:
        for name, value in zip(names, start * np.exp(logs), strict=True):
            setattr(model, name, float(value))
        # Compare in power instead of kerf where the wire would not cut at all.
        return [model.power_for(cut.kerf, cut.speed) for cut in cuts]

    def residuals(logs: NDArray[np.float64]) -> NDArray[np.float64]:
        powers = predict(logs)
        misfit = []
        for cut, power in zip(cuts, powers, strict=True):
            # Turn the kerf error into the power error it causes, which is always defined.
            wider = model.power_for(cut.kerf * (1 + _KERF_ERROR), cut.speed)
            misfit.append((power - cut.power) / (wider - power))
        return np.concatenate([np.array(misfit), logs / _PRIOR])

    logs = np.zeros(3)
    current = residuals(logs)
    damping = 1e-3
    for _ in range(200):
        jacobian = np.empty((len(current), 3))
        for i in range(3):
            step = np.zeros(3)
            step[i] = 1e-5
            jacobian[:, i] = (residuals(logs + step) - residuals(logs - step)) / 2e-5
        normal = jacobian.T @ jacobian
        change = np.linalg.solve(normal + damping * np.diag(np.diag(normal)), -jacobian.T @ current)
        change = np.clip(change, -1, 1)
        candidate = residuals(logs + change)
        if candidate @ candidate <= current @ current:
            logs, current, damping = logs + change, candidate, damping / 5
            if np.abs(change).max() < 1e-9:
                break
        else:
            damping *= 10
            if damping > 1e12:
                break
    predict(logs)
    kerfs = tuple(model.kerf(cut.power, cut.speed) for cut in cuts)
    errors = [abs(k / cut.kerf - 1) for k, cut in zip(kerfs, cuts, strict=True)]
    return Fit(model.air_loss, model.melt_energy, model.gap_conductance, kerfs, max(errors))


def read_cuts(path: Path) -> list[TestCut]:
    with path.open(newline="", encoding="utf-8-sig") as file:
        rows = csv.DictReader(file)
        try:
            cuts = [
                TestCut(float(r["power_w"]), float(r["speed_mm_s"]), float(r["kerf_mm"]))
                for r in rows
            ]
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"cannot read {path.name}: {error!r}") from error
    if not all(math.isfinite(v) for cut in cuts for v in (cut.power, cut.speed, cut.kerf)):
        raise ValueError(f"{path.name} contains a value that is not a number")
    return cuts


def main() -> None:
    materials = load_materials()
    parser = argparse.ArgumentParser(prog="python -m heatcut.calibration")
    parser.add_argument("cuts", type=Path, help="CSV file: power_w, speed_mm_s, kerf_mm")
    parser.add_argument("--material", choices=sorted(materials.materials), default="xps")
    arguments = parser.parse_args()
    config = load_machine_config()
    foam = materials.materials[arguments.material]
    try:
        cuts = read_cuts(arguments.cuts)
        result = fit(cuts, foam, materials.wire, config.wire.span.value, config.wire.diameter.value)
    except (OSError, ValueError) as error:
        sys.exit(str(error))

    print(f"{'power W':>9} {'speed mm/s':>11} {'measured mm':>12} {'model mm':>9}")
    for cut, kerf in zip(cuts, result.predictions, strict=True):
        print(f"{cut.power:9.1f} {cut.speed:11.2f} {cut.kerf:12.2f} {kerf:9.2f}")
    print(f"\nLargest difference: {result.largest_error:.0%}")
    if len(cuts) < 4:
        print("Fewer than four cuts: the starting values still have a strong influence.")
    print("\nValues for src/heatcut/config/materials.toml:")
    print(f"  wire.air_loss = {result.air_loss:.3g} W/(mm K)")
    print(f"  materials.{arguments.material}.melt_energy = {result.melt_energy:.3g} J/mm^3")
    print(f"  materials.{arguments.material}.gap_conductance = {result.gap_conductance:.3g} W/K")


if __name__ == "__main__":
    main()
