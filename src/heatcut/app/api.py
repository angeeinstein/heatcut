"""Web API: commands over HTTP, live state over one WebSocket."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator, Awaitable
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from heatcut.app.controller import POLL_INTERVAL_S
from heatcut.app.core import Core
from heatcut.app.settings import Connection
from heatcut.axes import Axis, AxisPosition
from heatcut.backend import BackendError, CommandRejected, ConnectionLost
from heatcut.config import iter_params
from heatcut.jobs import Job, JobError, JobSpec, max_wire_power, plan_job
from heatcut.limits import wire_extension

SEND_TIMEOUT_S = 2.0


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class JogRequest(_Model):
    distance: dict[Axis, Annotated[float, Field(ge=-5000, le=5000)]]
    """mm for a step; only the direction counts while a button is held."""
    speed: Annotated[float, Field(gt=0, le=1000)]


class HeaterRequest(_Model):
    power: Annotated[float, Field(ge=0, le=10000)]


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
    return {
        "type": "state",
        "machine": machine,
        "offline_reason": None if status else controller.offline_reason,
        "target": core.settings.current.connection.target,
        "update": core.updater.status().model_dump() if core.updater.available else None,
        "events": [
            {"id": e.id, "time": e.time, "level": e.level, "text": e.text}
            for e in controller.events
        ],
    }


def _job_message(job: Job) -> dict[str, Any]:
    return {
        "spec": job.spec.model_dump(),
        "left_face": job.left_face,
        "right_face": job.right_face,
        "holders": [_position(job.start), *(_position(cut.target) for cut in job.cuts)],
        "cutting_time": job.cutting_time,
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

    @router.put("/connection")
    async def set_connection(connection: Connection) -> Response:
        return await done(core.set_connection(connection))

    @router.post("/update")
    async def update() -> Response:
        return await done(core.request_update())

    @router.get("/machine")
    async def machine() -> dict[str, Any]:
        config = controller.config
        return {
            "name": config.name,
            "max_wire_power": max_wire_power(config),
            "params": {path: param.model_dump() for path, param in iter_params(config)},
        }

    @router.get("/job")
    async def current_job() -> dict[str, Any] | None:
        """The job that was started last, so that a newly opened screen can show it."""
        return _job_message(controller.job) if controller.job else None

    @router.post("/job/preview")
    async def preview(spec: JobSpec) -> dict[str, Any]:
        return _job_message(plan_job(spec, controller.config))

    @router.post("/job/start")
    async def start(spec: JobSpec) -> Response:
        return await done(controller.start_job(plan_job(spec, controller.config)))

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
                    elif message.get("type") == "release_jog":
                        await controller.release_jog(client)
                except ValidationError:
                    await send({"type": "error", "text": "The jog command was not understood."})
                except (BackendError, OSError, TimeoutError) as error:
                    await send({"type": "error", "text": str(error)})

        tasks = [asyncio.create_task(push()), asyncio.create_task(receive())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            for result in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(result, Exception) and not isinstance(
                    result, (WebSocketDisconnect, RuntimeError, TimeoutError, ValueError)
                ):
                    raise result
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

    @app.middleware("http")
    async def check_origin(request: Request, call_next: Any) -> Response:
        headers = request.headers
        if request.method not in ("GET", "HEAD") and not _same_origin(
            headers.get("origin"), headers.get("host")
        ):
            return JSONResponse({"detail": "Request from another website."}, status_code=403)
        response: Response = await call_next(request)
        return response

    @app.exception_handler(JobError)
    async def job_error(request: Request, error: JobError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.exception_handler(CommandRejected)
    async def rejected(request: Request, error: CommandRejected) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(ConnectionLost)
    @app.exception_handler(TimeoutError)
    @app.exception_handler(OSError)
    async def lost(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse(
            {"detail": str(error) or "The machine did not answer."}, status_code=503
        )

    app.include_router(_routes(core))
    if frontend:
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    return app
