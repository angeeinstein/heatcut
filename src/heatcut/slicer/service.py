"""Runs the slicer in a process of its own.

Slicing keeps a processor busy for seconds, and a damaged STEP file can crash OpenCascade.
Neither may disturb the process that watches over the hot wire.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import multiprocessing
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import TypeVar

from heatcut.config import MachineConfig
from heatcut.jobs import JobError
from heatcut.slicer.models import (
    Arranged,
    ArrangeRequest,
    Drawing,
    SliceRequest,
    SliceResult,
    StepFile,
    StepLook,
)

log = logging.getLogger(__name__)

TIMEOUT_S = 120.0


class NotNeeded(Exception):
    """Nobody waits for this result any more, so it was not worked out."""


T = TypeVar("T")


def _start_worker() -> None:
    import os
    import signal

    # The application ends the worker; Ctrl-C in a terminal reaches both.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    with contextlib.suppress(AttributeError, OSError):
        os.nice(10)


def _look(path: Path) -> StepLook:
    from heatcut.slicer.engine import look_at_step

    return look_at_step(path)


def _inspect(path: Path) -> StepFile:
    from heatcut.slicer.engine import inspect_step

    return inspect_step(path)


def _slice(request: SliceRequest, config: MachineConfig, files: Path) -> SliceResult:
    from heatcut.slicer.engine import slice_part

    return slice_part(request, config, files)


def _arrange(asked: ArrangeRequest, config: MachineConfig, files: Path) -> Arranged:
    from heatcut.slicer.engine import arrange_parts

    return arrange_parts(asked, config, files)


def _read_drawing(path: Path, name: str) -> Drawing:
    from heatcut.slicer.engine import read_drawing

    return read_drawing(path, name)


class SlicerService:
    """`files` is the folder with the uploaded STEP files, named as in `StepPart.file`."""

    def __init__(self, files: Path, timeout: float = TIMEOUT_S) -> None:
        self._files = files
        self._timeout = timeout
        self._pool: ProcessPoolExecutor | None = None
        self._lock = asyncio.Lock()

    async def _run(
        self, function: Callable[..., T], *args: object, needed: Callable[[], bool] = lambda: True
    ) -> T:
        # One at a time, so that the time limit counts only the work itself.
        async with self._lock:
            if not needed():
                raise NotNeeded
            if self._pool is None:
                self._pool = ProcessPoolExecutor(
                    max_workers=1,
                    mp_context=multiprocessing.get_context("spawn"),
                    initializer=_start_worker,
                )
            future = self._pool.submit(function, *args)
            try:
                async with asyncio.timeout(self._timeout):
                    return await asyncio.shield(asyncio.wrap_future(future))
            except TimeoutError:
                self._kill()
                raise JobError(
                    f"This part is too complex: no result after {self._timeout:.0f} s."
                ) from None
            except BrokenProcessPool:
                self._kill()
                log.warning("the slicer process ended unexpectedly")
                raise JobError("The slicer crashed on this file. Try exporting it again.") from None

            except (JobError, asyncio.CancelledError):
                raise
            except Exception as error:
                log.exception("the slicer failed")
                raise JobError("The slicer could not work with this shape.") from error

    async def look_at_step(self, file: str) -> StepLook:
        """Raises `JobError` with a message for the user."""
        return await self._run(_look, self._files / file)

    async def inspect_step(self, file: str) -> StepFile:
        """Raises `JobError` with a message for the user."""
        return await self._run(_inspect, self._files / file)

    async def slice(
        self,
        request: SliceRequest,
        config: MachineConfig,
        needed: Callable[[], bool] = lambda: True,
    ) -> SliceResult:
        """Raises `JobError` with a message for the user.

        `needed` is asked when it is this request's turn. If not, it raises `NotNeeded`.
        """
        return await self._run(_slice, request, config, self._files, needed=needed)

    async def arrange(self, asked: ArrangeRequest, config: MachineConfig) -> Arranged:
        """Find places for the parts that need little foam."""
        return await self._run(_arrange, asked, config, self._files)

    async def read_drawing(self, path: Path, name: str) -> Drawing:
        """Read a DXF or SVG file. `name` is what the user calls it."""
        return await self._run(_read_drawing, path, name)

    def _kill(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            for process in list((pool._processes or {}).values()):
                process.kill()
            pool.shutdown(wait=False, cancel_futures=True)

    def close(self) -> None:
        self._kill()
