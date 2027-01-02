"""Web API: commands over HTTP, live state over one WebSocket."""

from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Coroutine
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any, TypeVar
from urllib.parse import urlsplit

import anyio
from fastapi import APIRouter, FastAPI, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from heatcut.app import admin
from heatcut.app.admin import ADMIN, Admin, AdminRequired, WrongPin
from heatcut.app.controller import OVERRIDE_RANGE, POLL_INTERVAL_S
from heatcut.app.core import Core, MachineValueError
from heatcut.app.gcode import GcodeError, Reader, read_lines
from heatcut.app.library import Id, Material, Project, QuickAction, Target
from heatcut.app.settings import Connection
from heatcut.app.updates import LogPart, PowerAction, UpdateCheck, Updater
from heatcut.app.usb import UsbError, UsbFolder
from heatcut.axes import Axis, AxisPosition
from heatcut.backend import BackendError, CommandRejected, ConnectionLost
from heatcut.backend.link import UsbDevice, usb_devices
from heatcut.config import iter_params
from heatcut.edited import CutRequest
from heatcut.foam import Settings, Slit, StripResult, design, evaluate
from heatcut.jobs import Block, JobError, blocked_approach, build_program, max_wire_power
from heatcut.kerf import load_materials
from heatcut.limits import wire_extension
from heatcut.slicer import FoamTest, SliceResult, parse_airfoil
from heatcut.slicer.models import AirfoilPoints, ArrangeRequest, Drawing

SEND_TIMEOUT_S = 2.0

T = TypeVar("T")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class JogRequest(_Model):
    distance: dict[Axis, Annotated[float, Field(ge=-5000, le=5000)]]
    """mm for a step; only the direction counts while a button is held."""
    speed: Annotated[float, Field(gt=0, le=1000)]


class FreeRequest(JogRequest):
    power: Annotated[float, Field(gt=0, le=10000)]
    """For the wire in W."""


class HeaterRequest(_Model):
    power: Annotated[float, Field(ge=0, le=10000)]


Percent = Annotated[int, Field(ge=OVERRIDE_RANGE[0], le=OVERRIDE_RANGE[1])]


class AdjustRequest(_Model):
    speed: Percent
    power: Percent


class ConsoleRequest(_Model):
    line: Annotated[str, Field(max_length=200)]
    relative: bool = False
    """G91 was sent before. The browser remembers it, so that screens do not disturb each other."""
    speed: Annotated[float, Field(gt=0, le=1000)] = 10
    """In mm/s, for G1 without F."""


class TimeFactorRequest(_Model):
    value: Annotated[float, Field(ge=1, le=100)]


class KerfRequest(_Model):
    material: Annotated[str, Field(max_length=80)] = ""
    speed: Annotated[float, Field(gt=0, le=100)]
    power: Annotated[float, Field(gt=0, le=10000)]


class FoamTestRequest(_Model):
    name: Annotated[str, Field(min_length=1, max_length=80, pattern=r"\S")]
    like: Annotated[str, Field(max_length=40)] = "xps"
    block: Block


class FoamTestResult(_Model):
    test: FoamTest
    width: Annotated[float, Field(gt=0, le=5000)]
    """Of the block."""
    strips: Annotated[tuple[StripResult, ...], Field(max_length=12)]
    slit: Slit | None = None


class AirfoilFile(_Model):
    text: Annotated[str, Field(max_length=200_000)]
    """Content of a .dat file."""


class Note(_Model):
    note: Annotated[str, Field(max_length=500)]


def _position(position: AxisPosition) -> dict[str, float]:
    return {axis.value: position[axis] for axis in Axis}


