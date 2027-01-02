"""What the user keeps: projects, materials, quick actions and the history of cuts."""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Annotated, Any, Generic, Literal, Protocol, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from heatcut.edited import CutRequest
from heatcut.foam import Setting
from heatcut.slicer import StepPart
from heatcut.slicer.models import BlockPart

log = logging.getLogger(__name__)

HISTORY_LENGTH = 1000
MAX_ACTION_LINES = 50
MAX_WAITING = 200

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{1,64}$")]
Name = Annotated[str, Field(min_length=1, max_length=80, pattern=r"\S")]
Target = Literal["simulator", "machine"]


def new_id() -> str:
    return uuid.uuid4().hex


def step_files(parts: Iterable[BlockPart]) -> set[str]:
    return {p.shape.file for p in parts if isinstance(p.shape, StepPart)}


def _upgrade(spec: Any) -> Any:
    """Read what was saved before HeatCut had a slicer."""
    if not isinstance(spec, dict) or "cutting" in spec:
        return spec
    spec = dict(spec)
    shape = dict(spec.get("shape", {}))
    if shape.get("kind") == "wing":
        shape["kind"] = "wing_panel"
        shape["left_airfoil"] = {"kind": "naca", "code": shape.pop("airfoil", "0012")}
        shape["span"] = spec.get("block", {}).get("width")
    cutting = {"speed": spec.pop("speed", None), "power": spec.pop("power", None), "kerf": 0}
    return {**spec, "shape": shape, "cutting": cutting}


Spec = Annotated[CutRequest, BeforeValidator(_upgrade)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, allow_inf_nan=False)


class Material(Setting):
    """Its own values are the normal setting."""

    id: Id
    name: Name
    careful: Setting | None = None
    """For precise parts. HeatCut fills in an estimate for both if there is none."""
    fast: Setting | None = None
    """For parts that need not be accurate."""
    photo: Annotated[
        str, Field(max_length=100_000, pattern=r"^(data:image/jpeg;base64,[A-Za-z0-9+/=]+)?$")
    ] = ""
    """Small picture, to tell foams apart by their colour."""
    note: Annotated[str, Field(max_length=500)] = ""


class Project(_Model):
    id: Id
    spec: Spec
    material: Id | None = None
    source: Annotated[str, Field(max_length=200)] = ""
    """Name of the file it was made from, as the user knows it."""
    waiting: Annotated[tuple[BlockPart, ...], Field(max_length=MAX_WAITING)] = ()
    """Parts that did not fit into the block. They are listed, but not cut."""
    unfinished: bool = False
    """The steps in Prepare were not gone through to the last one yet, so it opens at the first."""
    sketch: Annotated[tuple[tuple[float, float], ...], Field(max_length=600)] = ()
    """Outline of the left end, for the small picture in lists."""
    changed: float = 0
    """Seconds since the epoch, set when it is saved."""

    @property
    def files(self) -> set[str]:
        return step_files((*self.spec.parts, *self.waiting))


class QuickAction(_Model):
    """A button that runs a few lines of G-code, with the same checks as the console."""

    id: Id
    name: Annotated[str, Field(min_length=1, max_length=30, pattern=r"\S")]
    lines: Annotated[tuple[str, ...], Field(min_length=1, max_length=MAX_ACTION_LINES)]


class CutRecord(_Model):
    id: Id = Field(default_factory=new_id)
    project: Id | None = None
    material: str = ""
    spec: Spec
    target: Target
    started: float
    """Seconds since the epoch."""
    cutting_time: float
    """Seconds the machine was cutting, without pauses."""
    result: Literal["finished", "cancelled", "stopped"]
    """Stopped means an alarm, an emergency stop or a lost connection."""
    fraction: float
    note: Annotated[str, Field(max_length=500)] = ""


