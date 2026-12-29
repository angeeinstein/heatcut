"""What the user keeps: projects, materials, quick actions and the history of cuts."""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Generic, Literal, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from heatcut.jobs import JobSpec

log = logging.getLogger(__name__)

HISTORY_LENGTH = 1000
MAX_ACTION_LINES = 50

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{1,64}$")]
Name = Annotated[str, Field(min_length=1, max_length=80, pattern=r"\S")]
Target = Literal["simulator", "machine"]


def new_id() -> str:
    return uuid.uuid4().hex


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, allow_inf_nan=False)


class Material(_Model):
    id: Id
    name: Name
    speed: Annotated[float, Field(gt=0, le=100)]
    """Cutting speed in mm/s."""
    power: Annotated[float, Field(gt=0, le=10000)]
    """Wire power in W."""
    note: Annotated[str, Field(max_length=500)] = ""


class Project(_Model):
    id: Id
    spec: JobSpec
    material: Id | None = None
    changed: float = 0
    """Seconds since the epoch, set when it is saved."""


class QuickAction(_Model):
    """A button that runs a few lines of G-code, with the same checks as the console."""

    id: Id
    name: Annotated[str, Field(min_length=1, max_length=30, pattern=r"\S")]
    lines: Annotated[tuple[str, ...], Field(min_length=1, max_length=MAX_ACTION_LINES)]


class CutRecord(_Model):
    id: Id = Field(default_factory=new_id)
    project: Id | None = None
    material: str = ""
    spec: JobSpec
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
            id="xps", name="XPS", speed=2.5, power=33, note="Reference cut on the old machine"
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
