"""Foam on the simulated table: what the hot wire does to it, and what is left.

The block is followed on three cross-sections: the left face, the middle and the right face.
Two modes exist:

- ideal: a straight wire that removes a slot of fixed width while it is hot
- physics: wire temperature, local kerf and wire lag from the uncalibrated model in
  docs/WIRE_PHYSICS.md

All of this is ground truth. The controller side must never use it.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
import shapely
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator
from shapely.geometry import LineString, Polygon, box
from shapely.geometry.base import BaseGeometry

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.kerf import AMBIENT_C, KerfModel, Materials, load_materials
from heatcut.lag import bow_at, bow_in_block

Point = tuple[float, float]
"""x and z in mm."""

DEFAULT_MATERIAL = "xps"
FACES = ("left", "middle", "right")
_FRACTIONS = (0.0, 0.5, 1.0)

_TIME_STEP = 0.02
_CELL = 0.5
"""Size in mm of the coarse map that tells fresh foam from an existing slot."""
_MARGIN = 5.0
_SLIVER_MM2 = 1.0
_ROUNDNESS = 16
_SLOTS_AT_ONCE = 50
"""So many slots are cut out of the foam together, because each time takes long."""
_FREE_RETURN = 50.0
"""Rate in 1/s at which a wire without contact swings back to a straight line."""
_SLOT_SHAPE = math.pi / 2
"""Relates growth in width to melted area, for a round end of the slot."""

_SCRAP = 0.05
"""A cross-section smaller than this share of the one around it does not belong to it."""


class FoamBlock(BaseModel):
    """A block lying on the table, centred along the wire. Sizes in mm."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    x: float = Field(ge=-1000, le=10000)
    """Where the block begins on the horizontal travel."""
    length: float = Field(gt=0, le=10000)
    height: float = Field(gt=0, le=5000)
    width: float = Field(gt=0, le=5000)
    """Along the wire."""


