"""Puts the parts of the application together."""

from __future__ import annotations

import asyncio
from pathlib import Path

from heatcut.app.controller import MachineController
from heatcut.app.settings import Connection, SettingsStore
from heatcut.app.simulator import SimulatorProcess
from heatcut.app.updates import Updater
from heatcut.backend import CommandRejected, ConnectionLost, MachineBackend
from heatcut.backend.grblhal import GrblHalBackend
from heatcut.config import MachineConfig

SIMULATOR_START_S = 10.0


class Core:
    def __init__(
        self,
        config: MachineConfig,
        data_folder: Path,
        simulator: SimulatorProcess,
        update_status_file: Path | None = None,
    ) -> None:
        self.config = config
        self.settings = SettingsStore(data_folder)
        self.simulator = simulator
        self.updater = Updater(data_folder, update_status_file)
        self.controller = MachineController(self._connect, config, locked=self._locked)

    async def run(self) -> None:
        try:
            await self.controller.run()
        finally:
            await self.simulator.stop()

    def _locked(self) -> str | None:
        return "HeatCut is being updated." if self.updater.in_progress else None

    async def _connect(self) -> MachineBackend:
        connection = self.settings.current.connection
        if connection.target == "simulator":
            return await self._connect_simulator()
        await self.simulator.stop()
        if not connection.host:
            raise ConnectionLost("No address has been entered for the machine.")
        backend = GrblHalBackend(self.config, connection.host, connection.port)
        await backend.connect()
        return backend

    async def _connect_simulator(self) -> MachineBackend:
        backend = GrblHalBackend(self.config, self.simulator.host, self.simulator.port)
        try:
            # One that was started by hand is used as it is.
            await backend.connect()
            return backend
        except ConnectionLost:
            await self.simulator.start()
        deadline = asyncio.get_running_loop().time() + SIMULATOR_START_S
        while True:
            try:
                await backend.connect()
                return backend
            except ConnectionLost as error:
                if not self.simulator.running:
                    raise ConnectionLost("The simulator could not be started.") from error
                if asyncio.get_running_loop().time() > deadline:
                    raise
            await asyncio.sleep(0.2)

    async def set_connection(self, connection: Connection) -> None:
        if self.controller.busy:
            raise CommandRejected("The machine is moving. Stop it before switching.")
        self.settings.save(self.settings.current.model_copy(update={"connection": connection}))
        self.controller.reconnect()

    async def request_update(self) -> None:
        if not self.updater.available:
            raise CommandRejected("This copy was not installed with the installer.")
        if self.controller.busy:
            raise CommandRejected("The machine is moving. Update when it has finished.")
        if self.updater.in_progress:
            raise CommandRejected("An update is already running.")
        self.updater.request()
