"""Pins in the table that a block is pushed against. They stand on its side towards zero."""

from __future__ import annotations

import math

from heatcut.config import MachineConfig
from heatcut.jobs import Block
from heatcut.slicer.models import Pin

_TOUCHING_MM = 0.05


def _first(config: MachineConfig) -> float:
    """Where a block begins that rests against the first row."""
    return config.table.first_pin_x.value + config.table.pin_diameter.value / 2


def snapped(config: MachineConfig, x: float, lowest: float) -> float:
    """The place next to x where a block rests against pins. x itself if the table has none."""
    spacing = config.table.pin_spacing.value
    if not spacing:
        return x
    first = _first(config)
    row = max(round((x - first) / spacing), math.ceil((lowest - first) / spacing - 1e-9), 0)
    return round(first + row * spacing, 3)


def pins_for(config: MachineConfig, block: Block) -> tuple[Pin, ...]:
    """Two pins, as far apart as the side of the block allows."""
    table = config.table
    spacing = table.pin_spacing.value
    if not spacing:
        return ()
    row = round((block.x - _first(config)) / spacing)
    if row < 0 or abs(_first(config) + row * spacing - block.x) > _TOUCHING_MM:
        return ()
    span, radius = config.wire.span.value, table.pin_diameter.value / 2
    start, first = (span - block.width) / 2, table.first_pin_y.value
    low = max(0, math.ceil((start + radius - first) / spacing - 1e-9))
    high = math.floor((start + block.width - radius - first) / spacing + 1e-9)
    if high <= low:
        return ()
    x = table.first_pin_x.value + row * spacing
    return tuple(
        Pin(x=round(x, 3), y=round(first + hole * spacing, 3), row=row + 1, hole=hole + 1)
        for hole in (low, high)
    )
