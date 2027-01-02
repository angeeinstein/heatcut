"""What goes into the slicer and what comes out. Everything here can be sent as JSON."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from heatcut.jobs import Block, Circle, Rectangle

Point = tuple[float, float]
"""x and z in mm."""
Vector = tuple[float, float, float]
FirstSide = Literal["auto", "top", "underside"]
"""Which side of the part is cut first."""


MAX_PARTS = 40
"""In one block."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


Size = Annotated[float, Field(gt=0, le=5000)]


class StepPart(_Model):
    """One body of a STEP file."""

    kind: Literal["step"] = "step"
    file: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}(\.(step|stp))?$")]
    """Name of the file in the folder that the slicer service was given."""
    body: Annotated[int, Field(ge=0)] = 0
    wire_axis: Vector | None = None
    """Direction in the file that ends up along the wire. None picks the best one."""
    roll: Annotated[float, Field(ge=-360, le=360)] = 0
    """Turn around the wire direction in degrees, on top of the automatic flat position."""
    swap_ends: bool = False
    """Exchange the left and the right end by turning the part around on the table."""
    silhouette: bool = False
    """Cut only the outline seen along the wire. For bodies a straight wire cannot follow."""
    tolerance: Annotated[float, Field(ge=0.05, le=5)] = 0.2
    """How far the straight wire may be from the real surface, in mm. More gives fewer panels."""
    panels: Annotated[int, Field(ge=1, le=40)] = 12
    """A part that is not straight from end to end may be split into up to this many."""


class NacaAirfoil(_Model):
    kind: Literal["naca"] = "naca"
    code: Annotated[str, Field(pattern=r"^\d{4}$")] = "0012"


class AirfoilPoints(_Model):
    """Coordinates as in the usual .dat files; `parse_airfoil` reads them."""

    kind: Literal["points"] = "points"
    name: str = ""
    points: Annotated[tuple[Point, ...], Field(min_length=6, max_length=2000)]
    """From the trailing edge over the top to the nose and back below. Chord 1, nose at 0."""


Airfoil = Annotated[NacaAirfoil | AirfoilPoints, Field(discriminator="kind")]


class WingPanel(_Model):
    """A wing section with straight edges. The trailing edge faces low x."""

    kind: Literal["wing_panel"] = "wing_panel"
    left_airfoil: Airfoil = NacaAirfoil()
    right_airfoil: Airfoil | None = None
    """None uses the left one."""
    left_chord: Size
    right_chord: Size
    span: Size
    """Along the wire."""
    sweep: Annotated[float, Field(ge=-2000, le=2000)] = 0
    """How far the right leading edge lies behind the left one, in mm towards low x."""
    twist: Annotated[float, Field(ge=-45, le=45)] = 0
    """Degrees the right end is turned nose up against the left one, around a quarter chord."""
    rise: Annotated[float, Field(ge=-500, le=500)] = 0
    """How much higher the right end lies in the block, in mm."""


class Outline(_Model):
    """Any flat drawing with the same shape on both ends, for example letters."""

    kind: Literal["outline"] = "outline"
    rings: Annotated[
        tuple[Annotated[tuple[Point, ...], Field(min_length=3)], ...],
        Field(min_length=1, max_length=200),
    ]
    """Closed outlines in mm. Rings inside others are holes."""
    scale: Annotated[float, Field(gt=0, le=1000)] = 1
    source: Annotated[str, Field(max_length=200)] = ""
    """Name of the drawing it came from, as the user knows it."""


class Drawing(_Model):
    """What was found in a 2D drawing."""

    shape: Outline
    size: tuple[float, float]
    """Length and height in mm."""
    ignored: str = ""
    """What was left out, for the user."""


Font = Literal["roboto", "fredoka", "anton", "lora", "pacifico"]


class Text(_Model):
    """Letters, the same on both ends. All outlines that touch become one piece."""

    kind: Literal["text"] = "text"
    text: Annotated[str, Field(min_length=1, max_length=100)]
    """May have several lines."""
    font: Font = "roboto"
    height: Annotated[float, Field(gt=0, le=2000)] = 80
    """Of a capital letter, in mm."""
    spacing: Annotated[float, Field(ge=-100, le=500)] = 0
    """Added between two letters, in mm."""


class TestStrip(_Model):
    __test__ = False  # not a pytest class

    speed: Annotated[float, Field(gt=0, le=100)]
    power: Annotated[float, Field(gt=0, le=10000)]


class FoamTest(_Model):
    """Not a part, but the test cut for a new foam. `heatcut.foam` chooses the strips."""

    kind: Literal["foam_test"] = "foam_test"
    name: Annotated[str, Field(min_length=1, max_length=80)]
    """Of the foam."""
    like: Annotated[str, Field(max_length=40)] = "xps"
    """The known foam that the test starts from."""
    thickness: Annotated[float, Field(gt=0, le=50)] = 10
    """Distance between the two cuts of a strip in mm. The strip is thinner by the gap."""
    strips: Annotated[tuple[TestStrip, ...], Field(min_length=1, max_length=12)]
    slit: TestStrip | None = None
    """A cut that ends in the block, to measure the lag."""


