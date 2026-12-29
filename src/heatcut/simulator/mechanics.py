"""Ground truth: where the machine really is, whatever the controller believes.

Only the simulator's own view and tests may look at this directly. The controller part sees
nothing but the home switches and the wire current.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.limits import wire_extension
from heatcut.simulator.settings import SimulatorSettings


class Mechanics:
    def __init__(self, config: MachineConfig, settings: SimulatorSettings) -> None:
        self._config = config
        self._settings = settings
        self._rng = random.Random(settings.seed)
        self.wire_broken = False
        self.overstretched = False
        """The wire broke because it was pulled too long."""
        self.stuck_switches: dict[Axis, bool] = {}
        """Switches that always report the given value."""
        self._true: dict[Axis, float] = {}
        for axes in ((Axis.LEFT_X, Axis.RIGHT_X), (Axis.LEFT_Z, Axis.RIGHT_Z)):
            limits = config.axis(axes[0])
            low, high = limits.min_position.value, limits.max_position.value
            gap = min(settings.start_misalignment, (high - low) / 4)
            middle = self._rng.uniform(low + gap, low + (high - low) / 2)
            for axis in axes:
                self._true[axis] = middle + self._rng.uniform(-gap / 2, gap / 2)
        self._commanded = dict.fromkeys(Axis, 0.0)
        self._bow_extension = 0.0
        self._trip_points: dict[Axis, float] = {}
        self.sample_switches()

    @property
    def position(self) -> AxisPosition:
        return AxisPosition(**{axis.value: self._true[axis] for axis in Axis})

    @property
    def wire_extension(self) -> float:
        """Extra length in mm for the distance between the towers and the bow of the wire."""
        return wire_extension(self._config.wire.span.value, self.position) + self._bow_extension

    def set_bow_extension(self, extension: float) -> None:
        self._bow_extension = extension
        self._check_wire_length()

    def zero(self, axis: Axis, commanded: float) -> None:
        """The controller redefines its position. Nothing moves."""
        self._commanded[axis] = commanded

    def renew_overstretched_wire(self) -> None:
        """A wire broken on purpose stays broken, so that the fault can be tried out."""
        if self.overstretched:
            self.wire_broken = self.overstretched = False
            self._bow_extension = 0.0

    def follow(self, commanded: Mapping[Axis, float]) -> None:
        """Motors follow the controller. Steps against an end stop are lost."""
        for axis, value in commanded.items():
            self._shift(axis, value - self._commanded[axis])
            self._commanded[axis] = value
        self._check_wire_length()

    def _check_wire_length(self) -> None:
        limit = self._config.wire.max_extension.value * self._settings.wire_break_factor
        if self.wire_extension > limit:
            self.wire_broken = self.overstretched = True

    def lose_steps(self, axis: Axis, distance: float) -> None:
        self._shift(axis, distance)

    def _shift(self, axis: Axis, distance: float) -> None:
        limits, margin = self._config.axis(axis), self._settings.end_stop_margin
        low, high = limits.min_position.value - margin, limits.max_position.value + margin
        self._true[axis] = min(high, max(low, self._true[axis] + distance))

    def home_direction(self, axis: Axis) -> int:
        limits = self._config.axis(axis)
        home = limits.home_position.value
        nearer_min = home - limits.min_position.value <= limits.max_position.value - home
        return -1 if nearer_min else 1

    def sample_switches(self) -> None:
        """Each approach finds the switch at a slightly different point."""
        for axis in Axis:
            home = self._config.axis(axis).home_position.value
            self._trip_points[axis] = home + self._rng.gauss(0, self._settings.switch_noise)

    def distance_to_switch(self, axis: Axis) -> float:
        """Distance to travel towards home until the switch triggers; infinite if stuck open."""
        if axis in self.stuck_switches:
            return 0.0 if self.stuck_switches[axis] else math.inf
        distance = (self._trip_points[axis] - self._true[axis]) * self.home_direction(axis)
        return distance if distance > 1e-9 else 0.0

    def switch_triggered(self, axis: Axis) -> bool:
        return self.distance_to_switch(axis) == 0.0
