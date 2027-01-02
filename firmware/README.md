# Firmware for the controller board

The board runs [grblHAL](https://github.com/grblHAL) with HeatCut's plugin, `heatcut/`. The plugin
adds what grblHAL does not have: whole jobs that are checked before they start, the heartbeat, the heat
of the wire and its measurement. The connection is described in [PROTOCOL.md](../docs/PROTOCOL.md).

## State

| | |
|---|---|
| Run with HeatCut in grblHAL's PC simulator | homing, jogs, whole cuts, pause, STOP and continue, freeing the wire, speed and heat changes, emergency stop, pulled cable, broken wire, stuck switch |
| Compared with HeatCut's own reader on a PC | several thousand jobs, good and faulty |
| Only compiled | Octopus Pro V1.1 (H723) with TMC5160, with and without the current sensor |
| Never run at all | the driver of the INA228 current sensor, and anything on a real board |

Start with the [desk test](../docs/DESK_TEST.md).

## Build it for the Octopus Pro V1.1 (H723)

```
firmware/octopus-pro/build.sh ~/heatcut-firmware          # without a current sensor
firmware/octopus-pro/build.sh ~/heatcut-firmware sensor   # with an INA228 on the I2C connector
```

It needs git, [uv](https://docs.astral.sh/uv/) and the internet, and takes a few minutes the first time.

| Use | Connector |
|---|---|
| Motors: left X, right Z, left Z, right X | motor 1, 2, 3, 4 |
| Home switches, in the same order | the first four endstop inputs (PG6, PG9, PG10, PG11) |
| Emergency stop, second contact | TB (PF3) |
| Heat of the wire (PWM), to the external MOSFET | FAN0 (PA8) |
| Current sensor | I2C (PB8, PB9) |

These come from grblHAL's file for the board. Compare them with the board's pinout before wiring.

The switches must be normally closed, between the input and ground. An open input counts as pressed,
so a broken cable stops the machine.

## Set it up

```
python -m heatcut.backend.board                          # shows the settings
python -m heatcut.backend.board --device /dev/ttyACM0    # stores them on the board
```

Add `--shunt 15` for a sensor with a shunt of 15 milliohm. Until this is done, the board allows 0 W.
HeatCut must not be connected at the same time. On an installed HeatCut, run it with the Python of the
installation, and with `--values` for the machine values that were changed in the interface. Motor
current (`$140` to `$143`, in mA) and microsteps (`$150` to `$153`) depend on the motors and are not set.

## Another board

Add the folder `heatcut/` to the grblHAL driver of the board and build it with `N_AXIS=4`, `ADD_MY_PLUGIN`
and an emergency stop input (`ESTOP_ENABLE=1`). The board needs a PWM output for a spindle. The options
are in `heatcut/heatcut.h`.

## Test it without a board

```
firmware/simulator/build.sh /tmp/heatcut-grblhal
HEATCUT_GRBLHAL_SIM=/tmp/heatcut-grblhal/heatcut-grblhal uv run pytest -n 4 tests/test_grblhal_plugin.py
```

`simulator/board.c` pretends to be the machine: switches, wire, sensor, and faults on request.

The plugin is under the GNU General Public License 3, like grblHAL, because it becomes part of it.
