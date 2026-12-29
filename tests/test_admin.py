from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from heatcut.app.api import create_app
from heatcut.app.core import Core
from heatcut.app.settings import SettingsStore
from heatcut.app.simulator import SimulatorProcess
from heatcut.config import MachineConfig

MATERIAL = {"id": "eps", "name": "EPS", "speed": 3, "power": 30}


@pytest.fixture
def client(machine: MachineConfig, tmp_path: Path) -> Iterator[TestClient]:
    # Without entering the context, so no machine is connected.
    yield TestClient(create_app(Core(machine, tmp_path, SimulatorProcess())))


def unlock(client: TestClient, pin: str) -> int:
    reply: httpx.Response = client.post("/api/admin/unlock", json={"pin": pin})
    return reply.status_code


def seconds(client: TestClient) -> int:
    return int(client.get("/api/library").headers["X-Admin-Seconds"])


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/api/machine", {"wire.max_extension": 30}),
        ("DELETE", "/api/machine", None),
        ("PUT", "/api/connection", {"target": "simulator"}),
        ("PUT", "/api/materials", MATERIAL),
        ("DELETE", "/api/materials/xps", None),
        ("PUT", "/api/actions", {"id": "a", "name": "A", "lines": ["M5"]}),
        ("DELETE", "/api/actions/park", None),
        ("POST", "/api/update", None),
        ("POST", "/api/power/restart", None),
        ("POST", "/api/power/shutdown", None),
        ("PUT", "/api/admin/pin", {"pin": "0000"}),
    ],
)
def test_changes_need_the_pin(
    client: TestClient, method: str, path: str, body: dict[str, object] | None
) -> None:
    before = client.get("/api/library").json(), client.get("/api/machine").json()
    reply = client.request(method, path, json=body)
    assert reply.status_code == 403 and reply.json()["code"] == "admin_required"
    assert (client.get("/api/library").json(), client.get("/api/machine").json()) == before
    assert unlock(client, "1234") == 204
    assert client.request(method, path, json=body).status_code != 403


def test_only_the_browser_with_the_pin_is_unlocked(client: TestClient) -> None:
    other = TestClient(client.app)
    assert unlock(client, "4321") == 403 and seconds(client) == 0
    assert unlock(client, "12345") == 422
    assert unlock(client, "1234") == 204 and seconds(client) > 590
    assert client.put("/api/materials", json=MATERIAL).status_code == 204
    assert seconds(other) == 0
    assert other.put("/api/materials", json=MATERIAL).status_code == 403
    client.post("/api/admin/lock")
    assert client.put("/api/materials", json=MATERIAL).status_code == 403


def test_locks_again_after_the_last_change(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000.0
    monkeypatch.setattr("heatcut.app.admin.time.monotonic", lambda: now)
    unlock(client, "1234")
    now += 500
    assert seconds(client) == 100  # looking does not make it longer
    assert client.put("/api/materials", json=MATERIAL).status_code == 204
    now += 500
    assert client.put("/api/materials", json=MATERIAL).status_code == 204
    now += 601
    assert client.put("/api/materials", json=MATERIAL).status_code == 403


def test_the_pin_can_be_changed_and_is_kept(client: TestClient, tmp_path: Path) -> None:
    assert client.get("/api/admin").json() == {"standard_pin": "1234"}
    unlock(client, "1234")
    assert client.put("/api/admin/pin", json={"pin": "٠١٢٣"}).status_code == 422
    assert client.put("/api/admin/pin", json={"pin": "0042"}).status_code == 204
    assert client.get("/api/admin").json() == {"standard_pin": None}
    assert unlock(client, "1234") == 403
    assert unlock(client, "0042") == 204
    assert SettingsStore(tmp_path).current.admin_pin == "0042"
