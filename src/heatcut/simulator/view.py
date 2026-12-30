"""The simulator's own page: true machine state, fault switches and time factor.

It has no machine controls on purpose. Those belong to HeatCut and use the machine connection.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from heatcut.axes import Axis, AxisPosition
from heatcut.simulator.cutting import DEFAULT_MATERIAL, FoamBlock, Target
from heatcut.simulator.foam_view import describe
from heatcut.simulator.server import MAX_TIME_FACTOR, SimulatorServer

_UPDATE_INTERVAL = 0.05
_FOAM_WAIT = 1.0
"""Longest time in s that HeatCut's view waits for the newest foam. Then it gets the last one."""
_STATIC = Path(__file__).with_name("static")


class TimeFactor(BaseModel):
    value: float = Field(gt=0, le=MAX_TIME_FACTOR)


class SetTimeFactor(TimeFactor):
    action: Literal["time_factor"]


class SetSwitch(BaseModel):
    action: Literal["switch"]
    axis: Axis
    stuck: bool | None
    """The value the switch is stuck at, or None for a working switch."""


class LoseSteps(BaseModel):
    action: Literal["lose_steps"]
    axis: Axis
    distance: float = Field(ge=-100, le=100, allow_inf_nan=False)


class SetFlag(BaseModel):
    action: Literal["wire_broken", "emergency_stop", "link_blocked"]
    value: bool


class SetKerf(BaseModel):
    action: Literal["kerf"]
    value: float | None = Field(gt=0, le=50, allow_inf_nan=False)
    """Slot width in mm for ideal cutting, or None for the wire physics."""


class ClearTrace(BaseModel):
    action: Literal["clear_trace"]


Action = Annotated[
    SetTimeFactor | SetSwitch | LoseSteps | SetFlag | SetKerf | ClearTrace,
    Field(discriminator="action"),
]


class PlaceFoam(FoamBlock):
    material: str = DEFAULT_MATERIAL
    """Unknown names use the default foam."""
    target: Target | None = None
    """Wanted outline on both foam faces, only for the comparison on the page."""


_ACTION: TypeAdapter[Action] = TypeAdapter(Action)


def _coordinates(position: AxisPosition) -> list[float]:
    return [round(position[axis], 4) for axis in Axis]


def geometry(server: SimulatorServer) -> dict[str, Any]:
    config = server.controller.config
    return {
        "span": config.wire.span.value,
        "cutting_length": config.wire.cutting_length.value,
        "x": [config.horizontal.min_position.value, config.horizontal.max_position.value],
        "z": [config.vertical.min_position.value, config.vertical.max_position.value],
        "max_power": config.heater.max_power.value,
        "max_extension": config.wire.max_extension.value,
        "max_time_factor": MAX_TIME_FACTOR,
        "materials": {
            key: foam.name for key, foam in server.controller.cutting.materials.materials.items()
        },
    }


def snapshot(server: SimulatorServer) -> dict[str, Any]:
    controller, mechanics = server.controller, server.controller.mechanics
    voltage, current = controller.heater_measurement()
    job = controller.job_progress
    cutting = controller.cutting
    return {
        "time": round(controller.time, 2),
        "time_factor": server.time_factor,
        "state": controller.state.name.lower(),
        "alarm": int(controller.alarm) if controller.state.name == "ALARM" else None,
        "true": _coordinates(mechanics.position),
        "reported": _coordinates(controller.position),
        "homed": len(controller.homed) == len(Axis),
        "switches": {axis: mechanics.switch_triggered(axis) for axis in Axis},
        "stuck": {axis: mechanics.stuck_switches.get(axis) for axis in Axis},
        "power": controller.heater_power,
        "voltage": round(voltage, 2),
        "current": round(current, 3),
        "extension": round(mechanics.wire_extension, 2),
        "wire_broken": mechanics.wire_broken,
        "emergency_stop": controller.emergency_button,
        "link_blocked": server.link_blocked,
        "client_connected": server.client_connected,
        "job": job and {"line": job[0], "lines": job[1], "name": job[2]},
        "job_id": controller.job_count,
        "trace_id": server.trace_id,
        "wire_temperature": round(cutting.wire_temperature),
        "bow": [round(part, 3) for part in cutting.bow],
        "slots": [round(kerf, 3) for kerf in cutting.local_kerfs],
        "kerf": cutting.kerf,
        "material": cutting.material,
        "pushed_cold": cutting.pushed_cold,
        "foam_changes": cutting.changes,
    }


