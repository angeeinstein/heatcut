"""Puts the parts of the application together."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections import OrderedDict
from collections.abc import AsyncIterable, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from heatcut.app.controller import ActiveJob, MachineController, Result
from heatcut.app.library import CutRecord, LibraryStore, Material, Project, new_id
from heatcut.app.settings import Connection, SettingsStore
from heatcut.app.simulator import SimulatorProcess
from heatcut.app.updates import Installed, PowerAction, Updater
from heatcut.app.usb import UsbSticks
from heatcut.backend import CommandRejected, ConnectionLost, MachineBackend
from heatcut.backend.grblhal import GrblHalBackend
from heatcut.backend.link import Link, NetworkLink, UsbLink
from heatcut.config import MachineConfig, iter_params, with_values
from heatcut.edited import CutRequest, edited_job, with_program
from heatcut.foam import Setting, lag_from_drag, model_of, neighbours
from heatcut.jobs import Job, JobError, max_wire_power
from heatcut.slicer import FoamTest, SliceResult, SlicerService, StepFile, to_job
from heatcut.slicer.models import Arranged, ArrangeRequest, Drawing, StepLook

log = logging.getLogger(__name__)

SIMULATOR_START_S = 10.0
MAX_FILE_BYTES = 200_000_000
MAX_DRAWING_BYTES = 30_000_000
_KEPT_RESULTS = 16


def machine_values_path(data_folder: Path) -> Path:
    """File with the machine values the user changed. The simulator reads it as well."""
    return data_folder / "machine-values.json"


class MachineValueError(ValueError):
    """The values do not fit together. The message is written for the user."""


class Picture(BaseModel):
    """What was worked out last for a project. Shown until it has been worked out again."""

    model_config = ConfigDict(frozen=True)

    spec: CutRequest
    result: SliceResult


class _Slicing:
    """A calculation that has not ended yet."""

    task: asyncio.Task[SliceResult]
    waiting = 0  # requests that need its result


class Core:
    def __init__(
        self,
        config: MachineConfig,
        data_folder: Path,
        simulator: SimulatorProcess,
        update_status_file: Path | None = None,
        installed: Installed | None = None,
        usb_folder: Path | None = None,
    ) -> None:
        """`config` holds the machine values without the changes made by the user."""
        self._default_config = config
        self._values_path = machine_values_path(data_folder)
        self.config = self._load_values(config)
        self.revision = 0
        """Changes whenever open screens must load projects, materials or machine values again."""
        self.library = LibraryStore(data_folder, changed=self._changed)
        self._complete_materials()
        self._files = data_folder / "step"
        self._pictures = data_folder / "pictures"
        self._slicer = SlicerService(self._files)
        self._results: OrderedDict[str, SliceResult] = OrderedDict()
        self._slicing: dict[str, _Slicing] = {}
        self._inspected: OrderedDict[str, StepFile] = OrderedDict()
        self.started: tuple[CutRequest, SliceResult] | None = None
        """The cut that was started last."""
        self._restart_simulator = False
        self.settings = SettingsStore(data_folder)
        self.simulator = simulator
        self.updater = Updater(data_folder, update_status_file, installed or Installed())
        self.usb = UsbSticks(usb_folder)
        self.controller = MachineController(
            self._connect,
            self.config,
            locked=self._locked,
            job_ended=self._job_ended,
            before_job=self._place_foam,
            time_factor=lambda: self.time_factor,
        )

    async def run(self) -> None:
        try:
            await self.controller.run()
        finally:
            self._slicer.close()
            await self.simulator.stop()

    @property
    def time_factor(self) -> float:
        """How fast the machine's time runs. A real machine always has 1."""
        return self.simulator.time_factor if self._simulated else 1.0

    @property
    def _simulated(self) -> bool:
        return self.settings.current.connection.target == "simulator"

    def require_simulator(self) -> SimulatorProcess:
        if not self._simulated:
            raise CommandRejected("This is only possible with the simulator.")
        return self.simulator

    def _changed(self) -> None:
        self.revision += 1

    def _job_ended(self, active: ActiveJob, result: Result) -> None:
        known = any(p.id == active.project for p in self.library.library.projects)
        assert isinstance(active.job.spec, CutRequest)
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
        if project and isinstance(project.spec.shape, FoamTest):
            return project.spec.shape.name
        return next((m.name for m in library.materials if project and m.id == project.material), "")

    async def _place_foam(self, job: Job, project: str | None) -> None:
        if not self._simulated:
            return
        outlines = self.started[1].foam_target if self.started else ()
        await self.simulator.place_foam(
            {
                **job.block.model_dump(),
                "material": self._material_name(project).lower(),
                # The simulator compares one outline. Parts with holes are cut all the same.
                "target": (
                    {"left": outlines[0].left, "right": outlines[0].right}
                    if len(outlines) == 1
                    else None
                ),
            }
        )

    # Slicing

    async def slice(self, request: CutRequest) -> SliceResult:
        """Slice, or give the same answer as last time for the same request."""
        key = request.model_dump_json() + self.config.model_dump_json()
        if key in self._results:
            self._results.move_to_end(key)
            return self._results[key]
        # Equal requests share one calculation. It is skipped if all of them were given up
        # before its turn, so that nobody waits for settings that were changed again.
        work = self._slicing.get(key)
        if work is None:
            work = self._slicing[key] = _Slicing()
            work.task = asyncio.create_task(self._work_out(key, request, work))
            # Reads the error, so that asyncio does not complain if everyone has left.
            work.task.add_done_callback(lambda task: task.cancelled() or task.exception())
        work.waiting += 1
        try:
            return await asyncio.shield(work.task)
        finally:
            work.waiting -= 1

    async def _work_out(self, key: str, request: CutRequest, work: _Slicing) -> SliceResult:
        try:
            if request.gcode is None:
                result = await self._slicer.slice(
                    request, self.config, needed=lambda: work.waiting > 0
                )
            else:
                sliced = await self.slice(request.model_copy(update={"gcode": None}))
                result = await asyncio.to_thread(with_program, self.config, sliced, request.gcode)
            self._results[key] = result
            if len(self._results) > _KEPT_RESULTS:
                self._results.popitem(last=False)
            return result
        finally:
            del self._slicing[key]

    async def arrange(self, asked: ArrangeRequest) -> Arranged:
        """New places for the parts of a block and a block that fits them."""
        return await self._slicer.arrange(asked, self.config)

    async def job(self, request: CutRequest) -> Job:
        """The job for the machine. Raises `JobError` if it cannot be cut."""
        return self._to_job(request, await self.slice(request))

    def _to_job(self, request: CutRequest, result: SliceResult) -> Job:
        if request.gcode is None or not result.ok:
            return to_job(request, result)  # raises if there is an error
        return edited_job(request, result, self.config)

    async def start_cut(self, request: CutRequest, project: str | None) -> None:
        result = await self.slice(request)
        job = self._to_job(request, result)
        before, self.started = self.started, (request, result)
        try:
            await self.controller.start_job(job, project)
        except BaseException:
            self.started = before
            raise

    async def add_step_file(self, content: AsyncIterable[bytes]) -> tuple[str, StepLook]:
        """Keep an uploaded file if the slicer can read it. Returns its new name."""
        name = f"{new_id()}.step"
        path = self._files / name
        try:
            await self._receive(content, path, MAX_FILE_BYTES)
            return name, await self._slicer.look_at_step(name)
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    async def read_drawing(self, content: AsyncIterable[bytes], name: str) -> Drawing:
        """Outlines of an uploaded DXF or SVG file. The file itself is not kept."""
        kind = Path(name).suffix.lower()
        if kind not in (".dxf", ".svg"):
            raise JobError("Only DXF and SVG drawings can be opened.")
        path = self._files / f"{new_id()}{kind}"
        try:
            await self._receive(content, path, MAX_DRAWING_BYTES)
            return await self._slicer.read_drawing(path, name)
        finally:
            path.unlink(missing_ok=True)

    async def _receive(self, content: AsyncIterable[bytes], path: Path, most: int) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        with path.open("wb") as file:
            async for part in content:
                size += len(part)
                if size > most:
                    raise JobError(f"The file is larger than {most // 10**6} MB.")
                file.write(part)

    async def look(self, file: str) -> StepLook:
        self._require(file)
        return await self._slicer.look_at_step(file)

    def _require(self, file: str) -> None:
        if not (self._files / file).is_file():
            raise JobError("The STEP file of this project is missing. Open it again.")

    async def inspect(self, file: str) -> StepFile:
        if file not in self._inspected:
            self._require(file)
            try:
                self._inspected[file] = await self._slicer.inspect_step(file)
            except JobError:
                # An upload that turned out to be useless.
                if not self.library.uses_file(file):
                    (self._files / file).unlink(missing_ok=True)
                raise
            if len(self._inspected) > _KEPT_RESULTS:
                self._inspected.popitem(last=False)
        return self._inspected[file]

    def put_project(self, project: Project) -> None:
        before = self._project(project.id)
        self.library.put_project(project)
        self._forget_files(before)

    def delete_project(self, id: str) -> None:
        before = self._project(id)
        self.library.delete_project(id)
        self._forget_files(before)
        with contextlib.suppress(OSError):
            self._picture_path(id).unlink()

    def _picture_path(self, id: str) -> Path:
        return self._pictures / f"{id}.json"

    def keep_picture(self, id: str, spec: CutRequest, result: SliceResult) -> None:
        """So that the project can be shown at once when it is opened the next time."""
        if self._project(id) is None:
            return
        path = self._picture_path(id)
        temporary = path.with_suffix(f".{new_id()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(Picture(spec=spec, result=result).model_dump_json())
            os.replace(temporary, path)
        except OSError as error:
            log.warning("cannot keep the picture of a project: %s", error)
            with contextlib.suppress(OSError):
                temporary.unlink()

    def picture(self, id: str) -> Picture | None:
        """Only to look at: another version of HeatCut or other machine values may have made it."""
        project = self._project(id)
        if project is None:
            return None
        try:
            picture = Picture.model_validate_json(self._picture_path(id).read_bytes())
        except (OSError, ValidationError):
            return None  # there is none yet, or it is from a version with other contents
        return picture if picture.spec == project.spec else None

    def _project(self, id: str) -> Project | None:
        return next((p for p in self.library.library.projects if p.id == id), None)

    def _forget_files(self, project: Project | None) -> None:
        """Delete STEP files this project had, unless it, another one or a past cut needs them."""
        for file in project.files if project else ():
            if not self.library.uses_file(file):
                with contextlib.suppress(OSError):
                    (self._files / file).unlink()

    def _complete_materials(self) -> None:
        """Materials saved before there were careful and fast settings get them."""
        for material in self.library.library.materials:
            if not (material.careful and material.fast):
                self.put_material(material)

    def put_material(self, material: Material) -> None:
        if not (material.careful and material.fast):
            careful, fast = neighbours(material, material.name, self.config)
            material = material.model_copy(
                update={"careful": material.careful or careful, "fast": material.fast or fast}
            )
        self.library.put_material(material)

    def estimate(self, material: str, speed: float, power: float) -> Setting:
        """Melted gap and lag from textbook values, until a test cut was measured."""
        model = model_of(material, self.config)
        power = min(power, max_wire_power(self.config))
        if speed > model.max_speed(power):
            raise JobError(
                f"{power:g} W is probably not enough to cut at {speed:g} mm/s. "
                f"The wire would manage about {model.max_speed(power):.1f} mm/s."
            )
        kerf = model.kerf(power, speed)
        lag = lag_from_drag(material, kerf, self.config)
        return Setting(speed=speed, power=power, kerf=round(kerf, 2), lag=lag)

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
        if self.updater.in_progress:
            return "HeatCut is being updated."
        return "The computer is restarting or shutting down." if self.updater.stopping else None

    async def _connect(self) -> MachineBackend:
        connection = self.settings.current.connection
        if connection.target == "simulator":
            return await self._connect_simulator()
        await self.simulator.stop()
        link: Link
        if connection.via == "usb":
            link = UsbLink(connection.device)
        elif connection.host:
            link = NetworkLink(connection.host, connection.port)
        else:
            raise ConnectionLost("No address has been entered for the machine.")
        backend = GrblHalBackend(self.config, link)
        await backend.connect()
        return backend

    async def _connect_simulator(self) -> MachineBackend:
        backend = GrblHalBackend(self.config, NetworkLink(self.simulator.host, self.simulator.port))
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
        if self.updater.stopping:
            raise CommandRejected("The computer is restarting or shutting down.")
        self.updater.request()

    async def request_power(self, action: PowerAction) -> None:
        if not self.updater.available:
            raise CommandRejected("This copy was not installed with the installer.")
        if self.controller.busy:
            raise CommandRejected("The machine is moving. Try again when it has finished.")
        if self.updater.in_progress:
            raise CommandRejected("An update is running. Try again when it has finished.")
        if self.updater.stopping:
            raise CommandRejected("The computer is already restarting or shutting down.")
        self.updater.request_power(action)
        status = self.controller.status
        if status and status.heater.commanded_power > 0:
            await self.controller.set_heater_power(0)

    async def request_update_check(self) -> None:
        """Only looks, so it is allowed during a cut."""
        if not self.updater.available:
            raise CommandRejected("This copy was not installed with the installer.")
        if self.updater.in_progress:
            raise CommandRejected("An update is running.")
        self.updater.request_check()
