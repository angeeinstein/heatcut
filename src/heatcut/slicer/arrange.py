"""Finds places for several parts in a block so that little foam is wasted.

Each part is drawn as a small picture on the left face, in the middle and on the right face of
the foam. Comparing a picture with all parts already placed, for every position at once, is one
multiplication after a Fourier transform. The parts are placed one by one where the block stays
shortest, and this is repeated with other orders and block heights while there is time.
That happens on coarse pictures. The best arrangements are then placed again on fine ones.
"""

from __future__ import annotations

import math
import random
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

import numpy as np
import numpy.typing as npt
import shapely
from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry

from heatcut.config import MachineConfig
from heatcut.jobs import CLEARANCE_MM, MIN_WALL_MM, Block, JobError
from heatcut.slicer.contours import Array, RingPair
from heatcut.slicer.corners import Bows
from heatcut.slicer.kerf import compensate
from heatcut.slicer.models import ArrangeRequest, BlockPart, Placement, SliceRequest
from heatcut.slicer.parts import CLOSEST_MM, PlacedPart, turned_panel
from heatcut.slicer.pins import snapped

TIME_S = 1.5
"""For trying other arrangements after the first one."""
BOW_WALL_MM = 1.0
"""Foam between the gap of a bow and anything it must not touch."""
_STEP_MM = 10.0
"""Sizes of blocks are rounded up to this."""
_HEIGHTS = 16
_CELLS = 400_000
_COARSE_CELLS = 100_000
"""For comparing many arrangements. Only the best ones are then placed exactly."""
_BEST = 4
_SECTIONS = (0.0, 0.5, 1.0)

Spectrum = npt.NDArray[np.complex64]


class NoRoom(JobError):
    def __init__(self, message: str, left_out: Sequence[int] = ()) -> None:
        """`left_out` are parts without which the others fit. Empty if that was not asked."""
        super().__init__(message)
        self.left_out = tuple(left_out)


@dataclass(slots=True)
class _Way:
    """A part in one position it can have on the table."""

    placement: Placement
    solid: list[BaseGeometry]
    """The part on each section, around the middle of its own box."""
    keep_off: list[BaseGeometry]
    """Where no other part may be."""
    low: Array
    high: Array
    """Room the part needs inside the block, with walls."""
    lowest: float
    """How low its middle can be above the table, so that the wire holders stay in their travel."""
    corner: tuple[int, int] = (0, 0)
    """Cell of the lower left corner of the pictures, from the middle of the part."""
    pictures: list[tuple[Spectrum, Spectrum]] = field(default_factory=list)
    """Transformed pictures of `solid` and `keep_off` on each section."""
    drawn: float = 0
    """Size of the cells in these pictures."""


@dataclass(frozen=True, slots=True)
class _Found:
    length: float
    height: float
    places: dict[int, tuple[_Way, float, float]]
    """Middle of each part, from the lower front corner of the block."""


def _outer(rings: Sequence[RingPair], t: float) -> BaseGeometry:
    return shapely.union_all([Polygon(r.at(t)).buffer(0) for r in rings if not r.hole])


def _way(
    part: PlacedPart,
    placement: Placement,
    width: float,
    asked: ArrangeRequest,
    config: MachineConfig,
    cell: float,
) -> _Way:
    cutting = asked.request.cutting
    bow = asked.request.corner_bow
    centred = PlacedPart(part.panel, placement.model_copy(update={"x": 0, "z": 0}), part.panels)
    rings = centred.on_foam(width)
    solid: list[BaseGeometry] = [_outer(rings, t) for t in _SECTIONS]
    spacing = max(asked.spacing, cutting.kerf + CLOSEST_MM + cell)
    keep_off: list[BaseGeometry] = [s.buffer(spacing) for s in solid]
    walls = np.full(2, MIN_WALL_MM + cutting.kerf / 2)
    bounds = np.array([s.bounds for s in solid])
    low, high = bounds[:, :2].min(axis=0) - walls, bounds[:, 2:].max(axis=0) + walls
    if bow:
        room = cutting.kerf / 2 + BOW_WALL_MM
        anywhere = Bows(bow, lambda left, right: True)
        ways = [compensate(r, width, cutting, anywhere)[0] for r in rings if not r.hole]
        for k, t in enumerate(_SECTIONS):
            for way in ways:
                if way:
                    line = way.at(t)
                    keep_off[k] = keep_off[k].union(LineString(line).buffer(room))
                    low = np.minimum(low, line.min(axis=0) - room - 0.1)
                    high = np.maximum(high, line.max(axis=0) + room + 0.1)
    beyond = (config.wire.span.value - width) / 2 / width
    holders = min(float(r.at(t)[:, 1].min()) for r in rings for t in (-beyond, 1 + beyond))
    lowest = config.vertical.min_position.value + cutting.kerf + 1 - holders
    return _Way(placement, solid, keep_off, low, high, max(lowest, -float(low[1])))


