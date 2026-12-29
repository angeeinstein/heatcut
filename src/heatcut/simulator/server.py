"""Runs the simulated machine in real time and connects it to the network."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator

from heatcut.simulator.controller import Controller
from heatcut.simulator.cutting import DEFAULT_MATERIAL, FoamBlock, Target

log = logging.getLogger(__name__)

TICK = 0.02
MAX_TIME_FACTOR = 100.0
_TRACE_TIME = 0.1
"""Machine time in s between two checks for a new trace point."""
_TRACE_DISTANCE = 0.5
_MAX_TRACE = 50_000
_MAX_UNSENT = 1_000_000

TracePoint = tuple[float, float, float, float]


class SimulatorServer:
    def __init__(self, controller: Controller) -> None:
        self.controller = controller
        self.time_factor = 1.0
        self.link_blocked = False
        self.trace: list[TracePoint | None] = []
        """True wire positions while hot. None marks a gap between two cuts."""
        self.trace_id = 0
        self._writer: asyncio.StreamWriter | None = None

    @property
    def client_connected(self) -> bool:
        return self._writer is not None

    @contextlib.asynccontextmanager
    async def running(self, host: str, port: int) -> AsyncIterator[int]:
        """Serve while the block runs. Gives the port, useful if 0 was asked for."""
        server = await asyncio.start_server(self._client, host, port)
        actual: int = server.sockets[0].getsockname()[1]
        log.info("machine connection on %s:%d", host, actual)
        clock = asyncio.create_task(self._clock())
        try:
            yield actual
        finally:
            clock.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await clock
            server.close()
            self._drop_client()

    def block_link(self, blocked: bool) -> None:
        """Simulate an unplugged network cable."""
        self.link_blocked = blocked
        if blocked:
            self._drop_client()

    def place_foam(
        self,
        block: FoamBlock | None,
        material: str = DEFAULT_MATERIAL,
        target: Target | None = None,
    ) -> None:
        """What a person does before a cut: clear the table, new foam, new wire if needed."""
        self.controller.cutting.place(block, material, target)
        self.controller.mechanics.renew_overstretched_wire()
        self.clear_trace()

    def clear_trace(self) -> None:
        self.trace = []
        self.trace_id += 1

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.link_blocked:
            writer.close()
            return
        if self._writer:
            writer.write(b"[MSG:Err: controller already in use]\n")
            writer.close()
            return
        self._writer = writer
        log.info("client connected")
        self.controller.client_connected()
        try:
            self._flush()
            while data := await reader.read(4096):
                if self._writer is not writer:
                    break
                self.controller.receive(data)
                self._flush()
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            if self._writer is writer:
                self._drop_client()

    def _drop_client(self) -> None:
        if self._writer:
            self._writer.close()
            self._writer = None
            self.controller.client_disconnected()
            log.info("client disconnected")

    def _flush(self) -> None:
        output = self.controller.take_output()
        if self._writer and output:
            self._writer.write("".join(f"{line}\n" for line in output).encode("ascii", "replace"))
            if self._writer.transport.get_write_buffer_size() > _MAX_UNSENT:
                self._drop_client()

    async def _clock(self) -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(TICK)
            now = time.monotonic()
            # After a long stall, for example a suspended computer, do not jump ahead.
            elapsed = min(now - last, 0.25)
            self._advance(elapsed * self.time_factor, now - last)
            last = now
            self._flush()

    def _advance(self, duration: float, link_time: float) -> None:
        while duration > 0:
            step = min(duration, _TRACE_TIME)
            self.controller.advance(step, link_time)
            link_time = 0.0
            duration -= step
            self._record()

    def _record(self) -> None:
        last = self.trace[-1] if self.trace else None
        if self.controller.heater_power <= 0:
            if last is not None:
                self.trace.append(None)
            return
        p = self.controller.mechanics.position
        point = (p.left_x, p.left_z, p.right_x, p.right_z)
        moved = (
            last is None
            or max(abs(a - b) for a, b in zip(point, last, strict=True)) >= _TRACE_DISTANCE
        )
        if moved and len(self.trace) < _MAX_TRACE:
            self.trace.append(point)
