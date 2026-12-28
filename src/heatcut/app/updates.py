"""Asks the system to update HeatCut, and reports how that is going.

HeatCut runs without administrator rights. It only leaves a request file; a system service
installed with it notices the file, runs the update and writes a status file.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

REQUEST_TIMEOUT_S = 60.0
"""A request nobody picks up for this long is withdrawn."""


class UpdateStatus(BaseModel):
    model_config = ConfigDict(extra="ignore")

    state: Literal["idle", "requested", "running", "done", "failed"] = "idle"
    message: str = ""
    finished_at: float | None = None


class Updater:
    def __init__(self, data_folder: Path, status_file: Path | None) -> None:
        self._request = data_folder / "update" / "request"
        self._status_file = status_file
        self._ignored: float | None = None

    @property
    def available(self) -> bool:
        """False for a development copy, which is not managed by the installer."""
        return self._status_file is not None

    def status(self) -> UpdateStatus:
        if self._status_file is None:
            return UpdateStatus()
        try:
            age = time.time() - self._request.stat().st_mtime
        except FileNotFoundError:
            pass
        else:
            if age < REQUEST_TIMEOUT_S:
                return UpdateStatus(state="requested", message="The update is about to start.")
            self._request.unlink(missing_ok=True)
            self._ignored = time.time()
        try:
            status = UpdateStatus.model_validate_json(self._status_file.read_bytes())
        except (OSError, ValidationError):
            status = UpdateStatus()
        if self._ignored and status.state != "running":
            if (status.finished_at or 0) < self._ignored:
                return UpdateStatus(
                    state="failed", message="The update service did not react to the request."
                )
        return status

    @property
    def in_progress(self) -> bool:
        return self.status().state in ("requested", "running")

    def request(self) -> None:
        self._ignored = None
        self._request.parent.mkdir(parents=True, exist_ok=True)
        self._request.touch()
