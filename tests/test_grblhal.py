import asyncio
from collections.abc import AsyncIterator

import pytest
from conftest import eventually
from fake_controller import FakeController

from heatcut.axes import Axis, AxisPosition
from heatcut.backend import CommandRejected, ConnectionLost, MachineState, Program
from heatcut.backend.grblhal import GrblHalBackend
from heatcut.backend.link import NetworkLink
from heatcut.config import MachineConfig


@pytest.fixture
async def backend(machine: MachineConfig, fake: FakeController) -> AsyncIterator[GrblHalBackend]:
    backend = GrblHalBackend(machine, NetworkLink("127.0.0.1", fake.port))
    await backend.connect()
    yield backend
    await backend.disconnect()


def test_example_report_from_the_protocol(machine: MachineConfig) -> None:
    status = GrblHalBackend(machine, NetworkLink("", 1))._parse_status(
        "<Run|MPos:500.000,110.000,100.000,510.000|FS:212.1,33|Pn:X|H:1,15"
        "|HC:33.0,27.37,1.206,0|HCJ:12,85,circle.nc>"
    )
    assert status.state is MachineState.RUNNING
    assert status.position == AxisPosition(left_x=500, left_z=100, right_x=510, right_z=110)
    assert status.homed == frozenset(Axis)
    assert [a for a, on in status.home_switches.items() if on] == [Axis.LEFT_X]
    assert status.heater.measured_current == 1.206
    assert status.program and (status.program.line, status.program.total_lines) == (12, 85)


@pytest.mark.parametrize(
    ("state", "reheating", "expected"),
    [
        ("Idle", 0, MachineState.IDLE),
        ("Hold:1", 0, MachineState.PAUSING),
        ("Hold:0", 0, MachineState.PAUSED),
        ("Hold:0", 1, MachineState.RESUMING),
        ("Alarm:11", 0, MachineState.NOT_HOMED),
        ("Alarm:10", 0, MachineState.EMERGENCY_STOP),
        ("Alarm:100", 0, MachineState.ALARM),
    ],
)
def test_states(machine: MachineConfig, state: str, reheating: int, expected: MachineState) -> None:
    report = f"<{state}|MPos:0,0,0,0|FS:0,0|H:0,1|HC:0.0,,,{reheating}>"
    status = GrblHalBackend(machine, NetworkLink("", 1))._parse_status(report)
    assert status.state is expected
    assert status.homed == {Axis.LEFT_X}
    assert status.heater.measured_voltage is None


async def test_jog_feed_is_converted_to_the_four_axis_path(
    backend: GrblHalBackend, fake: FakeController
) -> None:
    await backend.jog({Axis.LEFT_X: 10, Axis.RIGHT_X: 10}, speed=5)
    assert fake.lines[-1] == "$J=G91 G21 X10.0000 A10.0000 F424.26"  # 5 mm/s * 60 * sqrt(2)


async def test_upload_removes_comments_and_reports_the_reason_of_a_refusal(
    backend: GrblHalBackend, fake: FakeController
) -> None:
    await backend.load(Program("Wing, left!", "G21 (really?)\n\n; hi!\nM2\n"))
    assert fake.lines[-1].startswith("$HCU=Wing_left,2,")
    assert fake.uploaded == ["G21", "M2"]
    await backend.start()
    assert fake.lines[-1] == "$F=Wing_left"

    fake.state = "Idle"
    fake.answers["upload"] = "[MSG:Err: line 2: too far]\r\nerror:15"
    with pytest.raises(CommandRejected, match="line 2: too far"):
        await backend.load(Program("job", "G21\nM2\n"))
    with pytest.raises(CommandRejected):
        await backend.start()


async def test_emergency_stop_and_status_work_during_an_upload(
    backend: GrblHalBackend, fake: FakeController
) -> None:
    fake.hold_upload.clear()
    upload = asyncio.create_task(backend.load(Program("job", "G21\nM2\n")))
    await eventually(lambda: len(fake.uploaded) == 2)
    await backend.emergency_stop()
    fake.hold_upload.set()
    await upload
    assert (await backend.status()).state is MachineState.EMERGENCY_STOP


async def test_reset_releases_a_waiting_command(
    backend: GrblHalBackend, fake: FakeController
) -> None:
    fake.answers["$H"] = "[MSG:thinking]"
    homing = asyncio.create_task(backend.home())
    await eventually(lambda: "$H" in fake.lines)
    await backend.reset()
    with pytest.raises(CommandRejected, match="reset"):
        await homing


async def test_cancel_resets_only_while_homing(
    backend: GrblHalBackend, fake: FakeController
) -> None:
    fake.state = "Run"
    await backend.status()
    await backend.cancel()
    await eventually(lambda: fake.realtime)
    fake.state = "Home"
    await backend.status()
    await backend.cancel()
    await eventually(lambda: len(fake.realtime) == 2)
    assert fake.realtime == [0x19, 0x18]


async def test_loss_of_connection_reaches_everyone(
    backend: GrblHalBackend, fake: FakeController
) -> None:
    fake.silent = True
    waiting = asyncio.create_task(backend.status())
    await asyncio.sleep(0.05)
    fake.drop()
    with pytest.raises(ConnectionLost):
        await waiting
    with pytest.raises(ConnectionLost):
        await backend.home()


async def test_other_devices_are_refused(machine: MachineConfig, fake: FakeController) -> None:
    fake.answers["$I"] = "[AXS:3:XYZ]\nok"
    with pytest.raises(ConnectionLost, match="not set up"):
        await GrblHalBackend(machine, NetworkLink("127.0.0.1", fake.port)).connect()
