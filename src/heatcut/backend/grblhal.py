"""Backend for a grblHAL controller, or the simulator, over TCP. See docs/PROTOCOL.md."""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
from collections.abc import Mapping

from heatcut.axes import Axis, AxisPosition
from heatcut.backend.base import (
    CommandRejected,
    ConnectionLost,
    HeaterStatus,
    MachineBackend,
    MachineState,
    MachineStatus,
    Overrides,
    Program,
    ProgramProgress,
)
from heatcut.config import MachineConfig

GREETING = "GrblHAL"
AXIS_ORDER = "XYZA"
ANSWER_TIMEOUT_S = 5.0
UPLOAD_TIMEOUT_S = 60.0

STATUS = b"?"
PAUSE = b"!"
RESUME = b"~"
RESET = b"\x18"
STOP = b"\x19"
JOG_CANCEL = b"\x85"
EMERGENCY_STOP = b"\x9f"
HEARTBEAT = b"\xc0"
SPEED_STEPS = {10: b"\x91", -10: b"\x92", 1: b"\x93", -1: b"\x94"}
POWER_STEPS = {10: b"\x9a", -10: b"\x9b", 1: b"\x9c", -1: b"\x9d"}

_STATES = {
    "Idle": MachineState.IDLE,
    "Run": MachineState.RUNNING,
    "Jog": MachineState.JOGGING,
    "Home": MachineState.HOMING,
}
_NOT_HOMED_ALARM = 11
_EMERGENCY_STOP_ALARM = 10

_ALARMS = {
    1: "A limit switch was hit.",
    2: "A move would have left the travel.",
    3: "The machine was reset while moving.",
    8: "A home switch did not release.",
    9: "A home switch was not found.",
    100: "No current flows through the wire. It is broken or not connected.",
}
_ERRORS = {
    8: "Not possible in the machine's current state.",
    9: "Not possible in the machine's current state.",
    15: "This would leave the travel or put the towers too far apart.",
    39: "A value is out of range.",
    46: "The machine must be homed first.",
    50: "The emergency stop is active.",
    61: "The job could not be transferred.",
    84: "The machine does not know this job.",
}


def _steps(change: int, codes: Mapping[int, bytes]) -> bytes:
    sign = 1 if change > 0 else -1
    tens, ones = divmod(abs(change), 10)
    return codes[10 * sign] * tens + codes[sign] * ones


