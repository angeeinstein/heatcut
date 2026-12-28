# Open questions

Every value marked `assumed` or `placeholder` in `src/heatcut/config/machine.toml` is listed
here. A test keeps both in step.

| Value | Current | What would settle it |
|---|---|---|
| `horizontal.min_position` | 0 mm | Choice of origin |
| `horizontal.max_speed` | 30 mm/s | Motor and driver choice, then a test |
| `horizontal.acceleration` | 100 mm/s² | Motor and driver choice, then a test |
| `horizontal.steps_per_mm` | 80 | Final belt, pulley and microstepping |
| `horizontal.home_position` | 0 mm | Where the home switches are |
| `horizontal.homing_speed` | 15 mm/s | Test on the machine |
| `horizontal.homing_latch_speed` | 2 mm/s | Test on the machine |
| `horizontal.homing_backoff` | 5 mm | Switch type |
| `vertical.min_position` | 0 mm | How close the wire gets to the table |
| `vertical.max_speed` | 15 mm/s | Motor and driver choice, then a test |
| `vertical.acceleration` | 100 mm/s² | Motor and driver choice, then a test |
| `vertical.steps_per_mm` | 400 | Final lead screw and microstepping |
| `vertical.home_position` | 0 mm | Where the home switches are |
| `vertical.homing_speed` | 8 mm/s | Test on the machine |
| `vertical.homing_latch_speed` | 1 mm/s | Test on the machine |
| `vertical.homing_backoff` | 3 mm | Switch type |
| `wire.diameter` | 0.25 mm | Measure it, or choose a new wire |
| `wire.max_extension` | 40 mm | Spring choice, driven by the largest sweep and taper to be cut |
| `heater.max_voltage` | 36 V | Power supply choice |
| `heater.max_current` | 2 A | Power supply choice |
| `heater.max_power` | 50 W | Power supply choice |
| `heater.link_timeout` | 1 s | Controller choice |
| `heater.max_stationary_hot` | 5 s | Test cuts |
| `heater.pause_power_fraction` | 0 (off) | Owner's view on pausing, then test cuts |
| `heater.reheat_time` | 3 s | Test cuts |

## Not tied to one value

- Control connection shared by the simulator and the real board (see DECISIONS.md).
- Final controller board and motor drivers. The existing drivers need not be kept.
- Software-controlled power supply for the wire. It should measure current, so that a broken
  wire can be detected, and must switch off without the PC.
- Type and wiring of the existing limit switches.
- Whether there will be a screen at the machine.
- How to home without overstretching the wire when the towers start far apart, because their
  positions are unknown at that moment. To be worked out with the simulator.