def state_message(core: Core) -> dict[str, Any]:
    controller = core.controller
    status = controller.status
    machine: dict[str, Any] | None = None
    if status:
        machine = {
            "state": status.state.value,
            "position": _position(status.position),
            "wire_extension": wire_extension(controller.config.wire.span.value, status.position),
            "homed": sorted(axis.value for axis in status.homed),
            "home_switches": {a.value: status.home_switches.get(a, False) for a in Axis},
            "heater": {
                "commanded_power": status.heater.commanded_power,
                "measured_voltage": status.heater.measured_voltage,
                "measured_current": status.heater.measured_current,
            },
            "program": (
                {
                    "name": status.program.name,
                    "line": status.program.line,
                    "total_lines": status.program.total_lines,
                }
                if status.program
                else None
            ),
            "message": status.message,
        }
    active = controller.active
    return {
        "type": "state",
        "machine": machine,
        "revision": core.revision,
        "action": controller.action,
        "freeing": (
            ("moving" if controller.freeing.moving else "heating") if controller.freeing else None
        ),
        "job": (
            {
                "project": active.project,
                "started": active.started,
                "elapsed": active.elapsed,
                "remaining": active.remaining,
                "fraction": active.fraction,
                "time_done": active.time_done,
                "speed_percent": active.wanted.speed,
                "power_percent": active.wanted.power,
                "stopped": active.stopped,
            }
            if active
            else None
        ),
        "offline_reason": None if status else controller.offline_reason,
        "target": core.settings.current.connection.target,
        "time_factor": core.time_factor,
        "update": _update_message(core.updater) if core.updater.available else None,
        "power": core.updater.power().model_dump() if core.updater.available else None,
        "usb": [stick.model_dump() for stick in core.usb.list()],
        "events": [
            {"id": e.id, "time": e.time, "level": e.level, "text": e.text}
            for e in controller.events
        ],
    }


def _update_message(updater: Updater) -> dict[str, Any]:
    return {
        **updater.status().model_dump(),
        "installed": updater.installed.model_dump(),
        "restart_needed": updater.restart_needed,
        "check": updater.check().model_dump(exclude={"commits"}),
    }


class _Gone(Exception):
    """The browser does not wait for the answer any more."""


async def _while_wanted(request: Request, work: Coroutine[Any, Any, T]) -> T:
    """Give up as soon as the browser cancels the request, because its settings changed again."""
    task = asyncio.create_task(work)
    try:
        while not (await asyncio.wait({task}, timeout=0.2))[0]:
            if await request.is_disconnected():
                raise _Gone
        return task.result()
    finally:
        task.cancel()


def _slice_message(request: CutRequest, result: SliceResult) -> dict[str, Any]:
    return {
        **result.model_dump(),
        "spec": request.model_copy(update={"block": result.upright_block}).model_dump(),
        "holders": [_position(AxisPosition(*holder)) for holder in result.holders],
    }


