"""Careful, normal and fast settings for a foam, estimated or worked out from a test cut.

All of it rests on the kerf model: once it fits the foam, it tells how much heat every speed needs.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from heatcut import calibration
from heatcut.config import MachineConfig
from heatcut.jobs import Block, JobError, max_wire_power
from heatcut.kerf import Foam, KerfModel, WirePhysics, load_materials
from heatcut.lag import bow_at, bow_in_block
from heatcut.slicer.foam_test import DEPTH_MM, places, thickness
from heatcut.slicer.models import FoamTest, TestStrip

GOOD_GAP = 2.8
"""Width of the gap in wire diameters. The reference cut on the old machine had about this one, and
its result was good. A wider gap loses detail, in a narrower one the wire trails more."""
_NARROWEST_GAP = 1.8
"""As much as a fast cut may save on heat."""
_SUPPLY_SHARE = 0.95
_SPEEDS = (1.5, 2.5, 4.0)
_GAPS = (3.2, 2.2)
"""What the test tries, in wire diameters: hotter and cooler than a good cut."""
_WIDEST_GAP_MM = 5.0
_BAD_FIT = 0.15
LAG_TEST_WIDTH_MM = 400.0
"""In a narrower block the bow is too shallow to measure with a ruler."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Setting(BaseModel):
    """How to cut a foam. Stored with materials, so unknown fields are ignored."""

    model_config = ConfigDict(extra="ignore", frozen=True, allow_inf_nan=False)

    speed: Annotated[float, Field(gt=0, le=100)]
    """Cutting speed in mm/s."""
    power: Annotated[float, Field(gt=0, le=10000)]
    """Wire power in W."""
    kerf: Annotated[float, Field(ge=0, le=20)] = 0
    """Full width of the melted gap in mm at this speed and power. 0 if it is not known."""
    lag: Annotated[float, Field(ge=0, le=50)] = 0
    """How far the wire trails behind, in mm. See `Cutting.lag`. 0 if it is not known."""


class StripResult(_Model):
    thickness: Annotated[float, Field(gt=0, le=100)] | None = None
    """Measured in mm. None if it could not be measured."""
    clean: bool = True


class Slit(_Model):
    """How deep a ruler goes into the slit, in mm."""

    side: Annotated[float, Field(gt=0, le=200)]
    middle: Annotated[float, Field(gt=0, le=200)]


class Settings(_Model):
    careful: Setting
    normal: Setting
    fast: Setting
    lag_known: bool
    warning: str = ""


def _model(foam: Foam, wire: WirePhysics, config: MachineConfig) -> KerfModel:
    return KerfModel(foam, wire, config.wire.span.value, config.wire.diameter.value)


def model_of(material: str, config: MachineConfig) -> KerfModel:
    """From textbook values. Unknown foams are taken as XPS."""
    known = load_materials()
    foam = known.materials.get(material.lower(), known.materials["xps"])
    return _model(foam, known.wire, config)


def lag_from_drag(material: str, kerf: float, config: MachineConfig) -> float:
    """Lag in mm with foam along the whole wire, from textbook values."""
    known = load_materials()
    foam = known.materials.get(material.lower(), known.materials["xps"])
    pull = foam.drag.value * config.wire.span.value**2 / (8 * known.wire.tension.value)
    return round(min(pull / _grip(kerf, config), 50), 1)


def _grip(kerf: float, config: MachineConfig) -> float:
    """The lag is inversely proportional to this: a wide gap means that heat is plentiful."""
    return max((kerf / config.wire.diameter.value) ** 2 - 1, 0.05)


def _with_heat_for(
    model: KerfModel, speed: float, kerf: float, config: MachineConfig
) -> tuple[float, float, float]:
    """Speed, power and gap. Slower or with a narrower gap where the supply is too weak."""
    limit = _SUPPLY_SHARE * max_wire_power(config)
    power = model.power_for(kerf, speed)
    if power > limit:
        narrowest = min(kerf, _NARROWEST_GAP * config.wire.diameter.value)
        # The power grows evenly with the speed.
        idle = model.power_for(narrowest, 0)
        if idle >= limit:
            raise JobError("The wire supply is too weak for this foam.")
        possible = (limit - idle) / (model.power_for(narrowest, speed) - idle) * speed
        speed, power = min(speed, possible), limit
        kerf = model.kerf(power, speed)
    return speed, power, kerf


def neighbours(normal: Setting, material: str, config: MachineConfig) -> tuple[Setting, Setting]:
    """A careful and a fast setting to go with a normal one, from textbook values."""
    model = model_of(material, config)
    usual = model.kerf(normal.power, normal.speed)

    def other(share: float) -> Setting:
        try:
            speed, power, kerf = _with_heat_for(model, normal.speed * share, usual, config)
        except JobError:
            return normal
        lag = normal.lag * _grip(usual, config) / _grip(kerf, config)
        return Setting(
            speed=round(speed, 1) or normal.speed,
            power=round(power, 1),
            kerf=round(normal.kerf * kerf / usual, 2),
            lag=round(min(lag, 50), 1),
        )

    return other(0.6), other(1.6)


