from pathlib import Path

from heatcut.app.gcode import read_lines
from heatcut.app.library import CutRecord, LibraryStore, Material, Project
from heatcut.config import MachineConfig
from heatcut.jobs import Block, Circle, JobSpec

SPEC = JobSpec(
    name="Disc",
    shape=Circle(diameter=50),
    block=Block(x=300, length=200, height=80, width=600),
    speed=2.5,
    power=33,
)


def test_everything_survives_a_restart(tmp_path: Path) -> None:
    changes: list[int] = []
    store = LibraryStore(tmp_path, changed=lambda: changes.append(1))
    store.put_project(Project(id="a", spec=SPEC))
    store.put_project(Project(id="b", spec=SPEC))
    store.put_project(Project(id="a", spec=SPEC.model_copy(update={"name": "New"})))
    store.delete_project("b")
    store.put_material(Material(id="eps", name="EPS", speed=3, power=25))
    store.delete_material("xps")
    store.add_cut(
        CutRecord(
            id="c",
            spec=SPEC,
            target="simulator",
            started=1,
            cutting_time=60,
            result="cancelled",
            fraction=0.4,
        )
    )
    store.set_note("c", "too short")
    store.new_wire("machine")
    assert len(changes) == 9

    again = LibraryStore(tmp_path)
    assert [p.spec.name for p in again.library.projects] == ["New"]
    assert again.library.projects[0].changed > 0
    assert [m.name for m in again.library.materials] == ["EPS"]
    assert again.history.cuts[0].note == "too short"
    assert set(again.history.wire_changed) == {"machine"}


def test_a_damaged_file_is_kept(tmp_path: Path) -> None:
    (tmp_path / "library.json").write_text("{damaged")
    store = LibraryStore(tmp_path)
    store.put_material(Material(id="eps", name="EPS", speed=3, power=25))
    assert (tmp_path / "library.broken").read_text() == "{damaged"


def test_default_actions_are_valid(tmp_path: Path, machine: MachineConfig) -> None:
    for action in LibraryStore(tmp_path).library.actions:
        assert read_lines(machine, action.lines)
