"""The slicer as plain functions. They can take seconds; the application uses `service`."""

from __future__ import annotations

import math
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import numpy as np

from heatcut.config import MachineConfig
from heatcut.jobs import JobError
from heatcut.slicer.contours import RingPair
from heatcut.slicer.ends import plan_ends
from heatcut.slicer.models import (
    Body,
    Direction,
    Mesh,
    PanelInfo,
    SliceRequest,
    SliceResult,
    StepFile,
    StepPart,
    Vector,
    WingPanel,
)
from heatcut.slicer.plan import plan, smallest_block
from heatcut.slicer.ruled import (
    NotCuttable,
    Panel,
    candidate_axes,
    find_panels,
    silhouette,
    turned,
)
from heatcut.slicer.shapes import parametric
from heatcut.slicer.step import Solid, read_step

MAX_BODIES = 50
MAX_BLOCKS = 60


@lru_cache(maxsize=4)
def _solids(path: Path, changed: int) -> list[Solid]:
    return read_step(path)


def _open(path: Path) -> list[Solid]:
    try:
        return _solids(path, path.stat().st_mtime_ns)
    except FileNotFoundError:
        raise JobError("The STEP file of this project is missing. Upload it again.") from None


@lru_cache(maxsize=64)
def _step_panels(path: Path, changed: int, part: StepPart) -> list[Panel]:
    solids = _open(path)
    if part.body >= len(solids):
        raise JobError("This body is not in the STEP file.")
    solid = solids[part.body]
    axes = [part.wire_axis] if part.wire_axis else candidate_axes(solid)
    if part.wire_axis and np.linalg.norm(part.wire_axis) < 1e-6:
        raise JobError("The wire needs a direction.")
    if part.silhouette:
        return [silhouette(solid, axes[0], part.roll, part.swap_ends)]
    best: list[Panel] = []
    best_rank = _WORST
    reason = ""
    for order, axis in enumerate(axes):
        try:
            panels = find_panels(
                solid, axis, part.roll, part.swap_ends, part.panels, part.tolerance
            )
        except NotCuttable as error:
            reason = reason or str(error)
            continue
        rank = _rank(panels, order)
        if not best or rank < best_rank:
            best, best_rank = panels, rank
    if not best:
        raise JobError(f"A straight wire cannot cut this part. {reason}")
    return best


Rank = tuple[int, int, int, float, float]
_WORST: Rank = (1000, 0, 0, 0, 0)


def _rank(panels: list[Panel], order: int) -> Rank:
    """Fewer panels first, then fewer slanted ends, then the side with more shape to it, which is
    rarely a plain box. With slanted ends, the directions of the file come first."""
    points = sum(len(ring.left) for ring in panels[0].rings)
    slants = _slants(panels)
    first = order if slants else 0
    return len(panels), slants, first, -float(points > 8), -sum(p.width for p in panels)


def _slants(panels: list[Panel]) -> int:
    return sum(p.left_slant is not None for p in panels) + sum(
        p.right_slant is not None for p in panels
    )


def split(request: SliceRequest, panels: list[Panel], config: MachineConfig) -> list[Panel]:
    """Shorten panels until a block for each can be cut from the foam and by the wire."""
    result: list[Panel] = []
    for number, panel in enumerate(panels):
        most = config.wire.cutting_length.value
        if foam := request.foam:
            whole = request.model_copy(update={"panel": number, "block": None})
            needed = smallest_block(whole, panel, config).length
            long, short = max(foam.length, foam.width), min(foam.length, foam.width)
            most = min(most, long if needed <= short or needed > long else short)
        count = math.ceil(panel.width / most - 1e-6)
        if len(result) + count > MAX_BLOCKS:
            raise JobError(f"This part would need more than {MAX_BLOCKS} blocks.")
        width = panel.width / count
        for i in range(count):
            piece = Panel(
                panel.start + i * width,
                width,
                [RingPair(r.at(i / count), r.at((i + 1) / count), r.hole) for r in panel.rings],
                panel.deviation,
                panel.left_slant if i == 0 else None,
                panel.right_slant if i == count - 1 else None,
            )
            if count > 1 and _slant_too_long(piece):
                raise JobError(
                    "A slanted end is longer than one block. Larger foam, or no limit on the "
                    "foam, helps."
                )
            result.append(piece if count > 1 else replace(panel))
    return result


def _slant_too_long(panel: Panel) -> bool:
    """Whether an end reaches past the other end of the block."""
    for slant, side in ((panel.left_slant, -1), (panel.right_slant, 1)):
        for ring in panel.rings if slant else ():
            assert slant
            y = slant.y(np.vstack([ring.left, ring.right])) - panel.start
            if (y.max() > panel.width) if side < 0 else (y.min() < 0):
                return True
    return False


def inspect_step(path: Path) -> StepFile:
    """Bodies of a file, and how each can be cut."""
    solids = _open(path)
    if len(solids) > MAX_BODIES:
        raise JobError(f"This file has {len(solids)} bodies. Up to {MAX_BODIES} are possible.")
    return StepFile(bodies=tuple(_inspect(solid) for solid in solids))


def _inspect(solid: Solid) -> Body:
    found: list[tuple[Rank, Direction]] = []
    for order, axis in enumerate(candidate_axes(solid)):
        points, _ = turned(solid, axis, 0, False)
        size: Vector = (
            float(np.ptp(points[:, 0])),
            float(np.ptp(points[:, 1])),
            float(np.ptp(points[:, 2])),
        )
        try:
            panels = find_panels(solid, axis)
        except NotCuttable as error:
            direction = Direction(
                wire_axis=axis, cuttable=False, panels=(), size=size, reason=str(error)
            )
            found.append((_WORST, direction))
            continue
        info = tuple(
            PanelInfo(width=p.width, starts_at=p.start, deviation=p.deviation) for p in panels
        )
        found.append(
            (_rank(panels, order), Direction(wire_axis=axis, cuttable=True, panels=info, size=size))
        )
    found.sort(key=lambda item: item[0])
    spread = np.ptp(solid.points, axis=0)
    return Body(
        name=solid.name[:80],
        size=(float(spread[0]), float(spread[1]), float(spread[2])),
        mesh=Mesh(
            positions=tuple(np.round(solid.preview_points, 2).ravel().tolist()),
            indices=tuple(solid.preview_triangles.ravel().tolist()),
        ),
        directions=tuple(direction for _, direction in found),
    )


def slice_part(request: SliceRequest, config: MachineConfig, files: Path) -> SliceResult:
    """Raises `JobError` if there is nothing to show; otherwise problems are in the checks."""
    shape = request.shape
    if isinstance(shape, StepPart):
        path = files / shape.file
        _open(path)
        panels = _step_panels(path, path.stat().st_mtime_ns, shape)
    else:
        width = shape.span if isinstance(shape, WingPanel) else None
        if width is None:
            if request.block is None:
                raise JobError("Enter the width of the block. This shape has none of its own.")
            width = request.block.width
        panels = [Panel(0, width, parametric(shape), 0)]
    if isinstance(shape, StepPart | WingPanel):
        panels = split(request, panels, config)
    if request.panel >= len(panels):
        raise JobError(f"This part has only {len(panels)} panels.")
    if request.cut == "ends":
        return plan_ends(request, panels, config)
    return plan(request, panels, config)