def design(like: str, name: str, block: Block, config: MachineConfig) -> FoamTest:
    """Choose the strips for a block. The safest come first, and fewer in thin foam."""
    model = model_of(like, config)
    limit = _SUPPLY_SHARE * max_wire_power(config)
    room = len(places(block))
    if room < 3:
        raise JobError(
            "The foam is too thin or too short for the test. "
            f"It must be at least 25 mm thick and {2 * DEPTH_MM + 20:.0f} mm long."
        )
    diameter = config.wire.diameter.value
    strips = []
    for speed in _SPEEDS:
        for gap in _GAPS:
            power = min(limit, model.power_for(gap * diameter, speed))
            if model.max_speed(power) > 1.2 * speed:
                strips.append(TestStrip(speed=speed, power=round(power, 1)))
    if not strips:
        raise JobError("The wire supply is too weak for this test.")
    slit = strips[-2] if len(strips) > 1 else strips[-1]
    with_slit = block.width >= LAG_TEST_WIDTH_MM
    room -= with_slit
    # What says least about the foam goes first.
    for least in (1, 4, 2, 3):
        if len(strips) > room and least < len(strips):
            strips.pop(least)
    return FoamTest(
        name=name,
        like=like,
        thickness=thickness(block),
        strips=tuple(strips[:room]),
        slit=slit if with_slit else None,
    )


@dataclass(frozen=True, slots=True)
class _Fitted:
    model: KerfModel
    largest_error: float


def _fit(test: FoamTest, results: Sequence[StripResult], config: MachineConfig) -> _Fitted:
    diameter = config.wire.diameter.value
    cuts = []
    for number, (strip, result) in enumerate(zip(test.strips, results, strict=True), start=1):
        if result.thickness is None:
            continue
        kerf = test.thickness - result.thickness
        if not diameter <= kerf <= _WIDEST_GAP_MM:
            raise JobError(
                f"Strip {number} cannot be {result.thickness:g} mm thick. It must be thinner than "
                f"{test.thickness:g} mm by at least the wire. Measure it again, or leave it out."
            )
        cuts.append(calibration.TestCut(strip.power, strip.speed, kerf))
    if len(cuts) < 2:
        raise JobError("Measure at least two strips.")
    known = load_materials()
    start = known.materials.get(test.like, known.materials["xps"])
    found = calibration.fit(cuts, start, known.wire, config.wire.span.value, diameter)
    foam, wire = found.apply(start, known.wire)
    return _Fitted(_model(foam, wire, config), found.largest_error)


def _before_turning_back(left: float, speed: float, config: MachineConfig) -> float:
    """The lag during the cut, from the bow that is left at the end of the slit.

    While the towers slow down and turn back, the middle of the wire still creeps on.
    """

    def remaining(lag: float) -> float:
        step, delay = 0.002, lag / speed
        behind, crept, velocity = lag, 0.0, speed
        while behind > 0:
            velocity = max(
                velocity - config.horizontal.acceleration.value * step,
                -config.horizontal.max_speed.value,
            )
            creep = behind / delay * step
            crept += creep
            behind += velocity * step - creep
        return lag - crept + stopping

    stopping = speed**2 / (2 * config.horizontal.acceleration.value)
    low, high = left, 2 * left + 10
    for _ in range(30):
        middle = (low + high) / 2
        low, high = (middle, high) if remaining(middle) < left else (low, middle)
    return low if left else 0.0


def evaluate(
    test: FoamTest,
    width: float,
    results: Sequence[StripResult],
    slit: Slit | None,
    config: MachineConfig,
) -> Settings:
    """What the measured strips say about the foam. `width` is the one of the block."""
    if len(results) != len(test.strips):
        raise JobError("There must be one result for each strip.")
    clean = sorted(
        {s.speed for s, r in zip(test.strips, results, strict=True) if r.clean and r.thickness}
    )
    if not clean:
        raise JobError(
            "No strip came out clean, so there is nothing to recommend. "
            "Try the test again with a foam that is more alike."
        )
    fitted = _fit(test, results, config)
    model, good = fitted.model, GOOD_GAP * config.wire.diameter.value
    span = config.wire.span.value

    lag_with_grip = 0.0
    if slit and test.slit:
        bow = slit.side - slit.middle
        if bow < -1:
            raise JobError("The slit cannot be deeper in the middle than at the side.")
        left = max(0.0, bow) / (1 - bow_at(span, width, width / 2))
        in_middle = _before_turning_back(left, test.slit.speed, config)
        whole = in_middle / bow_in_block(span, width)
        lag_with_grip = whole * _grip(model.kerf(test.slit.power, test.slit.speed), config)

    def setting(speed: float) -> Setting:
        speed, power, kerf = _with_heat_for(model, speed, good, config)
        return Setting(
            speed=round(speed, 1),
            power=round(power, 1),
            kerf=round(kerf, 2),
            lag=round(min(50.0, lag_with_grip / _grip(kerf, config)), 1),
        )

    slow, fast = clean[0], clean[-1]
    if slow == fast:
        slow = 0.6 * fast
    warnings = []
    if fitted.largest_error > _BAD_FIT:
        warnings.append(
            "The measurements do not fit together well. Measure the strips again if you can."
        )
    return Settings(
        careful=setting(slow),
        normal=setting(math.sqrt(slow * fast)),
        fast=setting(fast),
        lag_known=bool(slit and test.slit),
        warning=" ".join(warnings),
    )
