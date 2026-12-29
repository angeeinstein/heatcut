"""Asks the system for updates and to restart or shut down, and reports how that is going.

HeatCut runs without administrator rights. It only leaves a request file; a system service
installed with it notices the file, does the work and writes files that HeatCut can only read
(tools/update_job.py).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Literal, TypeVar, get_args

from pydantic import BaseModel, ConfigDict, ValidationError

REQUEST_TIMEOUT_S = 60.0
"""A request nobody picks up for this long is withdrawn."""

LOG_CHUNK = 200_000

RESTART_NEEDED = Path("/run/reboot-required")
"""Debian creates this when a system package was updated that needs a restart of the computer."""

State = Literal["idle", "requested", "running", "done", "failed"]
PowerAction = Literal["restart", "shutdown"]


class _Report(BaseModel):
    model_config = ConfigDict(extra="ignore")

    state: State = "idle"
    message: str = ""

    @property
    def ended_at(self) -> float | None:
        raise NotImplementedError


Report = TypeVar("Report", bound=_Report)


class UpdateStatus(_Report):
    step: str = ""
    step_number: int = 0
    step_count: int = 0
    """0 while the number of steps is not known yet."""
    started_at: float | None = None
    finished_at: float | None = None
    elapsed: float = 0.0
    """In seconds. Worked out here, because the clock of the browser can differ."""

    @property
    def ended_at(self) -> float | None:
        return self.finished_at


class Commit(BaseModel):
    commit: str
    date: str
    subject: str


class UpdateCheck(_Report):
    installed: str = ""
    """The version it was compared with."""
    checked_at: float | None = None
    count: int = 0
    commits: list[Commit] = []
    """The newest ones, newest first. Can be fewer than `count`."""

    @property
    def ended_at(self) -> float | None:
        return self.checked_at


class Installed(BaseModel):
    commit: str = ""
    date: str = ""
    branch: str = ""
    """Empty after going back to an earlier version."""


class PowerStatus(_Report):
    action: PowerAction = "restart"
    finished_at: float | None = None

    @property
    def ended_at(self) -> float | None:
        return self.finished_at


class LogPart(BaseModel):
    run: float | None
    """Which update the log is from."""
    offset: int
    """Where the next part starts."""
    text: str


class Updater:
    def __init__(self, data_folder: Path, status_file: Path | None, installed: Installed) -> None:
        self._requests = data_folder / "update"
        self._status_file = status_file
        self._ignored: dict[str, float] = {}
        self.installed = installed

    @property
    def available(self) -> bool:
        """False for a development copy, which is not managed by the installer."""
        return self._status_file is not None

    @property
    def restart_needed(self) -> bool:
        return RESTART_NEEDED.exists()

    def status(self) -> UpdateStatus:
        status = self._report(UpdateStatus, "request", self._status_file)
        if status.started_at is not None:
            status.elapsed = max(0.0, (status.finished_at or time.time()) - status.started_at)
        return status

    def check(self) -> UpdateCheck:
        file = self._status_file and self._status_file.with_name("check.json")
        check = self._report(UpdateCheck, "check", file)
        if check.state == "done" and check.installed != self.installed.commit:
            return UpdateCheck()  # from before the last update
        return check

    def power(self) -> PowerStatus:
        file = self._status_file and self._status_file.with_name("power.json")
        status = PowerStatus()
        for action in get_args(PowerAction):
            found = self._report(PowerStatus, action, file)
            if found.state == "requested":
                return found.model_copy(update={"action": action})
            if found.state != "idle":
                status = found
        if status.state == "done" and time.time() - (status.finished_at or 0) > REQUEST_TIMEOUT_S:
            return PowerStatus()  # something held it up, and HeatCut still runs
        return status

    @property
    def stopping(self) -> bool:
        """The computer is about to restart or shut down."""
        return self.power().state in ("requested", "running", "done")

    def _report(self, kind: type[Report], request: str, file: Path | None) -> Report:
        if file is None:
            return kind()
        path = self._requests / request
        try:
            age = time.time() - path.stat().st_mtime
        except FileNotFoundError:
            pass
        else:
            if age < REQUEST_TIMEOUT_S:
                return kind(state="requested")
            path.unlink(missing_ok=True)
            self._ignored[request] = time.time()
        try:
            report = kind.model_validate_json(file.read_bytes())
        except (OSError, ValidationError):
            report = kind()
        ignored = self._ignored.get(request)
        if ignored and report.state != "running" and (report.ended_at or 0) < ignored:
            return kind(state="failed", message="The update service did not react to the request.")
        return report

    @property
    def in_progress(self) -> bool:
        return self.status().state in ("requested", "running")

    def log(self, run: float | None, offset: int) -> LogPart:
        """The log from `offset`, or from its start if `run` is not the last update."""
        current = self.status().started_at
        if self._status_file is None or current is None:
            return LogPart(run=None, offset=0, text="")
        offset = offset if run == current else 0
        try:
            with open(self._status_file.with_name("log.txt"), "rb") as file:
                file.seek(offset)
                data = file.read(LOG_CHUNK)
        except OSError:
            data = b""
        data = data[: data.rfind(b"\n") + 1]  # only whole lines
        return LogPart(
            run=current, offset=offset + len(data), text=data.decode("utf-8", errors="replace")
        )

    def request(self) -> None:
        self._ask("request")

    def request_check(self) -> None:
        self._ask("check")

    def request_power(self, action: PowerAction) -> None:
        self._ask(action)

    def _ask(self, request: str) -> None:
        self._ignored.pop(request, None)
        self._requests.mkdir(parents=True, exist_ok=True)
        (self._requests / request).touch()
