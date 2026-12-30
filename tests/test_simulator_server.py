import asyncio
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from heatcut.axes import AxisPosition
from heatcut.simulator import view
from heatcut.simulator.controller import Controller
from heatcut.simulator.cutting import Cutting, FoamBlock
from heatcut.simulator.foam_view import describe
from heatcut.simulator.server import SimulatorServer
from heatcut.simulator.view import create_app


def run(test: Callable[[SimulatorServer, int], Awaitable[None]]) -> None:
    async def main() -> None:
        server = SimulatorServer(Controller())
        async with server.running("127.0.0.1", 0) as port:
            await asyncio.wait_for(test(server, port), 10)

    asyncio.run(main())


async def line(reader: asyncio.StreamReader) -> str:
    return (await reader.readline()).decode().strip()


def test_real_connection() -> None:
    async def check(server: SimulatorServer, port: int) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        assert (await line(reader)).startswith("GrblHAL")
        writer.write(b"$H\n")
        assert await line(reader) == "ok"
        server.time_factor = 100
        while True:
            await asyncio.sleep(0.05)
            writer.write(b"?")
            if (await line(reader)).startswith("<Idle|"):
                break

        second, _ = await asyncio.open_connection("127.0.0.1", port)
        assert await line(second) == "[MSG:Err: controller already in use]"
        assert await second.read() == b""

        writer.close()
        while server.client_connected:
            await asyncio.sleep(0.01)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        await line(reader)
        writer.write(b"?")
        assert (await line(reader)).startswith("<Idle|")
        writer.close()

    run(check)


def test_unplugged_cable() -> None:
    async def check(server: SimulatorServer, port: int) -> None:
        reader, _ = await asyncio.open_connection("127.0.0.1", port)
        await line(reader)
        server.block_link(True)
        assert await reader.read() == b""
        blocked, _ = await asyncio.open_connection("127.0.0.1", port)
        assert await blocked.read() == b""
        server.block_link(False)
        again, _ = await asyncio.open_connection("127.0.0.1", port)
        assert (await line(again)).startswith("GrblHAL")

    run(check)


def test_view() -> None:
    server = SimulatorServer(Controller())
    with TestClient(create_app(server)) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        assert "HeatCut" in client.get("/").text
        assert client.get("/api/geometry").json()["span"] == 1080
        assert client.get("/api/job-path").json()["points"] == []
        with client.websocket_connect("/ws") as socket:
            assert socket.receive_json()["state"] == "alarm"
            socket.send_json({"action": "switch", "axis": "left_x", "stuck": True})
            socket.send_json({"action": "time_factor", "value": 20})
            socket.send_json({"action": "emergency_stop", "value": True})
            socket.send_json({"action": "time_factor", "value": -1})
            while "error" not in socket.receive_json():
                pass
            message = socket.receive_json()
            assert message["stuck"]["left_x"] is True
            assert message["time_factor"] == 20
            assert message["alarm"] == 10


def test_foam_over_the_view() -> None:
    server = SimulatorServer(Controller())
    block = {"x": 100, "length": 200, "height": 100, "width": 600}
    outline = [[150, 20], [250, 20], [250, 80], [150, 80]]
    with TestClient(create_app(server)) as client:
        assert client.get("/api/foam").json()["block"] is None
        assert client.put("/api/foam", json={**block, "height": -1}).status_code == 422
        target = {"left": outline, "right": outline}
        body = {**block, "material": "unknown", "target": target}
        assert client.put("/api/foam", json=body).status_code == 204
        [piece] = client.get("/api/foam").json()["pieces"]
        assert piece["on_table"]
        assert len(piece["solids"]) == 2

        cutting = server.controller.cutting
        cutting.kerf = 1.0
        path = [(85, 50), (150, 50), (150, 80), (250, 80), (250, 20), (150, 20), (150, 50)]
        for x, z in path:
            cutting.advance(1, AxisPosition.square(x, z), 0 if x == 85 else 33, False)
        foam = client.get("/api/foam").json()
        assert [piece["on_table"] for piece in foam["pieces"]] == [True, False]
        [measured] = foam["measured"]["pieces"]
        assert measured["at"] == pytest.approx([200, 50], abs=1)
        assert measured["height"] == pytest.approx(59, abs=0.3)
        assert foam["deviations"]["left"]["too_large"] == 0
        for piece in foam["pieces"]:
            for solid in piece["solids"]:
                assert [len(ring) for ring in solid["a"]] == [len(ring) for ring in solid["b"]]

        assert client.delete("/api/foam").status_code == 204
        assert client.get("/api/foam").json()["pieces"] == []


def test_new_foam_comes_with_a_new_wire_only_if_it_was_overstretched() -> None:
    server = SimulatorServer(Controller())
    mechanics = server.controller.mechanics
    mechanics.wire_broken = True
    server.place_foam(None)
    assert mechanics.wire_broken
    mechanics.wire_broken = False
    mechanics.set_bow_extension(100)
    assert mechanics.wire_broken
    server.place_foam(None)
    assert not mechanics.wire_broken


def test_machine_answers_while_the_foam_is_described(monkeypatch: pytest.MonkeyPatch) -> None:
    """Otherwise a cut with many pieces loses its connection."""
    go_on = threading.Event()

    def slow(cutting: Cutting) -> dict[str, Any]:
        go_on.wait(5)
        return describe(cutting)

    monkeypatch.setattr(view, "describe", slow)
    monkeypatch.setattr(view, "_FOAM_WAIT", 0.05)

    async def check(server: SimulatorServer, port: int) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        await line(reader)
        server.place_foam(FoamBlock(x=100, length=200, height=100, width=600))
        transport = httpx.ASGITransport(create_app(server))
        async with httpx.AsyncClient(transport=transport, base_url="http://simulator") as client:
            answer = (await client.get("/api/live?known=-1")).json()
            assert (answer["changes"], answer["foam"]) == (-1, None)
            writer.write(b"?")
            assert (await line(reader)).startswith("<Alarm")
            assert not go_on.is_set()
            go_on.set()
            while not (answer := (await client.get("/api/live?known=-1")).json())["foam"]:
                await asyncio.sleep(0.01)
            assert answer["changes"] == 1
            assert answer["foam"]["block"]["length"] == 200
            assert (await client.get("/api/live?known=1")).json()["foam"] is None
        writer.close()

    run(check)
