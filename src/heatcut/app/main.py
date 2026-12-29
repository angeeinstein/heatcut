"""Starts HeatCut: `heatcut`. Configured with environment variables, see README.md."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import uvicorn

from heatcut.app.api import create_app
from heatcut.app.core import Core, machine_values_path
from heatcut.app.simulator import SimulatorProcess
from heatcut.app.updates import Installed
from heatcut.config import load_machine_config


def _path(variable: str) -> Path | None:
    value = os.environ.get(variable)
    return Path(value) if value else None


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    host = os.environ.get("HEATCUT_HOST", "127.0.0.1")
    port = int(os.environ.get("HEATCUT_PORT", "8000"))
    repository = Path(__file__).parents[3]
    ui: Path | None = _path("HEATCUT_UI_DIR") or repository / "ui" / "dist"
    if ui and not (ui / "index.html").is_file():
        logging.warning("no browser interface at %s, build it first (see README.md)", ui)
        ui = None

    data_folder = _path("HEATCUT_DATA_DIR") or repository / "data"
    core = Core(
        config=load_machine_config(_path("HEATCUT_MACHINE_CONFIG")),
        data_folder=data_folder,
        # The 3D page of the simulator is reachable from wherever HeatCut is.
        simulator=SimulatorProcess(
            view_host=host, machine_values=machine_values_path(data_folder).absolute()
        ),
        update_status_file=_path("HEATCUT_UPDATE_STATUS"),
        installed=Installed(
            commit=os.environ.get("HEATCUT_COMMIT", ""),
            date=os.environ.get("HEATCUT_COMMIT_DATE", ""),
            branch=os.environ.get("HEATCUT_BRANCH", ""),
        ),
        usb_folder=_path("HEATCUT_USB_DIR"),
    )
    app = create_app(core, ui)
    logging.info("HeatCut runs at http://%s:%d", "localhost" if host == "0.0.0.0" else host, port)
    uvicorn.run(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=2)
