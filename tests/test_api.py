import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from heatcut.app.api import create_app
from heatcut.app.core import Core
from heatcut.app.simulator import SimulatorProcess
from heatcut.config import MachineConfig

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
def core(machine: MachineConfig, tmp_path: Path, unused_tcp_port: int) -> Core:
    simulator = SimulatorProcess(
        port=unused_tcp_port, command=(sys.executable, "-c", FAKE, str(Path(__file__).parent))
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
