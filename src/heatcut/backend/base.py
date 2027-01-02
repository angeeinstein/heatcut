"""Backend interface. All board-specific code sits behind `MachineBackend`.

Everything here must be something a real controller could report or do. Simulator ground
truth (lost steps, wire bow, wire temperature) must never be added to these types.

Units: mm, s, W, V, A.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from heatcut.axes import Axis, AxisPosition


class BackendError(Exception):
    """Base class for all backend errors."""


class CommandRejected(BackendError):
    """The controller refused a command, for example a jog while a job is running."""


class ConnectionLost(BackendError):
    """The controller cannot be reached. Its state is unknown."""


class MachineState(StrEnum):
    NOT_HOMED = "not_homed"
    HOMING = "homing"
    IDLE = "idle"
    JOGGING = "jogging"
    RUNNING = "running"
    PAUSING = "pausing"
    """Decelerating after a pause request."""
    PAUSED = "paused"
    RESUMING = "resuming"
    """Reheating the wire before motion continues."""
    ALARM = "alarm"
    EMERGENCY_STOP = "emergency_stop"


@dataclass(frozen=True, slots=True)
class HeaterStatus:
    commanded_power: float
    measured_voltage: float | None = None
    """None if the hardware cannot measure it."""
    measured_current: float | None = None
    """None if the hardware cannot measure it. Needed to detect a broken wire."""


@dataclass(frozen=True, slots=True)
class Program:
    """A complete job. G-code is internal and never something the user has to handle."""

    name: str
    gcode: str


@dataclass(frozen=True, slots=True)
class ProgramProgress:
    name: str
    line: int
    total_lines: int


@dataclass(frozen=True, slots=True)
class Overrides:
    """Changes to the running job, in percent of what it says."""

    speed: int = 100
    power: int = 100


@dataclass(frozen=True, slots=True)
class MachineStatus:
    state: MachineState
    position: AxisPosition
    """Where the controller believes the axes are, which is wrong after lost steps."""
    homed: frozenset[Axis]
    home_switches: Mapping[Axis, bool]
    """True where the switch is triggered."""
    heater: HeaterStatus
    program: ProgramProgress | None = None
    overrides: Overrides | None = None
    """Only while a job is active."""
    message: str | None = None
    """Reason for an alarm or emergency stop."""


class MachineBackend(ABC):
    """One controller board, real or simulated.

    Commands return once the controller has accepted them, not when the motion is finished;
    follow progress with `status`. They raise `CommandRejected` if the controller refuses and
    `ConnectionLost` if it cannot be reached.

    Heater rule: the controller side must turn the heater off by itself on emergency stop,
    alarm, cancel, job end, and when no `heartbeat` arrives within `heater.link_timeout`. A
    backend whose board cannot do this needs extra hardware that does.
    """

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def disconnect(self) -> None:
        """Turn the heater off, then close the connection."""

    @abstractmethod
    async def heartbeat(self) -> None:
        """Tell the controller that the application is alive.

        Only this call feeds the watchdog. `status` does not, so a forgotten status poll
        cannot keep the wire hot.
        """

    @abstractmethod
    async def status(self) -> MachineStatus: ...

    @abstractmethod
    async def home(self) -> None:
        """Home all axes and square the wire."""

    @abstractmethod
    async def jog(self, distance: Mapping[Axis, float], speed: float) -> None:
        """Move by a relative distance in mm. Axes not named stay where they are.

        `speed` in mm/s is that of the faster wire holder, measured in the x-z plane.
        """

    @abstractmethod
    async def stop_jog(self) -> None: ...

    @abstractmethod
    async def load(self, program: Program) -> None:
        """Transfer and check a whole job before it starts.

        The job then runs on the controller, so a slow connection cannot stall a hot wire.
        Raises `CommandRejected` for unknown commands or a job that breaks a limit.
        """

    @abstractmethod
    async def start(self) -> None:
        """Start the loaded job."""

    @abstractmethod
    async def pause(self) -> None:
        """Stop on the path without losing position and apply `heater.pause_power_fraction`."""

    @abstractmethod
    async def stop(self) -> None:
        """Brake and turn the heater off completely. Accepted in every state.

        A job is then paused and can be resumed. The position is kept, except during homing.
        """

    @abstractmethod
    async def resume(self) -> None:
        """Reheat for `heater.reheat_time`, then continue on the same path."""

    @abstractmethod
    async def change_overrides(self, now: Overrides, wanted: Overrides) -> None:
        """Change speed and power of the running job. `now` is what `status` reported last."""

    @abstractmethod
    async def cancel(self) -> None:
        """End the job and turn the heater off."""

    @abstractmethod
    async def set_heater_power(self, power: float) -> None:
        """Set the wire power in W for manual control. 0 turns the heater off."""

    @abstractmethod
    async def emergency_stop(self) -> None:
        """Stop motion and heater at once. Accepted in every state."""

    @abstractmethod
    async def reset(self) -> None:
        """Leave alarm or emergency stop. The machine must be homed again afterwards."""
