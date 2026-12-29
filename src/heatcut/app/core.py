"""Puts the parts of the application together."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import ValidationError

from heatcut.app.controller import ActiveJob, MachineController, Result
from heatcut.app.library import CutRecord, LibraryStore
from heatcut.app.settings import Connection, SettingsStore
from heatcut.app.simulator import SimulatorProcess
from heatcut.app.updates import Updater
from heatcut.backend import CommandRejected, ConnectionLost, MachineBackend
from heatcut.backend.grblhal import GrblHalBackend
from heatcut.config import MachineConfig, iter_params, with_values
from heatcut.jobs import Job

log = logging.getLogger(__name__)

SIMULATOR_START_S = 10.0


def machine_values_path(data_folder: Path) -> Path:
    """File with the machine values the user changed. The simulator reads it as well."""
    return data_folder / "machine-values.json"


class MachineValueError(ValueError):
    """The values do not fit together. The message is written for the user."""


class Core:
    def __init__(
        self,
        config: MachineConfig,
        data_folder: Path,
        simulator: SimulatorProcess,
        update_status_file: Path | None = None,
    ) -> None:
        """`config` holds the machine values without the changes made by the user."""
        self._default_config = config
        self._values_path = machine_values_path(data_folder)
        self.config = self._load_values(config)
        self.revision = 0
        """Changes whenever open screens must load projects, materials or machine values again."""
        self.library = LibraryStore(data_folder, changed=self._changed)
        self._restart_simulator = False
        self.settings = SettingsStore(data_folder)
        self.simulator = simulator
        self.updater = Updater(data_folder, update_status_file)
        self.controller = MachineController(
            self._connect,
            self.config,
            locked=self._locked,
            job_ended=self._job_ended,
            before_job=self._place_foam,
        )

    async def run(self) -> None:
        try:
            await self.controller.run()
        finally:
            await self.simulator.stop()

    def _changed(self) -> None:
        self.revision += 1

    def _job_ended(self, active: ActiveJob, result: Result) -> None:
        known = any(p.id == active.project for p in self.library.library.projects)
        self.library.add_cut(
            CutRecord(
                project=active.project if known else None,
                material=self._material_name(active.project),
                spec=active.job.spec,
                target=self.settings.current.connection.target,
                started=active.started,
                cutting_time=active.cutting_time,
                result=result,
                fraction=active.fraction,
            )
        )

    def _material_name(self, project_id: str | None) -> str:
        """Name of the material of a project, or an empty text."""
        library = self.library.library
        project = next((p for p in library.projects if p.id == project_id), None)
        return next((m.name for m in library.materials if project and m.id == project.material), "")

    async def _place_foam(self, job: Job, project: str | None) -> None:
        if self.settings.current.connection.target != "simulator":
            return
        await self.simulator.place_foam(
            {
                **job.spec.block.model_dump(),
                "material": self._material_name(project).lower(),
                "target": {"left": job.left_face[1:-1], "right": job.right_face[1:-1]},
            }
        )

    # Machine values

    def _load_values(self, config: MachineConfig) -> MachineConfig:
        try:
            return with_values(config, json.loads(self._values_path.read_text()))
        except FileNotFoundError:
            return config
        except (OSError, ValueError, TypeError) as error:
            log.warning("cannot use %s, using the defaults: %s", self._values_path, error)
            return config

    async def set_machine_values(self, values: Mapping[str, float] | None) -> None:
        """Change machine values, or go back to the defaults with None."""
        if self.controller.busy:
            raise CommandRejected("The machine is moving. Stop it before changing its values.")
        defaults = {path: param.value for path, param in iter_params(self._default_config)}
        changed: dict[str, float] = {}
        if values is not None:
            current = {path: param.value for path, param in iter_params(self.config)}
            changed = {k: v for k, v in {**current, **values}.items() if v != defaults.get(k)}
        try:
            config = with_values(self._default_config, changed)
        except ValidationError as error:
            first = error.errors()[0]
            where = " ".join(str(part) for part in first["loc"] if part != "value")
            what = first["msg"].removeprefix("Value error, ")
            raise MachineValueError(f"{where}: {what}.".replace("_", " ").capitalize()) from error
        except ValueError as error:
            raise MachineValueError(str(error)) from error
        self._values_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._values_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(changed, indent=2))
        os.replace(temporary, self._values_path)
        self.config = self.controller.config = config
        self._restart_simulator = True
        self._changed()
        self.controller.reconnect()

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
        if self._restart_simulator:
            self._restart_simulator = False
            await self.simulator.stop()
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
