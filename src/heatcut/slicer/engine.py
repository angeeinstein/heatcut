"""The slicer as plain functions. They can take seconds; the application uses `service`."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np

from heatcut.config import MachineConfig
from heatcut.jobs import JobError
from heatcut.slicer.arrange import arrange
from heatcut.slicer.foam_test import plan_foam_test
from heatcut.slicer.models import (
    ArrangeRequest,
    BlockPart,
    Body,
    Direction,
    Drawing,
    FoamTest,
    Mesh,
    PanelInfo,
    SliceRequest,
    SliceResult,
    SliceShape,
    StepFile,
    StepPart,
    Vector,
    WingPanel,
)
from heatcut.slicer.parts import PlacedPart, is_flat, put_together, turned_panel
from heatcut.slicer.plan import plan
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
    reason = ""
    for axis in axes:
        try:
            panels = find_panels(
                solid, axis, part.roll, part.swap_ends, part.panels, part.tolerance
            )
        except NotCuttable as error:
            reason = reason or str(error)
            continue
        if not best or _rank(panels) < _rank(best):
            best = panels
    if not best:
        raise JobError(f"A straight wire cannot cut this part. {reason}")
    return best


def _rank(panels: list[Panel]) -> tuple[int, float, float]:
    """Fewer panels first, then the side with more shape to it, which is rarely a plain box."""
    points = sum(len(ring.left) for ring in panels[0].rings)
    return len(panels), -float(points > 8), -sum(p.width for p in panels)


def inspect_step(path: Path) -> StepFile:
    """Bodies of a file, and how each can be cut."""
    solids = _open(path)
    if len(solids) > MAX_BODIES:
        raise JobError(f"This file has {len(solids)} bodies. Up to {MAX_BODIES} are possible.")
    return StepFile(bodies=tuple(_inspect(solid) for solid in solids))


def _inspect(solid: Solid) -> Body:
    found: list[tuple[tuple[int, float, float], Direction]] = []
    for axis in candidate_axes(solid):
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
            found.append(((1000, 0, 0), direction))
            continue
        info = tuple(
            PanelInfo(width=p.width, starts_at=p.start, deviation=p.deviation) for p in panels
        )
        found.append(
            (_rank(panels), Direction(wire_axis=axis, cuttable=True, panels=info, size=size))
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


def _panels(shape: SliceShape, files: Path, width: float | None) -> list[Panel]:
    """`width` is for flat shapes, which have none of their own."""
    if isinstance(shape, FoamTest):
        raise JobError("The test cut for a foam needs a block of its own.")
    if isinstance(shape, StepPart):
        path = files / shape.file
        _open(path)
        return _step_panels(path, path.stat().st_mtime_ns, shape)
    if isinstance(shape, WingPanel):
        return [Panel(0, shape.span, parametric(shape), 0)]
    if width is None:
        raise JobError("Enter the width of the block. This shape has none of its own.")
    return [Panel(0, width, parametric(shape), 0)]


def _placed(part: BlockPart, files: Path, width: float | None) -> PlacedPart:
    panels = _panels(part.shape, files, width)
    if part.panel >= len(panels):
        raise JobError(f"This part has only {len(panels)} panels.")
    return PlacedPart(turned_panel(panels[part.panel], part.placement), part.placement, panels)


def _all_parts(request: SliceRequest, files: Path) -> tuple[list[PlacedPart], float]:
    """All parts and the width of the block."""
    width = request.block.width if request.block else None
    if width is None:
        # As wide as the widest part that has a width of its own.
        own = [_placed(p, files, None) for p in request.parts if not is_flat(p.shape)]
        width = max((p.panel.width for p in own), default=None)
    parts = [_placed(p, files, width) for p in request.parts]
    assert width is not None  # a flat shape without one was refused
    return parts, width


def slice_part(request: SliceRequest, config: MachineConfig, files: Path) -> SliceResult:
    """Raises `JobError` if there is nothing to show; otherwise problems are in the checks."""
    if isinstance(request.shape, FoamTest) and not request.others:
        if request.block is None:
            raise JobError("Enter the size of the block.")
        return plan_foam_test(request, request.shape, config)
    parts, width = _all_parts(request, files)
    if len(parts) == 1:
        (part,) = parts
        panels = list(part.panels)
        panels[request.panel] = part.panel
        return plan(request, panels, config)
    return plan(request, parts[0].panels, config, put_together(parts, width, request.cutting.kerf))


def arrange_parts(asked: ArrangeRequest, config: MachineConfig, files: Path) -> SliceRequest:
    """The same request with new places for the parts and a block that fits.

    The block also gets as wide as its widest part.
    """
    parts, width = _all_parts(asked.request, files)
    widest = max(part.panel.width for part in parts)
    if asked.request.block and widest > width + 1e-6:
        block = asked.request.block.model_copy(update={"width": widest})
        asked = asked.model_copy(
            update={"request": asked.request.model_copy(update={"block": block})}
        )
        parts, width = _all_parts(asked.request, files)
    flat = [is_flat(part.shape) for part in asked.request.parts]
    return arrange(asked, parts, flat, width, config)


def read_drawing(path: Path, name: str) -> Drawing:
    from heatcut.slicer import drawing

    return drawing.read_drawing(path, name)
