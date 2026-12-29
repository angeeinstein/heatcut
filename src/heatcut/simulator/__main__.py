"""Start the virtual hot-wire cutter: `python -m heatcut.simulator`."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from pathlib import Path

import uvicorn

from heatcut.config import load_machine_config
from heatcut.simulator.controller import Controller
from heatcut.simulator.server import SimulatorServer
from heatcut.simulator.settings import SimulatorSettings
from heatcut.simulator.view import create_app


def _arguments() -> argparse.Namespace:
    env = os.environ.get
    parser = argparse.ArgumentParser(
        prog="python -m heatcut.simulator",
        description="Virtual hot-wire cutter. Options override the environment variables.",
    )
    parser.add_argument("--host", default=env("HEATCUT_SIM_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=env("HEATCUT_SIM_PORT", "2323"))
    parser.add_argument("--view-host", default=env("HEATCUT_SIM_VIEW_HOST", "127.0.0.1"))
    parser.add_argument("--view-port", type=int, default=env("HEATCUT_SIM_VIEW_PORT", "2380"))
    parser.add_argument("--config", type=Path, default=env("HEATCUT_MACHINE_CONFIG") or None)
    parser.add_argument("--values", type=Path, default=env("HEATCUT_MACHINE_VALUES") or None)
    parser.add_argument("--seed", type=int, default=1, help="start position and switch noise")
    return parser.parse_args()


async def _serve(arguments: argparse.Namespace) -> None:
    config = load_machine_config(arguments.config, arguments.values)
    server = SimulatorServer(Controller(config, SimulatorSettings(seed=arguments.seed)))
    view = uvicorn.Server(
        uvicorn.Config(
            create_app(server),
            host=arguments.view_host,
            port=arguments.view_port,
            log_level="warning",
            timeout_graceful_shutdown=1,
        )
    )
    async with server.running(arguments.host, arguments.port):
        logging.info("3D view on http://%s:%d", arguments.view_host, arguments.view_port)
        await view.serve()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        asyncio.run(_serve(_arguments()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
