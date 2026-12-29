"""One continuous path of the wire through all outlines.

The wire cannot be lifted out of the foam, so it reaches every outline through a cut from
another one and returns through the same cut. Each outline is joined to the nearest one that is
already part of the path. The connections between nearest outlines never cross a third one.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import LineString, Polygon

from heatcut.slicer.contours import Array, Indices, RingPair

_CANDIDATES = 160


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
class Route:
    left: Array
    right: Array
    slits: int
    """Holes that are reached by a cut through the finished part."""
    joints: tuple[RingPair, ...] = ()
    """The cuts between outlines, as pairs of end points."""


def _some(n: int) -> Indices:
    return np.unique(np.linspace(0, n - 1, min(n, _CANDIDATES)).astype(int))


def _sides(a: RingPair, b: RingPair) -> tuple[tuple[Array, Array], tuple[Array, Array]]:
    return (a.left, b.left), (a.right, b.right)


def _connections(a: RingPair, b: RingPair) -> list[tuple[float, int, int]]:
    """The best connections between two outlines: short, and alike at both ends."""
    at_a, at_b = _some(len(a.left)), _some(len(b.left))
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


def plan_route(rings: Sequence[RingPair]) -> Route:
    """Start and end at the point with the lowest x, where the wire comes in from outside."""
    first = min(range(len(rings)), key=lambda i: float(np.min(rings[i].at(0.5)[:, 0])))
    # Both sides of each line, so that a connection may touch the outline it starts from.
    borders = [
        [
            [Polygon(ring.at(t)).buffer(side).boundary for side in (-0.01, 0.01)]
            for t in (0.0, 0.5, 1.0)
        ]
        for ring in rings
    ]

    def free(p: tuple[int, int], q: tuple[int, int]) -> bool:
        """Whether the connection crosses no outline on its way."""
        for k, t in enumerate((0.0, 0.5, 1.0)):
            line = LineString([rings[p[0]].at(t)[p[1]], rings[q[0]].at(t)[q[1]]])
            for border in borders:
                if all(side.intersects(line) for side in border[k]):
                    return False
        return True

    root = _Node(first, int(np.argmin(rings[first].at(0.5)[:, 0])))
    placed = {first: root}
    joints: list[RingPair] = []
    options = {
        i: [(d, first, a, b) for d, a, b in _connections(rings[first], rings[i])]
        for i in range(len(rings))
        if i != first
    }
    while options:
        found: tuple[float, int, int, int, int] | None = None
        for i, choices in options.items():
            for d, parent, a, b in sorted(choices):
                if found and d >= found[0]:
                    break
                if free((parent, a), (i, b)):
                    found = (d, i, parent, a, b)
                    break
        if not found:
            raise NoRoute(
                "The wire cannot reach every outline of this shape without cutting into the part."
            )
        _, i, parent, a, b = found
        placed[i] = _Node(i, b)
        placed[parent].children.append((a, placed[i]))
        ends = [np.stack([p[a], q[b]]) for p, q in _sides(rings[parent], rings[i])]
        joints.append(RingPair(ends[0], ends[1]))
        del options[i]
        for j in options:
            options[j] += [(d, i, p, q) for d, p, q in _connections(rings[i], rings[j])]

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
    return Route(np.array(left), np.array(right), sum(ring.hole for ring in rings), tuple(joints))
