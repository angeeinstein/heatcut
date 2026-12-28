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
- [Decisions](docs/DECISIONS.md) and [open questions](docs/OPEN_QUESTIONS.md)
