import asyncio
import contextlib
import json
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import step_parts
from fake_controller import FakeController
from fastapi import Request
from fastapi.testclient import TestClient

from heatcut.app.api import _Gone, _while_wanted, create_app
from heatcut.app.core import Core
from heatcut.app.simulator import SimulatorProcess
from heatcut.app.updates import Installed
from heatcut.config import MachineConfig, load_machine_config
from heatcut.edited import CutRequest
from heatcut.jobs import JobError, naca4
from heatcut.slicer.service import NotNeeded

JOB = {
    "name": "Disc",
    "shape": {"kind": "circle", "diameter": 50},
    "block": {"x": 300, "length": 200, "height": 80, "width": 600},
    "cutting": {"speed": 2.5, "power": 33, "kerf": 1},
}
HOT = {"speed": 2.5, "power": 90, "kerf": 1}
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
    return Core(
        machine, tmp_path / "data", simulator, tmp_path / "status.json", Installed(commit="a1")
    )


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core)) as client:
        unlock(client)
        yield client


def unlock(client: TestClient, pin: str = "1234") -> int:
    reply: httpx.Response = client.post("/api/admin/unlock", json={"pin": pin})
    return reply.status_code


def wait(client: TestClient, **wanted: Any) -> None:
    for _ in range(400):  # patient, because other tests may keep the computer busy
        health = client.get("/api/health").json()
        if all(health[key] == value for key, value in wanted.items()):
            return
        time.sleep(0.05)
    raise AssertionError(health)


def test_starts_the_simulator_runs_a_job_and_stops_the_simulator(core: Core) -> None:
    with TestClient(create_app(core)) as client:
        unlock(client)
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


def test_stop_and_continue(core: Core, client: TestClient) -> None:
    wait(client, connected=True, job_active=False)
    assert client.post("/api/job/start", json=JOB).status_code == 204
    wait(client, job_active=True)
    with client.websocket_connect("/api/ws") as socket:

        def until(state: str) -> Any:
            for _ in range(100):
                message = socket.receive_json()
                if message["machine"]["state"] == state:
                    return message
            raise AssertionError(message["machine"])

        until("running")
        assert client.post("/api/stop").status_code == 204
        assert until("paused")["job"]["stopped"]
        assert client.post("/api/job/resume").status_code == 204
        until("running")
        assert client.post("/api/cancel").status_code == 204
        until("idle")
        jog = {"distance": {"left_z": 1, "right_z": 1}, "speed": 2, "power": 30}
        socket.send_json({"type": "hold_free", "jog": jog})
        while (message := socket.receive_json())["freeing"] != "heating":
            pass
        assert message["job"] is None
        socket.send_json({"type": "release_jog"})


def test_errors_are_readable(client: TestClient) -> None:
    response = client.post("/api/job/start", json={**JOB, "cutting": HOT})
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


def test_restart_and_shutdown(core: Core, client: TestClient, tmp_path: Path) -> None:
    wait(client, connected=True)
    assert client.post("/api/power/explode").status_code == 422
    assert client.post("/api/job/start", json=JOB).status_code == 204
    wait(client, job_active=True)
    assert client.post("/api/power/shutdown").status_code == 409
    assert client.post("/api/cancel").status_code == 204
    wait(client, job_active=False)
    requests = tmp_path / "data" / "update"
    assert not (requests / "shutdown").exists()

    assert client.post("/api/power/shutdown").status_code == 204
    assert (requests / "shutdown").exists() and not (requests / "restart").exists()
    for path in ("/api/home", "/api/update", "/api/power/restart"):
        assert client.post(path).status_code == 409
    with client.websocket_connect("/api/ws") as socket:
        power = socket.receive_json()["power"]
    assert (power["state"], power["action"]) == ("requested", "shutdown")
    # The service refused it, so HeatCut can be used again.
    (requests / "shutdown").unlink()
    refused = {"state": "failed", "action": "shutdown", "message": "No.", "finished_at": 5}
    (tmp_path / "power.json").write_text(json.dumps(refused))
    assert client.post("/api/job/start", json=JOB).status_code == 204


