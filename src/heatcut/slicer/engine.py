"""The slicer as plain functions. They can take seconds; the application uses `service`."""

from __future__ import annotations

import math
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import numpy as np

from heatcut.config import MachineConfig
from heatcut.jobs import JobError
from heatcut.slicer.arrange import NoRoom, arrange
from heatcut.slicer.contours import Array, Indices, RingPair
from heatcut.slicer.ends import plan_ends
from heatcut.slicer.foam_test import plan_foam_test
from heatcut.slicer.models import (
    MAX_PARTS,
    Arranged,
    ArrangeRequest,
    BlockPart,
    Body,
    Direction,
    Drawing,
    FoamTest,
    Mesh,
    PanelInfo,
    Placement,
    SliceRequest,
    SliceResult,
    SliceShape,
    StepFile,
    StepLook,
    StepPart,
    Vector,
    WingPanel,
)
from heatcut.slicer.parts import PlacedPart, is_flat, put_together, turned_panel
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
from heatcut.slicer.step import Solid, look, read_step

MAX_BODIES = 50
MAX_BLOCKS = 60


@lru_cache(maxsize=4)
def _solids(path: Path, changed: int) -> list[Solid]:
    return read_step(path)


def _changed(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        raise JobError("The STEP file of this project is missing. Upload it again.") from None


@lru_cache(maxsize=4 * MAX_PARTS)
def _axes(path: Path, changed: int, body: int) -> list[Vector]:
    solids = _solids(path, changed)
    if body >= len(solids):
        raise JobError("This body is not in the STEP file.")
    return candidate_axes(solids[body])


# Finding panels takes about a second. A file is looked at in all directions when it is opened, and
# the best of them is needed again right after that.
@lru_cache(maxsize=8 * MAX_PARTS)
def _found(
    path: Path,
    changed: int,
    body: int,
    axis: Vector,
    roll: float,
    swap: bool,
    most: int,
    off: float,
) -> list[Panel] | str:
    """The panels, or why a straight wire cannot cut them."""
    try:
        return find_panels(_solids(path, changed)[body], axis, roll, swap, most, off)
    except NotCuttable as error:
        return str(error)


# More than one block can hold, or the files of a full block are read again for every answer.
@lru_cache(maxsize=4 * MAX_PARTS)
def _step_panels(path: Path, changed: int, part: StepPart) -> list[Panel]:
    usual = _axes(path, changed, part.body)
    axes = [part.wire_axis] if part.wire_axis else usual
    if part.wire_axis and np.linalg.norm(part.wire_axis) < 1e-6:
        raise JobError("The wire needs a direction.")
    if part.silhouette:
        solid = _solids(path, changed)[part.body]
        return [silhouette(solid, axes[0], part.roll, part.swap_ends)]
    best: list[Panel] = []
    best_rank = _WORST
    reason = ""
    for order, axis in enumerate(axes):
        panels = _found(
            path, changed, part.body, axis, part.roll, part.swap_ends, part.panels, part.tolerance
        )
        if isinstance(panels, str):
            reason = reason or panels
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


def split(
    request: SliceRequest, placement: Placement, panels: list[Panel], config: MachineConfig
) -> list[Panel]:
    """Shorten panels until a block for each can be cut from the foam and by the wire."""
    result: list[Panel] = []
    for panel in panels:
        most = config.wire.cutting_length.value
        if foam := request.foam:
            whole = request.model_copy(update={"block": None})
            needed = smallest_block(whole, turned_panel(panel, placement), config).length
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


def look_at_step(path: Path) -> StepLook:
    """Only the shape of the bodies, to show something while the rest is worked out."""
    _changed(path)
    bodies = look(path)
    _check_number(len(bodies))
    return StepLook(bodies=tuple(_preview(*body) for body in bodies))


def _check_number(bodies: int) -> None:
    if bodies > MAX_BODIES:
        raise JobError(f"This file has {bodies} bodies. Up to {MAX_BODIES} are possible.")


def _preview(points: Array, triangles: Indices) -> Mesh:
    return Mesh(
        positions=tuple(np.round(points, 2).ravel().tolist()),
        indices=tuple(triangles.ravel().tolist()),
    )


def inspect_step(path: Path) -> StepFile:
    """Bodies of a file, and how each can be cut."""
    changed = _changed(path)
    solids = _solids(path, changed)
    _check_number(len(solids))
    bodies = (_inspect(path, changed, i, solid) for i, solid in enumerate(solids))
    return StepFile(bodies=tuple(bodies))


def _inspect(path: Path, changed: int, body: int, solid: Solid) -> Body:
    usual = StepPart(file=path.name, body=body)
    found: list[tuple[Rank, Direction]] = []
    for order, axis in enumerate(_axes(path, changed, body)):
        points, _ = turned(solid, axis, 0, False)
        size: Vector = (
            float(np.ptp(points[:, 0])),
            float(np.ptp(points[:, 1])),
            float(np.ptp(points[:, 2])),
        )
        panels = _found(
            path, changed, body, axis, usual.roll, usual.swap_ends, usual.panels, usual.tolerance
        )
        if isinstance(panels, str):
            direction = Direction(
                wire_axis=axis, cuttable=False, panels=(), size=size, reason=panels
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
        mesh=_preview(solid.preview_points, solid.preview_triangles),
        directions=tuple(direction for _, direction in found),
    )


def _panels(shape: SliceShape, files: Path, width: float | None) -> list[Panel]:
    """`width` is for flat shapes, which have none of their own."""
    if isinstance(shape, FoamTest):
        raise JobError("The test cut for a foam needs a block of its own.")
    if isinstance(shape, StepPart):
        path = files / shape.file
        return _step_panels(path, _changed(path), shape)
    if isinstance(shape, WingPanel):
        return [Panel(0, shape.span, parametric(shape), 0)]
    if width is None:
        raise JobError("Enter the width of the block. This shape has none of its own.")
    return [Panel(0, width, parametric(shape), 0)]


def _placed(
    part: BlockPart,
    request: SliceRequest,
    config: MachineConfig,
    files: Path,
    width: float | None,
) -> PlacedPart:
    panels = _panels(part.shape, files, width)
    if not is_flat(part.shape):
        panels = split(request, part.placement, panels, config)
    if part.panel >= len(panels):
        raise JobError(f"This part has only {len(panels)} panels.")
    return PlacedPart(turned_panel(panels[part.panel], part.placement), part.placement, panels)


def _all_parts(
    request: SliceRequest, config: MachineConfig, files: Path
) -> tuple[list[PlacedPart], float]:
    """All parts and the width of the block."""
    width = request.block.width if request.block else None
    if width is None:
        # As wide as the widest part that has a width of its own.
        own = [
            _placed(p, request, config, files, None) for p in request.parts if not is_flat(p.shape)
        ]
        width = max((p.panel.width for p in own), default=None)
    parts = [_placed(p, request, config, files, width) for p in request.parts]
    assert width is not None  # a flat shape without one was refused
    return parts, width


def slice_part(request: SliceRequest, config: MachineConfig, files: Path) -> SliceResult:
    """Raises `JobError` if there is nothing to show; otherwise problems are in the checks."""
    if isinstance(request.shape, FoamTest) and not request.others:
        if request.block is None:
            raise JobError("Enter the size of the block.")
        return plan_foam_test(request, request.shape, config)
    parts, width = _all_parts(request, config, files)
    if len(parts) == 1:
        make = plan_ends if request.cut == "ends" else plan
        return make(request, parts[0].panels, config)
    if request.cut == "ends":
        raise JobError("Slanted ends can only be cut while the part has a block of its own.")
    return plan(request, parts[0].panels, config, put_together(parts, width, request.cutting.kerf))


def arrange_parts(asked: ArrangeRequest, config: MachineConfig, files: Path) -> Arranged:
    """The same request with new places for the parts and a block that fits.

    The block also gets as wide as its widest part.
    """
    if not asked.leave_out:
        return Arranged(request=_arrange(asked, config, files))
    kept = list(range(len(asked.request.parts)))
    movable = set(kept if asked.parts is None else asked.parts)
    gone = {i for i in movable if not _fits_alone(asked.request, i, config, files)}
    while True:
        kept = [i for i in kept if i not in gone]
        if not kept:
            raise JobError("None of these parts fits on the table.")
        if asked.parts and gone.issuperset(movable):
            # Nothing new found room, so the block stays as it is.
            return Arranged(request=_only(asked, kept).request, left_out=tuple(sorted(gone)))
        try:
            request = _arrange(_only(asked, kept), config, files)
        except NoRoom as error:
            if not error.left_out:
                raise
            # Again without them, because the block may now be narrower or lower.
            gone |= {kept[i] for i in error.left_out}
        else:
            return Arranged(request=request, left_out=tuple(sorted(gone)))


def _fits_alone(request: SliceRequest, index: int, config: MachineConfig, files: Path) -> bool:
    """Whether the part can be split into pieces that the wire can cut."""
    width = request.block.width if request.block else config.wire.cutting_length.value
    try:
        _placed(request.parts[index], request, config, files, width)
    except JobError:
        return False
    return True


def _only(asked: ArrangeRequest, kept: list[int]) -> ArrangeRequest:
    """Without the other parts."""
    first, *others = (asked.request.parts[i] for i in kept)
    request = asked.request.model_copy(
        update={
            "shape": first.shape,
            "panel": first.panel,
            "placement": first.placement,
            "others": tuple(others),
        }
    )
    moving = None if asked.parts is None else {i for i, k in enumerate(kept) if k in asked.parts}
    return asked.model_copy(
        update={"request": request, "parts": None if moving is None else tuple(sorted(moving))}
    )


def _arrange(asked: ArrangeRequest, config: MachineConfig, files: Path) -> SliceRequest:
    parts, width = _all_parts(asked.request, config, files)
    widest = max(part.panel.width for part in parts)
    if asked.request.block and widest > width + 1e-6:
        block = asked.request.block.model_copy(update={"width": widest})
        asked = asked.model_copy(
            update={"request": asked.request.model_copy(update={"block": block})}
        )
        parts, width = _all_parts(asked.request, config, files)
    flat = [is_flat(part.shape) for part in asked.request.parts]
    return arrange(asked, parts, flat, width, config)


def read_drawing(path: Path, name: str) -> Drawing:
    from heatcut.slicer import drawing

    return drawing.read_drawing(path, name)
