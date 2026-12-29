import asyncio
from collections.abc import AsyncIterator

import pytest
from conftest import eventually
from fake_controller import FakeController

from heatcut.app import controller as module
from heatcut.app.controller import MachineController
from heatcut.app.gcode import read_lines
from heatcut.axes import Axis
from heatcut.backend import CommandRejected, ConnectionLost, MachineBackend, MachineState
from heatcut.backend.grblhal import GrblHalBackend
from heatcut.backend.link import NetworkLink
from heatcut.config import MachineConfig
from heatcut.jobs import Block, Circle, Job, JobSpec, plan_job


@pytest.fixture
async def controller(
    machine: MachineConfig, fake: FakeController, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[MachineController]:
    monkeypatch.setattr(module, "POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(module, "RECONNECT_DELAY_S", 0.02)

    async def connect() -> MachineBackend:
        backend = GrblHalBackend(machine, NetworkLink("127.0.0.1", fake.port))
        await backend.connect()
        return backend

    controller = MachineController(connect, machine)
    task = asyncio.create_task(controller.run())
    await eventually(lambda: controller.connected)
    yield controller
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
def job(machine: MachineConfig) -> Job:
    block = Block(x=300, length=200, height=80, width=600)
    spec = JobSpec(name="Disc", shape=Circle(diameter=50), block=block, speed=2.5, power=33)
    return plan_job(spec, machine)


async def state(controller: MachineController, wanted: MachineState) -> None:
    await eventually(lambda: controller.status and controller.status.state is wanted)


async def test_job_is_loaded_started_paused_and_cancelled(
    controller: MachineController, fake: FakeController, job: Job
) -> None:
    await controller.start_job(job)
    await state(controller, MachineState.RUNNING)
    assert controller.busy
    with pytest.raises(CommandRejected, match="running"):
        await controller.jog({Axis.LEFT_X: 1}, 5)
    await controller.pause()
    await state(controller, MachineState.PAUSED)
    await controller.resume()
    await state(controller, MachineState.RUNNING)
    await controller.cancel()
    await state(controller, MachineState.IDLE)
    assert not controller.busy


async def test_emergency_stop_during_the_transfer_prevents_the_start(
    controller: MachineController, fake: FakeController, job: Job
) -> None:
    fake.hold_upload.clear()
    start = asyncio.create_task(controller.start_job(job))
    await eventually(lambda: fake.uploaded and fake.uploaded[-1] == "M2")
    await controller.emergency_stop()
    fake.hold_upload.set()
    with pytest.raises(CommandRejected, match="cancelled"):
        await start
    assert not any(line.startswith("$F") for line in fake.lines)


async def test_job_does_not_start_through_the_block(
    controller: MachineController, fake: FakeController, job: Job
) -> None:
    fake.position = [400, 20, 20, 400]
    await eventually(lambda: controller.status and controller.status.position.left_x == 400)
    with pytest.raises(CommandRejected, match="block"):
        await controller.start_job(job)


async def test_hot_wire_standing_still_is_switched_off(
    machine: MachineConfig, controller: MachineController, fake: FakeController
) -> None:
    now = 0.0
    controller._clock = lambda: now
    await controller.set_heater_power(20)
    assert fake.power == 20
    await eventually(lambda: controller._hot_at)
    now = 4.9
    await asyncio.sleep(0.05)
    assert fake.power == 20
    fake.position = [110.0, 100, 100, 110]  # moving starts the time again
    await eventually(lambda: controller._hot_at and controller._hot_at[1] == 4.9)
    now = 9.0
    await asyncio.sleep(0.05)
    assert fake.power == 20
    now = 9.9
    await eventually(lambda: fake.power == 0)
    assert "without moving" in controller.events[-1].text


async def test_held_jog_stops_when_the_browser_goes_silent(
    controller: MachineController, fake: FakeController
) -> None:
    now = 0.0
    controller._clock = lambda: now
    right = {Axis.LEFT_X: 1.0, Axis.RIGHT_X: 1.0}
    await controller.hold_jog("a", right, 10)
    assert "X1900.0000 A1900.0000" in fake.lines[-1]
    now = 0.4
    await controller.hold_jog("a", right, 10)
    with pytest.raises(CommandRejected, match="another screen"):
        await controller.hold_jog("b", right, 10)
    now = 0.8
    await asyncio.sleep(0.05)
    assert 0x85 not in fake.realtime
    now = 1.0
    await eventually(lambda: 0x85 in fake.realtime)


async def test_loss_of_connection_and_recovery(
    controller: MachineController, fake: FakeController
) -> None:
    await fake.stop()
    await eventually(lambda: not controller.connected)
    with pytest.raises(ConnectionLost):
        await controller.emergency_stop()
    await fake.start()
    await eventually(lambda: controller.connected)
    assert [e.text for e in controller.events][1:] == [
        "No connection to the machine. Trying again.",
        "Connected to the machine.",
    ]


async def test_silent_controller_counts_as_lost_and_gets_no_heartbeats(
    controller: MachineController, fake: FakeController
) -> None:
    fake.silent = True
    beats = fake.heartbeats
    await eventually(lambda: not controller.connected)
    assert fake.heartbeats <= beats + 2


async def test_action_runs_step_by_step_and_can_be_stopped(
    machine: MachineConfig, controller: MachineController, fake: FakeController
) -> None:
    lines = ["M3 S20", "G1 X200 A200", "M5", "G1 X300 A300"]
    controller.start_action("Test", read_lines(machine, lines))
    await eventually(lambda: fake.state == "Jog")
    assert controller.busy and fake.power == 20
    with pytest.raises(CommandRejected, match="Test"):
        await controller.jog({Axis.LEFT_X: 1}, 5)
    fake.position, fake.state = [200, 100, 100, 200], "Idle"
    await eventually(lambda: fake.power == 0 and fake.state == "Jog")
    await state(controller, MachineState.JOGGING)
    await controller.cancel()
    assert controller.action is None
    await eventually(lambda: 0x85 in fake.realtime)


async def test_action_ends_with_an_emergency_stop(
    machine: MachineConfig, controller: MachineController, fake: FakeController
) -> None:
    controller.start_action("Test", read_lines(machine, ["G1 X200 A200", "M3 S20"]))
    await eventually(lambda: fake.state == "Jog")
    await controller.emergency_stop()
    await state(controller, MachineState.EMERGENCY_STOP)
    await asyncio.sleep(0.05)
    assert controller.action is None
    assert "M3 S20.0" not in fake.lines


async def test_result_of_a_job_is_reported(
    machine: MachineConfig, fake: FakeController, controller: MachineController, job: Job
) -> None:
    results: list[tuple[str, float]] = []
    controller._job_ended = lambda active, result: results.append((result, active.fraction))
    for end, expected in (("Idle", "finished"), ("Alarm:9", "stopped")):
        fake.state = "Idle"
        await state(controller, MachineState.IDLE)
        await controller.start_job(job)
        await state(controller, MachineState.RUNNING)
        fake.state = end
        await eventually(lambda: controller.active is None)
        assert results[-1][0] == expected
    assert results[0][1] == 1


async def test_wanted_overrides_are_sent_until_reported(
    controller: MachineController, fake: FakeController, job: Job
) -> None:
    await controller.start_job(job)
    await state(controller, MachineState.RUNNING)
    fake.overrides = [100, 100]
    controller.adjust(speed=79, power=110)
    await eventually(lambda: fake.overrides == [79, 110])
    await asyncio.sleep(0.05)
    assert fake.overrides == [79, 110]
