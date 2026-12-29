"""Outlines from 2D drawings: DXF files from CAD programs and SVG files from drawing programs."""

from __future__ import annotations

import math
from collections.abc import Iterator
from pathlib import Path

import ezdxf.path
import ezdxf.recover
import numpy as np
import shapely
import svgelements
from ezdxf.disassemble import recursive_decompose
from ezdxf.enums import InsertUnits
from ezdxf.lldxf.const import DXFError
from ezdxf.units import conversion_factor

from heatcut.jobs import JobError
from heatcut.slicer.contours import Array
from heatcut.slicer.models import Drawing, Outline
from heatcut.slicer.outlines import filled, rings_of

_TOLERANCE_MM = 0.02
_JOIN_MM = 0.05
"""Ends of lines that are closer than this belong together."""
_MAX_RINGS = 200
_MAX_POINTS = 20_000
_SVG_MM = 25.4 / 96
"""One pixel, as all browsers and Inkscape have it."""
_NOT_LINES = {
    "HATCH",
    "MPOLYGON",
    "POINT",
    "DIMENSION",
    "LEADER",
    "MULTILEADER",
    "IMAGE",
    "WIPEOUT",
}
_TEXTS = {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}


def _dxf(path: Path) -> tuple[list[Array], bool]:
    """All lines in mm, and whether there was text."""
    try:
        document, _ = ezdxf.recover.readfile(path)
    except (DXFError, OSError, ValueError) as error:
        raise JobError("This DXF file cannot be read. Try exporting it again.") from error
    unit = InsertUnits(document.units)
    known = unit != InsertUnits.Unitless
    scale = conversion_factor(unit, InsertUnits.Millimeters) if known else 1.0
    hidden = {layer.dxf.name for layer in document.layers if layer.is_off() or layer.is_frozen()}
    lines, text = [], False
    drawn = [e for e in document.modelspace() if e.dxftype() not in _NOT_LINES]
    for entity in recursive_decompose(drawn):
        if entity.dxf.get("layer", "0") in hidden or entity.dxf.get("invisible", 0):
            continue
        if entity.dxftype() in _TEXTS:
            text = True
            continue
        if entity.dxftype() in _NOT_LINES:
            continue
        try:
            way = ezdxf.path.make_path(entity)
        except TypeError:  # something that has no lines
            continue
        for part in way.sub_paths():
            points = np.array([(p.x, p.y) for p in part.flattening(_TOLERANCE_MM / scale / 2)])
            lines.append(points * scale)
    return lines, text


def _svg(path: Path) -> tuple[list[Array], bool]:
    try:
        document = svgelements.SVG.parse(str(path), ppi=96, reify=True)
    except Exception as error:  # the library reports damaged files in many ways
        raise JobError("This SVG file cannot be read. Try exporting it again.") from error
    lines, text = [], False
    for element in document.elements():
        values = getattr(element, "values", None) or {}
        if values.get("display") == "none" or values.get("visibility") == "hidden":
            continue
        if isinstance(element, svgelements.Text):
            text = True
        if not isinstance(element, svgelements.Shape):
            continue
        for part in svgelements.Path(element).as_subpaths():
            points = list(_svg_points(svgelements.Path(part)))
            lines.append(np.array(points).reshape(-1, 2) * [_SVG_MM, -_SVG_MM])
    return lines, text


def _svg_points(way: svgelements.Path) -> Iterator[tuple[float, float]]:
    for segment in way:
        if segment.end is None:
            continue
        if isinstance(segment, svgelements.Move | svgelements.Line | svgelements.Close):
            yield segment.end.x, segment.end.y
            continue
        length = segment.length(error=1e-3) * _SVG_MM
        steps = max(8, min(400, math.ceil(length / 0.5)))
        for point in segment.npoint(np.linspace(0, 1, steps + 1)[1:]):
            yield float(point[0]), float(point[1])


def _closed(lines: list[Array]) -> tuple[list[Array], int]:
    """Rings from all lines, also from ones that only join up at their ends. Counts the rest."""
    rings, open_lines = [], []
    for line in lines:
        if len(line) < 2 or not np.isfinite(line).all():
            continue
        if len(line) > 3 and math.dist(line[0], line[-1]) <= _JOIN_MM:
            rings.append(line[:-1])
        elif float(np.sum(np.hypot(*np.diff(line, axis=0).T))) > _JOIN_MM:
            open_lines.append(line)
    # Follow the lines from end to end. Where several meet, the closest one goes on.
    left_over = 0
    while open_lines:
        chain = open_lines.pop()
        both_ends = False
        while len(chain) < 4 or math.dist(chain[0], chain[-1]) > _JOIN_MM:
            best, at, turned = _JOIN_MM, -1, False
            for i, other in enumerate(open_lines):
                for end, backwards in ((other[0], False), (other[-1], True)):
                    if (distance := math.dist(chain[-1], end)) <= best:
                        best, at, turned = distance, i, backwards
            if at < 0:
                if both_ends:
                    break
                chain, both_ends = chain[::-1], True
                continue
            following = open_lines.pop(at)
            chain = np.vstack([chain, (following[::-1] if turned else following)[1:]])
        if len(chain) >= 4 and math.dist(chain[0], chain[-1]) <= _JOIN_MM:
            rings.append(chain[:-1])
        else:
            left_over += 1
    return [ring for ring in rings if len(ring) >= 3], left_over


def read_drawing(path: Path, name: str = "") -> Drawing:
    """Raises `JobError` with a message for the user."""
    lines, text = _dxf(path) if path.suffix.lower() == ".dxf" else _svg(path)
    closed, open_lines = _closed(lines)
    region = filled(closed)
    found = rings_of(region, _TOLERANCE_MM, smallest_area=0.01)
    if not found:
        if text:
            raise JobError(
                "This drawing has only text. Convert it to outlines in the drawing program, "
                "or enter it in HeatCut."
            )
        raise JobError("No closed outline was found in this drawing.")
    if len(found) > _MAX_RINGS or sum(map(len, found)) > _MAX_POINTS:
        raise JobError(
            f"This drawing is too detailed. Up to {_MAX_RINGS} outlines and {_MAX_POINTS} "
            "points are possible."
        )
    low, high = shapely.bounds(region)[:2], shapely.bounds(region)[2:]
    middle = (low + high) / 2
    ignored = []
    if open_lines:
        ignored.append("1 open line" if open_lines == 1 else f"{open_lines} open lines")
    if text:
        ignored.append("text that is not outlines")
    return Drawing(
        shape=Outline(
            rings=tuple(
                tuple((round(float(x), 3), round(float(z), 3)) for x, z in ring - middle)
                for ring in found
            ),
            source=name[:200],
        ),
        size=(float(high[0] - low[0]), float(high[1] - low[1])),
        ignored=" and ".join(ignored),
    )
