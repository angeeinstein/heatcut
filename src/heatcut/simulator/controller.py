"""The simulated controller board: states, jobs, homing, heater and the control protocol.

Has no clock, threads or network of its own. `receive` takes bytes from the client,
`take_output` returns the answer lines and `advance` lets time pass, so tests run
deterministically and faster than real time. See docs/PROTOCOL.md for the protocol.
"""

from __future__ import annotations

import math
import re
import zlib
from collections.abc import Generator, Iterable
from dataclasses import dataclass, field
from enum import Enum, auto

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig, load_machine_config
from heatcut.limits import max_tower_offset
from heatcut.simulator.cutting import Cutting
from heatcut.simulator.errors import AlarmCode, CommandError, ErrorCode
from heatcut.simulator.gcode import (
    CONTROLLER_LETTERS,
    Dwell,
    Item,
    Move,
    SetHeater,
    check_power,
    letters_to_axes,
    read_jog,
    read_program,
    split_words,
)
from heatcut.simulator.mechanics import Mechanics
from heatcut.simulator.motion import Phase, Run
from heatcut.simulator.settings import SimulatorSettings

GREETING = "GrblHAL 1.1f ['$' or '$HELP' for help]"
PROTOCOL_VERSION = 3

_MAX_LINE_LENGTH = 255
_MAX_JOB_LINES = 500_000
_UPLOAD_TIMEOUT = 5.0
_MAX_STEP = 0.02
"""Longest time in s between two updates of the mechanics. Does not affect the path."""
_EPS = 1e-12

_STATUS = {0x3F, 0x80}
_RESUME = {0x7E, 0x81}
_PAUSE = {0x21, 0x82}
_RESET = 0x18
_STOP = 0x19
_JOG_CANCEL = 0x85
_EMERGENCY_STOP = 0x9F
_HEARTBEAT = 0xC0
_HOLD = 0xC1
_SPEED_OVERRIDE = {0x90: None, 0x91: 10, 0x92: -10, 0x93: 1, 0x94: -1}
_POWER_OVERRIDE = {0x99: None, 0x9A: 10, 0x9B: -10, 0x9C: 1, 0x9D: -1}
_OVERRIDE_RANGE = (50, 150)


class State(Enum):
    ALARM = auto()
    IDLE = auto()
    HOMING = auto()
    JOGGING = auto()
    RUNNING = auto()
    PAUSING = auto()
    PAUSED = auto()
    REHEATING = auto()


_JOB_STATES = {State.RUNNING, State.PAUSING, State.PAUSED, State.REHEATING}


def _overridden(value: int, change: int | None) -> int:
    low, high = _OVERRIDE_RANGE
    return 100 if change is None else min(high, max(low, value + change))


@dataclass(slots=True)
class _Upload:
    name: str
    expected: int
    check: int
    """CRC-32 of all lines with their line ends."""
    lines: list[str] = field(default_factory=list)
    idle_time: float = 0.0


@dataclass(slots=True)
class _Path:
    """A run being executed."""

    run: Run
    phases: list[Phase]
    index: int = 0
    time: float = 0.0

    @property
    def finished(self) -> bool:
        return self.index >= len(self.phases)

    @property
    def phase(self) -> Phase:
        return self.phases[self.index]

    @property
    def move(self) -> int:
        return self.phases[min(self.index, len(self.phases) - 1)].move

    @property
    def distance(self) -> float:
        if self.finished:
            last = self.phases[-1]
            return last.distance_at(last.duration)
        return self.phase.distance_at(self.time)

    @property
    def speed(self) -> float:
        return 0.0 if self.finished else self.phase.speed_at(self.time)

    def replace(self, phases: list[Phase]) -> None:
        self.phases, self.index, self.time = phases, 0, 0.0


