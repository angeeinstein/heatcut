import asyncio
from collections.abc import Awaitable, Callable

from fastapi.testclient import TestClient

from heatcut.simulator.controller import Controller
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
