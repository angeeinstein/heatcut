"""Starts and stops the simulator, which is a separate program reached like a real machine."""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import sys
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

STOP_TIMEOUT_S = 5.0
_VIEW_TIMEOUT_S = 2.0


class SimulatorProcess:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 2323,
        view_host: str = "127.0.0.1",
        view_port: int = 2380,
        command: Sequence[str] = (sys.executable, "-m", "heatcut.simulator"),
        machine_values: Path | None = None,
    ) -> None:
        """`machine_values` is the file with the values changed by the user."""
        self.host = host
        self.port = port
        self.view_port = view_port
        self._environment = {
            "HEATCUT_SIM_HOST": host,
            "HEATCUT_SIM_PORT": str(port),
            "HEATCUT_SIM_VIEW_HOST": view_host,
            "HEATCUT_SIM_VIEW_PORT": str(view_port),
        }
        if machine_values:
            self._environment["HEATCUT_MACHINE_VALUES"] = str(machine_values)
        address = "127.0.0.1" if view_host == "0.0.0.0" else view_host
        self._view_url = f"http://{address}:{view_port}/api"
        self.time_factor = 1.0
        """How fast simulated time runs, as far as known."""
        self._command = command
        self._process: asyncio.subprocess.Process | None = None

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def start(self) -> None:
        """Start it unless it is running already."""
        if not self.running:
            log.info("starting the simulator")
            self.time_factor = 1.0
            self._process = await asyncio.create_subprocess_exec(
                *self._command, env={**os.environ, **self._environment}
            )

    async def place_foam(self, foam: dict[str, Any]) -> None:
        """Put a fresh block on the simulated table, like the user does at a real machine.

        Without foam the simulator still moves, so a failure is only logged.
        """
        try:
            await self._ask("PUT", "/foam", foam)
        except OSError as error:
            log.warning("cannot put foam on the simulated table: %s", error)

    async def clear_table(self) -> None:
        await self._ask("DELETE", "/foam")

    async def live(self, known: int) -> dict[str, Any]:
        """The simulated foam, only to be shown. Nothing that moves the machine may use it."""
        answer: dict[str, Any] = json.loads(await self._ask("GET", f"/live?known={known}"))
        self.time_factor = float(answer["time_factor"])
        return answer

    async def set_time_factor(self, value: float) -> None:
        await self._ask("PUT", "/time-factor", {"value": value})
        self.time_factor = value

    async def _ask(self, method: str, path: str, body: dict[str, Any] | None = None) -> bytes:
        """Talk to the simulator's own page. A real machine has nothing like it."""
        request = urllib.request.Request(
            self._view_url + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
            method=method,
        )
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def send() -> bytes:
            try:
                with direct.open(request, timeout=_VIEW_TIMEOUT_S) as response:
                    content: bytes = response.read()
                    return content
            except http.client.HTTPException as error:
                # Another program may use the port of the simulator's page.
                raise OSError("The simulator's page gives no useful answer.") from error

        return await asyncio.to_thread(send)

    async def stop(self) -> None:
        process, self._process = self._process, None
        if process is None or process.returncode is not None:
            return
        process.terminate()
        try:
            async with asyncio.timeout(STOP_TIMEOUT_S):
                await process.wait()
        except TimeoutError:
            process.kill()
            await process.wait()
