import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from heatcut.app.api import create_app
from heatcut.app.core import Core
from heatcut.app.simulator import SimulatorProcess
from heatcut.app.usb import UsbError, UsbSticks
from heatcut.config import MachineConfig


@pytest.fixture
def usb(tmp_path: Path) -> Path:
    """What the system service leaves for a stick that works and one that does not."""
    folder = tmp_path / "usb"
    (folder / "sdb1" / "Wings").mkdir(parents=True)
    (folder / "sdb1" / "System Volume Information").mkdir()
    (folder / "sdb1" / "Flügel 1.STEP").write_bytes(b"ISO-10303-21;")
    (folder / "sdb1" / "holiday.jpg").write_bytes(b"private")
    (folder / "sdb1" / "Wings" / "a.dxf").write_bytes(b"0")
    (folder / "sdb1.json").write_text(json.dumps({"id": "sdb1", "name": "KINGSTON"}))
    (folder / "sdc1.json").write_text(json.dumps({"id": "sdc1", "name": "MAC", "problem": "No."}))
    return folder


def test_shows_only_files_that_can_be_opened(usb: Path) -> None:
    content = UsbSticks(usb).open_folder("sdb1", "")
    assert content.folders == ["Wings"]
    assert [file.name for file in content.files] == ["Flügel 1.STEP"]
    assert [file.name for file in UsbSticks(usb).open_folder("sdb1", "Wings").files] == ["a.dxf"]
    with pytest.raises(UsbError):
        UsbSticks(usb).file("sdb1", "holiday.jpg")


def test_nothing_outside_the_stick_can_be_read(usb: Path, tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("secret")
    (usb / "sdb1" / "link.txt").symlink_to(tmp_path / "secret.txt")
    (usb / "sdb1" / "out").symlink_to(tmp_path)
    sticks = UsbSticks(usb)
    for path in ("../../secret.txt", str(tmp_path / "secret.txt"), "link.txt", "out/secret.txt"):
        with pytest.raises(UsbError):
            sticks.file("sdb1", path)
    for path in ("..", "/", "out"):
        with pytest.raises(UsbError):
            sticks.open_folder("sdb1", path)
    assert sticks.open_folder("sdb1", "").folders == ["Wings"]
    for stick in ("..", ".", "sdc1", "sdz9"):
        with pytest.raises(UsbError):
            sticks.open_folder(stick, "")


def test_stick_pulled_out(usb: Path) -> None:
    sticks = UsbSticks(usb)
    (usb / "sdb1" / "Flügel 1.STEP").unlink()
    with pytest.raises(UsbError):
        sticks.file("sdb1", "Flügel 1.STEP")
    (usb / "sdb1.json").unlink()
    with pytest.raises(UsbError, match="not plugged in"):
        sticks.open_folder("sdb1", "")


def test_not_installed() -> None:
    assert UsbSticks(None).list() == []
    assert UsbSticks(Path("/does/not/exist")).list() == []


def test_api(usb: Path, machine: MachineConfig, tmp_path: Path) -> None:
    core = Core(machine, tmp_path / "data", SimulatorProcess(), usb_folder=usb)
    client = TestClient(create_app(core))  # without `with`, so that no simulator is started
    assert client.get("/api/usb/sdb1").json()["folders"] == ["Wings"]
    answer = client.get("/api/usb/sdb1/file", params={"path": "Flügel 1.STEP"})
    assert answer.content == b"ISO-10303-21;"
    assert answer.headers["content-disposition"].startswith("attachment")
    gone = client.get("/api/usb/sdz1")
    assert gone.status_code == 409
    assert "not plugged in" in gone.json()["detail"]
