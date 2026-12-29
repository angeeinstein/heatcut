"""Starts and stops the simulator, which is a separate program reached like a real machine."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

log = logging.getLogger(__name__)

STOP_TIMEOUT_S = 5.0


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
