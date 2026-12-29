"""Starts and stops the simulator, which is a separate program reached like a real machine."""

from __future__ import annotations

import asyncio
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
_FOAM_TIMEOUT_S = 2.0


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
        self._foam_url = f"http://{address}:{view_port}/api/foam"
        self._command = command
        self._process: asyncio.subprocess.Process | None = None

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def start(self) -> None:
        """Start it unless it is running already."""
        if not self.running:
            log.info("starting the simulator")
            self._process = await asyncio.create_subprocess_exec(
                *self._command, env={**os.environ, **self._environment}
            )

    async def place_foam(self, foam: dict[str, Any]) -> None:
        """Put a fresh block on the simulated table, like the user does at a real machine.

        Nothing is ever read back. Without foam the simulator still moves, so a failure is only
        logged.
        """
        request = urllib.request.Request(
            self._foam_url,
            data=json.dumps(foam).encode(),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def send() -> None:
            with direct.open(request, timeout=_FOAM_TIMEOUT_S):
                pass

        try:
            await asyncio.to_thread(send)
        except OSError as error:
            log.warning("cannot put foam on the simulated table: %s", error)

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
