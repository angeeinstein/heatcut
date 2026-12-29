"""How wide a hot wire cuts: kerf, wire temperature and highest cutting speed.

The kerf is the full width in mm of the slot the wire leaves, measured across the cut in the
x-z plane at one place along the wire. A path must be offset by half of it.

UNCALIBRATED. The model is an energy balance with textbook values, see docs/WIRE_PHYSICS.md.
It is meant to be fitted to test cuts (`heatcut.calibration`) before it is trusted.

Per mm of wire, in steady state:

    power = air_loss * (T - ambient) + speed * kerf * melt_energy
    speed * kerf * melt_energy = gap_conductance / kerf * (T - melt_temperature)
"""

from __future__ import annotations

import math
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from heatcut.config.machine import Param, Positive, _Model

AMBIENT_C = 20.0


class AirLoss(Param):
    value: Positive
    unit: Literal["W/(mm K)"]


class HeatCapacity(Param):
    value: Positive
    unit: Literal["J/(mm K)"]


class Force(Param):
    value: Positive
    unit: Literal["N"]


class MeltEnergy(Param):
    value: Positive
    unit: Literal["J/mm^3"]


class MeltTemperature(Param):
    value: Annotated[float, Field(gt=AMBIENT_C)]
    unit: Literal["C"]


class GapConductance(Param):
    value: Positive
    unit: Literal["W/K"]


class LineForce(Param):
    value: Positive
    unit: Literal["N/mm"]


class WirePhysics(_Model):
    air_loss: AirLoss
    heat_capacity: HeatCapacity
    tension: Force


class Foam(_Model):
    name: str
    melt_energy: MeltEnergy
    melt_temperature: MeltTemperature
    gap_conductance: GapConductance
    drag: LineForce


class Materials(_Model):
    wire: WirePhysics
    materials: dict[Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,40}$")], Foam]


def default_materials_path() -> Path:
    return Path(__file__).parent / "config" / "materials.toml"


def load_materials(path: Path | None = None) -> Materials:
    with (path or default_materials_path()).open("rb") as file:
        return Materials.model_validate(tomllib.load(file))


class KerfModel:
    """The steady cut of one foam with one wire."""

    def __init__(self, foam: Foam, wire: WirePhysics, span: float, diameter: float) -> None:
        self.span = span
        self.diameter = diameter
        self.air_loss = wire.air_loss.value
        self.melt_energy = foam.melt_energy.value
        self.melt_temperature = foam.melt_temperature.value
        self.gap_conductance = foam.gap_conductance.value

    def _spare_power(self, power: float) -> float:
        """Power in W/mm left for melting once the wire is at melting temperature."""
        return power / self.span - self.air_loss * (self.melt_temperature - AMBIENT_C)

    @property
    def lowest_power(self) -> float:
        """Below this power in W the wire never gets hot enough to cut."""
        return self.span * self.air_loss * (self.melt_temperature - AMBIENT_C)

    def max_speed(self, power: float) -> float:
        """Fastest cut in mm/s: the slot is then just as wide as the wire. 0 if too cold."""
        losses = 1 + self.air_loss * self.diameter / self.gap_conductance
        return max(0.0, self._spare_power(power)) / (self.melt_energy * self.diameter * losses)

    def kerf(self, power: float, speed: float) -> float:
        """Kerf in mm at a wire power in W and a local wire speed in mm/s.

        Never less than the wire diameter. Beyond `max_speed` the wire cannot follow at all.
        """
        if speed <= 0:
            raise ValueError("the kerf is only defined for a moving wire")
        spare = self._spare_power(power)
        if spare <= 0:
            return self.diameter
        b = speed * self.melt_energy
        a = b * self.air_loss / self.gap_conductance
        return max(self.diameter, 2 * spare / (b + math.sqrt(b * b + 4 * a * spare)))

    def power_for(self, kerf: float, speed: float) -> float:
        """Wire power in W that gives this kerf at this speed."""
        melting = speed * kerf * self.melt_energy
        overheat = melting * kerf / self.gap_conductance
        rise = self.melt_temperature - AMBIENT_C + overheat
        return self.span * (self.air_loss * rise + melting)

    def wire_temperature(self, power: float, speed: float) -> float:
        """Temperature in degrees C of the wire inside the foam during a steady cut."""
        in_air = self.air_temperature(power)
        if self._spare_power(power) <= 0:
            return in_air
        kerf = self.kerf(power, speed)
        overheat = speed * kerf * kerf * self.melt_energy / self.gap_conductance
        return min(in_air, self.melt_temperature + overheat)

    def air_temperature(self, power: float) -> float:
        """Temperature in degrees C of the wire outside the foam."""
        return AMBIENT_C + power / self.span / self.air_loss