SliceShape = Annotated[
    StepPart | WingPanel | Outline | Text | Rectangle | Circle | FoamTest,
    Field(discriminator="kind"),
]


class Placement(_Model):
    """Where and how a part lies in the block. Without values it is centred.

    With several parts, x and z go from the middle of the block to the middle of the part.
    First the part is mirrored, then turned around on the table, then around the wire.
    """

    x: float = 0
    z: float = 0
    """Shift from the centred position in mm."""
    turn: Annotated[float, Field(ge=-360, le=360)] = 0
    """Around the wire in degrees, counter-clockwise as seen from the left."""
    flip: bool = False
    """Turned around on the table, so that the left end is on the right."""
    mirror: bool = False
    """The mirror image along the travel, for example the other half of a wing."""


class BlockPart(_Model):
    """One more part in the same block."""

    name: Annotated[str, Field(max_length=200)] = ""
    """Of the file it was made from, as the user knows it."""
    shape: SliceShape
    panel: Annotated[int, Field(ge=0)] = 0
    placement: Placement = Placement()


class Cutting(_Model):
    speed: Annotated[float, Field(gt=0, le=100)]
    """mm/s on the foam face where the wire moves faster."""
    power: Annotated[float, Field(gt=0, le=10000)]
    """W."""
    kerf: Annotated[float, Field(ge=0, le=20)]
    """Full width of the melted gap in mm at this speed and power, wire included."""
    kerf_exponent: Annotated[float, Field(ge=0, le=2)] = 0.78
    """How the gap widens where the wire is slower: kerf * (speed / local speed) ** exponent.
    The default is a fit to the uncalibrated wire physics of the simulator."""
    lag: Annotated[float, Field(ge=0, le=50)] = 0
    """How far the middle of the wire trails behind at this speed and power, in mm, with foam
    along the whole wire. HeatCut converts it to the width of the block. 0 if it is not known."""
    power_follows_speed: Annotated[float, Field(ge=0, le=1)] = 0
    """Share of the power that is reduced along with the mean speed of the wire."""
    kerf_power_exponent: Annotated[float, Field(ge=0, le=5)] = 1.9
    """How the gap narrows with less power: kerf * (local power / power) ** exponent.
    The default is a fit to the uncalibrated wire physics of the simulator."""
    less_power_if_thin: Annotated[float, Field(ge=0, le=0.5)] = 0
    """Share of the power that is left out where the part is thin, at the same speed. It is less
    if the wire would otherwise become too cold to melt its way."""


class FoamSize(_Model):
    """A sheet or block as it is bought. Blocks are cut from it lying flat."""

    length: Size
    width: Size
    height: Size


class HoleEntry(_Model):
    """Where the wire leaves another outline to reach a hole."""

    hole: Annotated[int, Field(ge=0)]
    """Index in `SliceResult.target`. Ignored if there is no such hole."""
    start: Point
    """Near which point of an outline the cut to the hole begins. See `SliceRequest.entry`."""


class SliceRequest(_Model):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    shape: SliceShape
    panel: Annotated[int, Field(ge=0)] = 0
    """Which panel to cut if the part is split. Panels are numbered from the left end."""
    cut: Literal["shape", "ends"] = "shape"
    """What this cut makes. Slanted ends are cut first, with the block turned a quarter turn."""
    foam: FoamSize | None = None
    """Parts are split so that each block can be cut from this. None allows any size."""
    block: Block | None = None
    """None uses the smallest block that works."""
    placement: Placement = Placement()
    others: Annotated[tuple[BlockPart, ...], Field(max_length=MAX_PARTS - 1)] = ()
    """More parts that are cut from the same block."""
    cutting: Cutting
    first_side: FirstSide = "auto"
    """Which side of each outer outline is cut first. "auto" is the top."""
    entry: Point | None = None
    """Near which point the wire first meets the part. None is the front, at the lowest x, or the
    back if the part is much thinner there.

    Seen on the left end, in mm from the middle of the bounding box of all its outlines, so that
    it stays valid when the block or the placement changes.
    """
    corner_bow: Annotated[float, Field(ge=0, le=30)] = 0
    """How far the wire runs past a sharp outer corner before it turns in the waste, in mm.
    0 follows the corner. Where there is no room, the bow is smaller or left out."""
    hole_entries: Annotated[tuple[HoleEntry, ...], Field(max_length=200)] = ()
    """For holes without one, the shortest way is used."""

    @property
    def parts(self) -> tuple[BlockPart, ...]:
        """All parts in the block, the first one included."""
        first = BlockPart(shape=self.shape, panel=self.panel, placement=self.placement)
        return (first, *self.others)

    @property
    def power(self) -> float:
        return self.cutting.power

    @property
    def speed(self) -> float:
        return self.cutting.speed


class ArrangeRequest(_Model):
    request: SliceRequest
    parts: tuple[Annotated[int, Field(ge=0)], ...] | None = None
    """Only these may be moved, counted as in `SliceRequest.parts`. None moves all of them,
    an empty list only fits the block to them."""
    keep_height: bool = False
    """The block keeps its height, and only its length changes."""
    may_turn: bool = True
    """Parts may be turned around on the table and upside down to save foam."""
    spacing: Annotated[float, Field(ge=0, le=100)] = 5
    """Foam between two parts in mm, melted gaps included."""
    leave_out: bool = False
    """Go on without parts that find no room, instead of refusing all of them."""


