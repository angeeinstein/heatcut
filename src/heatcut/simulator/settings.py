"""Behaviour of the simulated mechanics. These are model settings, not machine data."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SimulatorSettings:
    seed: int = 1
    switch_noise: float = 0.02
    """Standard deviation in mm of the point where a home switch triggers."""
    end_stop_margin: float = 5.0
    """Distance in mm between the end of the travel and the mechanical end stop."""
    start_misalignment: float = 20.0
    """Largest difference in mm between the towers at power-on."""
    junction_deviation: float = 0.01
    """grbl's cornering setting in mm: higher means faster through corners."""
    wire_break_factor: float = 1.25
    """The wire breaks when stretched to this multiple of `wire.max_extension`."""