def _routes(core: Core) -> APIRouter:
    controller = core.controller
    router = APIRouter(prefix="/api")

    async def done(command: Awaitable[None]) -> Response:
        await command
        return Response(status_code=204)

    @router.get("/health")
    async def health() -> dict[str, Any]:
        """For the installer. Answers also while the machine is not connected."""
        return {
            "status": "ok",
            "version": version("heatcut"),
            "connected": controller.connected,
            "job_active": controller.busy,
        }

    @router.get("/connection")
    async def connection() -> dict[str, Any]:
        return {
            **core.settings.current.connection.model_dump(),
            "simulator_view_port": core.simulator.view_port,
        }

    @router.get("/connection/usb")
    def usb_ports() -> list[UsbDevice]:
        """What is plugged into this computer and could be the controller."""
        return usb_devices()

    @router.put("/connection", dependencies=[ADMIN])
    async def set_connection(connection: Connection) -> Response:
        return await done(core.set_connection(connection))

    # Only with the simulator

    @router.get("/simulator")
    async def simulator(known: int = -1) -> dict[str, Any]:
        """The simulated foam to look at. `known` is the state that the screen already shows."""
        return await core.require_simulator().live(known)

    @router.put("/simulator/time-factor")
    async def set_time_factor(request: TimeFactorRequest) -> Response:
        return await done(core.require_simulator().set_time_factor(request.value))

    @router.delete("/simulator/foam")
    async def clear_table() -> Response:
        if controller.active:
            raise CommandRejected("The foam is being cut.")
        return await done(core.require_simulator().clear_table())

    @router.post("/update", dependencies=[ADMIN])
    async def update() -> Response:
        return await done(core.request_update())

    @router.post("/update/check")
    async def check_for_update() -> Response:
        return await done(core.request_update_check())

    @router.get("/update/check")
    async def update_check() -> UpdateCheck:
        return core.updater.check()

    @router.get("/update/log")
    async def update_log(
        run: float | None = None, offset: Annotated[int, Field(ge=0)] = 0
    ) -> LogPart:
        return core.updater.log(run, offset)

    @router.post("/power/{action}", dependencies=[ADMIN])
    async def power(action: PowerAction) -> Response:
        return await done(core.request_power(action))

    @router.get("/machine")
    async def machine() -> dict[str, Any]:
        config = controller.config
        return {
            "name": config.name,
            "max_wire_power": max_wire_power(config),
            "letters": {axis.value: letter for axis, letter in config.gcode_letters.items()},
            "params": {path: param.model_dump() for path, param in iter_params(config)},
        }

    @router.put("/machine", dependencies=[ADMIN])
    async def set_machine(values: dict[str, float]) -> Response:
        return await done(core.set_machine_values(values))

    @router.delete("/machine", dependencies=[ADMIN])
    async def reset_machine() -> Response:
        return await done(core.set_machine_values(None))

    # What the user keeps

    @router.get("/library")
    async def library() -> dict[str, Any]:
        return {
            "revision": core.revision,
            **core.library.library.model_dump(),
            **core.library.history.model_dump(),
        }

    @router.put("/projects")
    async def put_project(project: Project) -> Response:
        core.put_project(project)
        return Response(status_code=204)

    @router.delete("/projects/{id}")
    async def delete_project(id: Id) -> Response:
        core.delete_project(id)
        return Response(status_code=204)

    @router.get("/projects/{id}/picture")
    def project_picture(id: Id) -> dict[str, Any] | None:
        """The last answer of `/job/preview` for this project as it is saved, if it was kept."""
        picture = core.picture(id)
        return _slice_message(picture.spec, picture.result) if picture else None

    @router.put("/materials", dependencies=[ADMIN])
    async def put_material(material: Material) -> Response:
        core.put_material(material)
        return Response(status_code=204)

    @router.delete("/materials/{id}", dependencies=[ADMIN])
    async def delete_material(id: Id) -> Response:
        core.library.delete_material(id)
        return Response(status_code=204)

    @router.post("/kerf")
    async def kerf(request: KerfRequest) -> dict[str, float]:
        """Estimate the width of the melted gap and the lag of the wire."""
        found = core.estimate(request.material, request.speed, request.power)
        return {"kerf": found.kerf, "lag": found.lag}

    @router.get("/foam-test")
    async def known_foams() -> dict[str, str]:
        """What a new foam can be compared with, by id."""
        return {key: foam.name for key, foam in load_materials().materials.items()}

    @router.post("/foam-test")
    async def foam_test(request: FoamTestRequest) -> FoamTest:
        """Choose the strips of the test cut for this block."""
        return design(request.like, request.name, request.block, controller.config)

    @router.post("/foam-test/result")
    async def foam_test_result(request: FoamTestResult) -> Settings:
        """Work out the settings. Saving them is a change of the material."""
        return evaluate(
            request.test, request.width, request.strips, request.slit, controller.config
        )

    @router.put("/actions", dependencies=[ADMIN])
    async def put_action(action: QuickAction) -> Response:
        read_lines(controller.config, action.lines)
        core.library.put_action(action)
        return Response(status_code=204)

    @router.delete("/actions/{id}", dependencies=[ADMIN])
    async def delete_action(id: Id) -> Response:
        core.library.delete_action(id)
        return Response(status_code=204)

    @router.put("/cuts/{id}/note")
    async def set_note(id: Id, note: Note) -> Response:
        core.library.set_note(id, note.note)
        return Response(status_code=204)

    @router.post("/wire-changed/{target}")
    async def wire_changed(target: Target) -> Response:
        core.library.new_wire(target)
        return Response(status_code=204)

    # Jobs

    @router.get("/job")
    async def current_job() -> dict[str, Any] | None:
        """The job that was started last, so that a newly opened screen can show it."""
        return _slice_message(*core.started) if core.started else None

    @router.post("/job/preview")
    async def preview(
        spec: CutRequest, request: Request, project: Id | None = None
    ) -> dict[str, Any]:
        """Also answers if the job cannot be cut: the checks say why.

        With `project`, the answer is kept to show it at once when the project is opened again.
        """
        result = await _while_wanted(request, core.slice(spec))
        if project:
            await asyncio.to_thread(core.keep_picture, project, spec, result)
        return _slice_message(spec, result)

    @router.post("/job/arrange")
    async def arrange(asked: ArrangeRequest) -> dict[str, Any]:
        """The same job with new places for its parts and a block that fits them.

        With `leave_out`, the answer can have fewer parts and says which ones are missing.
        """
        return (await core.arrange(asked)).model_dump()

    @router.post("/job/program")
    async def program(spec: CutRequest) -> dict[str, str]:
        if spec.gcode is not None:
            return {"gcode": spec.gcode}
        return {"gcode": build_program(await core.job(spec), controller.config).gcode}

    @router.post("/job/ready")
    async def ready(spec: CutRequest, request: Request) -> dict[str, str | None]:
        """What stops this job from being started now, apart from the machine's state."""
        job = await _while_wanted(request, core.job(spec))
        status = controller.status
        return {"blocked": blocked_approach(job, status.position) if status else None}

    @router.post("/job/start")
    async def start(spec: CutRequest, project: Id | None = None) -> Response:
        return await done(core.start_cut(spec, project))

    # Files

    @router.post("/files")
    async def add_file(request: Request) -> dict[str, Any]:
        """Upload a STEP file as the body of the request.

        The answer comes quickly and only says what the bodies look like. How they can be cut
        takes longer, and is asked for with `GET /files/{file}`.
        """
        name, content = await core.add_step_file(request.stream())
        return {"file": name, **content.model_dump()}

    def check_name(file: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9-]{1,64}\.step", file):
            raise JobError("This is not a file of HeatCut.")

    @router.get("/files/{file}/look")
    async def look(file: str) -> dict[str, Any]:
        check_name(file)
        return (await core.look(file)).model_dump()

    @router.get("/files/{file}")
    async def inspect(file: str) -> dict[str, Any]:
        check_name(file)
        return {"file": file, **(await core.inspect(file)).model_dump()}

    @router.get("/usb/{stick}")
    def usb_folder(stick: str, folder: Annotated[str, Query(max_length=4000)] = "") -> UsbFolder:
        """What is in a folder of a USB stick at the computer that runs HeatCut."""
        return core.usb.open_folder(stick, folder)

    @router.get("/usb/{stick}/file")
    def usb_file(stick: str, path: Annotated[str, Query(max_length=4000)]) -> FileResponse:
        """The browser then sends it back like a file of its own."""
        file = core.usb.file(stick, path)
        return FileResponse(file, media_type="application/octet-stream", filename=file.name)

    @router.post("/drawing")
    async def drawing(request: Request, name: Annotated[str, Query(max_length=200)]) -> Drawing:
        """Upload a DXF or SVG file as the body of the request, and get its outlines."""
        return await core.read_drawing(request.stream(), name)

    @router.post("/airfoil")
    async def airfoil(file: AirfoilFile) -> AirfoilPoints:
        return parse_airfoil(file.text)

    @router.post("/job/adjust")
    async def adjust(request: AdjustRequest) -> Response:
        controller.adjust(request.speed, request.power)
        return Response(status_code=204)

    @router.post("/job/pause")
    async def pause() -> Response:
        return await done(controller.pause())

    @router.post("/job/resume")
    async def resume() -> Response:
        return await done(controller.resume())

    @router.post("/cancel")
    async def cancel() -> Response:
        return await done(controller.cancel())

    @router.post("/home")
    async def home() -> Response:
        return await done(controller.home())

    @router.post("/jog")
    async def jog(request: JogRequest) -> Response:
        return await done(controller.jog(request.distance, request.speed))

    @router.post("/heater")
    async def heater(request: HeaterRequest) -> Response:
        return await done(controller.set_heater_power(request.power))

    @router.post("/console")
    async def console(request: ConsoleRequest) -> dict[str, Any]:
        """Run one line of G-code with the same checks as every other move."""
        reader = Reader(controller.config, request.relative, request.speed)
        answer = await controller.run_line(request.line, reader)
        return {"answer": answer, "relative": reader.relative, "speed": reader.speed}

    @router.post("/actions/{id}/run")
    async def run_action(id: Id) -> Response:
        action = next((a for a in core.library.library.actions if a.id == id), None)
        if action is None:
            raise CommandRejected("This quick action does not exist any more.")
        controller.start_action(action.name, read_lines(controller.config, action.lines))
        return Response(status_code=204)

    @router.post("/stop")
    async def stop() -> Response:
        """What the STOP button does. A cut can go on afterwards."""
        return await done(controller.stop())

    @router.post("/emergency-stop")
    async def emergency_stop() -> Response:
        return await done(controller.emergency_stop())

    @router.post("/reset")
    async def reset() -> Response:
        return await done(controller.reset())

    @router.websocket("/ws")
    async def live(socket: WebSocket) -> None:
        if not _same_origin(socket.headers.get("origin"), socket.headers.get("host")):
            await socket.close(code=1008)
            return
        await socket.accept()
        client = uuid.uuid4().hex
        lock = asyncio.Lock()

        async def send(message: dict[str, Any]) -> None:
            async with lock, asyncio.timeout(SEND_TIMEOUT_S):
                await socket.send_json(message)

        async def push() -> None:
            while True:
                await send(state_message(core))
                await asyncio.sleep(POLL_INTERVAL_S)

        async def receive() -> None:
            while True:
                message = await socket.receive_json()
                try:
                    if message.get("type") == "hold_jog":
                        request = JogRequest.model_validate(message.get("jog"))
                        await controller.hold_jog(client, request.distance, request.speed)
                    elif message.get("type") == "hold_free":
                        free = FreeRequest.model_validate(message.get("jog"))
                        await controller.hold_free(client, free.distance, free.speed, free.power)
                    elif message.get("type") == "release_jog":
                        await controller.release_jog(client)
                except ValidationError:
                    await send({"type": "error", "text": "The jog command was not understood."})
                except (BackendError, OSError, TimeoutError) as error:
                    await send({"type": "error", "text": str(error)})

        try:
            # The first of the two that fails, usually because the browser is gone, ends both.
            # Not asyncio.TaskGroup: if the whole request is cancelled at the same moment, that
            # cancels again in a way the web framework does not recognize as its own.
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(push)
                tasks.start_soon(receive)
        except* (WebSocketDisconnect, RuntimeError, TimeoutError, ValueError):
            pass
        finally:
            # The browser is gone, so nobody can let go of the button any more.
            with contextlib.suppress(BackendError, OSError, TimeoutError):
                await controller.release_jog(client)

    return router


