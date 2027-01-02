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
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from heatcut.app.gcode import Command, GcodeError, Heat, Home, MoveTo, Reader, Wait
from heatcut.axes import Axis, AxisPosition
from heatcut.backend import (
    BackendError,
    CommandRejected,
    ConnectionLost,
    MachineBackend,
    MachineState,
    MachineStatus,
    Overrides,
)
from heatcut.config import MachineConfig
from heatcut.jobs import Job, blocked_approach, build_program, max_wire_power
from heatcut.jogging import allowed_fraction, allowed_speed, longest_holder_move
from heatcut.limits import check_position

log = logging.getLogger(__name__)

POLL_INTERVAL_S = 0.1
RECONNECT_DELAY_S = 1.0
CONNECT_TIMEOUT_S = 20.0
"""Includes starting the simulator."""
HOLD_LEASE_S = 0.5
"""A held jog button must be confirmed this often, or the motion stops."""
STOP_REACTION_S = 1.0
"""STOP becomes an emergency stop if the machine still moves or heats after this long, plus the time
it needs to brake."""
OVERRIDE_RANGE = (50, 150)
"""Percent of the speed and power of the running job."""
_STILL_MM = 0.01
_SETTLE_S = 2.0
"""An action gives up if the machine stands still elsewhere for this long."""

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


@dataclass(slots=True)
class ActiveJob:
    job: Job
    project: str | None
    started: float
    """Seconds since the epoch."""
    wanted: Overrides = Overrides()
    elapsed: float = 0.0
    """Seconds since the start, with pauses."""
    cutting_time: float = 0.0
    """Seconds spent cutting, without pauses."""
    time_done: float = 0.0
    """Seconds of the planned cutting time that are done."""
    seen: float | None = None
    """When the machine was last seen in this job."""
    was_cutting: bool = False
    cancelled: bool = False
    stopped: bool = False
    """Paused by STOP."""

    @property
    def fraction(self) -> float:
        total = sum(cut.duration for cut in self.job.cuts)
        return min(1.0, self.time_done / total) if total else 1.0

    @property
    def remaining(self) -> float:
        total = sum(cut.duration for cut in self.job.cuts)
        return max(0.0, total - self.time_done) * 100 / self.wanted.speed


@dataclass(slots=True)
class Freeing:
    """The wire is being moved out of the foam: heated first, then moved while a button is held."""

    direction: dict[Axis, float]
    speed: float
    power: float
    hot_from: float
    """When the wire is hot enough to move."""
    moving: bool = False


Result = Literal["finished", "cancelled", "stopped"]