def apply(server: SimulatorServer, action: Action) -> None:
    mechanics = server.controller.mechanics
    if isinstance(action, SetTimeFactor):
        server.time_factor = action.value
    elif isinstance(action, SetSwitch):
        if action.stuck is None:
            mechanics.stuck_switches.pop(action.axis, None)
        else:
            mechanics.stuck_switches[action.axis] = action.stuck
    elif isinstance(action, LoseSteps):
        mechanics.lose_steps(action.axis, action.distance)
    elif isinstance(action, ClearTrace):
        server.clear_trace()
    elif isinstance(action, SetKerf):
        server.controller.cutting.kerf = action.value
    elif action.action == "wire_broken":
        mechanics.wire_broken = action.value
        mechanics.overstretched = False
    elif action.action == "emergency_stop":
        server.controller.press_emergency_stop(action.value)
    else:
        server.block_link(action.value)


class _FoamView:
    """Describes the foam in a thread.

    With much foam cut this takes long, and the event loop must go on answering HeatCut:
    without an answer within `heater.link_timeout` the cut is stopped.
    """

    def __init__(self, server: SimulatorServer) -> None:
        self._server = server
        self._work: asyncio.Task[None] | None = None
        self.latest: tuple[int, dict[str, Any]] | None = None
        """What was described last, with its number of changes."""

    @property
    def current(self) -> bool:
        return self.latest is not None and self.latest[0] == self._server.controller.cutting.changes

    async def update(self) -> None:
        """Describe the foam as it is now, or wait for the description that is in work."""
        if self._work is None or self._work.done():
            if self.current:
                return
            self._work = asyncio.create_task(self._describe())
        await asyncio.shield(self._work)

    async def _describe(self) -> None:
        foam = self._server.controller.cutting.snapshot()
        self.latest = foam.changes, await asyncio.to_thread(describe, foam)


def create_app(server: SimulatorServer) -> FastAPI:
    app = FastAPI(title="HeatCut simulator", docs_url=None, redoc_url=None)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/geometry")
    async def get_geometry() -> dict[str, Any]:
        return geometry(server)

    @app.get("/api/job-path")
    async def job_path() -> dict[str, Any]:
        controller = server.controller
        moves = controller.last_job_moves
        points = [_coordinates(moves[0].start)] if moves else []
        points += [_coordinates(move.end) for move in moves]
        return {"job_id": controller.job_count, "points": points}

    @app.get("/api/foam")
    async def get_foam() -> dict[str, Any]:
        return await asyncio.to_thread(describe, server.controller.cutting.snapshot())

    foam_view = _FoamView(server)

    @app.get("/api/live")
    async def live(known: int = -1) -> dict[str, Any]:
        """For HeatCut's own view. `foam` is left out if there is nothing newer than `known`.

        `changes` belongs to the foam in the answer, which may be a little behind the wire.
        """
        if server.controller.cutting.changes != known:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(_FOAM_WAIT):
                    await foam_view.update()
        changes, foam = known, None
        if foam_view.latest and foam_view.latest[0] != known:
            changes, foam = foam_view.latest
        return {"time_factor": server.time_factor, "changes": changes, "foam": foam}

    @app.put("/api/time-factor", status_code=204)
    async def put_time_factor(factor: TimeFactor) -> None:
        server.time_factor = factor.value

    @app.put("/api/foam", status_code=204)
    async def put_foam(foam: PlaceFoam) -> None:
        block = FoamBlock(x=foam.x, length=foam.length, height=foam.height, width=foam.width)
        server.place_foam(block, foam.material, foam.target)

    @app.delete("/api/foam", status_code=204)
    async def delete_foam() -> None:
        server.place_foam(None)

    @app.websocket("/ws")
    async def socket(websocket: WebSocket) -> None:
        await websocket.accept()
        sender = asyncio.create_task(_send_updates(websocket, server))
        try:
            while True:
                try:
                    apply(server, _ACTION.validate_json(await websocket.receive_text()))
                except ValidationError as error:
                    await websocket.send_json({"error": error.errors()[0]["msg"]})
        except WebSocketDisconnect:
            pass
        finally:
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                await sender

    app.mount("/", StaticFiles(directory=_STATIC, html=True))
    return app


async def _send_updates(websocket: WebSocket, server: SimulatorServer) -> None:
    sent, trace_id = 0, -1
    while True:
        message = snapshot(server)
        if trace_id != server.trace_id:
            sent, trace_id = 0, server.trace_id
        message["trace_from"] = sent
        message["trace"] = server.trace[sent : sent + 5000]
        sent += len(message["trace"])
        await websocket.send_json(message)
        await asyncio.sleep(_UPDATE_INTERVAL)