def _same_origin(origin: str | None, host: str | None) -> bool:
    """Other web pages open in the same browser must not be able to move the machine."""
    return origin is None or urlsplit(origin).netloc == host


def create_app(core: Core, frontend: Path | None = None) -> FastAPI:
    """`frontend` is the folder with the built browser interface, if there is one."""

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(core.run())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="HeatCut", lifespan=lifespan)
    app.state.admin = Admin(core.settings)

    @app.middleware("http")
    async def check_origin(request: Request, call_next: Any) -> Response:
        headers = request.headers
        if request.method not in ("GET", "HEAD") and not _same_origin(
            headers.get("origin"), headers.get("host")
        ):
            return JSONResponse({"detail": "Request from another website."}, status_code=403)
        response: Response = await call_next(request)
        if request.url.path.startswith("/api/"):
            admin.add_remaining(request, response)
        return response

    @app.exception_handler(AdminRequired)
    async def admin_required(request: Request, error: AdminRequired) -> JSONResponse:
        return JSONResponse(
            {"detail": "This change needs the admin PIN.", "code": "admin_required"},
            status_code=403,
        )

    @app.exception_handler(WrongPin)
    async def wrong_pin(request: Request, error: WrongPin) -> JSONResponse:
        return JSONResponse({"detail": "Wrong PIN. Try again."}, status_code=403)

    @app.exception_handler(GcodeError)
    @app.exception_handler(MachineValueError)
    @app.exception_handler(JobError)
    async def wrong_input(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.exception_handler(_Gone)
    async def gone(request: Request, error: Exception) -> Response:
        return Response(status_code=499)  # nobody reads it

    @app.exception_handler(UsbError)
    @app.exception_handler(CommandRejected)
    async def rejected(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(ConnectionLost)
    @app.exception_handler(TimeoutError)
    @app.exception_handler(OSError)
    async def lost(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse(
            {"detail": str(error) or "The machine did not answer."}, status_code=503
        )

    app.include_router(_routes(core))
    app.include_router(admin.router)
    if frontend:
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    return app
