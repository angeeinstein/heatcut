"""USB sticks that are plugged into the computer HeatCut runs on.

HeatCut has no administrator rights. A system service installed with it (tools/usb_stick.py) opens
every stick read-only in a folder that HeatCut can read, and describes it in a file beside it. As
nothing is ever written to a stick, it can be pulled out at any time.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

SHOWN = {".step", ".stp", ".dxf", ".svg", ".dat", ".txt"}
"""Files that HeatCut can open. Others are neither listed nor sent."""
MAX_ENTRIES = 2000


class UsbError(Exception):
    """The message is written for the user."""


class Stick(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    problem: str = ""
    """Why it cannot be read, if so."""


class UsbFile(BaseModel):
    name: str
    size: int
    changed: float | None
    """Seconds since the epoch."""


class UsbFolder(BaseModel):
    folders: list[str]
    files: list[UsbFile]
    complete: bool
    """False if there are too many entries to show all of them."""


def _hidden(name: str) -> bool:
    return name.startswith((".", "$")) or name == "System Volume Information"


class UsbSticks:
    def __init__(self, folder: Path | None) -> None:
        """`folder` is where the system service opens the sticks, if it is installed."""
        self._folder = folder

    def list(self) -> list[Stick]:
        if self._folder is None:
            return []
        sticks = []
        for file in sorted(self._folder.glob("*.json")):
            try:
                sticks.append(Stick.model_validate_json(file.read_bytes()))
            except (OSError, ValidationError):
                continue  # pulled out just now
        return sticks

    def _find(self, stick: str, path: str) -> Path:
        if self._folder is None or stick not in {s.id for s in self.list() if not s.problem}:
            raise UsbError("The USB stick is not plugged in any more.")
        root = (self._folder / stick).resolve()
        try:
            found = (root / path).resolve()
        except (OSError, RuntimeError, ValueError) as error:
            raise _unreadable() from error
        # A stick can hold links to anywhere on this computer.
        if not found.is_relative_to(root):
            raise UsbError("This is not on the USB stick.")
        return found

    def open_folder(self, stick: str, path: str) -> UsbFolder:
        folders: list[str] = []
        files: list[UsbFile] = []
        try:
            entries = sorted(self._find(stick, path).iterdir(), key=lambda e: e.name.casefold())
            for entry in entries:
                if _hidden(entry.name) or entry.is_symlink():
                    continue
                if len(folders) + len(files) == MAX_ENTRIES:
                    return UsbFolder(folders=folders, files=files, complete=False)
                if entry.is_dir():
                    folders.append(entry.name)
                elif entry.suffix.lower() in SHOWN:
                    about = entry.stat()
                    files.append(
                        UsbFile(name=entry.name, size=about.st_size, changed=_time(about.st_mtime))
                    )
        except OSError as error:
            raise _unreadable() from error
        return UsbFolder(folders=folders, files=files, complete=True)

    def file(self, stick: str, path: str) -> Path:
        found = self._find(stick, path)
        try:
            if found.suffix.lower() in SHOWN and found.is_file():
                with found.open("rb") as file:
                    file.read(1)
                return found
        except OSError as error:
            raise _unreadable() from error
        raise UsbError("This file is not on the USB stick.")


def _time(seconds: float) -> float | None:
    """Without the made-up dates of files that have none."""
    return seconds if seconds > datetime(1990, 1, 1).timestamp() else None


def _unreadable() -> UsbError:
    return UsbError("The USB stick could not be read. Plug it in again.")
