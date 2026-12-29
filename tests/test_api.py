import asyncio
import contextlib
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from heatcut.app.api import create_app
from heatcut.app.core import Core
from heatcut.app.simulator import SimulatorProcess
from heatcut.config import MachineConfig, load_machine_config

JOB = {
    "name": "Disc",
    "shape": {"kind": "circle", "diameter": 50},
    "block": {"x": 300, "length": 200, "height": 80, "width": 600},
    "speed": 2.5,
    "power": 33,
}
FAKE = """
import asyncio, sys
sys.path.insert(0, sys.argv[1])
from fake_controller import FakeController
async def main():
    import os
    fake = FakeController()
    fake.port = int(os.environ["HEATCUT_SIM_PORT"])
    await fake.start()
    await asyncio.Event().wait()
asyncio.run(main())
"""


@pytest.fixture
def core(
    machine: MachineConfig, tmp_path: Path, unused_tcp_port_factory: Callable[[], int]
) -> Core:
    simulator = SimulatorProcess(
        port=unused_tcp_port_factory(),
        view_port=unused_tcp_port_factory(),
        command=(sys.executable, "-c", FAKE, str(Path(__file__).parent)),
    )
    return Core(machine, tmp_path / "data", simulator, tmp_path / "status.json")


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core)) as client:
        yield client


def wait(client: TestClient, **wanted: Any) -> None:
    for _ in range(100):
        health = client.get("/api/health").json()
        if all(health[key] == value for key, value in wanted.items()):
            return
        time.sleep(0.05)
    raise AssertionError(health)


def test_starts_the_simulator_runs_a_job_and_stops_the_simulator(core: Core) -> None:
    with TestClient(create_app(core)) as client:
        wait(client, connected=True, job_active=False)
        assert core.simulator.running
        preview = client.post("/api/job/preview", json=JOB).json()
        assert preview["cutting_time"] > 60
        assert client.post("/api/job/start", json=JOB).status_code == 204
        wait(client, job_active=True)
        assert client.get("/api/job").json()["spec"]["name"] == "Disc"
        connection = {"target": "machine", "host": "127.0.0.1", "port": 1}
        assert client.put("/api/connection", json=connection).status_code == 409
        assert client.post("/api/update").status_code == 409
        assert client.post("/api/cancel").status_code == 204
        wait(client, job_active=False)
        assert client.put("/api/connection", json=connection).status_code == 204
        wait(client, connected=False)
        with client.websocket_connect("/api/ws") as socket:
            message = socket.receive_json()
        assert message["machine"] is None and message["target"] == "machine"
        assert not core.simulator.running
        response = client.post("/api/emergency-stop")
        assert response.status_code == 503


def test_errors_are_readable(client: TestClient) -> None:
    response = client.post("/api/job/preview", json={**JOB, "power": 90})
    assert response.status_code == 422
    assert "supply allows" in response.json()["detail"]


def test_other_websites_cannot_control_the_machine(client: TestClient) -> None:
    headers = {"origin": "http://evil.example"}
    assert client.post("/api/home", headers=headers).status_code == 403
    assert client.post("/api/home", headers={"origin": "http://testserver"}).status_code != 403


def test_update_request_blocks_the_machine_until_it_is_finished(
    core: Core, client: TestClient, tmp_path: Path
) -> None:
    wait(client, connected=True)
    assert client.post("/api/update").status_code == 204
    request = tmp_path / "data" / "update" / "request"
    assert request.exists()
    assert client.post("/api/job/start", json=JOB).status_code == 409
    request.unlink()
    status = tmp_path / "status.json"
    status.write_text('{"state": "running", "message": "Installing.", "from": "a", "to": null}')
    assert client.post("/api/home").status_code == 409
    status.write_text('{"state": "done", "message": "Up to date.", "finished_at": 5}')
    assert client.post("/api/job/start", json=JOB).status_code == 204


