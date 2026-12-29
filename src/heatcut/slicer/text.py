"""Letters as outlines.

The fonts in `fonts/` are part of HeatCut, so a project looks the same on every machine. They
are unchanged files of the Fontsource project (SIL Open Font License, see the files next to
them) with the characters of western European languages.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont
from shapely import affinity
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from heatcut.jobs import JobError
from heatcut.slicer.contours import Array, signed_area
from heatcut.slicer.models import Text
from heatcut.slicer.outlines import areas, rings_of

_FONTS = Path(__file__).parent / "fonts"
_TOLERANCE_MM = 0.01
_LINE_HEIGHT = 1.6
"""From one line to the next, in heights of a capital letter."""
_CURVE_STEPS = np.linspace(0, 1, 17)[1:]


class _Outlines(BasePen):  # type: ignore[misc]
    """Collects the closed lines of a glyph, with curves as short straight pieces."""

    def __init__(self, glyphs: Any) -> None:
        super().__init__(glyphs)
        self.rings: list[list[tuple[float, float]]] = []

    def _moveTo(self, point: tuple[float, float]) -> None:
        self.rings.append([point])

    def _lineTo(self, point: tuple[float, float]) -> None:
        self.rings[-1].append(point)

    def _curveToOne(
        self, b: tuple[float, float], c: tuple[float, float], d: tuple[float, float]
    ) -> None:
        a = self.rings[-1][-1]
        t = _CURVE_STEPS[:, None]
        way = (
            (1 - t) ** 3 * np.array(a)
            + 3 * (1 - t) ** 2 * t * np.array(b)
            + 3 * (1 - t) * t**2 * np.array(c)
            + t**3 * np.array(d)
        )
        self.rings[-1] += [(float(x), float(y)) for x, y in way]


class _Font:
    def __init__(self, name: str) -> None:
        self._font = TTFont(_FONTS / f"{name}.woff")
        self._glyphs = self._font.getGlyphSet()
        self._names: dict[int, str] = self._font.getBestCmap()
        self.capital: float = self._font["OS/2"].sCapHeight
        self._shapes: dict[str, BaseGeometry] = {}
        self._pairs = list(self._kerning())

    def glyph(self, character: str) -> str:
        try:
            return self._names[ord(character)]
        except KeyError:
            raise JobError(f"The letters have no “{character}”. Use another character.") from None

    def advance(self, glyph: str) -> float:
        return float(self._glyphs[glyph].width)

    def shape(self, glyph: str) -> BaseGeometry:
        if glyph not in self._shapes:
            pen = _Outlines(self._glyphs)
            self._glyphs[glyph].draw(pen)
            region: BaseGeometry = Polygon()
            rings = [np.array(ring) for ring in pen.rings if len(ring) > 2]
            # Fonts draw the letter clockwise and what is left out of it the other way round.
            for ring in sorted(rings, key=lambda r: -abs(signed_area(r))):
                area = Polygon(ring).buffer(0)
                region = region.union(area) if signed_area(ring) < 0 else region.difference(area)
            self._shapes[glyph] = region
        return self._shapes[glyph]

    def _kerning(self) -> Any:
        """The tables that move two letters closer together, such as A and V."""
        if "GPOS" not in self._font:
            return
        table = self._font["GPOS"].table
        used = {
            index
            for record in table.FeatureList.FeatureRecord
            if record.FeatureTag == "kern"
            for index in record.Feature.LookupListIndex
        }
        for index in sorted(used):
            for sub in table.LookupList.Lookup[index].SubTable:
                sub = getattr(sub, "ExtSubTable", sub)
                if sub.LookupType == 2:
                    yield sub

    def kerning(self, first: str, second: str) -> float:
        for table in self._pairs:
            if first not in table.Coverage.glyphs:
                continue
            value = None
            if table.Format == 1:
                pairs = table.PairSet[table.Coverage.glyphs.index(first)].PairValueRecord
                found = next((p for p in pairs if p.SecondGlyph == second), None)
                if found is None:
                    continue
                value = found.Value1
            else:
                row = table.ClassDef1.classDefs.get(first, 0)
                column = table.ClassDef2.classDefs.get(second, 0)
                value = table.Class1Record[row].Class2Record[column].Value1
            return float(getattr(value, "XAdvance", 0) or 0)
        return 0.0


@lru_cache
def _font(name: str) -> _Font:
    return _Font(name)


def text_outlines(shape: Text) -> list[Array]:
    """Outlines in mm. Lines are centred below each other."""
    font = _font(shape.font)
    size = shape.height / font.capital
    letters: list[BaseGeometry] = []
    for number, line in enumerate(shape.text.replace("\r", "").split("\n")):
        glyphs = [font.glyph(character) for character in line]
        at, row = 0.0, []
        for i, glyph in enumerate(glyphs):
            if i:
                at += font.kerning(glyphs[i - 1], glyph) * size + shape.spacing
            row.append((at, font.shape(glyph)))
            at += font.advance(glyph) * size
        for x, letter in row:
            if not letter.is_empty:
                letter = affinity.scale(letter, size, size, origin=(0, 0))
                move = x - at / 2, -number * _LINE_HEIGHT * shape.height
                letters.append(affinity.translate(letter, *move))
    region: BaseGeometry = Polygon()
    for letter in letters:
        region = region.union(letter)
    if not areas(region):
        raise JobError("Enter the text to cut.")
    return rings_of(region, _TOLERANCE_MM, smallest_area=1e-3)