class GrblHalBackend(MachineBackend):
    def __init__(self, config: MachineConfig, host: str, port: int) -> None:
        self._config = config
        self._host = host
        self._port = port
        self._writer: asyncio.StreamWriter | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._lost: str | None = "Not connected."
        self._line_lock = asyncio.Lock()
        self._answer: asyncio.Future[None] | None = None
        self._reports: list[asyncio.Future[MachineStatus]] = []
        self._greeted: asyncio.Future[None] | None = None
        self._information: list[str] = []
        self._last_message = ""
        self._last_state: MachineState | None = None
        self._loaded: str | None = None

    # Connection

    async def connect(self) -> None:
        await self._close()
        try:
            async with asyncio.timeout(ANSWER_TIMEOUT_S):
                reader, self._writer = await asyncio.open_connection(self._host, self._port)
                self._lost = None
                self._greeted = asyncio.get_running_loop().create_future()
                self._reader_task = asyncio.create_task(self._read(reader))
                await self._greeted
                self._information.clear()
                await self._command("$I")
        except (OSError, TimeoutError) as error:
            await self._close()
            raise ConnectionLost(f"No answer from {self._host}:{self._port}.") from error
        except BaseException:
            await self._close()
            raise
        if not {f"[AXS:4:{AXIS_ORDER}]", "[HEATCUT:1]"} <= set(self._information):
            await self._close()
            raise ConnectionLost(
                f"The device at {self._host}:{self._port} is not set up as a hot-wire cutter."
            )

    async def disconnect(self) -> None:
        if self._lost is None:
            with contextlib.suppress(CommandRejected, ConnectionLost):
                await self.set_heater_power(0)
        await self._close()

    async def _close(self) -> None:
        self._fail("Not connected.")
        if self._reader_task:
            self._reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader_task
            self._reader_task = None
        if self._writer:
            self._writer.close()
            with contextlib.suppress(OSError):
                await self._writer.wait_closed()
            self._writer = None

    def _fail(self, reason: str) -> None:
        """Mark the connection as lost and release everyone who is waiting for an answer."""
        if self._lost is None:
            self._lost = reason
        waiting = [self._answer, self._greeted, *self._reports]
        self._reports = []
        for future in waiting:
            if future and not future.done():
                future.set_exception(ConnectionLost(reason))

    # Receiving

    async def _read(self, reader: asyncio.StreamReader) -> None:
        reason = "The controller closed the connection."
        try:
            while line := await reader.readline():
                self._handle(line.decode("ascii", "replace").strip())
            if self._last_message:
                reason = f"The controller closed the connection: {self._last_message}."
        except (OSError, ValueError):
            reason = "The connection to the controller failed."
        self._fail(reason)

    def _handle(self, line: str) -> None:
        if line.startswith("<") and line.endswith(">"):
            try:
                status = self._parse_status(line)
            except (ValueError, IndexError, KeyError) as error:
                raise ValueError(f"bad status report: {line}") from error
            self._last_state = status.state
            reports, self._reports = self._reports, []
            for report in reports:
                if not report.done():
                    report.set_result(status)
        elif line == "ok":
            if self._answer and not self._answer.done():
                self._answer.set_result(None)
        elif line.startswith("error:"):
            self._reject(self._error_text(line))
        elif line.startswith("[MSG:"):
            self._last_message = line[5:-1].removeprefix("Err:").strip()
        elif line.startswith(GREETING):
            if self._greeted and not self._greeted.done():
                self._greeted.set_result(None)
            else:  # the controller was reset and forgot what it was asked
                self._reject("The machine was reset.")
        elif line.startswith("["):
            self._information.append(line)

    def _reject(self, reason: str) -> None:
        if self._answer and not self._answer.done():
            self._answer.set_exception(CommandRejected(reason))

    def _error_text(self, line: str) -> str:
        code = int(line.removeprefix("error:"))
        text = _ERRORS.get(code, f"The machine refused the command (error {code}).")
        return f"{text} ({self._last_message})" if self._last_message else text

    def _parse_status(self, line: str) -> MachineStatus:
        name, *parts = line[1:-1].split("|")
        fields = dict(part.split(":", 1) for part in parts)
        axis_of = {letter: axis for axis, letter in self._config.gcode_letters.items()}

        values = [float(v) for v in fields["MPos"].split(",")]
        position = {
            axis_of[letter].value: value for letter, value in zip(AXIS_ORDER, values, strict=True)
        }
        mask = int(fields.get("H", "0,0").split(",")[1])
        homed = frozenset(axis_of[c] for i, c in enumerate(AXIS_ORDER) if mask & 1 << i)
        pins = fields.get("Pn", "")

        power, voltage, current, reheating = fields["HC"].split(",")
        progress = None
        if "HCJ" in fields:
            number, total, job = fields["HCJ"].split(",", 2)
            progress = ProgramProgress(name=job, line=int(number), total_lines=int(total))

        overrides = None
        if "Ov" in fields:
            speed, _, heat = fields["Ov"].split(",")
            overrides = Overrides(speed=int(speed), power=int(heat))

        state, message = self._parse_state(name, reheating == "1")
        return MachineStatus(
            state=state,
            position=AxisPosition(**position),
            homed=homed,
            home_switches={axis_of[letter]: letter in pins for letter in AXIS_ORDER},
            heater=HeaterStatus(
                commanded_power=float(power),
                measured_voltage=float(voltage) if voltage else None,
                measured_current=float(current) if current else None,
            ),
            program=progress,
            overrides=overrides,
            message=message,
        )

    @staticmethod
    def _parse_state(name: str, reheating: bool) -> tuple[MachineState, str | None]:
        base, _, detail = name.partition(":")
        if base == "Hold":
            if detail == "1":
                return MachineState.PAUSING, None
            return MachineState.RESUMING if reheating else MachineState.PAUSED, None
        if base == "Alarm":
            code = int(detail or 0)
            if code == _NOT_HOMED_ALARM:
                return MachineState.NOT_HOMED, None
            if code == _EMERGENCY_STOP_ALARM:
                return MachineState.EMERGENCY_STOP, "Emergency stop."
            return MachineState.ALARM, _ALARMS.get(code, f"Alarm {code}.")
        return _STATES[base], None

    # Sending

    def _send(self, data: bytes) -> None:
        if self._lost is not None or self._writer is None:
            raise ConnectionLost(self._lost or "Not connected.")
        self._writer.write(data)

    async def _command(self, line: str) -> None:
        async with self._line_lock:
            await self._exchange(f"{line}\n".encode("ascii"), ANSWER_TIMEOUT_S)

    async def _exchange(self, data: bytes, timeout: float) -> None:
        """Send and wait for the one answer. Only with the line lock held."""
        self._last_message = ""
        self._answer = asyncio.get_running_loop().create_future()
        try:
            self._send(data)
            async with asyncio.timeout(timeout):
                await self._answer
        except (TimeoutError, asyncio.CancelledError) as error:
            # A late answer would be taken for the answer to the next command.
            self._fail("The controller did not answer.")
            if isinstance(error, TimeoutError):
                raise ConnectionLost("The controller did not answer.") from error
            raise
        finally:
            self._answer = None

    # MachineBackend

    async def heartbeat(self) -> None:
        self._send(HEARTBEAT)

    async def status(self) -> MachineStatus:
        report: asyncio.Future[MachineStatus] = asyncio.get_running_loop().create_future()
        self._reports.append(report)
        self._send(STATUS)
        return await report

    async def home(self) -> None:
        await self._command("$H")

    async def jog(self, distance: Mapping[Axis, float], speed: float) -> None:
        longest = max(
            math.hypot(distance.get(Axis.LEFT_X, 0), distance.get(Axis.LEFT_Z, 0)),
            math.hypot(distance.get(Axis.RIGHT_X, 0), distance.get(Axis.RIGHT_Z, 0)),
        )
        if longest <= 0 or speed <= 0:
            raise CommandRejected("No movement given.")
        # The controller measures the feed along the path of all four axes together.
        feed = 60 * speed * math.hypot(*distance.values()) / longest
        letters = self._config.gcode_letters
        words = " ".join(f"{letters[axis]}{value:.4f}" for axis, value in distance.items())
        await self._command(f"$J=G91 G21 {words} F{feed:.2f}")

    async def stop_jog(self) -> None:
        self._send(JOG_CANCEL)

    async def load(self, program: Program) -> None:
        self._loaded = None
        name = re.sub(r"[^A-Za-z0-9_.-]+", "_", program.name)[:64].strip("_") or "job"
        lines = [re.sub(r"\([^)]*\)|;.*", "", line).strip() for line in program.gcode.splitlines()]
        lines = [line for line in lines if line]
        if any(set(line) & set("?!~") or not line.isascii() for line in lines):
            raise CommandRejected("The job contains characters the machine cannot accept.")
        async with self._line_lock:
            await self._exchange(f"$HCU={name},{len(lines)}\n".encode("ascii"), ANSWER_TIMEOUT_S)
            await self._exchange("".join(f"{x}\n" for x in lines).encode("ascii"), UPLOAD_TIMEOUT_S)
        self._loaded = name

    async def start(self) -> None:
        if self._loaded is None:
            raise CommandRejected("No job has been loaded.")
        await self._command(f"$F={self._loaded}")

    async def pause(self) -> None:
        self._send(PAUSE)

    async def resume(self) -> None:
        self._send(RESUME)

    async def change_overrides(self, now: Overrides, wanted: Overrides) -> None:
        self._send(
            _steps(wanted.speed - now.speed, SPEED_STEPS)
            + _steps(wanted.power - now.power, POWER_STEPS)
        )

    async def cancel(self) -> None:
        # Homing cannot be stopped in a known position, so it needs a full reset.
        self._send(RESET if self._last_state is MachineState.HOMING else STOP)

    async def set_heater_power(self, power: float) -> None:
        if power > 0:
            await self._command(f"M3 S{power:.1f}")
        else:
            await self._command("M5")

    async def emergency_stop(self) -> None:
        self._send(EMERGENCY_STOP)

    async def reset(self) -> None:
        self._send(RESET)
