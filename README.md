# HeatCut

Integrated software for a CNC hot-wire cutter: slicer, machine control and a digital twin in one application.

Status: Phase 1 (virtual hot-wire cutter) in progress. See [SPEC.md](SPEC.md) for the specification.

## Install on a Linux machine

On a clean Debian 13 (a PC, a virtual machine or a container that runs systemd), as your normal
user:

```bash
curl -fsSL https://raw.githubusercontent.com/angeeinstein/heatcut/main/install.sh | bash
```

It asks for the time zone, installs everything and starts HeatCut now and at every boot. Then open
`http://<address of the machine>/` in a browser. The same command later installs the newest
version. A minimal Debian may lack `curl` and `sudo`: as root, run
`apt install curl sudo && adduser <your user> sudo`, then log in again. As root the command works
too, for example in a container.

**Proxmox container:** create it from the Debian 13 template, unprivileged and with "Nesting" on
(systemd needs it), with 2 cores, 2 GB of memory and 8 GB of disk. In its console, as root, run
`apt update && apt install -y curl`, then the command above.

**Another branch:** put its name into the address and before `bash`, for example
`curl -fsSL https://raw.githubusercontent.com/angeeinstein/heatcut/my-branch/install.sh | HC_BRANCH=my-branch bash`.
Updates then follow that branch, until you run the command with `HC_BRANCH=main`.

**With its own screen:** on a PC without a desktop, the installer asks whether its screen should show
HeatCut and nothing else. `./heatcut touchscreen on` and `./heatcut touchscreen off` change that
later. HeatCut then opens there at every start, with a keyboard on the screen. To try how that
looks, open `http://<address of the machine>/?screen=touch` in any browser.

**USB sticks:** plug a stick into the computer that runs HeatCut and press *Open file*. FAT32, exFAT
and NTFS work. HeatCut only reads from it, so it can be pulled out at any time. A stick in your own
laptop or tablet works like any other file there. In a container, only the latter is possible.

There is no login, so everyone in the same network can operate the machine. Use it only in a
network you trust. Changes to the settings, materials and quick actions and installing updates need
the admin PIN. It is `1234` until you change it under Settings, Admin PIN. `./heatcut info` shows it
if it was forgotten.

In the checkout (`~/heatcut`):

| Command | What it does |
|---|---|
| `./heatcut update` | Get the newest version and apply it, like Install update in HeatCut |
| `./heatcut apply` | Repair: apply this version again (safe at any time) |
| `./heatcut rollback` | Back to the version before the last update |
| `./heatcut info` | Address, version, state and admin PIN |
| `./heatcut touchscreen on\|off` | Show HeatCut on this computer's own screen |
| `./heatcut logs [app\|update\|touchscreen\|usb]` | Logs |

The same is in HeatCut under Settings, Software update: it looks for a new version, lists what
changed, and shows the progress and the full log while it installs.

Settings, Restart and shut down, does that for the whole computer (or container). It needs the
admin PIN and is refused while the machine moves or an update runs.

Updates restart HeatCut, so they are refused while a job runs. Settings and jobs are in
`/var/lib/heatcut` and are never touched by an update. Settings of the machine itself, such as the
port, go in `config/local.yml`; all of them are described in
[ansible/group_vars/all/main.yml](ansible/group_vars/all/main.yml).

## Virtual hot-wire cutter

```
uv run python -m heatcut.simulator
```

Opens the machine connection on port 2323 and a 3D view on <http://127.0.0.1:2380>. The view shows
what the virtual machine really does, and can cause faults such as lost steps or a broken wire.
It has no machine controls: HeatCut moves the simulator through the same connection as a real
machine. Put a foam block on its table to see the cut, the pieces that come free and, if a wanted shape is
known, how far they are off. The wire physics behind it is
[estimated and not calibrated](docs/WIRE_PHYSICS.md). `--help` lists the options and their environment variables.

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
Dashboard shows the simulated foam and can speed up simulated time. The simulator's own view
(Settings > Connection > Open in a new tab) can also cause faults.

| Variable | Default | Meaning |
|---|---|---|
| `HEATCUT_HOST` | `127.0.0.1` | `0.0.0.0` makes it reachable from other devices. There is no login, so only do this in a network you trust |
| `HEATCUT_PORT` | `8000` | |
| `HEATCUT_DATA_DIR` | `data/` in the repository | Settings, projects, their STEP files, materials, quick actions, history of cuts and changed machine values |
| `HEATCUT_UI_DIR` | `ui/dist` in the repository | Built browser interface |
| `HEATCUT_MACHINE_CONFIG` | built-in `machine.toml` | Default machine values; changes made in the settings are kept in the data directory |
| `HEATCUT_UPDATE_STATUS` | not set | Set by the installer; turns on updates in the settings |
| `HEATCUT_USB_DIR` | not set | Set by the installer; where the USB sticks of this computer are opened |
| `HEATCUT_COMMIT`, `HEATCUT_COMMIT_DATE`, `HEATCUT_BRANCH` | not set | Set by the installer; the installed version |

## Controller board on USB

Under Settings, Connection, choose *Real machine* and *USB*. HeatCut finds the board by itself if it is
the only USB device of its kind, and connects again when the cable was pulled out. The board needs
grblHAL with [HeatCut's plugin](firmware/README.md). Without it, HeatCut says so and does not move
anything. No real board has been tried yet; the first time should be the [desk test](docs/DESK_TEST.md).

The installer gives HeatCut access to the port. Without the installer, your user must be in the group
`dialout`. A container needs the port passed through to it.

## Development

Needs Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run pytest -n auto
uv run mypy
uv run ruff check
```

- `src/heatcut/config/machine.toml`: machine values, each with unit and confidence
- `src/heatcut/limits.py`: travel and wire-stretch limits
- `src/heatcut/backend/base.py`: interface every controller board (and the simulator) implements
- [Control connection](docs/PROTOCOL.md): what HeatCut and the controller say to each other
- `src/heatcut/backend/grblhal.py`: connection to the simulator or a grblHAL board
- `src/heatcut/backend/link.py`: the network and USB under that connection
- `src/heatcut/backend/board.py`: stores the machine's values on a new board
- `firmware/`: [HeatCut's plugin for grblHAL](firmware/README.md), and how to test it without a board
- `src/heatcut/slicer/`: from STEP files, wings, text and drawings to the path of the wire, also for several parts in one block
- `src/heatcut/jobs.py`: from the path of the wire to the program for the controller
- `src/heatcut/edited.py`: checks programs that the user edited and writes them for the controller
- `src/heatcut/app/admin.py`: the admin PIN, and how a new setting is protected with it
- `src/heatcut/app/gcode.py`: G-code that the user types, for the console and the quick actions
- `src/heatcut/app/`: supervision of the machine, web API, start and stop of the simulator
- `tools/usb_stick.py`, `src/heatcut/app/usb.py`: USB sticks in the computer that runs HeatCut
- `ui/src/files.tsx`: use `pickFile` or `pickFiles` wherever files are opened, so that it also works from those sticks
- `install.sh`, `heatcut`, `ansible/`, `tools/update_job.py`: installer, updates, restart and shutdown; check changes with `shellcheck install.sh heatcut`
  and `ansible-lint -c ansible/ansible-lint.yml ansible/site.yml`
- `ui/`: browser interface; `npm run dev` there reloads on every change
- [Decisions](docs/DECISIONS.md) and [open questions](docs/OPEN_QUESTIONS.md)
