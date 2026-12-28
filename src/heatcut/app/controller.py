"""Supervises the machine: connection, live state, safety rules and commands.

Uses only what a real controller reports. Everything else in the application goes through this
class, never to the backend directly.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from heatcut.axes import Axis, AxisPosition
from heatcut.backend import (
    BackendError,
    CommandRejected,
    ConnectionLost,
    MachineBackend,
    MachineState,
    MachineStatus,
)
from heatcut.config import MachineConfig
from heatcut.jobs import Job, blocked_approach, build_program, max_wire_power
from heatcut.jogging import allowed_fraction, allowed_speed, longest_holder_move

log = logging.getLogger(__name__)

POLL_INTERVAL_S = 0.1
RECONNECT_DELAY_S = 1.0
CONNECT_TIMEOUT_S = 20.0
"""Includes starting the simulator."""
HOLD_LEASE_S = 0.5
"""A held jog button must be confirmed this often, or the motion stops."""
_STILL_MM = 0.01

JOB_STATES = frozenset(
    {MachineState.RUNNING, MachineState.PAUSING, MachineState.PAUSED, MachineState.RESUMING}
)
_RESTING_STATES = frozenset(
    {
        MachineState.NOT_HOMED,
        MachineState.IDLE,
        MachineState.ALARM,
        MachineState.EMERGENCY_STOP,
    }
)

Level = Literal["info", "warning", "error"]


@dataclass(frozen=True, slots=True)
class Event:
    id: int
    time: float
    """Seconds since the epoch."""
    level: Level
    text: str


class MachineController:
    """One instance per machine. `run` must be active for anything to work."""

    def __init__(
        self,
        connect: Callable[[], Awaitable[MachineBackend]],
        config: MachineConfig,
        *,
        locked: Callable[[], str | None] = lambda: None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`connect` returns a connected backend; it is called again after every loss.

        `locked` returns a reason while nothing may be started, for example during an update.
        """
        self.config = config
        self.status: MachineStatus | None = None
        """Last reported status, or None while the machine cannot be reached."""
        self.job: Job | None = None
        """The job that was started last."""
        self.offline_reason = "Connecting."
        self.events: deque[Event] = deque(maxlen=100)
        self._connect = connect
        self._locked = locked
        self._connected_backend: MachineBackend | None = None
        self._switch = asyncio.Event()
        self._clock = clock
        self._command_lock = asyncio.Lock()
        self._stop_count = 0
        self._next_event = 1
        self._offline_reported = False
        self._hold: tuple[str, float] | None = None
        self._hot_at: tuple[AxisPosition, float] | None = None

    @property
    def connected(self) -> bool:
        return self.status is not None

    @property
    def busy(self) -> bool:
        """True while a restart of the application would interrupt something."""
        return self.status is not None and self.status.state not in _RESTING_STATES

    @property
    def _backend(self) -> MachineBackend:
        if self._connected_backend is None:
            raise ConnectionLost("The machine is not connected.")
        return self._connected_backend

    # Supervision

    async def run(self) -> None:
        """Keep the connection and watch the machine until cancelled."""
        try:
            while True:
                self._switch.clear()
                try:
                    async with asyncio.timeout(CONNECT_TIMEOUT_S):
                        self._connected_backend = await self._connect()
                    await self._supervise()
                    self.offline_reason = "Connecting."
                except (BackendError, OSError, TimeoutError) as error:
                    self._went_offline(error)
                await self._disconnect()
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(RECONNECT_DELAY_S):
                        await self._switch.wait()
        finally:
            await self._disconnect()

    def reconnect(self) -> None:
        """Connect again, because another machine was chosen."""
        self._switch.set()

    async def _supervise(self) -> None:
        while not self._switch.is_set():
            # One loop for both: if the status hangs, the heartbeat stops as well and the
            # controller switches the heater off.
            async with asyncio.timeout(self.config.heater.link_timeout.value):
                await self._backend.heartbeat()
                status = await self._backend.status()
            self._take(status)
            try:
                await self._apply_rules(status)
            except CommandRejected as error:
                self._event("warning", str(error))
            await asyncio.sleep(POLL_INTERVAL_S)

    def _take(self, status: MachineStatus) -> None:
        before, self.status = self.status, status
        if before is None:
            self._offline_reported = False
            self._event("info", "Connected to the machine.")
        old = before.state if before else None
        if status.state == old:
            return
        if status.state is MachineState.ALARM:
            self._event("error", f"Alarm: {status.message or 'no reason reported'}")
        elif status.state is MachineState.EMERGENCY_STOP:
            self._event("error", "Emergency stop.")
        elif old is MachineState.HOMING and status.state is MachineState.IDLE:
            self._event("info", "Homing finished.")
        elif old in JOB_STATES and status.state is MachineState.IDLE:
            self._event("info", "The job has ended.")

    async def _apply_rules(self, status: MachineStatus) -> None:
        now = self._clock()
        if self._hold and now > self._hold[1]:
            self._hold = None
            await self._backend.stop_jog()

        # A hot wire must not stand still. During jobs and pauses the controller sees to that.
        if (
            status.state not in (MachineState.IDLE, MachineState.JOGGING)
            or status.heater.commanded_power <= 0
        ):
            self._hot_at = None
        elif self._hot_at is None or self._moved(self._hot_at[0], status.position):
            self._hot_at = (status.position, now)
        elif now - self._hot_at[1] >= self.config.heater.max_stationary_hot.value:
            self._hot_at = None
            await self._backend.set_heater_power(0)
            self._event("warning", "Wire switched off, because it was hot without moving.")

    @staticmethod
    def _moved(a: AxisPosition, b: AxisPosition) -> bool:
        return any(abs(a[axis] - b[axis]) > _STILL_MM for axis in Axis)

    def _went_offline(self, error: Exception) -> None:
        self.status = None
        self.offline_reason = str(error) or "The machine does not answer."
        self._hold = None
        self._hot_at = None
        self._stop_count += 1  # a job that is still being transferred must not start later
        if not self._offline_reported:
            self._offline_reported = True
            self._event("error", "No connection to the machine. Trying again.")
        log.debug("connection failed: %r", error)

    async def _disconnect(self) -> None:
        backend, self._connected_backend = self._connected_backend, None
        status, self.status = self.status, None
        if backend is None:
            return
        with contextlib.suppress(BackendError, OSError, TimeoutError):
            async with asyncio.timeout(2):
                if status and status.state in JOB_STATES:
                    await backend.cancel()
                await backend.disconnect()

    def _event(self, level: Level, text: str) -> None:
        self.events.append(Event(self._next_event, time.time(), level, text))
        self._next_event += 1

    # Commands

    def _require(self, *states: MachineState, action: str) -> MachineStatus:
        if self.status is None:
            raise ConnectionLost("The machine is not connected.")
        if self.status.state not in states:
            state = self.status.state.value.replace("_", " ")
            raise CommandRejected(f"{action} is not possible while the machine is: {state}.")
        return self.status

    @contextlib.asynccontextmanager
    async def _command(self) -> AsyncIterator[None]:
        """Commands run one at a time. Everything that stops the machine bypasses this."""
        if self._command_lock.locked():
            raise CommandRejected("The machine is still busy with the last command.")
        async with self._command_lock:
            yield

    def _require_unlocked(self) -> None:
        if reason := self._locked():
            raise CommandRejected(reason)

    async def home(self) -> None:
        async with self._command():
            self._require_unlocked()
            self._require(MachineState.NOT_HOMED, MachineState.IDLE, action="Homing")
            await self._backend.home()

    async def jog(self, distance: Mapping[Axis, float], speed: float) -> None:
        """Move by hand. The move is shortened if it would pass a limit."""
        async with self._command():
            await self._jog(distance, speed)

    async def hold_jog(self, client: str, direction: Mapping[Axis, float], speed: float) -> None:
        """Move while a button is held. `client` repeats this call until the button is let go."""
        lease = self._clock() + HOLD_LEASE_S
        if self._hold:
            if self._hold[0] != client:
                raise CommandRejected("The machine is being moved from another screen.")
            self._hold = (client, lease)
            return
        longest = longest_holder_move(direction)
        if longest <= 0:
            raise CommandRejected("No direction given.")
        reach = math.hypot(
            self.config.horizontal.max_position.value - self.config.horizontal.min_position.value,
            self.config.vertical.max_position.value - self.config.vertical.min_position.value,
        )
        far = {axis: value / longest * reach for axis, value in direction.items()}
        async with self._command():
            # Set first, so that letting go during the call is noticed.
            self._hold = (client, lease)
            try:
                await self._jog(far, speed)
            except BaseException:
                self._hold = None
                raise
            if self._hold is None:
                await self._backend.stop_jog()

    async def release_jog(self, client: str) -> None:
        """Stop a held jog. Does nothing if `client` is not moving the machine."""
        if self._hold and self._hold[0] == client:
            self._hold = None
            await self._backend.stop_jog()

    async def _jog(self, distance: Mapping[Axis, float], speed: float) -> None:
        self._require_unlocked()
        status = self._require(MachineState.IDLE, action="Moving")
        longest = longest_holder_move(distance)
        if longest <= 0 or speed <= 0:
            raise CommandRejected("No movement given.")
        fraction = allowed_fraction(self.config, status.position, distance)
        if fraction * longest < _STILL_MM:
            raise CommandRejected("The machine is at its limit in this direction.")
        move = {axis: value * fraction for axis, value in distance.items() if value}
        await self._backend.jog(move, allowed_speed(self.config, move, speed))

    async def set_heater_power(self, power: float) -> None:
        if power <= 0:
            if self.status is None:
                raise ConnectionLost("The machine is not connected.")
            if self.status.state in JOB_STATES:
                raise CommandRejected("Pause or cancel the job to switch the wire off.")
            await self._backend.set_heater_power(0)
            return
        async with self._command():
            self._require(MachineState.IDLE, action="Heating the wire by hand")
            limit = max_wire_power(self.config)
            if power > limit:
                raise CommandRejected(f"The wire supply allows up to {limit:.0f} W.")
            await self._backend.set_heater_power(power)

    async def start_job(self, job: Job) -> None:
        """Check the job against the current position, transfer it and start it."""
        async with self._command():
            self._require_unlocked()
            status = self._require(MachineState.IDLE, action="Starting a job")
            if reason := blocked_approach(job, status.position):
                raise CommandRejected(reason)
            stops = self._stop_count
            await self._backend.load(build_program(job, self.config))
            if self._stop_count != stops:
                raise CommandRejected("The start was cancelled.")
            await self._backend.start()
            self.job = job
            self._event("info", f"Job started: {job.spec.name}")

    async def pause(self) -> None:
        self._require(MachineState.RUNNING, MachineState.RESUMING, action="Pausing")
        await self._backend.pause()

    async def resume(self) -> None:
        async with self._command():
            self._require(MachineState.PAUSED, action="Continuing")
            await self._backend.resume()

    async def cancel(self) -> None:
        self._stop_count += 1
        self._require(*JOB_STATES, MachineState.HOMING, action="Cancelling")
        await self._backend.cancel()
        self._event("warning", "Cancelled.")

    async def emergency_stop(self) -> None:
        """Always sent, whatever state we believe the machine is in."""
        self._stop_count += 1
        self._hold = None
        await self._backend.emergency_stop()

    async def reset(self) -> None:
        async with self._command():
            self._require(MachineState.ALARM, MachineState.EMERGENCY_STOP, action="Resetting")
            await self._backend.reset()
