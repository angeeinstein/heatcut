# HeatCut

Integrated software for a CNC hot-wire cutter: slicer, machine control and a digital twin in one application.

Status: Phase 1 (virtual hot-wire cutter) in progress. See [SPEC.md](SPEC.md) for the specification.

## Virtual hot-wire cutter

```
uv run python -m heatcut.simulator
```

Opens the machine connection on port 2323 and a 3D view on <http://127.0.0.1:2380>. The view shows
what the virtual machine really does, and can cause faults such as lost steps or a broken wire.
It has no machine controls: HeatCut moves the simulator through the same connection as a real
machine. `--help` lists the options and their environment variables.

## Run HeatCut

HeatCut is a server that you use from a web browser. It starts the simulator by itself. Needs
Python 3.11 or newer, [uv](https://docs.astral.sh/uv/) and Node.js 20.19 or newer.

```
uv sync
cd ui
npm ci
npm run build
cd ..
uv run heatcut
```

Then open http://localhost:8000. Homing takes a minute or two, like on a real machine. The
simulator's own view (Machine > Open the simulator's own view) can speed up time and cause faults.

| Variable | Default | Meaning |
|---|---|---|
| `HEATCUT_HOST` | `127.0.0.1` | `0.0.0.0` makes it reachable from other devices. There is no login, so only do this in a network you trust |
| `HEATCUT_PORT` | `8000` | |
| `HEATCUT_DATA_DIR` | `data/` in the repository | Settings |
| `HEATCUT_UI_DIR` | `ui/dist` in the repository | Built browser interface |
| `HEATCUT_MACHINE_CONFIG` | built-in `machine.toml` | Machine values |
| `HEATCUT_UPDATE_STATUS` | not set | Set by the installer; shows the update button |

## Development

Needs Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run pytest
uv run mypy
uv run ruff check
```

- `src/heatcut/config/machine.toml`: machine values, each with unit and confidence
- `src/heatcut/limits.py`: travel and wire-stretch limits
- `src/heatcut/backend/base.py`: interface every controller board (and the simulator) implements
- [Control connection](docs/PROTOCOL.md): what HeatCut and the controller say to each other
- `src/heatcut/backend/grblhal.py`: connection to the simulator or a grblHAL board
- `src/heatcut/jobs.py`: from a shape to the path of the wire
- `src/heatcut/app/`: supervision of the machine, web API, start and stop of the simulator
- `ui/`: browser interface; `npm run dev` there reloads on every change
- [Decisions](docs/DECISIONS.md) and [open questions](docs/OPEN_QUESTIONS.md)