class Library(_Model):
    projects: tuple[Project, ...] = ()
    materials: tuple[Material, ...] = (
        Material(
            id="xps",
            name="XPS",
            speed=2.5,
            power=33,
            kerf=0.7,
            lag=0.2,
            note="Speed and power of the reference cut on the old machine; the rest is estimated",
        ),
    )
    actions: tuple[QuickAction, ...] = (
        QuickAction(id="park", name="Park the wire", lines=("M5", "G0 Z400 Y400", "G0 X20 A20")),
        QuickAction(id="lift", name="Lift the wire", lines=("G0 Z400 Y400",)),
        QuickAction(id="lower", name="Lower the wire", lines=("G0 Z40 Y40",)),
    )


class History(_Model):
    cuts: tuple[CutRecord, ...] = ()
    """Oldest first."""
    wire_changed: dict[Target, float] = Field(default_factory=dict)


Stored = TypeVar("Stored", bound=BaseModel)


class JsonFile(Generic[Stored]):
    """One value kept in one file, which is always replaced as a whole."""

    def __init__(self, path: Path, default: Stored) -> None:
        self._path = path
        self.current = self._load(default)

    def _load(self, default: Stored) -> Stored:
        try:
            return type(default).model_validate_json(self._path.read_bytes())
        except FileNotFoundError:
            return default
        except (OSError, ValidationError) as error:
            log.warning("cannot read %s, starting without it: %s", self._path, error)
            # Keep it, because the next save would overwrite what the user made.
            try:
                self._path.replace(self._path.with_suffix(".broken"))
            except OSError:
                pass
            return default

    def save(self, value: Stored) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".tmp")
        temporary.write_text(value.model_dump_json(indent=1))
        os.replace(temporary, self._path)
        self.current = value


class _HasId(Protocol):
    @property
    def id(self) -> str: ...


Item = TypeVar("Item", bound=_HasId)


def _with(items: tuple[Item, ...], new: Item) -> tuple[Item, ...]:
    """Replace the item with the same id, or add it at the end."""
    if any(item.id == new.id for item in items):
        return tuple(new if item.id == new.id else item for item in items)
    return (*items, new)


def _without(items: tuple[Item, ...], id: str) -> tuple[Item, ...]:
    return tuple(item for item in items if item.id != id)


class LibraryStore:
    def __init__(self, folder: Path, changed: Callable[[], None] = lambda: None) -> None:
        """`changed` is called after every change, so that open screens can reload."""
        self._library = JsonFile(folder / "library.json", Library())
        self._history = JsonFile(folder / "history.json", History())
        self._changed = changed

    @property
    def library(self) -> Library:
        return self._library.current

    @property
    def history(self) -> History:
        return self._history.current

    def uses_file(self, file: str) -> bool:
        return any(file in project.files for project in self.library.projects) or any(
            file in step_files(cut.spec.parts) for cut in self.history.cuts
        )

    def _save(self, **changes: object) -> None:
        self._library.save(self.library.model_copy(update=changes))
        self._changed()

    def _save_history(self, **changes: object) -> None:
        self._history.save(self.history.model_copy(update=changes))
        self._changed()

    def put_project(self, project: Project) -> None:
        project = project.model_copy(update={"changed": time.time()})
        self._save(projects=_with(self.library.projects, project))

    def delete_project(self, id: str) -> None:
        self._save(projects=_without(self.library.projects, id))

    def put_material(self, material: Material) -> None:
        self._save(materials=_with(self.library.materials, material))

    def delete_material(self, id: str) -> None:
        self._save(materials=_without(self.library.materials, id))

    def put_action(self, action: QuickAction) -> None:
        self._save(actions=_with(self.library.actions, action))

    def delete_action(self, id: str) -> None:
        self._save(actions=_without(self.library.actions, id))

    def add_cut(self, cut: CutRecord) -> None:
        self._save_history(cuts=(*self.history.cuts, cut)[-HISTORY_LENGTH:])

    def set_note(self, id: str, note: str) -> None:
        self._save_history(
            cuts=tuple(
                cut.model_copy(update={"note": note}) if cut.id == id else cut
                for cut in self.history.cuts
            )
        )

    def new_wire(self, target: Target) -> None:
        self._save_history(wire_changed={**self.history.wire_changed, target: time.time()})
