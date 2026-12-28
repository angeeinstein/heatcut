# HeatCut

Integrated software for a CNC hot-wire cutter: slicer, machine control and a digital twin in one application.

Status: Phase 1 (virtual hot-wire cutter) in progress. See [SPEC.md](SPEC.md) for the specification.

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
- [Decisions](docs/DECISIONS.md) and [open questions](docs/OPEN_QUESTIONS.md)
