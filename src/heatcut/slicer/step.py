"""Reads STEP files. The only module that uses OpenCascade.

Bodies are turned into fine triangle meshes, and everything after that works on the mesh. This
costs a few hundredths of a millimetre, far less than the melted gap varies, and avoids the many
special cases of cutting exact surfaces with planes.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from heatcut.jobs import JobError
from heatcut.slicer.contours import Array, Indices

MESH_TOLERANCE_MM = 0.02
_LONG_PART_TOLERANCE_MM = 0.05
"""Up to this for parts over 0.8 m, whose fine mesh would take a minute."""
_MESH_ANGLE = 0.2
_PREVIEW_TOLERANCE_MM = 0.3
_PREVIEW_ANGLE = 0.35


@dataclass(frozen=True, slots=True)
class Solid:
    name: str
    points: Array
    """Mesh points, shape (n, 3), in mm."""
    triangles: Indices
    vertices: Array
    """Corners of the original body. Where a part has a kink, there are some."""
    normals: Array
    """Directions of the flat faces, largest face first."""
    preview_points: Array
    preview_triangles: Indices


def look(path: Path) -> list[tuple[Array, Indices]]:
    """Coarse points and triangles of each body. Takes a fraction of the time of `read_step`."""
    return [_coarse(shape) for _, shape in _open(path, path.stat().st_mtime_ns)]


def read_step(path: Path) -> list[Solid]:
    bodies = _open(path, path.stat().st_mtime_ns)
    _open.cache_clear()  # the fine meshes stay with the shapes, and take a lot of memory
    return [_mesh(shape, name) for name, shape in bodies]


# A file is looked at first, and read completely right after that.
@lru_cache(maxsize=1)
def _open(path: Path, changed: int) -> list[tuple[str, object]]:
    """Names and shapes of the bodies."""
    from OCP.IFSelect import IFSelect_ReturnStatus
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_Reader

    reader = STEPControl_Reader()
    Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
    if reader.ReadFile(str(path)) != IFSelect_ReturnStatus.IFSelect_RetDone:
        raise JobError("This file could not be read. Is it a STEP file?")
    reader.TransferRoots()
    solids = []
    if reader.NbShapes():
        solids = _solids(reader.OneShape())
    if not solids:
        raise JobError(
            "This STEP file contains no solid body. Export the part as a solid, not as surfaces."
        )
    transfer = reader.WS().TransferReader()
    result = []
    for number, solid in enumerate(solids, 1):
        entity = transfer.EntityFromShapeResult(solid, 1)
        name = ""
        if entity is not None and hasattr(entity, "Name") and entity.Name() is not None:
            name = entity.Name().ToCString().strip()
        result.append((name or f"Body {number}", solid))
    return result


def _solids(shape: object) -> list[object]:
    from OCP.TopAbs import TopAbs_ShapeEnum
    from OCP.TopExp import TopExp_Explorer

    found = []
    explorer = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_SOLID)
    while explorer.More():
        found.append(explorer.Current())
        explorer.Next()
    return found


def _coarse(shape: object) -> tuple[Array, Indices]:
    from OCP.BRepMesh import BRepMesh_IncrementalMesh

    BRepMesh_IncrementalMesh(shape, _PREVIEW_TOLERANCE_MM, False, _PREVIEW_ANGLE, True)
    return _triangles(shape)


def _mesh(shape: object, name: str) -> Solid:
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_SurfaceType
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_ShapeEnum
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    preview_points, preview_triangles = _coarse(shape)
    BRepTools.Clean_s(shape)
    size = float(np.ptp(preview_points, axis=0).max()) if len(preview_points) else 0.0
    tolerance = min(_LONG_PART_TOLERANCE_MM, max(MESH_TOLERANCE_MM, size / 40000))
    BRepMesh_IncrementalMesh(shape, tolerance, False, _MESH_ANGLE, True)
    raw, triangles = _triangles(shape)
    if not len(triangles):
        raise JobError(f"The body {name} has no surface.")

    flat: list[tuple[float, tuple[float, float, float]]] = []
    explorer = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_FACE)
    while explorer.More():
        face = TopoDS.Face(explorer.Current())
        explorer.Next()
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() == GeomAbs_SurfaceType.GeomAbs_Plane:
            area = GProp_GProps()
            BRepGProp.SurfaceProperties_s(face, area)
            n = surface.Plane().Axis().Direction()
            flat.append((area.Mass(), (n.X(), n.Y(), n.Z())))

    corners = []
    explorer = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_VERTEX)
    while explorer.More():
        p = BRep_Tool.Pnt_s(TopoDS.Vertex(explorer.Current()))
        corners.append((p.X(), p.Y(), p.Z()))
        explorer.Next()

    # Faces share their borders but not their points. The odd shift keeps round coordinates
    # away from the places where rounding changes.
    _, first, index = np.unique(
        np.round(raw + 0.0000371, 4), axis=0, return_index=True, return_inverse=True
    )
    welded = index.reshape(-1)[triangles]
    distinct = (
        (welded[:, 0] != welded[:, 1])
        & (welded[:, 1] != welded[:, 2])
        & (welded[:, 2] != welded[:, 0])
    )
    flat.sort(key=lambda f: -f[0])
    return Solid(
        name,
        raw[first],
        welded[distinct],
        np.unique(np.array(corners), axis=0) if corners else np.zeros((0, 3)),
        np.array([n for _, n in flat]).reshape(-1, 3),
        preview_points,
        preview_triangles,
    )


def _triangles(shape: object) -> tuple[Array, Indices]:
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_Orientation, TopAbs_ShapeEnum
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    points: list[tuple[float, float, float]] = []
    triangles: list[tuple[int, int, int]] = []
    explorer = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_FACE)
    while explorer.More():
        face = TopoDS.Face(explorer.Current())
        explorer.Next()
        location = TopLoc_Location()
        mesh = BRep_Tool.Triangulation_s(face, location)
        if mesh is None:
            continue
        move, base = location.Transformation(), len(points)
        for i in range(1, mesh.NbNodes() + 1):
            p = mesh.Node(i).Transformed(move)
            points.append((p.X(), p.Y(), p.Z()))
        reverse = face.Orientation() == TopAbs_Orientation.TopAbs_REVERSED
        for i in range(1, mesh.NbTriangles() + 1):
            a, b, c = (mesh.Triangle(i).Value(k) + base - 1 for k in (1, 2, 3))
            triangles.append((a, c, b) if reverse else (a, b, c))
    return np.array(points).reshape(-1, 3), np.array(triangles, dtype=np.int64).reshape(-1, 3)
