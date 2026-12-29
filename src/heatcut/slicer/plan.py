"""From a shape to checked moves of the four axes."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt
import shapely
from shapely.geometry import LineString

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.jobs import CLEARANCE_MM, MIN_WALL_MM, Block, CutMove, Job, JobError, max_wire_power
from heatcut.limits import check_position
from heatcut.slicer.contours import Array, Indices, RingPair, dense
from heatcut.slicer.corners import Bows, Fits
from heatcut.slicer.kerf import compensate, evened, kerf_at, least_heat, with_material_left
from heatcut.slicer.lag import Lag, lead, retraced, trailing
from heatcut.slicer.models import (
    Check,
    CutPart,
    Cutting,
    End,
    PanelInfo,
    Point,
    Ring,
    SliceRequest,
    SliceResult,
    Slit,
)
from heatcut.slicer.outlines import distances
from heatcut.slicer.parts import Together, region, turned_panel
from heatcut.slicer.pins import pins_for, snapped
from heatcut.slicer.route import NoRoute, Outside, Route, plan_route
from heatcut.slicer.ruled import Panel
from heatcut.slicer.slants import Slant
from heatcut.slicer.thin import TOO_THIN_LENGTH_MM, TOO_THIN_MM, GentleHeat, Thickness, too_thin

PATH_TOLERANCE_MM = 0.01
"""How far the path may be from the exact one when points are left out."""
MAX_DEVIATION_MM = 0.3
"""More than this between the expected part and its target is worth a warning."""
_MIN_MOVE_MM = 1e-4
_HEAT_TOLERANCE_S = 0.05
"""The heat that went into the wire at any time may be off by this many seconds at full power."""
_THIN_END = 0.5
"""The wire comes in from the back if the part is thinner there by this factor."""
_APPROACH_STEPS = 2
"""Steps of a route from outside the block to the first outline."""
_MIN_MOVE_WITH_LAG_MM = 0.05
"""Where outlines are shifted, tiny steps can point backwards. The holders must not follow them."""
_BOW_WALL_MM = 1.0
"""Foam between a bow and the outside of the block."""


Free = npt.NDArray[np.bool_]


@dataclass(frozen=True, slots=True)
class _Timed:
    left: Array
    right: Array
    """Path on the ends of the part."""
    foam_left: Array
    foam_right: Array
    holders: Array
    """left x, left z, right x, right z"""
    durations: Array
    """One less than there are points."""
    speed_left: Array
    speed_right: Array
    """mm/s on the ends of the part for each move."""
    heat: Array
    """Share of the wire power for each move, for thin places."""
    free: Free
    """Moves back through a slot that is there already."""


def _simplified(path: Array, tolerance: float) -> Indices:
    """Indices of the points that are needed (Douglas-Peucker, on all columns at once)."""
    keep = np.zeros(len(path), dtype=bool)
    keep[[0, -1]] = True
    todo = [(0, len(path) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        line, between = path[b] - path[a], path[a + 1 : b] - path[a]
        size = float(line @ line)
        part = np.clip(between @ line / size, 0, 1) if size > 1e-18 else np.zeros(b - a - 1)
        off = np.linalg.norm(between - part[:, None] * line, axis=1)
        worst = int(np.argmax(off))
        if off[worst] > tolerance:
            keep[a + 1 + worst] = True
            todo += [(a, a + 1 + worst), (a + 1 + worst, b)]
    return np.flatnonzero(keep)


def _lengths(path: Array) -> Array:
    return np.asarray(np.hypot(*np.diff(path, axis=0).T))


def _time(
    config: MachineConfig,
    cutting: Cutting,
    route: Route,
    y: tuple[float, float],
    width: float,
    lag: Lag,
) -> _Timed:
    """Set the pace. `y` is where the ends of the part are, from the left foam face."""

    def on(place: float) -> Array:
        part = (place - y[0]) / (y[1] - y[0])
        return np.asarray(route.left + (route.right - route.left) * part)

    beyond = (config.wire.span.value - width) / 2
    left, right = route.left, route.right
    foam_left, foam_right = on(0), on(width)
    holders = np.hstack([on(-beyond), on(width + beyond)])
    wanted = np.maximum(_lengths(foam_left), _lengths(foam_right)) / cutting.speed
    fastest = np.array([config.horizontal.max_speed.value, config.vertical.max_speed.value] * 2)
    durations = np.maximum(wanted, np.max(np.abs(np.diff(holders, axis=0)) / fastest, axis=1))

    # Leave out points that lie on a straight line, as long as pace and power stay the same.
    clock = np.concatenate([[0.0], np.cumsum(durations)])
    heated = np.concatenate([[0.0], np.cumsum(durations * (route.heat[1:] + route.heat[:-1]) / 2)])
    keep = _simplified(
        np.column_stack([holders, clock * 0.02, heated * PATH_TOLERANCE_MM / _HEAT_TOLERANCE_S]),
        PATH_TOLERANCE_MM,
    )
    long_enough = np.ones(len(keep), dtype=bool)
    shortest = _MIN_MOVE_WITH_LAG_MM if lag.delay else _MIN_MOVE_MM
    long_enough[1:] = np.max(np.abs(np.diff(holders[keep], axis=0)), axis=1) > shortest
    keep = keep[long_enough]
    durations = np.diff(clock[keep])
    heat = np.diff(heated[keep]) / durations
    back = retraced(np.hstack([left, right]))
    steps = [slice(a, b) for a, b in zip(keep, keep[1:], strict=False)]
    free = np.array([bool(back[step].all()) for step in steps])

    if lag.delay:
        # The wire comes in hotter than it is later, so it trails less there, and running ahead
        # towards the part would cut into it.
        coming_in = np.array([step.stop <= _APPROACH_STEPS for step in steps])
        found = lead(config, lag, (left[keep] + right[keep]) / 2, durations, free, coming_in)
        heat = heat[found.index[1:] - 1]
        keep, durations, free = keep[found.index], found.durations, found.free
        # Never further out than the travel allows, unless the wire itself has to be there.
        wire = holders[keep]
        axes = [config.horizontal, config.vertical] * 2
        low = np.array([axis.min_position.value for axis in axes])
        high = np.array([axis.max_position.value for axis in axes])
        ahead = wire + np.tile(found.ahead, 2)
        shifted = np.clip(ahead, np.minimum(low, wire), np.maximum(high, wire))
    else:
        shifted = holders[keep]
    left, right = left[keep], right[keep]
    return _Timed(
        left,
        right,
        foam_left[keep],
        foam_right[keep],
        shifted,
        durations,
        _lengths(left) / durations,
        _lengths(right) / durations,
        heat,
        free,
    )


def _powers(cutting: Cutting, timed: _Timed) -> Array:
    mean = (timed.speed_left + timed.speed_right) / 2 / cutting.speed
    share = cutting.power_follows_speed
    return cutting.power * (1 - share + share * np.clip(mean, 0, 1)) * timed.heat


def _longest_stop(timed: _Timed, speed: float) -> float:
    """Longest time in s that one end of the wire hardly moves while the other one does."""
    longest = 0.0
    for speeds in (timed.speed_left, timed.speed_right):
        current = 0.0
        for slow, duration in zip(speeds < 0.05 * speed, timed.durations, strict=True):
            current = current + float(duration) if slow else 0.0
            longest = max(longest, current)
    return longest


def _ways(timed: _Timed, lag: Lag | None) -> Callable[[float], tuple[Array, Array, Array]]:
    """The path of the wire between the left end of the part, 0, and the right one, 1."""
    if lag is None or not lag.delay:
        return lambda t: (
            timed.left + (timed.right - timed.left) * t,
            timed.durations,
            timed.heat,
        )
    middle = (timed.holders[:, :2] + timed.holders[:, 2:]) / 2
    ahead = middle - (timed.left + timed.right) / 2
    where, clock, bow = trailing(lag, middle, timed.durations, timed.free)
    heat = timed.heat[np.ceil(where[1:]).astype(int) - 1]
    points = np.arange(len(middle))

    def way(t: float) -> tuple[Array, Array, Array]:
        straight = timed.left + (timed.right - timed.left) * t + ahead
        path = np.column_stack([np.interp(where, points, straight[:, k]) for k in (0, 1)])
        return path - bow * lag.share_at(t), np.diff(clock), heat

    return way


def expected_deviation(
    rings: Sequence[RingPair],
    joints: Sequence[RingPair],
    timed: _Timed,
    cutting: Cutting,
    lag: Lag | None = None,
) -> float:
    """Cut the shape on paper and measure how far the surface is from the target.

    With `lag` the wire trails behind the holders, otherwise it is where it shall be.

    Inner corners cannot be sharper than the round gap of the wire, so what remains there is
    not counted.
    """
    worst = 0.0
    ways = _ways(timed, lag)
    for t in (0.0, 0.5, 1.0):
        path, durations, heat = ways(t)
        share = evened(_lengths(path), durations * cutting.speed)
        radius = np.maximum(kerf_at(cutting, share, heat) / 2, 1e-3)
        lines = shapely.linestrings(np.stack([path[:-1], path[1:]], axis=1))
        gap = shapely.union_all(shapely.buffer(lines, radius, quad_segs=12))
        target = region([ring.at(t) for ring in rings])
        everything = target.buffer(20 + cutting.kerf)
        left_over = everything.difference(gap)
        pieces = [p for p in shapely.get_parts(left_over) if p.intersects(target)]
        kept = [p for p in pieces if p.intersection(target).area > 0.5 * p.area]
        if not kept:
            return math.inf
        surface = shapely.GeometryCollection([p.boundary for p in kept])
        # What a round gap can produce at best.
        size = float(np.median(radius))
        reach = target.buffer(size, quad_segs=24).buffer(-size, quad_segs=24)
        border = shapely.segmentize(reach.boundary, 0.5)
        points = np.asarray(shapely.points(shapely.get_coordinates(border)))
        for joint in joints:  # the mouths of the cuts through the part are meant to be there
            mouth = shapely.linestrings(joint.at(t))
            points = points[shapely.distance(points, mouth) > 3 * np.max(radius)]
        if len(points):
            worst = max(worst, float(np.max(distances(points, surface))))
    return worst


def _bow_fits(
    rings: Sequence[RingPair],
    block: Block,
    y: tuple[float, float],
    width: float,
    cutting: Cutting,
    config: MachineConfig,
) -> Fits:
    """A bow must stay in the waste, inside the block, and above the table."""
    parts = [region([ring.at(t) for ring in rings]) for t in (0.0, 0.5, 1.0)]
    room = cutting.kerf / 2 + _BOW_WALL_MM
    low = np.array([block.x + room, room])
    high = np.array([block.x + block.length - room, block.height - room])
    beyond = (config.wire.span.value - block.width) / 2
    travel = config.vertical
    heat = least_heat(cutting, config.wire.diameter.value)
    narrowest = float(kerf_at(cutting, np.ones(1), np.full(1, heat))[0])

    def fits(left: Array, right: Array) -> bool:
        way = RingPair(left, right)
        for place in (0.0, block.width):
            face = way.at((place - y[0]) / width)
            if np.any(face < low) or np.any(face > high):
                return False
        for place in (-beyond, block.width + beyond):
            z = way.at((place - y[0]) / width)[:, 1]
            if z.min() < travel.min_position.value or z.max() > travel.max_position.value:
                return False
        return all(
            part.distance(LineString(way.at(t))) > 0.45 * narrowest
            for t, part in zip((0.0, 0.5, 1.0), parts, strict=True)
        )

    return fits


def _thin_end_at_back(ring: RingPair) -> bool:
    """Whether the end at high x is much thinner than the one at low x."""
    outline = region([ring.at(0.5)])
    low_x, low_z, high_x, high_z = outline.bounds

    def height(share: float) -> float:
        x = low_x + (high_x - low_x) * share
        return float(outline.intersection(LineString([(x, low_z), (x, high_z)])).length)

    return height(0.95) < _THIN_END * height(0.05)


def _moved(point: Point, by: Array) -> Point:
    return point[0] + float(by[0]), point[1] + float(by[1])


def _bounds(rings: Sequence[Array]) -> tuple[Array, Array]:
    everything = np.vstack(list(rings))
    return everything.min(axis=0), everything.max(axis=0)


def _points(path: Array) -> tuple[Point, ...]:
    return tuple((round(float(x), 5), round(float(z), 5)) for x, z in path)


def _on_foam(rings: Sequence[RingPair], y: tuple[float, float], width: float) -> list[RingPair]:
    """Continue outlines from the ends of the part, at y, to the faces of the block."""
    part = y[1] - y[0]
    return [RingPair(r.at(-y[0] / part), r.at((width - y[0]) / part), r.hole) for r in rings]


def _lift(panel: Panel, cutting: Cutting, config: MachineConfig) -> float:
    """How much the part must be raised to keep the wire off the table.

    Beyond a tapered part the wire goes lower than the part itself.
    """
    beyond = (config.wire.span.value - panel.width) / 2 / panel.width
    lowest = min(float(np.min(r.at(t)[:, 1])) for r in panel.rings for t in (-beyond, 1 + beyond))
    return config.vertical.min_position.value + cutting.kerf + 1 - lowest


def smallest_block(request: SliceRequest, panel: Panel, config: MachineConfig) -> Block:
    """With foam left around the path of the wire, in a good place on the table."""
    cutting = request.cutting
    width = request.block.width if request.block else panel.width
    y = ((width - panel.width) / 2, (width + panel.width) / 2)
    margin = MIN_WALL_MM + cutting.kerf / 2
    foam = _on_foam(panel.rings, y, width)
    low, high = _bounds([side for r in foam for side in (r.left, r.right)])
    around = np.full(2, margin)
    if request.corner_bow:
        anywhere = Bows(request.corner_bow, lambda left, right: True)
        reach = [compensate(ring, panel.width, cutting, anywhere)[0] for ring in panel.rings]
        path = _on_foam([ring for ring in reach if ring], y, width)
        path_low, path_high = _bounds([side for r in path for side in (r.left, r.right)])
        room = cutting.kerf / 2 + _BOW_WALL_MM + 0.1
        around = np.maximum(around, np.maximum(low - path_low, path_high - high) + room)
    lift = _lift(panel, cutting, config)
    length = math.ceil(high[0] - low[0] + 2 * around[0])
    # In the middle of the travel, where both towers have the most room to be apart.
    travel = config.horizontal
    lowest = math.ceil(CLEARANCE_MM + travel.min_position.value)
    middle = (travel.min_position.value + travel.max_position.value) / 2
    return Block(
        x=snapped(config, max(lowest, round(middle - length / 2)), lowest),
        length=length,
        height=math.ceil(high[1] + max(around[1] - low[1], lift) + around[1]),
        width=width,
    )


def _seen_from_above(panel: Panel) -> tuple[Point, ...]:
    corners = []
    for end, slant in ((0, panel.left_slant), (1, panel.right_slant)):
        points = np.vstack([r.left if end == 0 else r.right for r in panel.rings])
        middle = (points[:, 1].min() + points[:, 1].max()) / 2
        for x in (points[:, 0].min(), points[:, 0].max()):
            y = panel.start + end * panel.width
            if slant:
                y = float(slant.y(np.array([x, middle])))
            corners.append((round(float(x), 2), round(y, 2)))
    return corners[0], corners[1], corners[3], corners[2]


def describe(
    request: SliceRequest, panels: Sequence[Panel], config: MachineConfig
) -> tuple[PanelInfo, ...]:
    upright = request.model_copy(update={"block": None})
    return tuple(
        PanelInfo(
            width=p.width,
            starts_at=p.start,
            deviation=p.deviation,
            block=smallest_block(upright, turned_panel(p, request.placement), config),
            left_slant=round(p.left_slant.angle, 2) if p.left_slant else 0,
            right_slant=round(p.right_slant.angle, 2) if p.right_slant else 0,
            seen_from_above=_seen_from_above(p),
        )
        for p in panels
    )


def plan(
    request: SliceRequest,
    panels: Sequence[Panel],
    config: MachineConfig,
    together: Together | None = None,
) -> SliceResult:
    """Place one panel in its block, find the path of the wire and check everything.

    `together` holds all parts if there are several. Then `panels` is only for information.
    Otherwise the panel is turned as the request asks.
    """
    checks: list[Check] = []

    def check(id: str, bad: bool, text: str, fine: str = "", level: str = "error") -> None:
        if bad or fine:
            checks.append(
                Check.model_validate(
                    {"id": id, "level": level if bad else "ok", "text": text if bad else fine}
                )
            )

    panel = together.panel if together else turned_panel(panels[request.panel], request.placement)
    cutting = request.cutting
    width = request.block.width if request.block and not together else panel.width
    y = ((width - panel.width) / 2, (width + panel.width) / 2)

    def on_foam(rings: Sequence[RingPair]) -> list[RingPair]:
        return _on_foam(rings, y, width)

    smallest = smallest_block(request, panel, config)
    block = request.block or smallest
    margin = MIN_WALL_MM + cutting.kerf / 2
    foam = on_foam(panel.rings)
    low, high = _bounds([side for r in foam for side in (r.left, r.right)])
    lift = _lift(panel, cutting, config)
    middle_z = max(block.height / 2 - (low[1] + high[1]) / 2, lift)
    if together:
        shift = np.array([block.x + block.length / 2, block.height / 2])
        if request.block is None:
            shift = np.array([shift[0] - (low[0] + high[0]) / 2, middle_z])
    else:
        shift = np.array([block.x + block.length / 2 - (low[0] + high[0]) / 2, middle_z]) + [
            request.placement.x,
            request.placement.z,
        ]
    rings = [RingPair(r.left + shift, r.right + shift, r.hole) for r in panel.rings]
    foam = on_foam(rings)
    low, high = _bounds([side for r in foam for side in (r.left, r.right)])

    widest = together.widest if together else panel.width
    what, fits = (
        ("The parts do", "The parts fit") if together else ("The part does", "The part fits")
    )
    if together:
        check("parts", bool(together.problem), together.problem)
        check(
            "ends",
            any(p.panel.left_slant or p.panel.right_slant for p in together.parts),
            "A part here has a slanted end, which stays square. "
            "It can only be cut while the part has a block of its own.",
            level="warning",
        )
    if widest > width + 1e-6:
        checks.append(
            Check(
                id="block",
                level="error",
                text=f"The part is {widest:.0f} mm wide, but the block only {width:.0f} mm.",
            )
        )
    else:
        gap = min(
            low[0] - block.x,
            block.x + block.length - high[0],
            low[1],
            block.height - high[1],
        )
        needed = f"It needs at least {smallest.length:.0f} x {smallest.height:.0f} mm."
        check(
            "block",
            gap < margin - 1e-6,
            f"{what} not fit in the block with {MIN_WALL_MM:g} mm of foam all around. "
            + (
                needed
                if smallest.length > block.length or smallest.height > block.height
                else "Arrange them again."
                if together
                else "Move it closer to the middle."
            ),
            f"{fits} in the block.",
        )
    check(
        "width",
        width > config.wire.cutting_length.value,
        f"The block is {width:.0f} mm wide. "
        f"The wire can cut up to {config.wire.cutting_length.value:.0f} mm.",
    )
    pins = pins_for(config, block)
    if config.table.pin_spacing.value and not pins:
        better = snapped(config, block.x, travel_start(config))
        check(
            "pins",
            True,
            "No row of pins fits this block. "
            + (f"One does if it starts at x = {better:g} mm." if better != block.x else ""),
            level="warning",
        )
    if foam_size := request.foam:
        long, short = max(foam_size.length, foam_size.width), min(foam_size.length, foam_size.width)
        needs = [f"{block.height:g} mm high"] if block.height > foam_size.height else []
        if max(block.length, width) > long or min(block.length, width) > short:
            needs.insert(0, f"{block.length:g} x {width:g} mm")
        check(
            "foam",
            bool(needs),
            f"The block is {' and '.join(needs)}, which is more than the chosen foam has.",
            level="warning",
        )
    travel = config.horizontal
    check(
        "travel",
        block.x < travel.min_position.value + CLEARANCE_MM
        or block.x + block.length > travel.max_position.value,
        f"The block must lie between {travel.min_position.value + CLEARANCE_MM:.0f} and "
        f"{travel.max_position.value:.0f} mm along the table.",
    )
    safe_z = block.height + CLEARANCE_MM
    check(
        "height",
        safe_z > config.vertical.max_position.value,
        f"The block can be up to {config.vertical.max_position.value - CLEARANCE_MM:.0f} mm high, "
        "because the wire must pass above it.",
    )
    limit = max_wire_power(config)
    check(
        "power",
        cutting.power > limit,
        f"{cutting.power:g} W is too much. The wire supply allows {limit:.0f} W.",
    )
    check(
        "kerf",
        cutting.kerf < config.wire.diameter.value,
        "The width of the melted gap is not known for this material, so the part will come out "
        "too small. A test cut gives the value.",
        level="warning",
    )

    sections = [region([ring.at(t) for ring in rings]) for t in (0.0, 0.5, 1.0)]
    thickness = Thickness(sections)
    gentle = GentleHeat(thickness, least_heat(cutting, config.wire.diameter.value))
    thin = max(too_thin(dense(with_material_left(ring), 1.0), thickness) for ring in rings)
    check(
        "thin",
        thin > TOO_THIN_LENGTH_MM,
        f"The part is thinner than {TOO_THIN_MM:g} mm over a length of {thin:.0f} mm. Foam that "
        "thin probably melts through or warps.",
        level="warning",
    )
    paths, without_bow = [], 0
    bows = Bows(request.corner_bow, _bow_fits(rings, block, y, panel.width, cutting, config))
    for ring in rings:
        found, missing = compensate(
            ring, panel.width, cutting, bows if request.corner_bow else None, gentle
        )
        paths.append(found)
        without_bow += missing
    check(
        "corners",
        without_bow > 0,
        f"{without_bow} sharp {'corner has' if without_bow == 1 else 'corners have'} no room "
        "for a bow in the waste. A larger block or a smaller bow helps.",
        level="warning",
    )
    lost = sum(path is None for path in paths)
    check(
        "details",
        lost > 0,
        f"{lost} {'opening is' if lost == 1 else 'openings are'} narrower than the melted gap "
        "and left out.",
        level="warning",
    )
    outside = Outside(block.x - CLEARANCE_MM, block.x + block.length + CLEARANCE_MM, safe_z)
    first = _bounds([ring.left for ring in rings])
    middle_left = (first[0] + first[1]) / 2
    kept = [i for i, path in enumerate(paths) if path]
    starts = {
        kept.index(wish.hole): _moved(wish.start, middle_left)
        for wish in request.hole_entries
        if wish.hole in kept and rings[wish.hole].hole
    }
    remaining = [path for path in paths if path]
    # The thin end is set free last, so it does not hang loose while the rest is cut.
    outer = [ring for ring in rings if not ring.hole]
    from_back = (
        len(outer) == 1
        and outside.back <= config.horizontal.max_position.value
        and _thin_end_at_back(outer[0])
    )
    try:
        route = plan_route(
            remaining,
            outside,
            _moved(request.entry, middle_left) if request.entry else None,
            starts,
            request.first_side,
            from_back,
        )
    except NoRoute as error:
        checks.append(Check(id="route", level="error", text=str(error)))
        # The way around the first outline, so that there is something to show.
        route = plan_route(remaining[:1], outside)
    check(
        "slits",
        route.slits > 0,
        f"The wire reaches {route.slits} "
        f"{'opening' if route.slits == 1 else 'openings'} through a thin cut in the part.",
        level="warning",
    )
    lag = Lag.of(config, cutting, width, panel.width)
    timed = _time(config, cutting, route, y, width, lag)
    powers = _powers(cutting, timed)

    problems: dict[Axis | None, str] = {}
    for holder in timed.holders:
        for violation in check_position(config, AxisPosition(*map(float, holder))):
            problems.setdefault(violation.axis, violation.message)
    stretched = problems.get(None)
    apart = float(np.max(np.hypot(*(timed.holders[:, :2] - timed.holders[:, 2:]).T)))
    check(
        "reach",
        bool(problems),
        f"The towers would have to stand {apart:.0f} mm apart, which stretches the wire too far. "
        "Less sweep, or a panel cut in two, helps."
        if stretched
        else "The wire holders would have to leave their travel. "
        "Move the block or make it higher or lower on the table.",
        "The towers reach the whole path.",
    )
    stop = _longest_stop(timed, cutting.speed)
    check(
        "standing",
        stop > config.heater.max_stationary_hot.value,
        f"One end of the wire stands almost still for {stop:.0f} s and melts a hole there.",
        level="warning",
    )

    deviation: float | None = None
    if not any(c.id == "route" for c in checks):
        joints = [joint.cut for joint in route.joints]
        deviation = expected_deviation(rings, joints, timed, cutting)
        without_lag = deviation
        if lag.delay and math.isfinite(deviation):
            deviation = expected_deviation(rings, joints, timed, cutting, lag)
        if math.isinf(deviation):
            deviation = None
            checks.append(
                Check(id="shape", level="error", text="Nothing would remain of the part.")
            )
        else:
            trails = f"The wire trails up to {lag.delay * cutting.speed:.1f} mm behind"
            check(
                "lag",
                deviation > max(MAX_DEVIATION_MM, without_lag + 0.1),
                f"{trails}, and the towers can make up for only a part of it: details come out "
                f"up to {deviation:.1f} mm off. Cutting slower or a narrower block helps.",
                f"{trails}. The path of the towers makes up for it." if lag.delay else "",
                level="warning",
            )
            check(
                "shape",
                without_lag > MAX_DEVIATION_MM,
                f"Small details will be lost: the part differs by up to {without_lag:.1f} mm "
                "from its shape.",
                "The wire can follow the shape.",
                level="warning",
            )

    clock = np.concatenate([[0.0], np.cumsum(timed.durations)])
    heat_time = config.heater.reheat_time.value
    infos = describe(request, panels, config)
    order = {"error": 0, "warning": 1, "ok": 2}
    return SliceResult(
        checks=tuple(sorted(checks, key=lambda c: order[c.level])),
        panels=infos,
        panel=request.panel,
        block=block,
        upright_block=block,
        smallest_block=smallest,
        pins=pins,
        ends=(
            _end(panel.left_slant, panel, shift, y[0]),
            _end(panel.right_slant, panel, shift, y[0]),
        ),
        part_left_y=y[0],
        part_width=panel.width,
        target=tuple(
            Ring(left=_points(r.left), right=_points(r.right), hole=r.hole) for r in rings
        ),
        parts=together.cut_parts(shift)
        if together
        else (
            CutPart(
                left_y=y[0],
                width=panel.width,
                rings=tuple(
                    Ring(left=_points(r.left), right=_points(r.right), hole=r.hole) for r in rings
                ),
                panels=infos,
            ),
        ),
        foam_target=tuple(
            Ring(left=_points(r.left), right=_points(r.right), hole=r.hole) for r in foam
        ),
        entry=(_points(route.approach.left)[1], _points(route.approach.right)[1]),
        slits=tuple(
            Slit(
                hole=kept[joint.ring],
                left=(_points(joint.cut.left)[0], _points(joint.cut.left)[1]),
                right=(_points(joint.cut.right)[0], _points(joint.cut.right)[1]),
            )
            for joint in route.joints
            if rings[kept[joint.ring]].hole
        ),
        path_left=_points(timed.foam_left),
        path_right=_points(timed.foam_right),
        holders=tuple(
            (round(a, 5), round(b, 5), round(c, 5), round(d, 5))
            for a, b, c, d in timed.holders.tolist()
        ),
        times=tuple(clock.tolist()),
        powers=(cutting.power, *(round(p, 2) for p in powers.tolist())),
        safe_z=safe_z,
        heat_time=heat_time,
        cutting_time=heat_time + float(clock[-1]),
        cut_length=float(np.sum(np.maximum(_lengths(timed.foam_left), _lengths(timed.foam_right)))),
        expected_deviation=deviation,
    )


def travel_start(config: MachineConfig) -> float:
    """The lowest x at which a block may begin."""
    return config.horizontal.min_position.value + CLEARANCE_MM


def _end(slant: Slant | None, panel: Panel, shift: Array, part_left: float) -> End | None:
    """The slanted end as seen from the left foam face."""
    if slant is None:
        return None
    moved = slant.moved(float(shift[0]), float(shift[1]))
    return End(offset=moved.offset - panel.start + part_left, by_x=moved.by_x, by_z=moved.by_z)


def to_job(request: SliceRequest, result: SliceResult) -> Job:
    """What the machine controller takes. Its `spec` is the request with the block filled in."""
    failed = [check.text for check in result.checks if check.level == "error"]
    if failed:
        raise JobError(failed[0])
    positions = [AxisPosition(*holder) for holder in result.holders]
    cuts = tuple(
        CutMove(position, after - before, power)
        for position, before, after, power in zip(
            positions[1:], result.times[:-1], result.times[1:], result.powers[1:], strict=True
        )
    )
    return Job(
        spec=request.model_copy(update={"block": result.upright_block}),
        left_face=result.path_left,
        right_face=result.path_right,
        start=positions[0],
        cuts=cuts,
        safe_z=result.safe_z,
        heat_time=result.heat_time,
        turned_block=result.block if request.cut == "ends" else None,
    )