class Arranged(_Model):
    request: SliceRequest
    """With new places, and without the parts that were left out."""
    left_out: tuple[int, ...] = ()
    """Counted as in the request that was sent."""


class Check(_Model):
    id: str
    level: Literal["ok", "warning", "error"]
    text: str


class PanelInfo(_Model):
    width: float
    """Along the wire, in mm."""
    starts_at: float
    """Distance from the left end of the whole part."""
    deviation: float
    """How far a straight wire is from the real surface at most, in mm."""
    block: Block | None = None
    """The smallest one for this panel. None where only the direction is judged."""
    left_slant: float = 0
    """Degrees between the end and a square one. 0 is a square end, which needs no cut."""
    right_slant: float = 0
    seen_from_above: tuple[Point, ...] = ()
    """Four corners: x along the travel, and the distance from the left end of the whole part."""


class End(_Model):
    """A slanted end: distance along the wire from the left foam face, for a point x, z."""

    offset: float
    by_x: float
    by_z: float


class Pin(_Model):
    x: float
    y: float
    """From the left end of the wire."""
    row: int
    """Along the travel, counted from 1."""
    hole: int
    """Along the wire, counted from 1."""


class Ring(_Model):
    left: tuple[Point, ...]
    right: tuple[Point, ...]
    hole: bool


class CutPart(_Model):
    """One finished part."""

    left_y: float
    """Where its left end lies along the wire, measured from the left foam face."""
    width: float
    rings: tuple[Ring, ...]
    """Outlines at its own ends."""
    panels: tuple[PanelInfo, ...]
    """All panels of the shape it belongs to."""


class Slit(_Model):
    """The cut through the part to a hole, from the other outline to the hole."""

    hole: int
    """Index in `SliceResult.target`."""
    left: tuple[Point, Point]
    right: tuple[Point, Point]


class SliceResult(_Model):
    checks: tuple[Check, ...]
    """If one of them is an error, the job cannot be cut."""
    panels: tuple[PanelInfo, ...]
    panel: int
    block: Block
    """As it lies on the table for this cut."""
    upright_block: Block
    """As it lies for cutting the shape. The request holds this one."""
    smallest_block: Block
    pins: tuple[Pin, ...] = ()
    """Pins to push the block against. Empty if the table has none, or none fit."""
    ends: tuple[End | None, End | None] = (None, None)
    """Slanted left and right end, in the position for cutting the shape."""
    part_left_y: float
    """Where the left end of the part lies along the wire, measured from the left foam face."""
    part_width: float
    """With several parts, these two are the whole width of the block."""
    target: tuple[Ring, ...]
    """Outlines of the finished part at its own ends. With several parts, on the foam faces."""
    parts: tuple[CutPart, ...]
    foam_target: tuple[Ring, ...]
    """The same on the foam faces. Differs only if the block is wider than the part."""
    entry: tuple[Point, Point]
    """Where the wire first meets the part, on its left and right end."""
    slits: tuple[Slit, ...]
    path_left: tuple[Point, ...]
    path_right: tuple[Point, ...]
    """Where the wire passes the two foam faces."""
    holders: tuple[tuple[float, float, float, float], ...]
    """Where the wire holders are: left x, left z, right x, right z. Outside the machine's reach
    if a check says so."""
    times: tuple[float, ...]
    """Seconds since cutting began. Path, holders and times have one entry for each point."""
    powers: tuple[float, ...]
    """W on the way to each point. The first is the power for heating up."""
    safe_z: float
    heat_time: float
    cutting_time: float
    """Seconds, with heating up."""
    cut_length: float
    """mm on the longer foam face."""
    expected_deviation: float | None
    """Largest distance between the part and its target if the gap is as wide as assumed."""

    @property
    def ok(self) -> bool:
        return all(check.level != "error" for check in self.checks)


class Direction(_Model):
    wire_axis: Vector
    cuttable: bool
    panels: tuple[PanelInfo, ...]
    size: Vector
    """Length along the travel, width along the wire and height, in mm."""
    reason: str = ""
    """Why it cannot be cut this way, for the user."""


class Mesh(_Model):
    """Coarse triangles for the preview, in the coordinates of the file."""

    positions: tuple[float, ...]
    indices: tuple[int, ...]


class StepLook(_Model):
    """What a file looks like, before it is known how it can be cut."""

    bodies: tuple[Mesh, ...]


class Body(_Model):
    name: str
    size: Vector
    mesh: Mesh
    directions: tuple[Direction, ...]
    """Best first."""

    @property
    def cuttable(self) -> bool:
        return any(d.cuttable for d in self.directions)


class StepFile(_Model):
    bodies: tuple[Body, ...]

    @model_validator(mode="after")
    def _check(self) -> StepFile:
        if not self.bodies:
            raise ValueError("a STEP file without bodies must be reported as an error")
        return self