class Target(BaseModel):
    """Wanted outline on both faces, point by point in the same order."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    left: list[Point] = Field(min_length=3, max_length=20000)
    right: list[Point] = Field(min_length=3, max_length=20000)

    @field_validator("right")
    @classmethod
    def _same_length(cls, right: list[Point], info: ValidationInfo) -> list[Point]:
        if len(right) != len(info.data.get("left", right)):
            raise ValueError("both faces need the same number of points")
        return right

    def outline(self, fraction: float) -> Polygon:
        points = [
            (a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction)
            for a, b in zip(self.left, self.right, strict=True)
        ]
        polygon = Polygon(points)
        return polygon if polygon.is_valid else _largest(_polygons(polygon.buffer(0)))


@dataclass(frozen=True, slots=True)
class Deviation:
    """How a piece differs from its target, in mm along the outline."""

    too_large: float
    """Most foam left standing outside the target."""
    too_small: float
    """Deepest cut into the target."""
    mean: float
    """Average signed difference. Positive means too large."""


def compare(piece: Polygon, target: Polygon) -> Deviation:
    """Compare outlines in both directions, so that missing and extra parts both count."""
    differences = []
    for outline, other, sign in ((target, piece, 1), (piece, target, -1)):
        ring = shapely.segmentize(outline.exterior, 0.5)
        points = shapely.points(shapely.get_coordinates(ring)[:-1])
        distance = np.atleast_1d(shapely.distance(points, other.exterior))
        inside = shapely.contains_xy(other, shapely.get_x(points), shapely.get_y(points))
        differences.append([sign * (d if i else -d) for d, i in zip(distance, inside, strict=True)])
    values = [float(value) for part in differences for value in part]
    # The piece's own points are spread evenly over what is really there.
    mean = sum(map(float, differences[1])) / len(differences[1])
    return Deviation(max(0.0, *values), max(0.0, *(-value for value in values)), mean)


def _polygons(geometry: BaseGeometry) -> list[Polygon]:
    parts = shapely.get_parts(geometry)
    return [part for part in parts if isinstance(part, Polygon) and part.area > _SLIVER_MM2]


def _largest(polygons: Sequence[Polygon]) -> Polygon:
    return max(polygons, key=lambda polygon: polygon.area, default=Polygon())


class _Section:
    """One cross-section of the block."""

    def __init__(self, block: FoamBlock, y: float, diameter: float) -> None:
        self.y = y
        self.outline = box(block.x, 0, block.x + block.length, block.height)
        self.bounds = (block.x, 0.0, block.x + block.length, block.height)
        self.kerf = diameter
        self.temperature = AMBIENT_C
        self.wire: Point | None = None
        self._removed: BaseGeometry = Polygon()
        self._slots: list[BaseGeometry] = []
        """Finished, but not part of `_removed` yet."""
        self._slot: list[Point] = []
        self._slot_width = 0.0
        self._cells: set[tuple[int, int]] = set()
        self._marked: Point | None = None

    def contains(self, point: Point, margin: float = 0.0) -> bool:
        x0, z0, x1, z1 = self.bounds
        return x0 - margin < point[0] < x1 + margin and z0 - margin < point[1] < z1 + margin

    def is_solid(self, point: Point) -> bool:
        return self.contains(point) and _cell(point) not in self._cells

    def solid_ahead(self, point: Point, direction: Point, kerf: float) -> float:
        """Share of the slot width with fresh foam in front of the wire."""
        reach = kerf / 2 + 1.2 * _CELL
        ahead = (point[0] + direction[0] * reach, point[1] + direction[1] * reach)
        count = 0
        for side in (-0.35 * kerf, 0.0, 0.35 * kerf):
            count += self.is_solid((ahead[0] - direction[1] * side, ahead[1] + direction[0] * side))
        return count / 3

    def remove(self, start: Point, end: Point, width: float) -> None:
        """Melt the foam between two wire positions."""
        if not self.contains(end, _MARGIN):
            self._finish_slot()
            return
        if not self._slot or self._slot[-1] != start or abs(width - self._slot_width) > 0.01:
            self._finish_slot()
            self._slot = [start]
            self._slot_width = width
        if end != start:
            self._slot.append(end)
        if len(self._slot) > 2000:
            self._finish_slot()
        self._mark(end, width)

    def _mark(self, point: Point, width: float) -> None:
        if self._marked and math.dist(self._marked, point) < _CELL / 2:
            return
        self._marked = point
        radius = max(width / 2, _CELL)
        reach = math.ceil(radius / _CELL)
        column, row = _cell(point)
        for i in range(column - reach, column + reach + 1):
            for j in range(row - reach, row + reach + 1):
                center = ((i + 0.5) * _CELL, (j + 0.5) * _CELL)
                if math.dist(center, point) <= radius:
                    self._cells.add((i, j))

    def _finish_slot(self) -> None:
        if not self._slot:
            return
        shape = LineString(self._slot * 2 if len(self._slot) == 1 else self._slot)
        slot = shape.simplify(0.002).buffer(self._slot_width / 2, quad_segs=_ROUNDNESS)
        self._slots.append(slot)
        self._slot = []
        if len(self._slots) >= _SLOTS_AT_ONCE:
            self._merge_slots()

    def _merge_slots(self) -> None:
        if self._slots:
            self._removed = shapely.union_all([self._removed, *self._slots])
            self._slots = []

    def snapshot(self) -> _Section:
        """The foam as it is now. Not meant for cutting on."""
        self._finish_slot()
        frozen = copy.copy(self)
        frozen._slots = list(self._slots)
        return frozen

    def pieces(self) -> list[Polygon]:
        self._finish_slot()
        self._merge_slots()
        if self._removed.is_empty:
            return [self.outline]
        return _polygons(self.outline.difference(self._removed))


def _cell(point: Point) -> tuple[int, int]:
    return math.floor(point[0] / _CELL), math.floor(point[1] / _CELL)


@dataclass(frozen=True, slots=True)
class Piece:
    """One separate part of the block with its cross-sections, which may be split up."""

    sections: tuple[tuple[Polygon, ...], ...]

    @property
    def on_table(self) -> bool:
        return any(polygon.bounds[1] < 1e-3 for part in self.sections for polygon in part)


@dataclass(slots=True)
class Cutting:
    """Follows the wire through the foam. `kerf` selects ideal cutting, None the physics."""

    config: MachineConfig
    materials: Materials = field(default_factory=load_materials)
    kerf: float | None = None
    block: FoamBlock | None = None
    target: Target | None = None
    material: str = DEFAULT_MATERIAL
    changes: int = 0
    """Goes up whenever foam was removed or replaced."""
    bow: Point = (0.0, 0.0)
    """How far the middle of the wire lags behind the straight line."""
    pushed_cold: bool = False
    """The wire was driven into solid foam without being hot enough."""
    _sections: list[_Section] = field(default_factory=list)
    _air_temperature: float = AMBIENT_C
    _straight: AxisPosition | None = None
    _model: KerfModel | None = None

    def __post_init__(self) -> None:
        self._select_material(self.material)

    def _select_material(self, name: str) -> None:
        """Unknown names use the default foam."""
        self.material = name if name in self.materials.materials else DEFAULT_MATERIAL
        self._model = KerfModel(
            self.materials.materials[self.material],
            self.materials.wire,
            self.config.wire.span.value,
            self.config.wire.diameter.value,
        )

    def place(
        self,
        block: FoamBlock | None,
        material: str = DEFAULT_MATERIAL,
        target: Target | None = None,
    ) -> None:
        """Put a fresh block on the table, or clear it."""
        self._select_material(material)
        self.block, self.target = block, target
        self.pushed_cold = False
        self.bow = (0.0, 0.0)
        self.changes += 1
        self._sections = []
        if block:
            start = (self.config.wire.span.value - block.width) / 2
            self._sections = [
                _Section(block, start + block.width * fraction, self.config.wire.diameter.value)
                for fraction in _FRACTIONS
            ]
            for section in self._sections:
                section.temperature = self._air_temperature

    @property
    def section_places(self) -> list[float]:
        """Distance in mm of the three sections from the left tower."""
        return [section.y for section in self._sections]

    @property
    def wire_temperature(self) -> float:
        """Temperature in degrees C in the middle of the wire."""
        if len(self._sections) == len(FACES) and self.kerf is None:
            return self._sections[1].temperature
        return self._air_temperature

    @property
    def local_kerfs(self) -> list[float]:
        """Current slot width on the three sections."""
        return [self.kerf or section.kerf for section in self._sections]

    @property
    def bow_extension(self) -> float:
        """Extra wire length in mm for the bow, taken as a flat parabola over the whole wire."""
        return 8 * math.hypot(*self.bow) ** 2 / (3 * self.config.wire.span.value)

    @property
    def _width(self) -> float:
        """Foam along the wire. Beyond the holders it does not count."""
        return min(self.block.width, self.config.wire.span.value) if self.block else 0.0

    # --- Time ---

    def advance(self, duration: float, position: AxisPosition, power: float, broken: bool) -> None:
        """The holders moved in a straight line to `position` during `duration`."""
        before = self._straight or position
        self._straight = position
        for section in self._sections:
            if section.wire is None:
                # Foam placed around the wire is taken to have a slot there already.
                section.wire = _wire_at(before, section.y / self.config.wire.span.value)
                section.remove(section.wire, section.wire, section.kerf)
        if broken:
            power = 0.0
            self.bow = (0.0, 0.0)
        warm = power > 0 or self._air_temperature > AMBIENT_C + 0.5
        moved = before != position
        if duration <= 0 or not (warm or (moved and self._sections)):
            return
        steps = max(1, math.ceil(duration / _TIME_STEP - 1e-9))
        for i in range(steps):
            a = _between(before, position, i / steps) if steps > 1 else before
            b = _between(before, position, (i + 1) / steps) if steps > 1 else position
            self._step(duration / steps, a, b, power, broken)

    def _step(
        self, dt: float, a: AxisPosition, b: AxisPosition, power: float, broken: bool
    ) -> None:
        self._air_temperature = self._heated(self._air_temperature, dt, power, 0.0)
        if broken or not self._sections:
            return
        span = self.config.wire.span.value
        lines = [(_wire_at(a, s.y / span), _wire_at(b, s.y / span)) for s in self._sections]
        if self.kerf is not None:
            self._ideal_step(lines, power)
        else:
            self._physics_step(dt, lines, power)

    def _heated(self, temperature: float, dt: float, power: float, into_foam: float) -> float:
        """Implicit step of the heat balance per mm of wire; `into_foam` in W/mm."""
        loss = self.materials.wire.air_loss.value
        capacity = self.materials.wire.heat_capacity.value
        gain = power / self.config.wire.span.value - into_foam + loss * AMBIENT_C
        return (temperature + dt * gain / capacity) / (1 + dt * loss / capacity)

    def _ideal_step(self, lines: list[tuple[Point, Point]], power: float) -> None:
        assert self.kerf is not None
        self.bow = (0.0, 0.0)
        for section, (start, end) in zip(self._sections, lines, strict=True):
            section.wire = end
            if power > 0:
                if section.contains(end, _MARGIN):
                    section.remove(start, end, self.kerf)
                    self.changes += 1
            elif start != end and section.is_solid(end):
                self.pushed_cold = True

    def _physics_step(self, dt: float, lines: list[tuple[Point, Point]], power: float) -> None:
        assert self._model
        model, span = self._model, self.config.wire.span.value
        middle = lines[1]
        moved = (middle[1][0] - middle[0][0], middle[1][1] - middle[0][1])
        pull = (self.bow[0] + moved[0], self.bow[1] + moved[1])

        contact = 0.0
        free_speed = math.inf
        pull_length = math.hypot(*pull)
        for section, (start, _) in zip(self._sections, lines, strict=True):
            wire = section.wire or start
            if pull_length < 1e-9:
                continue
            ahead = (pull[0] / pull_length, pull[1] / pull_length)
            fresh = section.solid_ahead(wire, ahead, section.kerf)
            if fresh:
                contact += fresh / len(self._sections)
                free_speed = min(free_speed, self._fastest_melting(section))
        self.bow = self._lag(dt, pull, contact, free_speed)
        if contact and free_speed == 0 and math.hypot(*moved) > 0:
            self.pushed_cold = True

        for section, (start, end) in zip(self._sections, lines, strict=True):
            share = bow_at(span, self._width, abs(section.y - span / 2))
            before = section.wire or start
            wire = (end[0] - self.bow[0] * share, end[1] - self.bow[1] * share)
            section.wire = wire
            # A wire that trailed behind swings out of the foam within one step.
            if not any(section.contains(point, section.kerf / 2) for point in (before, wire)):
                section.kerf = model.diameter
                section.temperature = self._heated(section.temperature, dt, power, 0.0)
                continue
            speed = math.dist(before, wire) / dt
            overheat = section.temperature - model.melt_temperature
            if overheat <= 0:
                section.temperature = self._heated(section.temperature, dt, power, 0.0)
                continue
            section.kerf = self._grown(section.kerf, dt, overheat, speed)
            # Implicit in the temperature, because thin gaps conduct very well.
            conductance = model.gap_conductance / section.kerf
            capacity = self.materials.wire.heat_capacity.value
            cooled = overheat / (1 + dt * conductance / capacity)
            into_foam = (overheat - cooled) * capacity / dt
            section.temperature = self._heated(section.temperature, dt, power, into_foam)
            section.remove(before, wire, section.kerf)
            self.changes += 1

    def _fastest_melting(self, section: _Section) -> float:
        """Speed in mm/s at which the slot would be only as wide as the wire."""
        assert self._model
        overheat = max(0.0, section.temperature - self._model.melt_temperature)
        area = self._model.melt_energy * self._model.diameter**2
        return self._model.gap_conductance * overheat / area

    def _lag(self, dt: float, pull: Point, contact: float, free_speed: float) -> Point:
        """Balance of wire tension and foam resistance, one implicit step.

        The foam resists with drag * u / (free_speed - u) at a wire speed u.
        """
        if not contact:
            rate = _FREE_RETURN
        else:
            stiffness = 8 * self.materials.wire.tension.value / self.config.wire.span.value**2
            foam = bow_in_block(self.config.wire.span.value, self._width)
            drag = self.materials.materials[self.material].drag.value * contact * foam
            tension = stiffness * math.hypot(*pull)
            rate = min(_FREE_RETURN, free_speed * stiffness / (tension + drag))
        factor = 1 / (1 + rate * dt)
        return pull[0] * factor, pull[1] * factor

    def _grown(self, kerf: float, dt: float, overheat: float, speed: float) -> float:
        """Width of the slot after `dt`: melting widens it, moving on into fresh foam narrows it."""
        assert self._model
        model = self._model
        melting = model.gap_conductance * overheat / (kerf * model.melt_energy)
        # d(area)/dt = melting - speed * kerf, implicit in the second part
        width = (kerf + dt * melting / (_SLOT_SHAPE * kerf)) / (1 + dt * speed / _SLOT_SHAPE / kerf)
        return max(model.diameter, width)

    # --- Results ---

    def snapshot(self) -> Cutting:
        """The foam as it is now. Its results can be worked out in another thread."""
        frozen = copy.copy(self)
        frozen._sections = [section.snapshot() for section in self._sections]
        return frozen

    def cross_sections(self) -> list[list[Polygon]]:
        """Foam that is left on the left face, in the middle and on the right face."""
        return [section.pieces() for section in self._sections]

    def pieces(self) -> list[Piece]:
        """Separate parts, joined along the wire where their cross-sections overlap."""
        sections = self.cross_sections()
        nodes = [(i, j) for i, polygons in enumerate(sections) for j in range(len(polygons))]
        group = {node: node for node in nodes}

        def root(node: tuple[int, int]) -> tuple[int, int]:
            while group[node] != node:
                node = group[node]
            return node

        # Each cross-section belongs to the neighbour that covers most of it. This also joins
        # parts that split or merge along the wire. A small one inside a much larger one is
        # something else: on a tapered part, scraps lie in another place on each section.
        for i in range(len(sections) - 1):
            alone: dict[int, list[int]] = {i: [], i + 1: []}
            for here, there in ((i, i + 1), (i + 1, i)):
                for j, polygon in enumerate(sections[here]):
                    shared = [polygon.intersection(other).area for other in sections[there]]
                    most = max(shared, default=0.0)
                    k = shared.index(most) if shared else 0
                    if most > 0.5 * polygon.area and most > _SCRAP * sections[there][k].area:
                        group[root((there, k))] = root((here, j))
                    else:
                        alone[here].append(j)
            # Scraps keep their order along the travel.
            left = sorted(alone[i], key=lambda j: sections[i][j].centroid.x)  # noqa: B023
            right = sorted(alone[i + 1], key=lambda k: sections[i + 1][k].centroid.x)  # noqa: B023
            if len(left) == len(right):
                for j, k in zip(left, right, strict=True):
                    if 0.4 < sections[i][j].area / sections[i + 1][k].area < 2.5:
                        group[root((i + 1, k))] = root((i, j))
        found: dict[tuple[int, int], list[list[Polygon]]] = {}
        for i, j in nodes:
            parts = found.setdefault(root((i, j)), [[] for _ in sections])
            parts[i].append(sections[i][j])
        pieces = [Piece(tuple(tuple(part) for part in parts)) for parts in found.values()]
        return sorted(pieces, key=lambda p: -sum(q.area for part in p.sections for q in part))

    def deviations(self) -> dict[str, Deviation] | None:
        """Compare the best matching piece on each section with the target."""
        if not self.target:
            return None
        result = {}
        for name, fraction, polygons in zip(FACES, _FRACTIONS, self.cross_sections(), strict=True):
            target = self.target.outline(fraction)
            best = matching_piece(polygons, target)
            if best is None:
                return None
            result[name] = compare(best, target)
        return result


def matching_piece(polygons: Sequence[Polygon], target: Polygon) -> Polygon | None:
    """The polygon that is mostly the target, or None if it is not cut free yet."""
    best = max(polygons, key=lambda polygon: polygon.intersection(target).area, default=None)
    if best is None:
        return None
    overlap = best.intersection(target).area
    return best if overlap > 0.5 * max(best.area, target.area) else None


@dataclass(frozen=True, slots=True)
class LoosePiece:
    """Size in mm in the middle of the wire, as calipers would show it."""

    length: float
    height: float
    middle: Point


@dataclass(frozen=True, slots=True)
class OpenSlit:
    """A slot that ends in the foam: how deep a ruler goes in, in mm."""

    side: float
    middle: float


@dataclass(frozen=True, slots=True)
class Measured:
    pieces: list[LoosePiece]
    """From the front to the back, and from top to bottom."""
    slits: list[OpenSlit]


_SLIT_MM = 3.5
"""Anything wider is not a slit."""
_SLIT_SIMPLIFY = 0.01
"""Melted curves have thousands of points, and widening them all takes far too long."""


def measure(sections: Sequence[Sequence[Polygon]]) -> Measured:
    """What a person can measure on the foam after a cut, given its three sections."""
    if not sections or not all(sections):
        return Measured([], [])
    block = [_largest(polygons) for polygons in sections]
    middle = block[1].centroid.x
    loose = sorted(
        (p for p in sections[1] if p is not block[1]),
        key=lambda p: (p.centroid.x > middle, -p.centroid.y),
    )
    pieces = []
    for piece in loose:
        # Halfway along, because a cut that turns rounds the corners.
        x0, _, x1, _ = piece.bounds
        x = (x0 + x1) / 2
        height = piece.intersection(LineString([(x, -1), (x, 10000)])).length
        pieces.append(LoosePiece(x1 - x0, height, (x, piece.centroid.y)))
    at_side = _slits(block[0])
    slits = [
        OpenSlit(side=beside, middle=depth)
        for z, depth in _slits(block[1])
        for z_beside, beside in at_side
        if abs(z - z_beside) < _SLIT_MM
    ]
    return Measured(pieces, slits)


def _slits(block: Polygon) -> list[tuple[float, float]]:
    """Height and depth of narrow slots that begin at the front or the back."""
    half = _SLIT_MM / 2
    outline = block.simplify(_SLIT_SIMPLIFY)
    closed = outline.buffer(half, join_style="mitre").buffer(-half, join_style="mitre")
    x0, _, x1, _ = block.bounds
    found = []
    for slot in _polygons(closed.difference(outline)):
        a, low, b, high = slot.bounds
        if high - low < _SLIT_MM and b - a > _SLIT_MM and (a < x0 + 0.1 or b > x1 - 0.1):
            found.append(((low + high) / 2, b - a))
    return found


def _between(a: AxisPosition, b: AxisPosition, share: float) -> AxisPosition:
    return AxisPosition(*(a[axis] + (b[axis] - a[axis]) * share for axis in Axis))


def _wire_at(p: AxisPosition, fraction: float) -> Point:
    """The straight wire at a share of the span, counted from the left tower."""
    return (
        p.left_x + (p.right_x - p.left_x) * fraction,
        p.left_z + (p.right_z - p.left_z) * fraction,
    )
