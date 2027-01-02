"""HeatCut's plugin inside grblHAL's own PC simulator, with HeatCut's real connection to it.

Needs a program that takes a minute to build, so these tests are skipped without it:
    firmware/simulator/build.sh /tmp/firmware
    HEATCUT_GRBLHAL_SIM=/tmp/firmware/heatcut-grblhal uv run pytest tests/test_grblhal_plugin.py
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from grblhal_board import PROGRAM, GrblHalBoard
from usb_cable import UsbCable

from heatcut.axes import Axis
from heatcut.backend import CommandRejected, MachineState, MachineStatus, Program, grblhal, link
from heatcut.backend.base import Overrides
from heatcut.backend.board import BoardError, board_settings, write_settings
from heatcut.backend.grblhal import GrblHalBackend
from heatcut.backend.link import UsbLink
from heatcut.config import MachineConfig
from heatcut.jobs import Block, Circle, JobSpec, build_program, plan_job

pytestmark = pytest.mark.skipif(not PROGRAM, reason="HEATCUT_GRBLHAL_SIM is not set")

ALL = {Axis.LEFT_X, Axis.RIGHT_X, Axis.LEFT_Z, Axis.RIGHT_Z}
LONG = "G21 G90 G94\nM3 S30\nG4 P1\nG93\nG1 X{x} Z40 A{x} Y40 F{f}\nG94\nM5\nM2\n"


class Machine:
    """A board on a pretended USB cable and HeatCut's backend, with its heartbeat."""

    def __init__(self, board: GrblHalBoard, cable: UsbCable, backend: GrblHalBackend) -> None:
        self.board, self.cable, self.backend = board, cable, backend
        self._heartbeat: asyncio.Task[None] | None = None

    async def connect(self) -> None:
        await self.backend.connect()
        self._heartbeat = asyncio.create_task(self._beat())

    async def _beat(self) -> None:
        with contextlib.suppress(Exception):
            while True:
                await self.backend.heartbeat()
                await asyncio.sleep(0.03)

    def silence(self) -> None:
        """HeatCut hangs."""
        assert self._heartbeat
        self._heartbeat.cancel()

    async def until(
        self, condition: Callable[[MachineStatus], object], timeout: float = 25
    ) -> MachineStatus:
        status = await self.backend.status()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                while not condition(status):
                    await asyncio.sleep(0.01)
                    status = await self.backend.status()
                return status
        pytest.fail(f"still {status}")

    async def state(self, *wanted: MachineState) -> MachineStatus:
        return await self.until(lambda status: status.state in wanted)

    async def home(self) -> MachineStatus:
        await self.backend.home()
        return await self.state(MachineState.IDLE)

    async def run(self, gcode: str) -> None:
        await self.backend.load(Program("test", gcode))
        await self.backend.start()

    def steps(self, status: MachineStatus) -> tuple[int, int, int, int]:
        """Steps from the switches that the reported position stands for."""
        place = status.position
        return (
            round(place.left_x * 80),
            round(place.right_z * 400),
            round(place.left_z * 400),
            round(place.right_x * 80),
        )


