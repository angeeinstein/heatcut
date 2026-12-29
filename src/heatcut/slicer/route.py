"""One continuous path of the wire through all outlines.

The wire cannot be lifted out of the foam, so it reaches every outline through a cut from
another one and returns through the same cut. Each outline is joined to the nearest one that is
already part of the path. The connections between nearest outlines never cross a third one.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import LineString, Polygon

from heatcut.slicer.contours import Array, Indices, RingPair
from heatcut.slicer.models import Point

_CANDIDATES = 200
_SPACING_MM = 1.0
_APPROACH_MM = 6.0


class NoRoute(ValueError):
    """Some outline cannot be reached. The message is written for the user."""


@dataclass
class _Node:
    ring: int
    entry: int
    """Index of the point where the path joins this ring."""
    children: list[tuple[int, _Node]] = field(default_factory=list)
    """Where the path leaves for other rings."""


@dataclass(frozen=True, slots=True)
class Joint:
    ring: int
    cut: RingPair
    """From the outline where it begins to the ring it leads to, as pairs of end points."""


@dataclass(frozen=True, slots=True)
class Outside:
    """Lines beside and above the block, where the wire is out of the foam."""

    front: float
    back: float
    top: float

    def ways(self, left: Array, right: Array) -> list[RingPair]:
        """Straight ways in to a point: from the front, the back and the top."""

        def way(place: float, k: int) -> RingPair:
            ends = [np.stack([end, end]) for end in (left, right)]
            for end in ends:
                end[0, k] = place
            return RingPair(ends[0], ends[1])

        return [way(self.front, 0), way(self.back, 0), way(self.top, 1)]


@dataclass(frozen=True, slots=True)
class Route:
    left: Array
    right: Array
    slits: int
    """Holes that are reached by a cut through the finished part."""
    joints: tuple[Joint, ...]
    """The cuts between outlines."""
    approach: RingPair
    """From outside the block to the first outline."""


def _some(n: int) -> Indices:
    return np.unique(np.linspace(0, n - 1, min(n, _CANDIDATES)).astype(int))


def _sides(a: RingPair, b: RingPair) -> tuple[tuple[Array, Array], tuple[Array, Array]]:
    return (a.left, b.left), (a.right, b.right)


def _connections(a: RingPair, b: RingPair) -> list[tuple[float, int, int]]:
    """The best connections between two outlines: short, and alike at both ends."""
    at_a, at_b = (r.beside_part[_some(len(r.beside_part))] for r in (a, b))
    ways = [q[at_b][None, :, :] - p[at_a][:, None, :] for p, q in _sides(a, b)]
    lengths = [np.linalg.norm(way, axis=2) for way in ways]
    # If the ends go different ways, the middle of the wire hardly moves and melts a wide hole.
    distance = np.maximum(*lengths) + np.linalg.norm(ways[0] - ways[1], axis=2)
    # One option for each point on b, so that there are alternatives in different places.
    rows = np.argmin(distance, axis=0)
    options = [
        (float(distance[row, k]), int(at_a[row]), int(at_b[k])) for k, row in enumerate(rows)
    ]
    return sorted(options)


def _dense(ring: RingPair) -> RingPair:
    """Points at short distances, so that connections can start anywhere on a straight edge."""
    ends = [np.vstack([side, side[:1]]) for side in (ring.left, ring.right)]
    way = np.maximum(*(np.hypot(*np.diff(side, axis=0).T) for side in ends))
    index = np.concatenate(
        [i + np.arange(n) / n for i, n in enumerate(np.ceil(way / _SPACING_MM).clip(1).astype(int))]
    )
    whole = np.arange(len(way) + 1)
    left, right = (
        np.column_stack([np.interp(index, whole, side[:, k]) for k in (0, 1)]) for side in ends
    )
    if ring.bow is None:
        return RingPair(left, right, ring.hole)
    # Between two points of a bow there is only bow.
    before = np.floor(index).astype(int)
    whole_bow = np.append(ring.bow, ring.bow[0])
    bow = whole_bow[before] | ((index > before) & whole_bow[before + 1])
    return RingPair(left, right, ring.hole, bow)


def _closest(ring: RingPair, point: Point) -> tuple[float, int]:
    beside = ring.beside_part
    distance = np.hypot(*(ring.left[beside] - point).T)
    return float(np.min(distance)), int(beside[np.argmin(distance)])


def plan_route(
    rings: Sequence[RingPair],
    outside: Outside,
    entry: Point | None = None,
    starts: Mapping[int, Point] | None = None,
) -> Route:
    """The wire comes in from the front at the lowest x, or else near `entry`.

    `starts` says for some rings near which point of another ring the cut to them begins. Both
    are places on the left end.
    """
    rings = [_dense(ring) for ring in rings]
    # Both sides of each line, so that a connection may touch the outline it starts from.
    borders = [
        [
            [Polygon(ring.at(t)[ring.beside_part]).buffer(side).boundary for side in (-0.01, 0.01)]
            for t in (0.0, 0.5, 1.0)
        ]
        for ring in rings
    ]

    def clear(way: RingPair) -> bool:
        """Whether a straight cut crosses no outline."""
        for k, t in enumerate((0.0, 0.5, 1.0)):
            line = LineString(way.at(t))
            for border in borders:
                if all(side.intersects(line) for side in border[k]):
                    return False
        return True

    def between(p: tuple[int, int], q: tuple[int, int]) -> RingPair:
        a, b = rings[p[0]], rings[q[0]]
        return RingPair(
            np.stack([a.left[p[1]], b.left[q[1]]]), np.stack([a.right[p[1]], b.right[q[1]]])
        )

    if entry is None:
        first = min(range(len(rings)), key=lambda i: float(np.min(rings[i].at(0.5)[:, 0])))
        at = int(np.argmin(rings[first].at(0.5)[:, 0]))
        approach = outside.ways(rings[first].left[at], rings[first].right[at])[0]
    else:
        first = min(range(len(rings)), key=lambda i: _closest(rings[i], entry)[0])
        at = _closest(rings[first], entry)[1]
        ways = outside.ways(rings[first].left[at], rings[first].right[at])
        ways.sort(key=lambda way: float(np.hypot(*(way.left[0] - way.left[1]))))
        possible = [way for way in ways if clear(way)]
        if not possible:
            raise NoRoute(
                "The wire cannot get to the chosen starting point from the front, the back or "
                "the top without cutting into the part."
            )
        approach = possible[0]

    # Rings with a chosen start wait until the outline it lies on is part of the path.
    chosen: dict[int, tuple[int, int]] = {}
    for i, point in (starts or {}).items():
        others = [k for k in range(len(rings)) if k != i]
        if i != first and others:
            parent = min(others, key=lambda k: _closest(rings[k], point)[0])
            chosen[i] = parent, _closest(rings[parent], point)[1]

    def ways_to(i: int, parent: int) -> list[tuple[float, int, int, int]]:
        if i not in chosen:
            return [(d, parent, a, b) for d, a, b in _connections(rings[parent], rings[i])]
        if chosen[i][0] != parent:
            return []
        a = chosen[i][1]
        beside = set(rings[i].beside_part.tolist())
        moves = [q - p[a] for p, q in _sides(rings[parent], rings[i])]
        distance = np.maximum(*(np.hypot(*move.T) for move in moves)) + np.hypot(
            *(moves[0] - moves[1]).T
        )
        return [(float(d), parent, a, b) for b, d in enumerate(distance) if b in beside]

    root = _Node(first, at)
    placed = {first: root}
    joints: list[Joint] = []
    options = {i: ways_to(i, first) for i in range(len(rings)) if i != first}
    while options:
        found: tuple[float, int, int, int, int] | None = None
        for i, choices in options.items():
            for d, parent, a, b in sorted(choices):
                if found and d >= found[0]:
                    break
                if clear(between((parent, a), (i, b))):
                    found = (d, i, parent, a, b)
                    break
        if not found:
            raise NoRoute(
                "The wire cannot reach a hole from the chosen point without cutting into "
                "something else. Choose another point."
                if any(i in chosen for i in options)
                else "The wire cannot reach every outline of this shape without cutting into "
                "the part."
            )
        _, i, parent, a, b = found
        placed[i] = _Node(i, b)
        placed[parent].children.append((a, placed[i]))
        joints.append(Joint(i, between((parent, a), (i, b))))
        del options[i]
        for j in options:
            options[j] += ways_to(j, i)

    left: list[Array] = []
    right: list[Array] = []

    def walk(node: _Node) -> None:
        ring = rings[node.ring]
        n = len(ring.left)
        for step in range(n + 1):
            i = (node.entry + step) % n
            left.append(ring.left[i])
            right.append(ring.right[i])
            if step == n:
                break
            for at, child in node.children:
                if at == i:
                    walk(child)
                    left.append(ring.left[i])
                    right.append(ring.right[i])

    walk(root)
    # Both ends arrive together. Otherwise the one with the shorter way would creep towards the
    # part and melt it.
    ways_in = []
    for path, way in ((left, approach.left), (right, approach.right)):
        length = float(np.hypot(*(way[1] - way[0])))
        near = way[1] + (way[0] - way[1]) * min(1.0, _APPROACH_MM / max(length, 1e-9))
        ways_in.append(np.vstack([way[0], near, np.array(path), near, way[0]]))
    return Route(ways_in[0], ways_in[1], sum(ring.hole for ring in rings), tuple(joints), approach)