class MachineController:
    """One instance per machine. `run` must be active for anything to work."""

    def __init__(
        self,
        connect: Callable[[], Awaitable[MachineBackend]],
        config: MachineConfig,
        *,
        locked: Callable[[], str | None] = lambda: None,
        job_ended: Callable[[ActiveJob, Result], None] = lambda job, result: None,
        before_job: Callable[[Job, str | None], Awaitable[None]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        time_factor: Callable[[], float] = lambda: 1.0,
    ) -> None:
        """`connect` returns a connected backend; it is called again after every loss.

        `locked` returns a reason while nothing may be started, for example during an update.
        `time_factor` tells how fast the machine's time runs. Only simulated time can run faster.
        """
        self.config = config
        self.status: MachineStatus | None = None
        """Last reported status, or None while the machine cannot be reached."""
        self.job: Job | None = None
        """The job that was started last."""
        self.active: ActiveJob | None = None
        """The job that is being cut."""
        self.action: str | None = None
        """Name of the quick action that is running."""
        self.offline_reason = "Connecting."
        self.events: deque[Event] = deque(maxlen=100)
        self._connect = connect
        self._locked = locked
        self._job_ended = job_ended
        self._before_job = before_job
        self._action_task: asyncio.Task[None] | None = None
        self._connected_backend: MachineBackend | None = None
        self._switch = asyncio.Event()
        self._clock = clock
        self._time_factor = time_factor
        self._command_lock = asyncio.Lock()
        self._stop_count = 0
        self._next_event = 1
        self._offline_reported = False
        self._hold: tuple[str, float] | None = None
        self._hot_at: tuple[AxisPosition, float] | None = None
        self.freeing: Freeing | None = None
        """While a button to free the wire is held."""
        self._stopping: tuple[float, float] | None = None
        """When STOP was sent, and until when it must have worked."""
        self._asked_at = 0.0
        """When the last status was asked for."""

    @property
    def connected(self) -> bool:
        return self.status is not None

    @property
    def busy(self) -> bool:
        """True while a restart of the application would interrupt something."""
        return self.status is not None and (
            self.status.state not in _RESTING_STATES
            or self.action is not None
            or self.freeing is not None
        )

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
                self._asked_at = self._clock()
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
        self._follow_job(old, status)
        if self.active and status.state is MachineState.RUNNING and self._stopping is None:
            self.active.stopped = False
        if status.state == old:
            return
        if status.state is MachineState.ALARM:
            self._event("error", f"Alarm: {status.message or 'no reason reported'}")
        elif status.state is MachineState.EMERGENCY_STOP:
            self._event("error", "Emergency stop.")
        elif old is MachineState.HOMING and status.state is MachineState.IDLE:
            self._event("info", "Homing finished.")

    def _follow_job(self, old: MachineState | None, status: MachineStatus) -> None:
        active = self.active
        if active is None:
            return
        if status.state not in JOB_STATES:
            if old in JOB_STATES:
                finished = status.state is MachineState.IDLE and not active.cancelled
                self._end_job("finished" if finished else self._reason_to_end(active))
            return
        now = self._clock()
        passed = 0.0 if active.seen is None else (now - active.seen) * self._time_factor()
        active.seen = now
        active.elapsed += passed
        cutting = status.state is MachineState.RUNNING
        if cutting:
            if active.was_cutting:
                active.cutting_time += passed
            if status.program:
                done = active.job.time_cut(status.program.line, status.position)
                active.time_done = max(active.time_done, done)
        active.was_cutting = cutting

    @staticmethod
    def _reason_to_end(active: ActiveJob) -> Result:
        return "cancelled" if active.cancelled else "stopped"

    def _end_job(self, result: Result) -> None:
        active, self.active = self.active, None
        if active is None:
            return
        if result == "finished":
            active.time_done = sum(cut.duration for cut in active.job.cuts)
            self._event("info", f"Finished: {active.job.spec.name}")
        self._job_ended(active, result)

    async def _apply_rules(self, status: MachineStatus) -> None:
        now = self._clock()
        await self._check_stop(status, now)
        if self.active and status.overrides and status.overrides != self.active.wanted:
            await self._backend.change_overrides(status.overrides, self.active.wanted)
        if self._hold and now > self._hold[1]:
            await self._let_go()
        if self.freeing:
            await self._free(self.freeing, status, now)

        # A hot wire must not stand still. During jobs and pauses the controller sees to that.
        if (
            status.state not in (MachineState.IDLE, MachineState.NOT_HOMED, MachineState.JOGGING)
            or (self.freeing and not self.freeing.moving)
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

    async def _check_stop(self, status: MachineStatus, now: float) -> None:
        """Make sure that STOP has worked."""
        if self._stopping is None:
            return
        sent, until = self._stopping
        if (
            self._asked_at >= sent  # not an answer from before STOP
            and status.state in (*_RESTING_STATES, MachineState.PAUSED)
            and status.heater.commanded_power <= 0
        ):
            self._stopping = None
        elif now > until:
            self._stopping = None
            self._event("error", "The machine did not react to STOP, so it got an emergency stop.")
            await self._backend.emergency_stop()

    def _went_offline(self, error: Exception) -> None:
        self.status = None
        self.offline_reason = str(error) or "The machine does not answer."
        self._hold = self.freeing = None
        self._hot_at = None
        self._stop_count += 1  # a job that is still being transferred must not start later
        if not self._offline_reported:
            self._offline_reported = True
            self._event("error", "No connection to the machine. Trying again.")
        log.debug("connection failed: %r", error)

    async def _disconnect(self) -> None:
        backend, self._connected_backend = self._connected_backend, None
        status, self.status = self.status, None
        self._stop_action()
        if self.active:
            self._end_job(self._reason_to_end(self.active))
        if backend is None:
            return
        if self._stopping is not None:  # it may still listen, although it does not answer
            with contextlib.suppress(BackendError, OSError):
                await backend.emergency_stop()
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
        if self.action is not None and asyncio.current_task() is not self._action_task:
            raise CommandRejected(f"“{self.action}” is running. Stop it first.")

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
            await self._let_go()

    async def _let_go(self) -> None:
        self._hold = self.freeing = None
        await self._backend.stop_jog()

    async def hold_free(
        self, client: str, direction: Mapping[Axis, float], speed: float, power: float
    ) -> None:
        """Heat the wire, then move it while a button is held, to get it out of the foam.

        Also possible before homing, because homing would pull the wire down through the foam. Then
        the positions are unknown: both towers only move together, and only slowly.
        """
        lease = self._clock() + HOLD_LEASE_S
        if self._hold:
            if self._hold[0] != client:
                raise CommandRejected("The machine is being moved from another screen.")
            self._hold = (client, lease)
            return
        longest = longest_holder_move(direction)
        if longest <= 0 or speed <= 0 or power <= 0:
            raise CommandRejected("No direction, speed or power given.")
        if (limit := max_wire_power(self.config)) < power:
            raise CommandRejected(f"The wire supply allows up to {limit:.0f} W.")
        async with self._command():
            self._require_unlocked()
            status = self._require(
                MachineState.IDLE, MachineState.NOT_HOMED, action="Freeing the wire"
            )
            move = {axis: value / longest for axis, value in direction.items() if value}
            if status.state is MachineState.NOT_HOMED:
                if any(
                    abs(move.get(left, 0) - move.get(right, 0)) > 1e-6
                    for left, right in (
                        (Axis.LEFT_X, Axis.RIGHT_X),
                        (Axis.LEFT_Z, Axis.RIGHT_Z),
                    )
                ):
                    raise CommandRejected("Before homing, both towers must move together.")
                if self._at_switch(move, status):
                    raise CommandRejected("The machine is at its end in this direction.")
                speed = min(speed, *(self.config.axis(axis).homing_speed.value for axis in move))
            self._hold = (client, lease)
            self.freeing = Freeing(move, speed, power, hot_from=math.inf)
            try:
                await self._heat_to_free(self.freeing)
            except BaseException:
                self._hold = self.freeing = None
                raise

    async def _heat_to_free(self, freeing: Freeing) -> None:
        await self._backend.set_heater_power(freeing.power)
        reheat = self.config.heater.reheat_time.value / self._time_factor()
        freeing.hot_from = self._clock() + reheat

    async def _free(self, freeing: Freeing, status: MachineStatus, now: float) -> None:
        if freeing.moving:
            # Nothing but the switches tells where the towers are before homing.
            if not status.homed and self._at_switch(freeing.direction, status):
                await self._let_go()
                self._event("warning", "Stopped at the end of the travel.")
            return
        if now < freeing.hot_from:
            return
        if status.heater.commanded_power <= 0:
            await self._let_go()
            self._event("warning", "The wire did not get hot, so it was not moved.")
            return
        freeing.moving = True
        reach = math.hypot(
            self.config.horizontal.max_position.value - self.config.horizontal.min_position.value,
            self.config.vertical.max_position.value - self.config.vertical.min_position.value,
        )
        far = {axis: value * reach for axis, value in freeing.direction.items()}
        try:
            if status.state is MachineState.NOT_HOMED:
                await self._backend.jog(far, freeing.speed)
            else:
                await self._jog(far, freeing.speed)
        except CommandRejected:
            self._hold = self.freeing = None
            raise
        if self.freeing is not freeing:  # let go or stopped during the call
            await self._backend.stop_jog()

    def _at_switch(self, direction: Mapping[Axis, float], status: MachineStatus) -> bool:
        """True if an axis would move on towards a home switch that is already pressed."""

        def home_sign(axis: Axis) -> int:
            limits = self.config.axis(axis)
            home = limits.home_position.value
            return -1 if home - limits.min_position.value <= limits.max_position.value - home else 1

        return any(
            status.home_switches.get(axis, False) and value * home_sign(axis) > 0
            for axis, value in direction.items()
        )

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

    async def move_to(
        self, target: Mapping[Axis, float], speed: float | None, *, relative: bool = False
    ) -> AxisPosition:
        """Move to a position. Unlike a jog it is refused, not shortened, at a limit."""
        async with self._command():
            self._require_unlocked()
            here = self._require(MachineState.IDLE, action="Moving").position
            goal = {a: here[a] for a in Axis}
            for axis, value in target.items():
                goal[axis] = value + (here[axis] if relative else 0)
            end = AxisPosition(**goal)
            if violations := check_position(self.config, end):
                raise CommandRejected(f"Not moved: {violations[0].message}.")
            move = {axis: end[axis] - here[axis] for axis in Axis}
            if longest_holder_move(move) < _STILL_MM:
                return end
            fastest = sum(self.config.axis(a).max_speed.value for a in Axis)
            limited = allowed_speed(self.config, move, speed or fastest)
            await self._backend.jog({a: v for a, v in move.items() if v}, limited)
            return end

    # G-code typed by the user

    async def run_line(self, line: str, reader: Reader) -> str:
        """Run one line from the console and return what to answer."""
        command = reader.read(line)
        if command is None:
            return "ok, relative positions" if reader.relative else "ok"
        if isinstance(command, Wait):
            raise GcodeError("G4 is only useful in a quick action.")
        await self._run_command(command)
        return "ok"

    async def _run_command(self, command: Command) -> AxisPosition | None:
        if isinstance(command, MoveTo):
            return await self.move_to(command.axes, command.speed, relative=command.relative)
        if isinstance(command, Heat):
            await self.set_heater_power(command.power)
        elif isinstance(command, Home):
            await self.home()
        else:
            await asyncio.sleep(command.seconds)
        return None

    def start_action(self, name: str, commands: Sequence[Command]) -> None:
        self._require_unlocked()
        first_homes = isinstance(commands[0], Home)
        allowed = [MachineState.IDLE, *([MachineState.NOT_HOMED] if first_homes else [])]
        self._require(*allowed, action="Starting an action")
        self.action = name
        self._action_task = asyncio.create_task(self._run_action(name, commands))

    async def _run_action(self, name: str, commands: Sequence[Command]) -> None:
        try:
            for command in commands:
                goal = await self._run_command(command)
                if isinstance(command, (MoveTo, Home)):
                    await self._wait_until_still(goal)
        except (BackendError, OSError, TimeoutError) as error:
            self._event("warning", f"{name} stopped. {error}")
            await self._heater_off()
        except asyncio.CancelledError:
            raise
        finally:
            if self._action_task is asyncio.current_task():
                self.action = None
                self._action_task = None

    async def _wait_until_still(self, goal: AxisPosition | None) -> None:
        """Wait for the end of a move to `goal`, or of homing if there is none."""
        still_since = self._clock()
        while True:
            await asyncio.sleep(POLL_INTERVAL_S)
            if self.status is None:
                raise ConnectionLost("The connection was lost.")
            state = self.status.state
            if state in (MachineState.JOGGING, MachineState.HOMING):
                still_since = self._clock()
                continue
            waited = self._clock() - still_since
            if goal is None:
                # The state may still be the one from before homing was accepted.
                if state is MachineState.IDLE and waited > 3 * POLL_INTERVAL_S:
                    return
            elif state is MachineState.IDLE:
                if not self._moved(goal, self.status.position):
                    return
            else:
                raise CommandRejected("The machine was stopped.")
            if waited > _SETTLE_S:
                raise CommandRejected("The machine did not finish the move.")

    def _stop_action(self) -> bool:
        task, self._action_task, self.action = self._action_task, None, None
        if task:
            task.cancel()
        return task is not None

    async def _heater_off(self) -> None:
        with contextlib.suppress(BackendError, OSError, TimeoutError):
            if self.status and self.status.heater.commanded_power > 0:
                await self._backend.set_heater_power(0)

    async def set_heater_power(self, power: float) -> None:
        if power <= 0:
            if self.status is None:
                raise ConnectionLost("The machine is not connected.")
            if self.status.state in JOB_STATES:
                raise CommandRejected("Pause or cancel the job to switch the wire off.")
            await self._backend.set_heater_power(0)
            return
        async with self._command():
            self._require_unlocked()
            self._require(MachineState.IDLE, action="Heating the wire by hand")
            limit = max_wire_power(self.config)
            if power > limit:
                raise CommandRejected(f"The wire supply allows up to {limit:.0f} W.")
            await self._backend.set_heater_power(power)

    async def start_job(self, job: Job, project: str | None = None) -> None:
        """Check the job against the current position, transfer it and start it."""
        async with self._command():
            self._require_unlocked()
            status = self._require(MachineState.IDLE, action="Starting a job")
            if reason := blocked_approach(job, status.position):
                raise CommandRejected(reason)
            stops = self._stop_count
            if self._before_job:
                await self._before_job(job, project)
            await self._backend.load(build_program(job, self.config))
            if self._stop_count != stops:
                raise CommandRejected("The start was cancelled.")
            await self._backend.start()
            self.job = job
            self.active = ActiveJob(job, project, time.time())
            self._event("info", f"Job started: {job.spec.name}")

    async def pause(self) -> None:
        self._require(MachineState.RUNNING, MachineState.RESUMING, action="Pausing")
        await self._backend.pause()

    async def resume(self) -> None:
        async with self._command():
            self._require(MachineState.PAUSED, action="Continuing")
            if self._stopping is not None:
                raise CommandRejected("The machine is still stopping.")
            await self._backend.resume()

    def adjust(self, speed: int, power: int) -> None:
        """Change speed and power of the running job, in percent of what it says."""
        self._require(*JOB_STATES, action="Adjusting")
        if self.active is None:
            raise CommandRejected("This job was not started here.")
        low, high = OVERRIDE_RANGE
        self.active.wanted = Overrides(
            speed=min(high, max(low, speed)), power=min(high, max(low, power))
        )

    async def cancel(self) -> None:
        """End whatever is moving, without losing the position (except during homing)."""
        self._stop_count += 1
        stopped = self._stop_action()
        status = self._require(
            *JOB_STATES,
            MachineState.HOMING,
            MachineState.JOGGING,
            *([MachineState.IDLE] if stopped else []),
            action="Stopping",
        )
        if status.state not in JOB_STATES and status.state is not MachineState.HOMING:
            self._hold = self.freeing = None
            await self._backend.stop_jog()
            await self._heater_off()
            return
        if self.active:
            self.active.cancelled = True
        await self._backend.cancel()
        self._event("info", "Cancelled.")

    async def stop(self) -> None:
        """STOP: brake, heat off, motors hold. A cut can go on afterwards, or be ended.

        Always sent, whatever state we believe the machine is in. If it does not work within a
        moment, an emergency stop follows, see `_check_stop`.
        """
        self._stop_count += 1
        self._hold = self.freeing = None
        self._stop_action()
        braking = max(
            self.config.axis(axis).max_speed.value / self.config.axis(axis).acceleration.value
            for axis in Axis
        )
        if self._stopping is None:
            now = self._clock()
            self._stopping = (now, now + braking + STOP_REACTION_S)
        await self._backend.stop()
        if self.active:
            self.active.stopped = True
        self._event("info", "Stopped.")

    async def emergency_stop(self) -> None:
        """Always sent, whatever state we believe the machine is in."""
        self._stop_count += 1
        self._hold = self.freeing = None
        self._stop_action()
        await self._backend.emergency_stop()

    async def reset(self) -> None:
        async with self._command():
            self._require(MachineState.ALARM, MachineState.EMERGENCY_STOP, action="Resetting")
            await self._backend.reset()
