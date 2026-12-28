"""Example jobs. Paths are those of the wire holders, not yet corrected for the kerf.

They use G93 (inverse time), so the speed does not depend on how F is defined.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

Point = tuple[float, float]

CUTTING_SPEED = 2.5
"""mm/s of the faster wire holder, from the reference cut in XPS."""
POWER = 33.0
PREHEAT = 5.0


def _job(left: Sequence[Point], right: Sequence[Point]) -> str:
    """Cut along matching points of both sides. The first point must be outside the foam."""
    (lx, lz), (rx, rz) = left[0], right[0]
    safe = max(z for _, z in (*left, *right)) + 40
    lines = [
        "G21 G90 G93",
        f"G0 Z{safe:.4f} Y{safe:.4f}",
        f"G0 X{lx:.4f} A{rx:.4f}",
        f"G0 Z{lz:.4f} Y{rz:.4f}",
        f"M3 S{POWER:g}",
        f"G4 P{PREHEAT:g}",
    ]
    previous = (left[0], right[0])
    for a, b in zip(left[1:], right[1:], strict=True):
        distance = max(math.dist(previous[0], a), math.dist(previous[1], b))
        previous = (a, b)
        if distance < 1e-6:
            continue
        feed = 60 * CUTTING_SPEED / distance
        lines.append(f"G1 X{a[0]:.4f} Z{a[1]:.4f} A{b[0]:.4f} Y{b[1]:.4f} F{feed:.4f}")
    lines += ["M5", f"G0 Z{safe:.4f} Y{safe:.4f}", "M2"]
    return "\n".join(lines) + "\n"


def rectangle(x: float = 300, z: float = 60, width: float = 200, height: float = 80) -> str:
    path = [
        (x - 30, z),
        (x, z),
        (x + width, z),
        (x + width, z + height),
        (x, z + height),
        (x, z),
        (x - 30, z),
    ]
    return _job(path, path)


def circle(x: float = 400, z: float = 120, radius: float = 50, segments: int = 360) -> str:
    angles = [math.pi - 2 * math.pi * i / segments for i in range(segments + 1)]
    points = [(x + radius * math.cos(a), z + radius * math.sin(a)) for a in angles]
    lead = (x - radius - 30, z)
    path = [lead, *points, lead]
    return _job(path, path)


def naca_symmetric(thickness: float = 0.12, points: int = 80) -> list[Point]:
    """Symmetric four-digit NACA airfoil with chord 1, from the trailing edge over the top."""

    def half(x: float) -> float:
        # The last coefficient is the variant that closes the trailing edge.
        polynomial = 0.2969 * math.sqrt(x) - 0.1260 * x - 0.3516 * x**2 + 0.2843 * x**3
        return 5 * thickness * (polynomial - 0.1036 * x**4)

    spaced = [(1 + math.cos(math.pi * i / points)) / 2 for i in range(points + 1)]
    upper = [(x, max(0.0, half(x))) for x in spaced]
    lower = [(x, -z) for x, z in reversed(upper[:-1])]
    return upper + lower


def _wing(
    left_chord: float, right_chord: float, sweep: float, x: float = 300, z: float = 120
) -> str:
    """The trailing edge faces the start. `sweep` moves the right leading edge back, in mm."""

    def side(chord: float, leading_edge: float) -> list[Point]:
        profile = [(leading_edge - px * chord, z + pz * chord) for px, pz in naca_symmetric()]
        lead = (x - 30, z)
        return [lead, *profile, lead]

    front = x + left_chord
    return _job(side(left_chord, front), side(right_chord, front - sweep))


def airfoil() -> str:
    return _wing(200, 200, 0)


def tapered_wing() -> str:
    return _wing(240, 140, 60)


EXAMPLES: dict[str, Callable[[], str]] = {
    "rectangle": rectangle,
    "circle": circle,
    "airfoil": airfoil,
    "tapered_wing": tapered_wing,
}
