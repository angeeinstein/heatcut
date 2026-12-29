import asyncio
import errno
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
import serial
from conftest import eventually
from fake_controller import FakeController
from usb_cable import ID, UsbCable

from heatcut.app import controller as module
from heatcut.app.controller import MachineController
from heatcut.app.settings import Connection, SettingsStore
from heatcut.axes import Axis
from heatcut.backend import ConnectionLost, MachineBackend, MachineState, Program, grblhal, link
from heatcut.backend.grblhal import GrblHalBackend
from heatcut.backend.link import UsbDevice, UsbLink
from heatcut.config import MachineConfig
from heatcut.jobs import Block, Circle, JobSpec, plan_job
from heatcut.simulator.controller import Controller, State
from heatcut.simulator.server import SimulatorServer


@pytest.fixture
async def cable(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[UsbCable]:
    monkeypatch.setattr(grblhal, "GREETING_WAIT_S", 0.05)
    cable = UsbCable()
    monkeypatch.setattr(link, "usb_devices", lambda: cable.devices)
    yield cable
    await cable.close()


@pytest.fixture
async def backend(
    machine: MachineConfig, fake: FakeController, cable: UsbCable
) -> AsyncIterator[GrblHalBackend]:
    """Not connected yet, but everything is plugged in."""
    await cable.attach(fake.port)
    await eventually(lambda: b"GrblHAL" in cable.from_board)
    cable.plug_in()
    backend = GrblHalBackend(machine, UsbLink())
    yield backend
    await backend.disconnect()


async def test_board_that_does_not_greet(backend: GrblHalBackend, fake: FakeController) -> None:
    await backend.connect()
    assert (await backend.status()).state is MachineState.IDLE
    await backend.jog({Axis.LEFT_X: 1}, 5)
    assert fake.lines[-1].startswith("$J=G91")
    await backend.heartbeat()
    await eventually(lambda: fake.heartbeats)


async def test_rest_of_an_old_line_does_nothing(
    backend: GrblHalBackend, fake: FakeController, cable: UsbCable
) -> None:
    cable.type(b"$J=G91 G21 X10 F42")
    await asyncio.sleep(0.05)
    await backend.connect()
    assert fake.lines[0].endswith("F42$")  # not a number, so the board refuses it
    assert fake.lines[1:] == ["$I"]


async def test_long_job_never_fills_the_memory_of_the_board(
    backend: GrblHalBackend, fake: FakeController
) -> None:
    await backend.connect()
    lines = [f"G1 X{n}.123 Y{n}.456 Z{n}.789 A{n}.123 F100" for n in range(2000)]
    await backend.load(Program("long", "\n".join(lines)))
    assert fake.uploaded == lines
    portions = list(grblhal._portions(lines))
    assert max(sum(len(line) + 1 for line in part) for part in portions) <= 512


async def test_no_board_several_boards_and_a_chosen_one(
    machine: MachineConfig, backend: GrblHalBackend, cable: UsbCable
) -> None:
    board = cable.devices[0]
    other = UsbDevice(id="/dev/ttyUSB7", path="/dev/ttyUSB7", name="Scale")
    cable.devices = [board, other]
    with pytest.raises(ConnectionLost, match="Several"):
        await backend.connect()
    chosen = GrblHalBackend(machine, UsbLink(ID))
    await chosen.connect()
    await chosen.disconnect()
    cable.devices = [other]
    with pytest.raises(ConnectionLost, match="not plugged in"):
        await chosen.connect()
    cable.devices = []
    with pytest.raises(ConnectionLost, match="No controller"):
        await backend.connect()


async def test_board_without_the_plugin(backend: GrblHalBackend, fake: FakeController) -> None:
    fake.answers["$I"] = "[VER:1.1f.20261201:]\n[AXS:4:XYZA]\nok"
    with pytest.raises(ConnectionLost, match="plugin"):
        await backend.connect()


async def test_device_that_is_no_controller(
    backend: GrblHalBackend, fake: FakeController, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grblhal, "ANSWER_TIMEOUT_S", 0.2)
    fake.silent = True
    with pytest.raises(ConnectionLost, match="did not answer"):
        await backend.connect()


@pytest.mark.parametrize(
    ("number", "message"), [(errno.EACCES, "may not use"), (errno.EBUSY, "Another program")]
)
async def test_port_that_cannot_be_opened(
    backend: GrblHalBackend, monkeypatch: pytest.MonkeyPatch, number: int, message: str
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise serial.SerialException(number, "could not open port")

    monkeypatch.setattr(serial, "Serial", refuse)
    with pytest.raises(ConnectionLost, match=message):
        await backend.connect()


async def test_second_program_is_kept_out(machine: MachineConfig, backend: GrblHalBackend) -> None:
    await backend.connect()
    with pytest.raises(ConnectionLost, match="Another program"):
        await GrblHalBackend(machine, UsbLink()).connect()


@pytest.fixture
async def simulator() -> AsyncIterator[tuple[SimulatorServer, int]]:
    server = SimulatorServer(Controller())
    async with server.running("127.0.0.1", 0) as port:
        yield server, port


async def test_cable_pulled_out_during_a_cut(
    machine: MachineConfig,
    cable: UsbCable,
    simulator: tuple[SimulatorServer, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "RECONNECT_DELAY_S", 0.05)
    server, port = simulator
    board = server.controller
    await cable.attach(port)
    cable.plug_in()

    async def connect() -> MachineBackend:
        backend = GrblHalBackend(machine, UsbLink(ID))
        await backend.connect()
        return backend

    ended: list[str] = []
    app = MachineController(connect, machine, job_ended=lambda job, result: ended.append(result))
    running = asyncio.create_task(app.run())

    def state(wanted: MachineState) -> Callable[[], bool]:
        return lambda: app.status is not None and app.status.state is wanted

    try:
        await eventually(state(MachineState.NOT_HOMED))
        server.time_factor = 100
        await app.home()
        await eventually(state(MachineState.IDLE), 20)
        server.time_factor = 20
        block = Block(x=300, length=200, height=80, width=600)
        spec = JobSpec(name="Disc", shape=Circle(diameter=50), block=block, speed=2.5, power=33)
        await app.start_job(plan_job(spec, machine))
        await eventually(lambda: board.state is State.RUNNING and board.heater_power > 0, 20)
        server.time_factor = 1

        cable.unplug()
        await eventually(lambda: not app.connected, 0.5)
        await eventually(lambda: board.heater_power == 0, 1.5)
        await eventually(lambda: board.state is State.PAUSED)
        assert ended == ["stopped"]
        stopped_at = board.position
        await eventually(lambda: "not plugged in" in app.offline_reason)

        cable.plug_in()
        await eventually(state(MachineState.PAUSED))
        await asyncio.sleep(0.5)
        assert board.heater_power == 0 and board.position == stopped_at
        await app.cancel()
        await eventually(state(MachineState.IDLE))
        assert app.status and app.status.homed == frozenset(Axis)
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


def test_settings_from_before_usb_keep_their_address(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_text(
        '{"connection": {"target": "machine", "host": "10.0.0.5", "port": 23}}'
    )
    store = SettingsStore(tmp_path)
    assert store.current.connection.via == "network"
    assert Connection().via == "usb"


def test_names_that_last_are_preferred(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from serial.tools.list_ports_common import ListPortInfo

    device = tmp_path / "ttyACM0"
    device.touch()
    (tmp_path / "by-id").mkdir()
    (tmp_path / "by-id" / "usb-ST_Board").symlink_to(device)
    board, built_in = ListPortInfo(str(device)), ListPortInfo("/dev/ttyS0")
    board.vid, board.product = 0x0483, "Board"
    monkeypatch.setattr(link, "_BY_ID", tmp_path / "by-id")
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [built_in, board])
    found = link.usb_devices()
    assert [(d.path, d.id, d.name) for d in found] == [
        (str(device), str(tmp_path / "by-id" / "usb-ST_Board"), "Board")
    ]


async def test_port_is_free_again_after_a_board_hung(
    machine: MachineConfig, backend: GrblHalBackend, fake: FakeController
) -> None:
    await backend.connect()
    fake.silent = True
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.2):
            await backend.disconnect()
    fake.silent = False
    again = GrblHalBackend(machine, UsbLink())
    await again.connect()
    await again.disconnect()