@pytest.fixture(scope="module")
def prepared(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The memory of a board that has been set up with HeatCut's program for it."""
    from heatcut.config import load_machine_config

    folder = tmp_path_factory.mktemp("board")
    wanted = board_settings(load_machine_config(), shunt_milliohm=15)

    async def prepare() -> None:
        board = GrblHalBoard(folder)
        await board.start()
        device = f"socket://127.0.0.1:{board.port}"
        changes = await asyncio.to_thread(write_settings, device, wanted)
        assert "$452: 0.0 -> 50" in changes, changes
        assert await asyncio.to_thread(write_settings, device, wanted) == []
        with pytest.raises(BoardError, match="refused"):
            await asyncio.to_thread(write_settings, device, {450: "100"})
        # The simulator runs 4 times faster than the test: one real second for a heartbeat
        await asyncio.to_thread(write_settings, device, {450: "4"})
        await board.stop()

    asyncio.run(prepare())
    return folder / "eeprom"


@pytest.fixture
async def new(
    prepared: Path, tmp_path: Path, machine: MachineConfig, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Callable[..., Awaitable[Machine]]]:
    monkeypatch.setattr(grblhal, "GREETING_WAIT_S", 0.05)
    shutil.copy(prepared, tmp_path / "eeprom")
    made: list[Machine] = []

    async def make(**options: Any) -> Machine:
        board = GrblHalBoard(tmp_path, **options)
        cable = UsbCable()
        monkeypatch.setattr(link, "usb_devices", lambda: cable.devices)
        cutter = Machine(board, cable, GrblHalBackend(machine, UsbLink()))
        made.append(cutter)
        await board.start()
        await cable.attach(board.port)
        cable.plug_in()
        await cutter.connect()
        return cutter

    yield make
    for cutter in made:
        with contextlib.suppress(Exception):
            await cutter.backend.disconnect()
        cutter.silence()
        await cutter.cable.close()
        await cutter.board.stop()


@pytest.fixture
async def cutter(new: Callable[..., Awaitable[Machine]]) -> Machine:
    made = await new()
    assert isinstance(made, Machine)
    return made


async def test_what_is_refused_before_homing(cutter: Machine) -> None:
    status = await cutter.backend.status()
    assert status.state is MachineState.NOT_HOMED
    assert status.homed == frozenset()
    for action in (
        cutter.backend.jog({Axis.LEFT_X: 5}, 10),
        cutter.backend._command("$J=G90 X5 A5 F600"),
        cutter.backend._command("$F=test"),
        cutter.backend._command("G1 X10 F100"),
        cutter.backend._command("$X"),
        cutter.backend._command("$C"),
        cutter.backend._command("$N0=G0 X10"),
    ):
        with pytest.raises(CommandRejected):
            await action
    assert cutter.board.heat() == []


async def test_homing(cutter: Machine) -> None:
    await cutter.backend.home()
    assert (await cutter.backend.status()).state is MachineState.HOMING
    with pytest.raises(CommandRejected):
        await cutter.backend.jog({Axis.LEFT_X: 5}, 10)
    status = await cutter.state(MachineState.IDLE)
    assert status.homed == ALL
    assert cutter.steps(status) == (400, 2000, 2000, 400)
    assert not any(status.home_switches.values())
    await cutter.backend.set_heater_power(1)
    # The motors really are 5 mm from the switches, give or take the way it takes to stop
    assert cutter.board.heat()[-1][2] == pytest.approx((400, 2000, 2000, 400), abs=8)


async def test_homing_from_pressed_switches(new: Callable[..., Awaitable[Machine]]) -> None:
    cutter = await new(start="0,-1,60,20")
    assert (await cutter.backend.status()).home_switches[Axis.LEFT_X]
    assert (await cutter.home()).homed == ALL


async def test_stuck_switch_does_not_tear_the_wire(new: Callable[..., Awaitable[Machine]]) -> None:
    cutter = await new(start="20,8,8,20")
    cutter.board.fault("stuck_x")
    await cutter.until(lambda status: status.home_switches[Axis.LEFT_X])
    await cutter.backend.home()
    status = await cutter.state(MachineState.ALARM)
    assert status.message == "A home switch did not release."
    with pytest.raises(CommandRejected, match="reset"):
        await cutter.backend.home()
    cutter.board.fault()
    await cutter.backend.reset()
    await cutter.state(MachineState.NOT_HOMED)
    assert (await cutter.home()).homed == ALL


async def test_missing_switch(new: Callable[..., Awaitable[Machine]]) -> None:
    cutter = await new(start="300,2000,2000,300", speed=20)
    await cutter.backend.home()
    status = await cutter.state(MachineState.ALARM)
    assert status.message == "A home switch was not found."


async def test_reset_ends_homing(new: Callable[..., Awaitable[Machine]]) -> None:
    cutter = await new(start="300,60,60,300")
    await cutter.backend.home()
    await cutter.until(lambda status: status.position.left_z < -5)
    await cutter.backend.cancel()
    status = await cutter.state(MachineState.NOT_HOMED)
    assert status.homed == frozenset()
    await asyncio.sleep(0.2)  # its greeting follows
    assert (await cutter.home()).homed == ALL


async def test_jogs(cutter: Machine) -> None:
    await cutter.home()
    await cutter.backend.jog({Axis.LEFT_X: 20, Axis.RIGHT_X: 20}, 30)
    await cutter.state(MachineState.JOGGING)
    status = await cutter.state(MachineState.IDLE)
    assert cutter.steps(status) == (2000, 2000, 2000, 2000)
    with pytest.raises(CommandRejected, match="leave its travel"):
        await cutter.backend.jog({Axis.LEFT_Z: -6}, 10)
    with pytest.raises(CommandRejected, match="too far apart"):
        await cutter.backend.jog({Axis.LEFT_X: 400}, 10)

    await cutter.backend.jog({Axis.LEFT_X: 200, Axis.RIGHT_X: 200}, 30)
    await cutter.until(lambda status: status.position.left_x > 40)
    await cutter.backend.stop_jog()
    status = await cutter.state(MachineState.IDLE)
    assert 40 < status.position.left_x < 80
    assert status.position.left_x == status.position.right_x
    # Nothing was lost: the motors are where the report says
    await cutter.backend.set_heater_power(1)
    real = cutter.board.heat()[-1][2]
    await cutter.backend.set_heater_power(0)
    assert real == pytest.approx(cutter.steps(status), abs=8)


async def test_manual_heat(cutter: Machine) -> None:
    await cutter.home()
    with pytest.raises(CommandRejected, match="limit"):
        await cutter.backend.set_heater_power(51)
    await cutter.backend.set_heater_power(30)
    status = await cutter.until(lambda status: status.heater.measured_current)
    assert status.heater.commanded_power == 30
    assert status.heater.measured_voltage and status.heater.measured_current
    power = status.heater.measured_voltage * status.heater.measured_current
    assert power == pytest.approx(30, rel=0.01)
    assert cutter.board.power() == pytest.approx(30, rel=0.001)
    await cutter.backend.jog({Axis.LEFT_X: 20, Axis.RIGHT_X: 20}, 30)
    await cutter.state(MachineState.JOGGING)
    assert cutter.board.power() == pytest.approx(30, rel=0.001), cutter.board.heat()
    await cutter.backend.set_heater_power(0)  # also while jogging
    assert cutter.board.power() == 0
    assert (await cutter.backend.status()).state is MachineState.JOGGING


async def test_no_heartbeat_no_heat_and_no_jog(cutter: Machine) -> None:
    await cutter.home()
    await cutter.backend.set_heater_power(30)
    await cutter.backend.jog({Axis.LEFT_X: 1000, Axis.RIGHT_X: 1000}, 30)
    await cutter.state(MachineState.JOGGING)
    cutter.silence()
    await cutter.state(MachineState.IDLE)
    assert cutter.board.power() == 0


def _until_idle(status: MachineStatus, seen: list[MachineStatus]) -> bool:
    seen.append(status)
    return status.state is MachineState.IDLE


def _circle(machine: MachineConfig) -> str:
    block = Block(x=60, length=60, height=50, width=600)
    spec = JobSpec(name="Disc", shape=Circle(diameter=30), block=block, speed=8, power=33)
    return build_program(plan_job(spec, machine), machine).gcode


async def test_whole_cut(cutter: Machine, machine: MachineConfig) -> None:
    await cutter.home()
    gcode = _circle(machine)
    await cutter.run(gcode)
    seen: list[MachineStatus] = []
    status = await cutter.until(lambda status: _until_idle(status, seen), timeout=50)
    assert status.program is None and status.heater.commanded_power == 0
    assert {status.state for status in seen[:-1]} == {MachineState.RUNNING}
    lines = [status.program.line for status in seen if status.program]
    assert lines == sorted(lines) and lines[-1] > len(gcode.splitlines()) - 4
    assert b"[MSG:Job finished: test]" in cutter.cable.from_board

    # Switched on once, at the entry, and off once
    heat = [power for _, power, _ in cutter.board.heat()]
    assert heat == [pytest.approx(33, rel=0.001), 0]


async def test_power_changes_without_stopping(cutter: Machine) -> None:
    await cutter.home()
    lines = [f"G1 X{5 + n} A{5 + n} S{20 + n % 2 * 10} F600" for n in range(1, 60)]
    await cutter.run("\n".join(["M3 S20", *lines, "M2"]))
    speeds: list[MachineStatus] = []
    await cutter.until(lambda status: _until_idle(status, speeds), timeout=30)
    rows = cutter.board.heat()
    changes = [steps[0] / 80 for _, _, steps in rows[1:-1]]
    assert len(changes) == 59
    # Each change is where the job wants it, and the axes never waited
    assert changes == pytest.approx([5 + n for n in range(59)], abs=0.15)
    times = [time for time, _, _ in rows[2:-2]]
    waits = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert max(waits) < 1.2 * 60_000 / (600 / 2**0.5)


async def test_pause_and_resume(cutter: Machine) -> None:
    await cutter.home()
    await cutter.run(LONG.format(x=305, f=3))
    await cutter.until(lambda status: status.position.left_x > 40)
    await cutter.backend.pause()
    paused = await cutter.state(MachineState.PAUSED)
    assert paused.program and cutter.board.power() == 0
    await asyncio.sleep(0.2)
    assert (await cutter.backend.status()).position == paused.position

    await cutter.backend.resume()
    status = await cutter.state(MachineState.RESUMING)
    assert cutter.board.power() == pytest.approx(30, rel=0.001)
    assert status.position == paused.position
    await cutter.backend.pause()  # and changed their mind
    await cutter.state(MachineState.PAUSED)
    assert cutter.board.power() == 0
    await cutter.backend.resume()
    await cutter.state(MachineState.RUNNING)
    on, moving = cutter.board.heat()[-1][0], cutter.board.heat()[-1][2]
    assert on and moving == cutter.board.heat()[-2][2]  # hot before it moves
    status = await cutter.state(MachineState.IDLE)
    assert cutter.steps(status) == (24400, 16000, 16000, 24400)
    assert cutter.board.heat()[-1][2] == pytest.approx(cutter.steps(status), abs=8)


@pytest.mark.parametrize("when", ["cutting", "paused", "reheating"])
async def test_stop_pauses_and_the_cut_can_go_on(cutter: Machine, when: str) -> None:
    await cutter.home()
    await cutter.run(LONG.format(x=305, f=3))
    await cutter.until(lambda status: status.position.left_x > 40)
    if when != "cutting":
        await cutter.backend.pause()
        await cutter.state(MachineState.PAUSED)
    if when == "reheating":
        await cutter.backend.resume()
        await cutter.state(MachineState.RESUMING)
    await cutter.backend.stop()
    await cutter.state(MachineState.PAUSED)
    assert cutter.board.power() == 0
    await asyncio.sleep(1)
    assert (await cutter.backend.status()).state is MachineState.PAUSED
    await cutter.backend.resume()
    await cutter.state(MachineState.RUNNING)
    assert cutter.board.power() == pytest.approx(30, rel=0.001)
    status = await cutter.state(MachineState.IDLE)
    assert cutter.steps(status) == (24400, 16000, 16000, 24400)
    assert cutter.board.heat()[-1][2] == pytest.approx(cutter.steps(status), abs=8)


async def test_stop_while_the_wire_heats_up(cutter: Machine) -> None:
    await cutter.home()
    await cutter.run("M3 S30\nG4 P8\nG1 X15 A15 F600\nM5\nM2")
    await cutter.until(lambda status: status.heater.commanded_power == 30)
    await cutter.backend.stop()
    await cutter.state(MachineState.PAUSED)
    assert cutter.board.power() == 0
    await cutter.backend.resume()
    assert (await cutter.state(MachineState.IDLE)).position.left_x == 15


async def test_stop_ends_jogs_heat_and_homing(cutter: Machine) -> None:
    await cutter.home()
    await cutter.backend.set_heater_power(20)
    await cutter.backend.jog({Axis.LEFT_X: 300, Axis.RIGHT_X: 300}, 20)
    await cutter.until(lambda status: status.position.left_x > 20)
    await cutter.backend.stop()
    status = await cutter.state(MachineState.IDLE)
    assert status.position.left_x < 200 and status.homed == ALL
    assert cutter.board.power() == 0
    await cutter.backend.home()
    await cutter.state(MachineState.HOMING)
    await cutter.backend.stop()
    await cutter.state(MachineState.NOT_HOMED)


async def test_wire_is_freed_after_an_emergency_stop(cutter: Machine) -> None:
    await cutter.home()
    await cutter.run(LONG.format(x=305, f=3))
    await cutter.until(lambda status: status.position.left_x > 40)
    await cutter.backend.emergency_stop()
    await cutter.state(MachineState.EMERGENCY_STOP)
    with pytest.raises(CommandRejected, match="emergency stop"):
        await cutter.backend.set_heater_power(20)
    await cutter.backend.reset()
    before = await cutter.state(MachineState.NOT_HOMED)
    with pytest.raises(CommandRejected, match="homed"):
        await cutter.backend.jog({Axis.LEFT_Z: 20}, 5)
    await cutter.backend.set_heater_power(20)
    await cutter.backend.jog({Axis.LEFT_Z: 20, Axis.RIGHT_Z: 20}, 5)
    await cutter.state(MachineState.JOGGING)
    assert cutter.board.power() == pytest.approx(20, rel=0.001)
    after = await cutter.state(MachineState.NOT_HOMED)
    assert after.position.left_z - before.position.left_z == pytest.approx(20, abs=0.01)
    assert after.position.right_z - before.position.right_z == pytest.approx(20, abs=0.01)
    assert cutter.board.power() == pytest.approx(20, rel=0.001)
    await cutter.backend.stop()
    await asyncio.sleep(0.05)
    assert cutter.board.power() == 0
    assert (await cutter.home()).homed == ALL


async def test_pause_while_the_wire_heats_up(cutter: Machine) -> None:
    await cutter.home()
    await cutter.run("M3 S30\nG4 P8\nG1 X15 A15 F600\nM5\nM2")
    await cutter.until(lambda status: status.heater.commanded_power == 30)
    await cutter.backend.pause()
    await cutter.state(MachineState.PAUSED)
    assert cutter.board.power() == 0
    await asyncio.sleep(2.5)  # longer than the dwell
    await cutter.backend.resume()
    status = await cutter.state(MachineState.RUNNING)
    assert status.position.left_x == 5
    status = await cutter.state(MachineState.IDLE)
    assert status.position.left_x == 15
    first, off, again, *_ = cutter.board.heat()
    hot = off[0] - first[0] + cutter.board.heat()[-1][0] - again[0]
    assert hot > 8000 + 3000


@pytest.mark.parametrize("while_paused", [False, True])
async def test_cancel_keeps_the_position(cutter: Machine, while_paused: bool) -> None:
    await cutter.home()
    await cutter.run(LONG.format(x=305, f=3))
    await cutter.until(lambda status: status.position.left_x > 40)
    if while_paused:
        await cutter.backend.pause()
        await cutter.state(MachineState.PAUSED)
    await cutter.backend.cancel()
    await asyncio.sleep(0.05)
    assert cutter.board.power() == 0
    status = await cutter.state(MachineState.IDLE)
    assert status.program is None and status.homed == ALL
    assert 40 < status.position.left_x < 100
    # Good enough to go on from here
    await cutter.run("G0 X20 A20\nM2")
    await cutter.state(MachineState.RUNNING)
    assert (await cutter.state(MachineState.IDLE)).position.left_x == 20
    await cutter.backend.set_heater_power(1)
    assert cutter.board.heat()[-1][2][0] == pytest.approx(1600, abs=8)


async def test_overrides(cutter: Machine) -> None:
    await cutter.home()
    await cutter.run(LONG.format(x=605, f=1))
    status = await cutter.until(lambda status: status.position.left_x > 40)
    assert status.overrides == Overrides(speed=100, power=100)
    for wanted, power in ((Overrides(speed=150, power=120), 36), (Overrides(50, 150), 45)):
        assert status.overrides
        await cutter.backend.change_overrides(status.overrides, wanted)
        await asyncio.sleep(0.4)
        begin = (cutter.steps(await cutter.backend.status())[0], len(cutter.board.heat()))
        status = await cutter.backend.status()
        assert status.overrides == wanted
        assert cutter.board.power() == pytest.approx(power, rel=0.001)
        assert begin
    await cutter.backend.cancel()
    await cutter.state(MachineState.IDLE)
    await cutter.run(LONG.format(x=305, f=3))
    assert (await cutter.backend.status()).overrides == Overrides(speed=100, power=100)


async def test_emergency_stop_and_reset(cutter: Machine) -> None:
    await cutter.home()
    await cutter.run(LONG.format(x=305, f=3))
    await cutter.until(lambda status: status.position.left_x > 40)
    await cutter.backend.emergency_stop()
    status = await cutter.state(MachineState.EMERGENCY_STOP)
    assert cutter.board.power() == 0
    assert status.homed == frozenset() and status.program is None
    with pytest.raises(CommandRejected, match="emergency stop"):
        await cutter.backend.home()
    await cutter.backend.reset()
    await cutter.state(MachineState.NOT_HOMED)
    assert (await cutter.home()).homed == ALL
    assert cutter.board.power() == 0


async def test_emergency_stop_button(cutter: Machine) -> None:
    await cutter.home()
    await cutter.backend.set_heater_power(30)
    cutter.board.fault("estop")
    await cutter.state(MachineState.EMERGENCY_STOP)
    assert cutter.board.power() == 0
    await cutter.backend.reset()  # still pressed
    await asyncio.sleep(0.2)
    assert (await cutter.backend.status()).state is MachineState.EMERGENCY_STOP
    cutter.board.fault()
    await asyncio.sleep(0.1)
    await cutter.backend.reset()
    await cutter.state(MachineState.NOT_HOMED)


async def test_cable_pulled_out_during_a_cut(cutter: Machine) -> None:
    await cutter.home()
    await cutter.run(LONG.format(x=305, f=3))
    await cutter.until(lambda status: status.position.left_x > 40)
    cutter.silence()
    cutter.cable.unplug()
    await asyncio.sleep(1.5)  # 6 s for the board
    assert cutter.board.power() == 0
    cutter.cable.plug_in()
    await cutter.connect()
    status = await cutter.backend.status()
    assert status.state is MachineState.PAUSED and status.homed == ALL
    assert status.program and status.program.name == "test"
    await cutter.backend.resume()
    await cutter.state(MachineState.RUNNING)
    status = await cutter.state(MachineState.IDLE)
    assert cutter.board.heat()[-1][2] == pytest.approx(cutter.steps(status), abs=8)


@pytest.mark.parametrize(
    ("fault", "power", "text"),
    [("broken_wire", 30, "No current"), ("stuck_mosfet", 0, "Current flows")],
)
async def test_wrong_current(cutter: Machine, fault: str, power: float, text: str) -> None:
    await cutter.home()
    await cutter.backend.set_heater_power(power)
    await asyncio.sleep(0.5)
    assert (await cutter.backend.status()).state is MachineState.IDLE
    cutter.board.fault(fault)
    status = await cutter.state(MachineState.ALARM)
    assert status.message and text in status.message
    assert cutter.board.power() == 0
    cutter.board.fault()
    await cutter.backend.reset()
    await cutter.state(MachineState.NOT_HOMED)
    await cutter.home()


async def test_jobs_that_are_refused(cutter: Machine) -> None:
    for gcode, reason in (
        ("G2 X10 I5", "line 1: this G code is not supported"),
        ("G21\nG1 X10", "line 2: G1 needs a feed"),
        ("G0 X2001", "line 1: X would leave its travel"),
        ("G0 X400", "line 1: the towers would be too far apart"),
        ("M3 S60", "line 1: heater power"),
        ("M3 S30\nG1 X1 F100\nG4 P6", "line 3: the hot wire would stand still"),
    ):
        with pytest.raises(CommandRejected, match=reason):
            await cutter.backend.load(Program("bad", gcode))
    with pytest.raises(CommandRejected, match="arrived damaged"):
        await cutter.backend._exchange(b"$HCU=x,1,00000000\nG21\n", 5, lines=2)
    await cutter.home()
    with pytest.raises(CommandRejected, match="does not know"):
        await cutter.backend._command("$F=bad")