def test_projects_history_and_progress(core: Core, client: TestClient) -> None:
    wait(client, connected=True)
    project = {"id": "p1", "spec": JOB, "material": "xps"}
    assert client.put("/api/projects", json=project).status_code == 204
    assert client.post("/api/job/start?project=p1", json=JOB).status_code == 204
    wait(client, job_active=True)
    assert client.post("/api/job/adjust", json={"speed": 80, "power": 110}).status_code == 204
    assert client.post("/api/job/adjust", json={"speed": 500, "power": 1}).status_code == 422
    with client.websocket_connect("/api/ws") as socket:
        job = socket.receive_json()["job"]
    assert job["speed_percent"] == 80 and job["project"] == "p1" and job["remaining"] > 0
    client.post("/api/cancel")
    wait(client, job_active=False)
    library = client.get("/api/library").json()
    assert library["projects"][0]["spec"]["name"] == "Disc"
    assert [(c["result"], c["material"]) for c in library["cuts"]] == [("cancelled", "XPS")]


def test_console_and_actions(core: Core, client: TestClient) -> None:
    wait(client, connected=True)

    def send(line: str) -> tuple[int, str]:
        response = client.post("/api/console", json={"line": line})
        body = response.json()
        return response.status_code, body.get("answer") or body["detail"]

    assert send("M3 S500") == (409, "The wire supply allows up to 50 W.")
    code, text = send("G1 X2100")
    assert code == 409 and "outside 0 to 2000" in text
    code, text = send("G1 X900")
    assert code == 409 and "too far apart" in text
    assert send("G7")[0] == 422
    assert send("M3 S20") == (200, "ok") and send("M5") == (200, "ok")
    assert send("G1 X300 A300") == (200, "ok")
    action = {"id": "x", "name": "Bad", "lines": ["G1"]}
    assert client.put("/api/actions", json=action).status_code == 422
    assert client.post("/api/actions/none/run").status_code == 409


def test_machine_values_are_checked_saved_and_given_to_the_simulator(
    machine: MachineConfig, tmp_path: Path, core: Core, client: TestClient
) -> None:
    wait(client, connected=True)
    response = client.put("/api/machine", json={"horizontal.homing_speed": 99})
    assert response.status_code == 422 and "homing speed" in response.json()["detail"]
    assert client.put("/api/machine", json={"wire.foo": 1}).status_code == 422
    assert client.put("/api/machine", json={"wire.max_extension": 30}).status_code == 204
    value = client.get("/api/machine").json()["params"]["wire.max_extension"]
    assert value["value"] == 30 and value["note"] == "Set in HeatCut"
    assert core.controller.config.wire.max_extension.value == 30
    values = tmp_path / "data" / "machine-values.json"
    assert load_machine_config(None, values).wire.max_extension.value == 30
    again = Core(machine, tmp_path / "data", core.simulator)
    assert again.config.wire.max_extension.value == 30
    assert client.delete("/api/machine").status_code == 204
    assert core.config == machine


async def test_foam_is_put_on_the_simulated_table(
    unused_tcp_port_factory: Callable[[], int],
) -> None:
    simulator = SimulatorProcess(
        port=unused_tcp_port_factory(), view_port=unused_tcp_port_factory()
    )
    foam = {"x": 300, "length": 200, "height": 80, "width": 600, "material": "eps"}
    await simulator.place_foam(foam)  # not running: must not raise
    await simulator.start()
    try:
        for _ in range(100):
            await simulator.place_foam(foam)
            with contextlib.suppress(httpx.TransportError):
                async with httpx.AsyncClient(trust_env=False) as http:
                    url = f"http://127.0.0.1:{simulator.view_port}/api/foam"
                    shown = (await http.get(url)).json()
                if shown.get("block"):
                    break
            await asyncio.sleep(0.1)
        assert shown["block"]["length"] == 200
    finally:
        await simulator.stop()