@dataclass(slots=True)
class _Job:
    name: str
    items: list[Item]
    total_lines: int
    next_item: int = 0
    line: int = 1
    dwell: float = 0.0
    power: float = 0.0
    """Power written in the job, also while the heater is off during a pause."""
    cold: bool = False
    """No heat at all until the job is resumed, whatever a normal pause keeps."""
    drop_when_stopped: bool = False


class Controller:
    def __init__(
        self,
        config: MachineConfig | None = None,
        settings: SimulatorSettings | None = None,
    ) -> None:
        self.config = config or load_machine_config()
        self.settings = settings or SimulatorSettings()
        self.mechanics = Mechanics(self.config, self.settings)
        self.cutting = Cutting(self.config)
        """Foam and wire, ground truth like the mechanics."""
        self.time = 0.0
        self.state = State.ALARM
        self.alarm: int = AlarmCode.HOMING_REQUIRED
        self.homed: set[Axis] = set()
        self.heater_power = 0.0
        self.speed_override = 100
        """Percent. Applies to the cuts of the running job only."""
        self.power_override = 100
        self.emergency_button = False
        self.last_job_moves: list[Move] = []
        """Moves of the running or last job, for display."""
        self.job_count = 0

        self._letters = letters_to_axes(self.config)
        self._position = dict.fromkeys(Axis, 0.0)
        self._output: list[str] = []
        self._buffer = bytearray()
        self._upload: _Upload | None = None
        self._stored: tuple[str, str] | None = None
        self._job: _Job | None = None
        self._path: _Path | None = None
        self._homing: Generator[None, float, None] | None = None
        self._reheat_left = 0.0
        self._link_age = math.inf

    # --- What the controller knows and reports ---

    @property
    def position(self) -> AxisPosition:
        """Where the controller believes the axes are."""
        return AxisPosition(**{axis.value: self._position[axis] for axis in Axis})

    @property
    def speed(self) -> float:
        """Speed along the four-axis path in mm/s."""
        return self._path.speed if self._path else 0.0

    @property
    def job_progress(self) -> tuple[int, int, str] | None:
        """Current line, number of lines and name of the active job."""
        return (self._job.line, self._job.total_lines, self._job.name) if self._job else None

    def heater_measurement(self) -> tuple[float, float]:
        """Measured voltage and current."""
        voltage = math.sqrt(self.heater_power * self.config.wire.resistance.value)
        voltage = min(voltage, self.config.heater.max_voltage.value)
        if self.mechanics.wire_broken:
            return voltage, 0.0
        return voltage, voltage / self.config.wire.resistance.value

    def status_state(self) -> str:
        return {
            State.ALARM: f"Alarm:{int(self.alarm)}",
            State.IDLE: "Idle",
            State.HOMING: "Home",
            State.JOGGING: "Jog",
            State.RUNNING: "Run",
            State.PAUSING: "Hold:1",
            State.PAUSED: "Hold:0",
            State.REHEATING: "Hold:0",
        }[self.state]

    def status_report(self) -> str:
        ordered = [(letter, self._letters[letter]) for letter in CONTROLLER_LETTERS]
        position = ",".join(f"{self._position[axis]:.3f}" for _, axis in ordered)
        fields = [
            self.status_state(),
            f"MPos:{position}",
            f"FS:{self.speed * 60:.1f},{self.heater_power:g}",
        ]
        pins = "".join(k for k, axis in ordered if self.mechanics.switch_triggered(axis))
        if pins:
            fields.append(f"Pn:{pins}")
        mask = sum(1 << i for i, (_, axis) in enumerate(ordered) if axis in self.homed)
        fields.append(f"H:{int(len(self.homed) == len(Axis))},{mask}")
        voltage, current = self.heater_measurement()
        reheating = int(self.state is State.REHEATING)
        fields.append(f"HC:{self.heater_power:.1f},{voltage:.2f},{current:.3f},{reheating}")
        if progress := self.job_progress:
            fields.append(f"Ov:{self.speed_override},100,{self.power_override}")
            fields.append("HCJ:{},{},{}".format(*progress))
        return f"<{'|'.join(fields)}>"

    def take_output(self) -> list[str]:
        output, self._output = self._output, []
        return output

    # --- Client side ---

    def client_connected(self) -> None:
        self._buffer.clear()
        self._upload = None
        self._output = [GREETING]

    def client_disconnected(self) -> None:
        self._buffer.clear()
        self._upload = None
        self._output = []

    def receive(self, data: bytes) -> None:
        for byte in data:
            if self._real_time_byte(byte):
                continue
            if byte == 0x0A:
                line = self._buffer.decode("ascii", errors="replace").rstrip("\r")
                self._buffer.clear()
                self._line(line)
            elif len(self._buffer) <= _MAX_LINE_LENGTH + 1:
                self._buffer.append(byte)

    def _real_time_byte(self, byte: int) -> bool:
        if byte in _STATUS:
            self._output.append(self.status_report())
        elif byte in _PAUSE:
            self._pause()
        elif byte in _RESUME:
            self._resume()
        elif byte == _RESET:
            self._reset()
        elif byte == _STOP:
            self._stop_job()
            self._stop_jog()
            self.heater_power = 0.0
        elif byte == _HOLD:
            self._hold_everything()
        elif byte == _JOG_CANCEL:
            self._stop_jog()
        elif byte == _EMERGENCY_STOP:
            self._raise_alarm(AlarmCode.EMERGENCY_STOP, "emergency stop")
        elif byte == _HEARTBEAT:
            self._link_age = 0.0
        elif byte in _SPEED_OVERRIDE:
            self._override_speed(_SPEED_OVERRIDE[byte])
        elif byte in _POWER_OVERRIDE:
            self._override_power(_POWER_OVERRIDE[byte])
        else:
            return False
        return True

    def _line(self, line: str) -> None:
        try:
            if self._upload:
                self._upload_line(line)
            elif len(line) > _MAX_LINE_LENGTH or not line.isascii():
                raise CommandError(ErrorCode.MALFORMED, "line too long or not ASCII")
            else:
                self._command(line.strip())
        except CommandError as error:
            self._output.append(f"[MSG:Err: {error.message}]")
            self._output.append(f"error:{int(error.code)}")
        else:
            self._output.append("ok")

    def _command(self, line: str) -> None:
        upper = line.upper()
        if not line:
            return
        if upper == "$I":
            self._output += ["[AXS:4:XYZA]", f"[HEATCUT:{PROTOCOL_VERSION}]"]
        elif upper == "$H":
            self._start_homing()
        elif upper == "$X":
            raise CommandError(ErrorCode.HOMING_REQUIRED, "reset and home the machine instead")
        elif upper.startswith("$J="):
            self._require_ready(homed=False)
            self._start_jog(line[3:])
        elif upper.startswith("$HCU="):
            self._start_upload(line[5:])
        elif upper.startswith("$F="):
            self._require_ready()
            self._start_job(line[3:])
        elif line.startswith("$"):
            raise CommandError(ErrorCode.UNKNOWN_COMMAND, f"unknown command {line}")
        else:
            self._manual_heater(line)

    def _require_ready(self, homed: bool = True) -> None:
        """Without `homed`, it is enough that only homing is missing."""
        if self.state is State.ALARM:
            if not homed and self.alarm == AlarmCode.HOMING_REQUIRED:
                return
            if self.alarm == AlarmCode.EMERGENCY_STOP:
                raise CommandError(ErrorCode.EMERGENCY_STOP, "emergency stop is active")
            raise CommandError(ErrorCode.HOMING_REQUIRED, "home the machine first")
        if self.state is not State.IDLE:
            raise CommandError(ErrorCode.WRONG_STATE, "the machine is busy")

    def _manual_heater(self, line: str) -> None:
        words = split_words(line)
        if words == [("M", 5.0)]:
            power = 0.0
        elif len(words) == 2 and dict(words).keys() == {"M", "S"} and dict(words)["M"] == 3:
            power = dict(words)["S"]
        else:
            raise CommandError(ErrorCode.DIRECT_GCODE, "motion needs $J= or an uploaded job")
        if power == 0 and self.state is State.JOGGING:
            self.heater_power = 0.0
            return
        self._require_ready(homed=False)
        check_power(self.config, power)
        self.heater_power = power

    # --- Uploading ---

    def _start_upload(self, arguments: str) -> None:
        match = re.fullmatch(r"([A-Za-z0-9_.-]{1,64}),(\d{1,7}),([0-9a-f]{8})", arguments)
        if not match or not 1 <= int(match[2]) <= _MAX_JOB_LINES:
            raise CommandError(ErrorCode.MALFORMED, "expected $HCU=<name>,<lines>,<crc>")
        homing_required = self.state is State.ALARM and self.alarm == AlarmCode.HOMING_REQUIRED
        if self.state is not State.IDLE and not homing_required:
            raise CommandError(ErrorCode.WRONG_STATE, "the machine is busy or in alarm")
        self._stored = None
        self._upload = _Upload(match[1], int(match[2]), int(match[3], 16))

    def _upload_line(self, line: str) -> None:
        """Take one line of a job. The last one is only accepted if the whole job is good."""
        upload = self._upload
        assert upload
        upload.lines.append(line)
        upload.idle_time = 0.0
        if len(upload.lines) < upload.expected:
            return
        self._upload = None
        text = "".join(f"{line}\n" for line in upload.lines)
        if zlib.crc32(text.encode("ascii", "replace")) != upload.check:
            raise CommandError(ErrorCode.UPLOAD_FAILED, "the job arrived damaged")
        for number, text in enumerate(upload.lines, start=1):
            if len(text) > _MAX_LINE_LENGTH or not text.isascii():
                raise CommandError(ErrorCode.MALFORMED, "line too long or not ASCII", number)
        gcode = "\n".join(upload.lines)
        read_program(self.config, gcode, self.position)
        self._stored = (upload.name, gcode)

    # --- Jobs and jogs ---

    def _start_job(self, name: str) -> None:
        if self._stored is None or self._stored[0] != name:
            raise CommandError(ErrorCode.NO_SUCH_JOB, f"no job named {name}")
        gcode = self._stored[1]
        items = read_program(self.config, gcode, self.position)
        self.last_job_moves = [item for item in items if isinstance(item, Move)]
        self.job_count += 1
        self.heater_power = 0.0
        self.speed_override = self.power_override = 100
        self._job = _Job(name, items, len(gcode.split("\n")))
        self.state = State.RUNNING
        self._next_item()

    def _next_item(self) -> None:
        """Begin the next part of the job, or finish it."""
        job = self._job
        assert job
        self._path = None
        while job.next_item < len(job.items):
            item = job.items[job.next_item]
            job.line = item.line
            if isinstance(item, SetHeater):
                self._job_power(item.power)
                job.next_item += 1
            elif isinstance(item, Dwell):
                job.dwell = item.duration
                job.next_item += 1
                if job.dwell > 0:
                    return
            else:
                moves: list[Move] = []
                while job.next_item < len(job.items):
                    move = job.items[job.next_item]
                    if not isinstance(move, Move):
                        break
                    moves.append(move)
                    job.next_item += 1
                run = self._run(moves)
                self._path = _Path(run, run.plan())
                self._job_power(moves[0].power)
                return
        self._end_job()
        self._output.append(f"[MSG:Job finished: {job.name}]")

    def _job_power(self, power: float) -> None:
        assert self._job
        self._job.power = power
        self.heater_power = self._hot_power()

    def _hot_power(self) -> float:
        """Power for the job with the override, which never exceeds what the heater allows."""
        assert self._job
        if self._job.cold:
            return 0.0
        limit = self.config.heater.max_power.value
        return min(self._job.power * self.power_override / 100, limit)

    def _run(self, moves: list[Move]) -> Run:
        deviation = self.settings.junction_deviation
        return Run(self.config, moves, deviation, self.speed_override / 100)

    def _override_speed(self, change: int | None) -> None:
        if not self._job:
            return
        self.speed_override = _overridden(self.speed_override, change)
        path = self._path
        if path:
            path.run = self._run(path.run.moves)
            if self.state is State.RUNNING and not path.finished:
                phases = path.run.plan_change(path.move, path.distance, path.speed)
                if phases:
                    path.replace(phases)

    def _override_power(self, change: int | None) -> None:
        if not self._job:
            return
        self.power_override = _overridden(self.power_override, change)
        if self.state in (State.RUNNING, State.REHEATING):
            self.heater_power = self._hot_power()

    def _end_job(self) -> None:
        self.heater_power = 0.0
        self._job = None
        self._path = None
        self.state = State.IDLE

    def _start_jog(self, text: str) -> None:
        homed = len(self.homed) == len(Axis)
        move = read_jog(self.config, text, self.position, homed)
        if move is None:
            return
        run = Run(self.config, [move], self.settings.junction_deviation)
        self._path = _Path(run, run.plan())
        self.state = State.JOGGING

    def _stop_jog(self) -> None:
        if self.state is State.JOGGING:
            self._slow_down()

    def _slow_down(self) -> None:
        path = self._path
        if path and not path.finished:
            stop = path.run.plan_stop(path.move, path.distance, path.speed)
            path.replace(stop or [Phase(path.move, path.distance, 0.0, 0.0, 0.0)])

    def _pause(self) -> None:
        if self.state is State.REHEATING:
            self.state = State.PAUSED
        elif self.state is State.RUNNING:
            self.state = State.PAUSING
            self._slow_down()
        else:
            return
        assert self._job
        if self.state is State.PAUSED:
            self._apply_pause_power()

    def _apply_pause_power(self) -> None:
        assert self._job
        self.heater_power = self._hot_power() * self.config.heater.pause_power_fraction.value

    def _resume(self) -> None:
        if self.state is not State.PAUSED:
            return
        assert self._job
        self._job.cold = False
        self.heater_power = self._hot_power()
        self._reheat_left = self.config.heater.reheat_time.value if self._job.power else 0.0
        self.state = State.REHEATING

    def _continue_job(self) -> None:
        self.state = State.RUNNING
        path = self._path
        if path:
            path.replace(path.run.plan(path.move, path.distance))

    def _hold_everything(self) -> None:
        """STOP: no heat and no motion, but a job can be resumed."""
        self.heater_power = 0.0
        self._stop_jog()
        if self._job:
            self._job.cold = True
            self._pause()

    def _stop_job(self) -> None:
        if self.state not in _JOB_STATES:
            return
        assert self._job
        self._job.drop_when_stopped = True
        self._job.power = 0.0
        self.heater_power = 0.0
        if self.state is State.RUNNING:
            self.state = State.PAUSING
            self._slow_down()
        elif self.state is not State.PAUSING:
            self._end_job()

    # --- Stops and alarms ---

    def _halt(self) -> None:
        self.heater_power = 0.0
        self._job = None
        self._path = None
        self._homing = None
        self.homed.clear()

    def _raise_alarm(self, code: AlarmCode, message: str) -> None:
        self._halt()
        self.state = State.ALARM
        self.alarm = code
        self._output += [f"ALARM:{int(code)}", f"[MSG:Err: {message}]"]

    def _reset(self) -> None:
        if self.emergency_button:
            return
        moving = self._path is not None or self._homing is not None
        self._halt()
        self._buffer.clear()
        self._upload = None
        self.state = State.ALARM
        self.alarm = AlarmCode.HOMING_REQUIRED
        if moving:
            self._output.append(f"ALARM:{int(AlarmCode.RESET_WHILE_MOVING)}")
        self._output.append(GREETING)

    def press_emergency_stop(self, pressed: bool) -> None:
        """The physical button."""
        if pressed and not self.emergency_button:
            self._raise_alarm(AlarmCode.EMERGENCY_STOP, "emergency stop button pressed")
        self.emergency_button = pressed

    # --- Time ---

    def advance(self, duration: float, link_time: float | None = None) -> None:
        """Let machine time pass. `link_time` is the real time for the heartbeat, if different."""
        self._check_link(duration if link_time is None else link_time)
        self._check_wire()
        while duration > _EPS:
            power = self.heater_power
            step = min(duration, self._advance_step(duration))
            self.cutting.advance(step, self.mechanics.position, power, self.mechanics.wire_broken)
            self.mechanics.set_bow_extension(self.cutting.bow_extension)
            duration -= step
            self.time += step
            self._check_wire()

    def _check_link(self, elapsed: float) -> None:
        if self._upload:
            self._upload.idle_time += elapsed
            if self._upload.idle_time > _UPLOAD_TIMEOUT:
                self._upload = None
                self._output += [
                    "[MSG:Err: upload timed out]",
                    f"error:{int(ErrorCode.UPLOAD_FAILED)}",
                ]
        self._link_age += elapsed
        if self._link_age <= self.config.heater.link_timeout.value:
            return
        if self.state in (State.RUNNING, State.REHEATING):
            self._pause()
            self.heater_power = 0.0
            self._output.append("[MSG:Warning: connection lost, job paused]")
        elif self.state is State.JOGGING:
            self._stop_jog()
        if self.heater_power:
            self.heater_power = 0.0
            self._output.append("[MSG:Warning: connection lost, heater off]")

    def _check_wire(self) -> None:
        if self.heater_power > 0 and self.mechanics.wire_broken:
            self._raise_alarm(AlarmCode.WIRE_BROKEN, "no heater current: wire broken")

    def _advance_step(self, available: float) -> float:
        """Advance by at most `available` and return the time used."""
        if self._homing:
            step = min(available, _MAX_STEP)
            homing = self._homing
            try:
                homing.send(step)
            except StopIteration:
                if self.state is State.HOMING:
                    self._homing = None
                    self.homed = set(Axis)
                    self.state = State.IDLE
            return step
        if self.state is State.REHEATING:
            step = min(available, self._reheat_left)
            self._reheat_left -= step
            if self._reheat_left <= _EPS:
                self._continue_job()
            return step
        if self._path and self.state in (State.RUNNING, State.PAUSING, State.JOGGING):
            return self._follow_path(self._path, available)
        if self._job and self.state is State.PAUSING:
            self._standstill()
            return 0.0
        if self._job and self.state is State.RUNNING:
            step = min(available, self._job.dwell)
            self._job.dwell -= step
            if self._job.dwell <= _EPS:
                self._next_item()
            return step
        return available

    def _follow_path(self, path: _Path, available: float) -> float:
        step = 0.0
        if not path.finished:
            step = min(available, _MAX_STEP, path.phase.duration - path.time)
            path.time += step
            self._position = {
                axis: path.run.position(path.move, path.distance)[axis] for axis in Axis
            }
            self.mechanics.follow(self._position)
            if path.time >= path.phase.duration - _EPS:
                # Keep the last phase in place, so a stopped path still knows where it is.
                if path.index == len(path.phases) - 1:
                    path.time = path.phase.duration
                    self._standstill()
                    return step
                path.index += 1
                path.time = 0.0
            if self._job and self.state is State.RUNNING:
                move = path.run.moves[path.move]
                self._job.line = move.line
                self._job_power(move.power)
        return step

    def _standstill(self) -> None:
        """The current path has come to its end or to a requested stop."""
        if self.state is State.JOGGING:
            self._path = None
            # A jog does not tell where the axes are, so the alarm stays as it was.
            self.state = State.IDLE if len(self.homed) == len(Axis) else State.ALARM
        elif self.state is State.PAUSING:
            assert self._job
            if self._job.drop_when_stopped:
                self._end_job()
            else:
                self.state = State.PAUSED
                self._apply_pause_power()
        else:
            self._next_item()

    # --- Homing ---

    def _start_homing(self) -> None:
        if self.state is State.ALARM and self.alarm != AlarmCode.HOMING_REQUIRED:
            if self.alarm == AlarmCode.EMERGENCY_STOP:
                raise CommandError(ErrorCode.EMERGENCY_STOP, "emergency stop is active")
            raise CommandError(ErrorCode.WRONG_STATE, "reset the alarm first")
        if self.state not in (State.ALARM, State.IDLE):
            raise CommandError(ErrorCode.WRONG_STATE, "the machine is busy")
        self.heater_power = 0.0
        self.homed.clear()
        self.state = State.HOMING
        self._homing = self._home_all()
        next(self._homing)

    def _home_all(self) -> Generator[None, float, None]:
        """Both towers always move together, so their distance never grows beyond the start.

        Acceleration is ignored here; homing speeds are low.
        """
        for pair in ((Axis.LEFT_Z, Axis.RIGHT_Z), (Axis.LEFT_X, Axis.RIGHT_X)):
            limits = self.config.axis(pair[0])
            backoff = limits.homing_backoff.value
            travel = limits.max_position.value - limits.min_position.value

            # A switch that is already on must release first. If it is stuck, seeking would
            # leave this tower behind while the other one moves away.
            pressed = [axis for axis in pair if self.mechanics.switch_triggered(axis)]
            if pressed and not (yield from self._back_off(pressed, backoff)):
                return
            self.mechanics.sample_switches()
            reach = travel + 2 * (self.settings.end_stop_margin + backoff)
            if not (yield from self._seek(pair, limits.homing_speed.value, reach)):
                return
            if not (yield from self._back_off(pair, backoff)):
                return
            self.mechanics.sample_switches()
            if not (yield from self._seek(pair, limits.homing_latch_speed.value, 2 * backoff)):
                return
            for axis in pair:
                self._position[axis] = limits.home_position.value
                self.mechanics.zero(axis, limits.home_position.value)
            if not (yield from self._back_off(pair, backoff)):
                return
            for axis in pair:
                direction = self.mechanics.home_direction(axis)
                self._position[axis] = limits.home_position.value - direction * backoff
                self.mechanics.follow({axis: self._position[axis]})

    def _move_axis(self, axis: Axis, distance: float) -> None:
        self._position[axis] += distance
        self.mechanics.follow({axis: self._position[axis]})

    def _back_off(self, axes: Iterable[Axis], distance: float) -> Generator[None, float, bool]:
        axes = tuple(axes)
        speed = self.config.axis(axes[0]).homing_speed.value
        left = distance
        while left > _EPS:
            step = min(left, speed * (yield))
            left -= step
            for axis in axes:
                self._move_axis(axis, -self.mechanics.home_direction(axis) * step)
        for axis in axes:
            if self.mechanics.switch_triggered(axis):
                self._raise_alarm(
                    AlarmCode.SWITCH_NOT_RELEASED, f"home switch {axis} does not release"
                )
                return False
        return True

    def _seek(
        self, pair: tuple[Axis, Axis], speed: float, reach: float
    ) -> Generator[None, float, bool]:
        """Move towards home until both switches trigger."""
        lag_limit = max_tower_offset(
            self.config.wire.span.value, self.config.wire.max_extension.value
        )
        waiting = dict.fromkeys(pair, 0.0)
        lag = 0.0
        while waiting:
            step = speed * (yield)
            if len(waiting) < len(pair):
                lag += step
            for axis in tuple(waiting):
                distance = self.mechanics.distance_to_switch(axis)
                self._move_axis(axis, self.mechanics.home_direction(axis) * min(step, distance))
                waiting[axis] += step
                if distance <= step:
                    del waiting[axis]
                elif waiting[axis] > reach or lag > lag_limit:
                    self._raise_alarm(
                        AlarmCode.SWITCH_NOT_FOUND, f"home switch {axis} was not found"
                    )
                    return False
        return True
