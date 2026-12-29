"""Machine configuration: every value carries its unit and how far it can be trusted.

Values live in a TOML file, never in code. `machine.toml` next to this module holds the
defaults. Units are part of the schema, so a value given in the wrong unit is rejected.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterator, Mapping
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from heatcut.axes import Axis

CHANGED_NOTE = "Set in HeatCut"


class Confidence(StrEnum):
    KNOWN = "known"
    MEASURED = "measured"
    APPROXIMATE = "approximate"
    ASSUMED = "assumed"
    """Our reading of incomplete information, to be confirmed."""
    PLACEHOLDER = "placeholder"
    """A sensible default with no knowledge of the real machine behind it."""

    @property
    def is_open(self) -> bool:
        """Open values must be listed in docs/OPEN_QUESTIONS.md."""
        return self in (Confidence.ASSUMED, Confidence.PLACEHOLDER)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Param(_Model):
    value: float
    unit: str
    confidence: Confidence
    note: str = ""


Positive = Annotated[float, Field(gt=0)]
NonNegative = Annotated[float, Field(ge=0)]


class Coordinate(Param):
    unit: Literal["mm"]


class Length(Param):
    value: Positive
    unit: Literal["mm"]


class Distance(Param):
    value: NonNegative
    unit: Literal["mm"]


class Speed(Param):
    value: Positive
    unit: Literal["mm/s"]


class Acceleration(Param):
    value: Positive
    unit: Literal["mm/s^2"]


class StepsPerMm(Param):
    value: Positive
    unit: Literal["steps/mm"]


class Duration(Param):
    value: NonNegative
    unit: Literal["s"]


class Resistance(Param):
    value: Positive
    unit: Literal["ohm"]


class Voltage(Param):
    value: Positive
    unit: Literal["V"]


class Current(Param):
    value: Positive
    unit: Literal["A"]


class Power(Param):
    value: Positive
    unit: Literal["W"]


class Fraction(Param):
    value: Annotated[float, Field(ge=0, le=1)]
    unit: Literal["1"]


class AxisTypeConfig(_Model):
    """Settings shared by the left and right axis of one direction."""

    min_position: Coordinate
    max_position: Coordinate
    max_speed: Speed
    acceleration: Acceleration
    steps_per_mm: StepsPerMm
    home_position: Coordinate
    homing_speed: Speed
    homing_latch_speed: Speed
    homing_backoff: Length

    @model_validator(mode="after")
    def _check(self) -> Self:
        low, high = self.min_position.value, self.max_position.value
        if low >= high:
            raise ValueError("min_position must be below max_position")
        if not low <= self.home_position.value <= high:
            raise ValueError("home_position must lie within the travel")
        if self.homing_backoff.value > high - low:
            raise ValueError("homing_backoff must not exceed the travel")
        if self.homing_speed.value > self.max_speed.value:
            raise ValueError("homing_speed must not exceed max_speed")
        if self.homing_latch_speed.value > self.homing_speed.value:
            raise ValueError("homing_latch_speed must not exceed homing_speed")
        return self


class WireConfig(_Model):
    span: Length
    cutting_length: Length
    diameter: Length
    resistance: Resistance
    max_extension: Length

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.cutting_length.value > self.span.value:
            raise ValueError("cutting_length must not exceed span")
        return self


class HeaterConfig(_Model):
    max_voltage: Voltage
    max_current: Current
    max_power: Power
    link_timeout: Duration
    max_stationary_hot: Duration
    pause_power_fraction: Fraction
    reheat_time: Duration

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.max_power.value > self.max_voltage.value * self.max_current.value:
            raise ValueError("max_power must not exceed max_voltage * max_current")
        if self.link_timeout.value <= 0:
            raise ValueError("link_timeout must be positive")
        if self.reheat_time.value > self.max_stationary_hot.value:
            raise ValueError("reheat_time must not exceed max_stationary_hot")
        return self


class TableConfig(_Model):
    """Holes for pins that a block is pushed against, in a square pattern."""

    pin_spacing: Distance
    """0 means that the table has no holes."""
    first_pin_x: Coordinate
    first_pin_y: Coordinate
    """From the left end of the wire."""
    pin_diameter: Length


class MachineConfig(_Model):
    name: str
    horizontal: AxisTypeConfig
    vertical: AxisTypeConfig
    wire: WireConfig
    heater: HeaterConfig
    table: TableConfig
    gcode_letters: dict[Axis, Annotated[str, Field(pattern=r"^[XYZABCUVW]$")]]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if set(self.gcode_letters) != set(Axis):
            raise ValueError("gcode_letters must name all four axes")
        if len(set(self.gcode_letters.values())) != len(Axis):
            raise ValueError("gcode_letters must be different for each axis")
        return self

    def axis(self, axis: Axis) -> AxisTypeConfig:
        return self.horizontal if axis.is_horizontal else self.vertical


def iter_params(model: BaseModel, prefix: str = "") -> Iterator[tuple[str, Param]]:
    """Yield every value in the configuration with its dotted path."""
    for name in type(model).model_fields:
        child = getattr(model, name)
        path = f"{prefix}{name}"
        if isinstance(child, Param):
            yield path, child
        elif isinstance(child, BaseModel):
            yield from iter_params(child, f"{path}.")


def with_values(config: MachineConfig, values: Mapping[str, float]) -> MachineConfig:
    """Replace values by their dotted path, for example `wire.span`. The result is checked."""
    data = config.model_dump()
    known = dict(iter_params(config))
    for path, value in values.items():
        if path not in known:
            raise ValueError(f"unknown machine value {path}")
        if value == known[path].value:
            continue
        *groups, name = path.split(".")
        group = data
        for key in groups:
            group = group[key]
        group[name] |= {"value": value, "confidence": Confidence.KNOWN, "note": CHANGED_NOTE}
    return MachineConfig.model_validate(data)


def default_machine_path() -> Path:
    return Path(__file__).with_name("machine.toml")


def load_machine_config(path: Path | None = None, values: Path | None = None) -> MachineConfig:
    """Load a machine file, or the defaults if no path is given.

    `values` is a JSON file with the values the user changed, if there is one.
    """
    with (path or default_machine_path()).open("rb") as file:
        config = MachineConfig.model_validate(tomllib.load(file))
    if values and values.is_file():
        config = with_values(config, json.loads(values.read_text()))
    return config
