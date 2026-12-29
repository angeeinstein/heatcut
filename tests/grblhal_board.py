"""grblHAL itself, with HeatCut's plugin, on a pretended cutter. See firmware/README.md."""

from __future__ import annotations

import asyncio
import os
import socket
from pathlib import Path

PROGRAM = os.environ.get("HEATCUT_GRBLHAL_SIM", "")
HIGHEST_POWER = 36**2 / 22.7
"""W, with the output always on."""


class GrblHalBoard:
    def __init__(self, folder: Path, start: str = "20,8,8,20", speed: float = 4) -> None:
        self.folder = folder
        self.start_position = start
        self.speed = speed
        self.port = 0
        self._process: asyncio.subprocess.Process | None = None

    async def start(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as free:
            self.port = free.getsockname()[1]
        self.fault()
        environment = {
            **os.environ,
            "HEATCUT_SIM_START": self.start_position,
            "HEATCUT_SIM_FAULTS": str(self.folder / "faults"),
            "HEATCUT_SIM_LOG": str(self.folder / "heat.csv"),
        }
        options = f"-n -t {self.speed} -p {self.port} -e {self.folder / 'eeprom'}".split()
        with (self.folder / "output").open("ab") as output:
            self._process = await asyncio.create_subprocess_exec(
                PROGRAM, *options, env=environment, stdout=output, stderr=output
            )
        async with asyncio.timeout(10):
            while not await self._listens():
                await asyncio.sleep(0.05)

    async def _listens(self) -> bool:
        """Look without connecting: the simulator takes only one connection well."""
        await asyncio.sleep(0)
        wanted = f":{self.port:04X} 00000000:0000 0A"
        return wanted in Path("/proc/net/tcp").read_text()

    async def stop(self) -> None:
        if self._process:
            assert self._process.returncode is None, (self.folder / "output").read_text()[-3000:]
            self._process.kill()
            await self._process.wait()

    def fault(self, *names: str) -> None:
        """What is wrong from now on, for example "broken_wire". Nothing without names."""
        (self.folder / "faults").write_text(" ".join(names))

    def heat(self) -> list[tuple[int, float, tuple[int, ...]]]:
        """Each change of the heater output: ms, W, and where the motors were in steps."""
        rows = []
        for line in (self.folder / "heat.csv").read_text().splitlines():
            time, duty, *steps = line.split(",")
            rows.append((int(time), float(duty) * HIGHEST_POWER, tuple(map(int, steps))))
        return rows

    def power(self) -> float:
        """W that the wire gets now."""
        rows = self.heat()
        return rows[-1][1] if rows else 0.0
