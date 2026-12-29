"""How the hot wire bends behind while the foam holds it back.

The foam pulls evenly on the part of the wire that is inside it, and the spring keeps the wire
tight. So the wire hangs like a loaded rope: a parabola inside the foam, straight outside. The
bow is given for its middle, where it is largest; foam lies in the middle of the wire.
"""

from __future__ import annotations


def bow_in_block(span: float, width: float) -> float:
    """Bow with foam of this width, as a share of the bow with foam along the whole wire."""
    return width * (2 * span - width) / span**2


def bow_at(span: float, width: float, distance: float) -> float:
    """Bow at this distance from the middle of the wire, as a share of the one in the middle."""
    if distance <= width / 2:
        return 1 - 4 * distance**2 / (width * (2 * span - width))
    return (span - 2 * distance) * 2 / (2 * span - width)