def test_check_for_updates(
    core: Core, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    restart = tmp_path / "reboot-required"
    monkeypatch.setattr("heatcut.app.updates.RESTART_NEEDED", restart)
    wait(client, connected=True)
    assert client.post("/api/job/start", json=JOB).status_code == 204
    wait(client, job_active=True)
    assert client.post("/api/update/check").status_code == 204  # allowed during a cut
    request = tmp_path / "data" / "update" / "check"
    assert request.exists()
    assert client.get("/api/update/check").json()["state"] == "requested"
    request.unlink()
    commit = {"commit": "b2", "date": "2026-12-29T12:00:00+01:00", "subject": "Something new"}
    result = {"state": "done", "installed": "a1", "checked_at": 5, "count": 1, "commits": [commit]}
    file = tmp_path / "check.json"
    file.write_text(json.dumps(result))
    assert client.get("/api/update/check").json()["commits"] == [commit]
    with client.websocket_connect("/api/ws") as socket:
        update = socket.receive_json()["update"]
    assert update["installed"]["commit"] == "a1" and not update["restart_needed"]
    assert update["check"]["count"] == 1 and "commits" not in update["check"]
    restart.touch()
    with client.websocket_connect("/api/ws") as socket:
        assert socket.receive_json()["update"]["restart_needed"]
    # A check from before the last update says nothing about this version.
    file.write_text(json.dumps({**result, "installed": "a0"}))
    assert client.get("/api/update/check").json()["state"] == "idle"


def test_update_log_is_read_in_parts(core: Core, client: TestClient, tmp_path: Path) -> None:
    def part(**query: float) -> dict[str, Any]:
        reply: dict[str, Any] = client.get("/api/update/log", params=query).json()
        return reply

    assert part() == {"run": None, "offset": 0, "text": ""}
    (tmp_path / "status.json").write_text('{"state": "running", "started_at": 1.5}')
    log = tmp_path / "log.txt"
    log.write_text("Grüße\nhalf a li")
    first = part()
    assert first == {"run": 1.5, "offset": 8, "text": "Grüße\n"}
    log.write_text("Grüße\nhalf a line\n")
    assert part(run=1.5, offset=8)["text"] == "half a line\n"
    assert part(run=1.0, offset=8)["text"] == "Grüße\nhalf a line\n"  # another update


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

        live = await simulator.live(-1)
        assert live["foam"]["block"]["length"] == 200
        assert (await simulator.live(live["changes"]))["foam"] is None
        await simulator.set_time_factor(20)
        assert simulator.time_factor == 20
        assert (await simulator.live(-1))["time_factor"] == 20
        await simulator.clear_table()
        assert (await simulator.live(live["changes"]))["foam"]["block"] is None
    finally:
        await simulator.stop()


async def test_another_program_on_the_port_of_the_simulators_page(fake: FakeController) -> None:
    simulator = SimulatorProcess(view_port=fake.port)
    await simulator.place_foam({})  # must not raise, because the cut goes on without foam
    with pytest.raises(OSError):
        await simulator.live(-1)


def test_real_machine_has_no_simulated_time(core: Core, client: TestClient) -> None:
    wait(client, connected=True, job_active=False)
    core.simulator.time_factor = 5
    assert core.time_factor == 5
    connection = {"target": "machine", "host": "127.0.0.1", "port": 1}
    assert client.put("/api/connection", json=connection).status_code == 204
    assert core.time_factor == 1
    assert client.get("/api/simulator").status_code == 409
    assert client.put("/api/simulator/time-factor", json={"value": 5}).status_code == 409


def test_step_file_from_upload_to_cut(core: Core, client: TestClient, tmp_path: Path) -> None:
    wait(client, connected=True)
    content = step_parts.write(tmp_path / "wing.step", step_parts.tapered_wing()).read_bytes()
    uploaded = client.post("/api/files", content=content).json()
    file, look = uploaded["file"], uploaded["bodies"][0]
    assert len(look["positions"]) % 3 == 0 and max(look["indices"]) < len(look["positions"]) / 3
    assert client.get(f"/api/files/{file}/look").json() == {"bodies": [look]}
    body = client.get(f"/api/files/{file}").json()["bodies"][0]
    assert body["directions"][0]["cuttable"]
    assert body["mesh"] == look
    spec = {**JOB, "shape": {"kind": "step", "file": file}, "block": None}
    preview = client.post("/api/job/preview", json=spec).json()
    assert preview["spec"]["block"]["width"] == pytest.approx(600)
    assert len(preview["holders"]) == len(preview["times"])
    spec["block"] = {"x": 300, "length": 320, "height": 60, "width": 600}
    client.put("/api/projects", json={"id": "p", "spec": spec, "source": "wing.step"})
    assert "G1 X" in client.post("/api/job/program", json=spec).json()["gcode"]
    assert client.post("/api/job/start?project=p", json=spec).status_code == 204
    wait(client, job_active=True)
    client.post("/api/cancel")
    wait(client, job_active=False)
    stored = tmp_path / "data" / "step" / file
    client.delete("/api/projects/p")
    assert stored.exists()  # the history can still cut it again


def test_bad_files_are_refused_and_not_kept(client: TestClient, tmp_path: Path) -> None:
    response = client.post("/api/files", content=b"this is not a STEP file")
    assert response.status_code == 422 and isinstance(response.json()["detail"], str)
    assert not list((tmp_path / "data" / "step").iterdir())
    assert client.get("/api/files/..%2Flibrary.json").status_code in (404, 422)
    assert client.get("/api/files/00.step").status_code == 422


def test_file_goes_with_its_last_project(client: TestClient, tmp_path: Path) -> None:
    content = step_parts.write(tmp_path / "box.step", step_parts.box()).read_bytes()
    file = client.post("/api/files", content=content).json()["file"]
    spec = {**JOB, "shape": {"kind": "step", "file": file}}
    for id in ("a", "b"):
        client.put("/api/projects", json={"id": id, "spec": spec})
    client.delete("/api/projects/a")
    assert (tmp_path / "data" / "step" / file).exists()
    client.delete("/api/projects/b")
    assert not (tmp_path / "data" / "step" / file).exists()


def test_project_is_shown_at_once_when_it_is_opened_again(
    client: TestClient, tmp_path: Path
) -> None:
    kept = tmp_path / "data" / "pictures"
    picture = "/api/projects/p/picture"
    client.post("/api/job/preview?project=p", json=JOB)
    assert not kept.exists()  # no such project
    client.put("/api/projects", json={"id": "p", "spec": JOB})
    assert client.get(picture).json() is None
    shown = client.post("/api/job/preview?project=p", json=JOB).json()
    assert client.get(picture).json() == shown
    # A picture of something else would be wrong.
    client.put("/api/projects", json={"id": "p", "spec": {**JOB, "cutting": HOT}})
    assert client.get(picture).json() is None
    client.put("/api/projects", json={"id": "p", "spec": JOB})
    (kept / "p.json").write_text('{"spec": {}}')
    assert client.get(picture).json() is None
    client.delete("/api/projects/p")
    assert not list(kept.iterdir())


def test_useless_step_file_is_not_kept(
    core: Core, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(file: str) -> None:
        raise JobError("No use.")

    content = step_parts.write(tmp_path / "box.step", step_parts.box()).read_bytes()
    file = client.post("/api/files", content=content).json()["file"]
    monkeypatch.setattr(core._slicer, "inspect_step", fail)
    assert client.get(f"/api/files/{file}").status_code == 422
    assert not list((tmp_path / "data" / "step").iterdir())


def test_airfoil_file_and_kerf_estimate(client: TestClient) -> None:
    text = "Test\n" + "\n".join(f"{x} {z}" for x, z in naca4("0012"))
    assert client.post("/api/airfoil", json={"text": text}).json()["name"] == "Test"
    assert client.post("/api/airfoil", json={"text": "nothing"}).status_code == 422
    kerf = client.post("/api/kerf", json={"material": "XPS", "speed": 2.5, "power": 33}).json()
    assert 0.3 < kerf["kerf"] < 2
    too_cold = client.post("/api/kerf", json={"speed": 20, "power": 20})
    assert too_cold.status_code == 422 and "not enough" in too_cold.json()["detail"]


def test_edited_gcode_is_checked_kept_and_cut(core: Core, client: TestClient) -> None:
    wait(client, connected=True)
    gcode = client.post("/api/job/program", json=JOB).json()["gcode"]
    edited = {**JOB, "gcode": gcode.replace("G93\n", "G93 (mine)\n")}
    assert "(mine)" in client.post("/api/job/program", json=edited).json()["gcode"]
    preview = client.post("/api/job/preview", json=edited).json()
    assert {c["id"]: c["level"] for c in preview["checks"]}["gcode"] == "ok"
    assert len(preview["times"]) == len(preview["holders"]) > 100

    bad = {**JOB, "gcode": gcode.replace("M3 S33.0", "M3 S900")}
    preview = client.post("/api/job/preview", json=bad).json()
    assert preview["checks"][0]["text"].startswith("Line 6: The power S")
    assert client.post("/api/job/start", json=bad).status_code == 422

    client.put("/api/projects", json={"id": "p1", "spec": edited})
    saved = next(p for p in client.get("/api/library").json()["projects"] if p["id"] == "p1")
    assert saved["spec"]["gcode"] == edited["gcode"]
    assert client.post("/api/job/start?project=p1", json=saved["spec"]).status_code == 204
    wait(client, job_active=True)
    assert core.controller.job and core.controller.job.program


def test_parts_are_arranged_and_their_files_kept(
    core: Core, client: TestClient, tmp_path: Path
) -> None:
    content = step_parts.write(tmp_path / "part.step", step_parts.box()).read_bytes()
    file = client.post("/api/files", content=content).json()["file"]
    part = {"shape": {"kind": "step", "file": file}}
    asked = {**JOB, "others": [part]}
    placed = client.post("/api/job/arrange", json={"request": asked}).json()["request"]
    result = client.post("/api/job/preview", json=placed).json()
    assert not [c for c in result["checks"] if c["level"] == "error"]
    assert len(result["parts"]) == 2

    path = next(tmp_path.rglob(file))
    client.put("/api/projects", json={"id": "p", "spec": placed})
    assert path.exists()
    waiting = [{"name": "part.step", **part}]
    client.put("/api/projects", json={"id": "p", "spec": JOB, "waiting": waiting})
    assert path.exists()
    client.put("/api/projects", json={"id": "p", "spec": JOB})  # the part was removed
    assert not path.exists()


def test_drawing_becomes_outlines_and_is_not_kept(client: TestClient, tmp_path: Path) -> None:
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="20mm" viewBox="0 0 40 20">'
    svg += b'<rect width="40" height="20"/></svg>'
    found = client.post("/api/drawing?name=plate.svg", content=svg).json()
    assert found["size"] == pytest.approx([40, 20], abs=0.01)
    assert found["shape"]["source"] == "plate.svg"
    assert not list(tmp_path.rglob("*.svg"))
    assert client.post("/api/drawing?name=plate.pdf", content=svg).status_code == 422


def test_foam_test_and_material_settings(client: TestClient) -> None:
    [xps] = client.get("/api/library").json()["materials"]
    assert xps["careful"]["speed"] < xps["speed"] < xps["fast"]["speed"]

    assert "xps" in client.get("/api/foam-test").json()
    block = {"x": 300, "length": 200, "height": 100, "width": 600}
    question = {"name": "Blue foam", "like": "xps", "block": block}
    test = client.post("/api/foam-test", json=question).json()
    first = test["strips"][0]
    spec = {
        "name": "Blue foam test",
        "shape": test,
        "block": block,
        "cutting": {"speed": first["speed"], "power": first["power"], "kerf": 0},
    }
    preview = client.post("/api/job/preview", json=spec).json()
    assert all(check["level"] == "ok" for check in preview["checks"])
    project = {"id": "t1", "spec": spec, "material": None}
    assert client.put("/api/projects", json=project).status_code == 204
    # Only alone in a block.
    other = {"shape": test, "name": "", "panel": 0, "placement": {"x": 0, "z": 0}}
    assert client.post("/api/job/preview", json={**spec, "others": [other]}).status_code == 422
    small = {**question, "block": {**block, "height": 15}}
    assert "too thin" in client.post("/api/foam-test", json=small).json()["detail"]

    strips = [{"thickness": t, "clean": True} for t in (9.2, 9.4) * 3]
    answer = {"test": test, "width": 600, "strips": strips, "slit": {"side": 60, "middle": 58}}
    found = client.post("/api/foam-test/result", json=answer).json()
    assert found["lag_known"] and found["normal"]["lag"] > 0

    photo = "data:image/jpeg;base64,/9j/4AAQ"
    material = {**found["normal"], "id": "blue", "name": "Blue foam", "photo": photo}
    assert client.put("/api/materials", json=material).status_code == 204
    saved = client.get("/api/library").json()["materials"][-1]
    assert saved["photo"] == photo and saved["careful"] and saved["fast"]
    bad = {**material, "photo": "data:image/svg+xml;base64,AAAA"}
    assert client.put("/api/materials", json=bad).status_code == 422


def test_materials_from_before_get_all_settings(
    machine: MachineConfig, tmp_path: Path, core: Core
) -> None:
    old = {"id": "eps", "name": "EPS", "speed": 3, "power": 30, "kerf": 0.8, "note": ""}
    (tmp_path / "library.json").write_text(json.dumps({"materials": [old]}))
    [eps] = Core(machine, tmp_path, core.simulator).library.library.materials
    assert (eps.speed, eps.kerf, eps.lag) == (3, 0.8, 0)
    assert eps.careful and eps.fast and eps.careful.speed < 3 < eps.fast.speed


async def test_equal_requests_share_one_calculation_and_old_ones_are_skipped(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    worked_out: list[float] = []
    first_runs, go_on = asyncio.Event(), asyncio.Event()

    async def run(function: Any, asked: CutRequest, *args: Any, needed: Any = None) -> Any:
        async with lock:
            if not needed():
                raise NotNeeded
            worked_out.append(asked.cutting.speed)
            first_runs.set()
            await go_on.wait()
            return SimpleNamespace(speed=asked.cutting.speed)

    lock = asyncio.Lock()
    monkeypatch.setattr(core._slicer, "_run", run)

    def ask(speed: float) -> "asyncio.Task[Any]":
        cutting = {**JOB["cutting"], "speed": speed}  # type: ignore[dict-item]
        return asyncio.create_task(
            core.slice(CutRequest.model_validate({**JOB, "cutting": cutting}))
        )

    running = ask(1)
    await first_runs.wait()
    old = [ask(2), ask(2), ask(3)]
    newest = [ask(4), ask(4)]
    await asyncio.sleep(0)
    for task in (running, *old):
        task.cancel()
    await asyncio.sleep(0)
    again = ask(3)  # back to settings that were given up, but still wait for their turn
    go_on.set()
    assert [r.speed for r in await asyncio.gather(*newest, again)] == [4, 4, 3]
    assert sorted(worked_out) == [1, 3, 4]
    assert (await ask(1)).speed == 1  # was finished and kept
    assert (await ask(2)).speed == 2
    assert worked_out.count(1) == worked_out.count(2) == 1
    assert not core._slicing


async def test_a_cancelled_request_gives_its_calculation_up() -> None:
    ended = asyncio.Event()

    async def work() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            ended.set()

    async def receive() -> dict[str, str]:
        return {"type": "http.disconnect"}

    with pytest.raises(_Gone):
        await _while_wanted(Request({"type": "http"}, receive), work())
    await asyncio.wait_for(ended.wait(), 1)
