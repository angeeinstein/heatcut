"""Makes STEP files for the tests, with OpenCascade itself. The wire direction is y."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge,
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakePolygon,
    BRepBuilderAPI_MakeWire,
)
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.BRepPrimAPI import (
    BRepPrimAPI_MakeBox,
    BRepPrimAPI_MakeCylinder,
    BRepPrimAPI_MakeHalfSpace,
    BRepPrimAPI_MakePrism,
    BRepPrimAPI_MakeSphere,
)
from OCP.collections import HArray1_gp_Pnt
from OCP.GeomAPI import GeomAPI_Interpolate
from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pln, gp_Pnt, gp_Vec
from OCP.IFSelect import IFSelect_ReturnStatus
from OCP.STEPControl import STEPControl_StepModelType, STEPControl_Writer

from heatcut.jobs import naca4

WIDTH = 600.0


def write(path: Path, *shapes: Any) -> Path:
    writer = STEPControl_Writer()
    for shape in shapes:
        writer.Transfer(shape, STEPControl_StepModelType.STEPControl_AsIs)
    assert writer.Write(str(path)) == IFSelect_ReturnStatus.IFSelect_RetDone
    return path


def polygon(points: Sequence[tuple[float, float]], y: float = 0) -> Any:
    maker = BRepBuilderAPI_MakePolygon()
    for x, z in points:
        maker.Add(gp_Pnt(x, y, z))
    maker.Close()
    return maker.Wire()


def circle(radius: float, y: float = 0, x: float = 0, z: float = 0) -> Any:
    ring = gp_Circ(gp_Ax2(gp_Pnt(x, y, z), gp_Dir(0, 1, 0)), radius)
    return BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(ring).Edge()).Wire()


def airfoil(code: str, chord: float, y: float = 0, nose: float = 0, turn: float = 0) -> Any:
    """One smooth curve from trailing edge to trailing edge, as a CAD program makes it."""
    points = np.array(naca4(code)) - [1, 0]
    angle = math.radians(turn)
    points = points @ np.array(
        [[math.cos(angle), math.sin(angle)], [-math.sin(angle), math.cos(angle)]]
    )
    array = HArray1_gp_Pnt(1, len(points))
    for i, (x, z) in enumerate(points, 1):
        array.SetValue(i, gp_Pnt(nose + x * chord, y, z * chord))
    spline = GeomAPI_Interpolate(array, False, 1e-6)
    spline.Perform()
    return BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(spline.Curve()).Edge()).Wire()


def loft(*wires: Any, ruled: bool = True, matched: bool = False) -> Any:
    maker = BRepOffsetAPI_ThruSections(True, ruled)
    for wire in wires:
        maker.AddWire(wire)
    maker.CheckCompatibility(matched)
    maker.Build()
    return maker.Shape()


def extrude(wire: Any, width: float = WIDTH) -> Any:
    return BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(wire).Face(), gp_Vec(0, width, 0)).Shape()


def drill(shape: Any, x: float, z: float, radius: float) -> Any:
    axis = gp_Ax2(gp_Pnt(x, -10, z), gp_Dir(0, 1, 0))
    return BRepAlgoAPI_Cut(shape, BRepPrimAPI_MakeCylinder(axis, radius, 2000).Shape()).Shape()


def box() -> Any:
    return BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, WIDTH, 60)).Shape()


def straight_wing() -> Any:
    return loft(airfoil("2412", 200), airfoil("2412", 200, WIDTH))


def tapered_wing() -> Any:
    return loft(airfoil("2412", 240), airfoil("2412", 150, WIDTH, nose=-40))


def mixed_wing() -> Any:
    """Different airfoils and twist."""
    return loft(airfoil("4415", 240), airfoil("0010", 160, WIDTH, nose=-30, turn=-3))


def kinked_wing() -> Any:
    return loft(
        airfoil("2412", 240), airfoil("2412", 220, 350), airfoil("2412", 120, 700, nose=-60)
    )


def curved_wing() -> Any:
    return loft(
        airfoil("2412", 240),
        airfoil("2412", 225, 250, nose=-5),
        airfoil("2412", 170, 500, nose=-25),
        ruled=False,
    )


def drilled_wing() -> Any:
    return drill(tapered_wing(), -70, 2, 6)


def square_to_round() -> Any:
    return loft(
        polygon([(-60, -60), (60, -60), (60, 60), (-60, 60)]), circle(45, 300), matched=True
    )


def cone() -> Any:
    return loft(circle(60), circle(35, 300))


def letter() -> Any:
    """An H, with four inner corners."""
    h = [(0, 0), (20, 0), (20, 40), (60, 40), (60, 0), (80, 0), (80, 100), (60, 100), (60, 60)]
    return extrude(polygon([*h, (20, 60), (20, 100), (0, 100)]), 200)


def sawn(shape: Any, y: float, across: float, up: float, side: int) -> Any:
    """Cut off everything beyond the plane y + across * x + up * z on one side (-1 or 1)."""
    plane = gp_Pln(gp_Pnt(0, y, 0), gp_Dir(-across, 1, -up))
    face = BRepBuilderAPI_MakeFace(plane).Face()
    waste = BRepPrimAPI_MakeHalfSpace(face, gp_Pnt(0, y + side * 1000, 0)).Solid()
    return BRepAlgoAPI_Cut(shape, waste).Shape()


def slanted_box() -> Any:
    """Left end slanted from above, right end leaning."""
    return sawn(sawn(box(), 0, 0.2, 0, -1), WIDTH, 0, -0.6, 1)


def slanted_wing() -> Any:
    """A tapered wing whose tip is slanted both ways."""
    return sawn(tapered_wing(), WIDTH - 40, 0.15, 0.3, 1)


def steep_box() -> Any:
    """Slanted by 45 degrees seen from above, which is more than the wire can be turned."""
    return sawn(box(), 0, 1, 0, -1)


def long_wing() -> Any:
    return loft(airfoil("2412", 240), airfoil("2412", 150, 2400, nose=-40))


def long_slanted_wing() -> Any:
    return sawn(long_wing(), 2380, 0.1, 0, 1)


def sphere() -> Any:
    return BRepPrimAPI_MakeSphere(80.0).Shape()


PARTS: dict[str, Callable[[], Any]] = {
    part.__name__: part
    for part in (
        box,
        straight_wing,
        tapered_wing,
        mixed_wing,
        kinked_wing,
        curved_wing,
        drilled_wing,
        square_to_round,
        cone,
        letter,
        slanted_box,
        slanted_wing,
        steep_box,
        long_wing,
        long_slanted_wing,
        sphere,
    )
}