def _same(a: _Way, b: _Way) -> bool:
    return all(
        p.symmetric_difference(q).area < 0.002 * p.area + 0.1
        for p, q in zip(a.solid, b.solid, strict=True)
    )


def _positions(placement: Placement, flat: bool, may_turn: bool) -> list[Placement]:
    if not may_turn:
        return [placement]
    turns = (0, 180, 90, 270) if flat else (0, 180)
    return [
        placement.model_copy(
            update={
                "turn": (placement.turn + turn + 180) % 360 - 180,
                "flip": placement.flip != flip,
            }
        )
        for flip in ((False,) if flat else (False, True))
        for turn in turns
    ]


class _Table:
    """The pictures of everything that is placed, on a grid as large as the largest block."""

    def __init__(
        self, length: float, height: float, reach: float, cell: float, finest: float
    ) -> None:
        self.cell = cell
        self.finest = finest
        # Parts may hang over the edge by `reach`, which must not come in again on the other side.
        self.shape = (_good_size(length / cell + reach), _good_size(height / cell + reach))

    def picture(
        self, area: BaseGeometry, corner: tuple[int, int], size: tuple[int, int]
    ) -> npt.NDArray[np.float32]:
        xs = (np.arange(size[0]) + corner[0]) * self.cell
        zs = (np.arange(size[1]) + corner[1]) * self.cell
        shapely.prepare(area)
        x, z = np.meshgrid(xs, zs, indexing="ij")
        return np.asarray(shapely.intersects_xy(area, x, z), dtype=np.float32)

    def draw(self, way: _Way) -> None:
        if way.drawn == self.cell:
            return
        way.drawn = self.cell
        # The part itself is drawn a little larger, so that thin edges are not lost between cells.
        # Coarse pictures may lose some, or they would leave out arrangements that are possible.
        solid = [s.buffer(0.71 * min(self.cell, self.finest)) for s in way.solid]
        off = [s.buffer(0) for s in way.keep_off]
        bounds = np.array([s.bounds for s in (*solid, *off)])
        first = np.floor(bounds[:, :2].min(axis=0) / self.cell).astype(int) - 1
        last = np.ceil(bounds[:, 2:].max(axis=0) / self.cell).astype(int) + 2
        way.corner = (int(first[0]), int(first[1]))
        size = (int(last[0] - first[0]), int(last[1] - first[1]))
        way.pictures = [
            (
                np.fft.rfft2(self.picture(a, way.corner, size), self.shape),
                np.fft.rfft2(self.picture(b, way.corner, size), self.shape),
            )
            for a, b in zip(solid, off, strict=True)
        ]

    def shifted(self, picture: Spectrum, cells: tuple[int, int]) -> Spectrum:
        nx, nz = self.shape
        x = np.exp(-2j * math.pi * cells[0] * np.arange(nx) / nx)
        z = np.exp(-2j * math.pi * cells[1] * np.arange(nz // 2 + 1) / nz)
        return np.asarray(picture * np.outer(x, z).astype(np.complex64))


def _good_size(least: float) -> int:
    """The next size that is fast to transform."""
    size = math.ceil(least)
    while True:
        rest = size
        for prime in (2, 3, 5):
            while rest % prime == 0:
                rest //= prime
        if rest == 1 and size % 2 == 0:
            return size
        size += 1


class _Search:
    def __init__(self, table: _Table, fixed: dict[int, tuple[_Way, float, float]]) -> None:
        self._table = table
        self.fixed = fixed

    def run(
        self,
        order: Sequence[int],
        ways: dict[int, list[_Way]],
        height: float,
        longest: float,
        left_out: list[int] | None = None,
    ) -> _Found | None:
        """Place the parts in this order, each where the block stays shortest.

        Parts without room are added to `left_out`. Without such a list, nothing is found then.
        """
        table, cell = self._table, self._table.cell
        half = (table.shape[0], table.shape[1] // 2 + 1)
        placed = [(np.zeros(half, np.complex64), np.zeros(half, np.complex64)) for _ in _SECTIONS]
        places: dict[int, tuple[_Way, float, float]] = {}
        length = 0.0

        def put(i: int, way: _Way, cx: int, cz: int) -> None:
            nonlocal length
            places[i] = way, cx * cell, cz * cell
            length = max(length, cx * cell + float(way.high[0]))
            at = cx + way.corner[0], cz + way.corner[1]
            for total, own in zip(placed, way.pictures, strict=True):
                for whole, picture in zip(total, own, strict=True):
                    whole += table.shifted(picture, at)

        for i, (way, x, z) in self.fixed.items():
            put(i, way, round(x / cell), round(z / cell))
            places[i] = way, x, z
        for i in order:
            best: tuple[tuple[float, float, float], _Way, int, int, float] | None = None
            for way in ways[i]:
                # Middles that keep the part inside the block and the wire above the table
                x0 = math.ceil(-way.low[0] / cell)
                x1 = math.floor((longest - way.high[0]) / cell)
                z0 = math.ceil(way.lowest / cell)
                room = height - float(way.high[1])
                z1 = math.floor(room / cell)
                exact = 0.0
                if z1 < z0 and room >= way.lowest - 1e-6:
                    # A tight block, where the only possible height lies between two cells.
                    middle = (way.lowest + room) / 2
                    z0 = z1 = round(middle / cell)
                    exact = middle - z0 * cell
                if x1 < x0 or z1 < z0:
                    continue
                touching = sum(
                    np.conj(own[0]) * total[1] + np.conj(own[1]) * total[0]
                    for total, own in zip(placed, way.pictures, strict=True)
                )
                # The value at (x, z) says how much of the part hits something, with the corner
                # of its picture there.
                hits = np.fft.irfft2(touching, table.shape)
                xs = (np.arange(x0, x1 + 1) + way.corner[0]) % table.shape[0]
                zs = (np.arange(z0, z1 + 1) + way.corner[1]) % table.shape[1]
                free = hits[np.ix_(xs, zs)] < 0.5
                columns = np.flatnonzero(free.any(axis=1))
                if not len(columns):
                    continue
                cx = int(columns[0])
                cz = int(np.argmax(free[cx]))
                end = max(length, (cx + x0) * cell + float(way.high[0]))
                score = end, (cx + x0) * cell + float(way.high[0]), cz * cell
                if best is None or score < best[0]:
                    best = score, way, cx + x0, cz + z0, exact
            if best is None:
                if left_out is None:
                    return None
                left_out.append(i)
                continue
            put(i, *best[1:4])
            way, x, z = places[i]
            places[i] = way, x, z + best[4]
        return _Found(length, height, places)


def _heights(ways: dict[int, list[_Way]], most: float) -> list[float]:
    """Block heights worth trying, from room for one part to all of them on top of each other."""
    needs = [min(w.lowest + float(w.high[1]) for w in options) for options in ways.values()]
    least, top = _up(max(needs)), min(_up(sum(needs)), most)
    count = min(_HEIGHTS, max(1, round((top - least) / _STEP_MM) + 1))
    return sorted({_up(h) for h in np.linspace(least, top, count).tolist() if h <= most}) or [most]


def _up(size: float) -> float:
    return math.ceil(size / _STEP_MM - 1e-6) * _STEP_MM


def arrange(
    asked: ArrangeRequest,
    parts: Sequence[PlacedPart],
    flat: Sequence[bool],
    width: float,
    config: MachineConfig,
) -> SliceRequest:
    """New places for the parts, and the block for them. Raises `JobError` if there is no room."""
    request, block = asked.request, asked.request.block
    given = request.parts
    moving = sorted(set(range(len(given)) if asked.parts is None else asked.parts))
    if any(i >= len(given) for i in moving):
        raise JobError("This part is not in the block.")
    fixed = [i for i in range(len(given)) if i not in moving]
    if fixed and block is None:
        raise JobError("The block needs a size as long as parts stay where they are.")

    travel = config.horizontal
    longest = travel.max_position.value - travel.min_position.value - CLEARANCE_MM
    highest = config.vertical.max_position.value - CLEARANCE_MM
    if block and asked.keep_height:
        highest = block.height

    # Fine enough for the spacing, but not finer than there is time for.
    sizes = np.array([np.ptp(np.vstack([r.left for r in p.on_foam(width)]), axis=0) for p in parts])
    room = np.minimum([longest, highest], (sizes + 25).sum(axis=0) + (block.length if block else 0))
    cell = max(1.0, math.sqrt(float(room[0] * room[1]) / _CELLS))

    ways: dict[int, list[_Way]] = {}
    for i in range(len(parts)):
        # Undo what was asked before, so that every position starts from the shape itself.
        original = parts[i].panels[given[i].panel]
        options: list[_Way] = []
        may_turn = asked.may_turn and i in moving and len(given) > 1
        turned = _positions(given[i].placement, flat[i], may_turn)
        for placement in turned:
            part = PlacedPart(turned_panel(original, placement), placement, parts[i].panels)
            way = _way(part, placement, width, asked, config, cell)
            if not any(_same(way, other) for other in options):
                options.append(way)
        ways[i] = options
    # Before anything is drawn, because pictures of huge parts take up too much memory.
    huge = [
        i
        for i in moving
        if all(
            w.high[0] - w.low[0] > longest or w.lowest + w.high[1] > highest + 1e-6 for w in ways[i]
        )
    ]
    if huge and len(given) > 1:
        numbers = ", ".join(str(i + 1) for i in huge)
        raise NoRoom(
            f"Too large for {'this block' if asked.keep_height else 'the table'}: part {numbers}.",
            huge if asked.leave_out else (),
        )
    if not moving and block:
        return _placed(request, _around(ways, given, block), width, config, fixed=False)
    span = np.max([w.high - w.low for o in ways.values() for w in o], axis=0)
    room = np.minimum([longest, highest], np.maximum(room, 2 * span))
    if fixed and block:
        higher = min(highest, block.height + float(span[1]) + _STEP_MM)
        room = np.maximum(room, [block.length, max(higher, block.height)])
    stays: dict[int, tuple[_Way, float, float]] = {}
    if block:
        for i in fixed:
            place = given[i].placement
            stays[i] = ways[i][0], block.length / 2 + place.x, block.height / 2 + place.z
    free = {i: ways[i] for i in moving}
    if block and (asked.keep_height or fixed):
        heights = [block.height]
    else:
        heights = _heights(free, highest)

    def size(i: int, by: int) -> float:
        way = ways[i][0]
        return float((way.high - way.low)[by]) if by < 2 else way.solid[0].area

    orders = [sorted(moving, key=lambda i: -size(i, by)) for by in (2, 0, 1)]
    coarse = math.sqrt(float(room[0] * room[1]) / _COARSE_CELLS)

    def search(options: dict[int, list[_Way]], size: float) -> _Search:
        """Draws the ways, in place of pictures with cells of another size."""
        table = _Table(room[0], room[1], float(span.max()) / size + 8, size, cell)
        for i in range(len(parts)):
            for way in options.get(i, ways[i]):
                table.draw(way)
        return _Search(table, stays)

    def best_in(heights: Sequence[float]) -> _Found | None:
        exact: list[_Found] = []
        if len(moving) > 1 and coarse > 1.5 * cell:
            for rough, order in _best(search(free, coarse), free, heights, orders, float(room[0])):
                chosen = {i: [rough.places[i][0]] if i in rough.places else free[i] for i in moving}
                found = search(chosen, cell).run(order, chosen, rough.height, float(room[0]))
                if found:
                    exact.append(found)
        if not exact:
            # A single part, or a block so tight that there is no room on a coarse picture
            tried = _best(search(free, cell), free, heights, orders, float(room[0]))
            exact = [found for found, _ in tried]
        if not (block and (asked.keep_height or fixed)):
            exact = [replace(found, height=_needed_height(found)) for found in exact]
        return min(exact, key=_foam, default=None)

    higher_ones: list[float] = []
    if block and fixed and not asked.keep_height:
        alone = _heights(free, highest)[-1]
        above = min(highest, _up(block.height + float(span[1])))
        higher_ones = sorted({h for h in (alone, above) if h > block.height})
    if asked.leave_out:
        # In the highest block, and before the search, which takes long if there is no room.
        most = (heights + higher_ones)[-1]
        # In the order of the list first, so that new parts do not push out older ones.
        checks = [moving, *orders]
        left: list[int] = []
        if coarse <= cell or not search(free, coarse).run(moving, free, most, float(room[0])):
            left = _left_out(search(free, cell), free, most, checks, float(room[0]))
        if left:
            raise NoRoom("The parts do not fit on the table together.", left)
    best = best_in(heights)
    if best is None and higher_ones:
        # The block must get higher, for a high part or because the table is full.
        heights = higher_ones
        best = best_in(heights)
    if best is None:
        raise NoRoom(
            "There is no room for all parts in a block of this height. "
            "Allow another height, or make a second project for some of them."
            if asked.keep_height
            else "The parts do not fit on the table together. "
            "Make a second project for some of them.",
            moving[-1:] if asked.leave_out else (),
        )
    return _placed(request, best, width, config, fixed=bool(fixed))


def _around(ways: dict[int, list[_Way]], given: Sequence[BlockPart], block: Block) -> _Found:
    """The smallest block around all parts as they lie."""
    x = {i: block.length / 2 + part.placement.x for i, part in enumerate(given)}
    z = {i: block.height / 2 + part.placement.z for i, part in enumerate(given)}
    only = {i: options[0] for i, options in ways.items()}
    front = min(x[i] + float(way.low[0]) for i, way in only.items())
    under = min(z[i] - way.lowest for i, way in only.items())
    places = {i: (way, x[i] - front, z[i] - under) for i, way in only.items()}
    return _Found(
        max(px + float(way.high[0]) for way, px, _ in places.values()),
        _up(max(pz + float(way.high[1]) for way, _, pz in places.values())),
        places,
    )


def _left_out(
    search: _Search,
    ways: dict[int, list[_Way]],
    height: float,
    orders: Sequence[Sequence[int]],
    longest: float,
) -> list[int]:
    """The fewest parts that find no room in a block of this height."""
    fewest = list(ways)
    for order in orders:
        left: list[int] = []
        search.run(order, ways, height, longest, left)
        if len(left) < len(fewest):
            fewest = left
        if not fewest:
            break
    return fewest


def _best(
    search: _Search,
    ways: dict[int, list[_Way]],
    heights: Sequence[float],
    orders: list[list[int]],
    longest: float,
) -> list[tuple[_Found, Sequence[int]]]:
    """The heights that need the least foam, each with its best arrangement and the order in which
    that was made."""
    end = time.monotonic() + TIME_S
    chance = random.Random(1)  # the same answer for the same parts, as far as time allows
    best: _Found | None = None
    good: list[tuple[_Found, Sequence[int]]] = []
    tried: set[tuple[float, tuple[int, ...]]] = set()

    def attempt(order: Sequence[int], height: float) -> None:
        nonlocal best
        if (height, tuple(order)) in tried:
            return
        tried.add((height, tuple(order)))
        # Nothing longer than this can be among the best.
        worst = good[-1][0] if len(good) == _BEST else None
        limit = longest if worst is None else min(longest, worst.length * worst.height / height)
        found = search.run(order, ways, height, limit)
        if found:
            # One for each height, or small changes of the same arrangement push out all others.
            same = next((item for item in good if item[0].height == height), None)
            if same and _foam(same[0]) <= _foam(found):
                return
            if same:
                good.remove(same)
            good.append((found, order))
            good.sort(key=lambda item: _foam(item[0]))
            del good[_BEST:]
            best = good[0][0]

    for height in heights:
        for order in orders:
            if best is None or time.monotonic() < end:
                attempt(order, height)
    if best is None or len(ways) < 2:
        return good
    for _ in range(200):
        if time.monotonic() > end:
            break
        order = [i for i in best.places if i in ways]
        a, b = chance.randrange(len(order)), chance.randrange(len(order))
        order[a], order[b] = order[b], order[a]
        attempt(order, best.height if chance.random() < 0.7 else chance.choice(heights))
    return good


def _needed_height(found: _Found) -> float:
    top = max(z + float(way.high[1]) for way, _, z in found.places.values())
    return min(found.height, _up(top))


def _foam(found: _Found) -> tuple[float, float]:
    return _up(found.length) * found.height, found.length * found.height


def _placed(
    request: SliceRequest,
    found: _Found,
    width: float,
    config: MachineConfig,
    *,
    fixed: bool,
) -> SliceRequest:
    """With `fixed` parts the block may only grow, away from its front."""
    old = request.block
    length, height = _up(found.length), found.height
    if fixed and old:
        length = max(length, old.length)
    spare = (length - found.length) / 2 if not fixed else 0.0
    lowest = CLEARANCE_MM + config.horizontal.min_position.value
    last = config.horizontal.max_position.value - length
    # In the middle of the travel the towers have the most room, also beyond a tapered part. So a
    # block that grows starts where it did only if that leaves as much room behind it.
    x: float = round(
        (config.horizontal.min_position.value + config.horizontal.max_position.value - length) / 2
    )
    if old:
        x = min(old.x, x)
    x = snapped(config, max(lowest, min(x, last)), lowest)
    block = Block(x=x, length=length, height=height, width=width)
    parts: list[BlockPart] = []
    for i, part in enumerate(request.parts):
        way, px, pz = found.places[i]
        place = way.placement.model_copy(
            update={
                "x": round(px + spare - length / 2, 2),
                "z": round(pz - height / 2, 2),
            }
        )
        parts.append(part.model_copy(update={"placement": place}))
    return request.model_copy(
        update={
            "block": block,
            "placement": parts[0].placement,
            "others": tuple(parts[1:]),
            # Places on the old outlines
            "entry": None,
            "hole_entries": (),
        }
    )
