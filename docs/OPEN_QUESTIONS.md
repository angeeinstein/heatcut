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
| `table.pin_spacing` | 0 mm (no pins) | Pattern of the holes, once the table has them |
| `table.first_pin_x` | 50 mm | The same |
| `table.first_pin_y` | 90 mm | The same |
| `table.pin_diameter` | 8 mm | The same |

## Not tied to one value

- Whether HeatCut's plugin works on a real board as it does in grblHAL's PC simulator
  ([desk test](DESK_TEST.md)).
- Final controller board and motor drivers. The existing drivers need not be kept.
- Software-controlled power supply for the wire. It should measure current, so that a broken
  wire can be detected, and must switch off without the PC.
- Type and wiring of the existing limit switches.
- Whether there will be a screen at the machine.

## Foam and wire physics

Values in `src/heatcut/config/materials.toml`. None is calibrated; see
[WIRE_PHYSICS.md](WIRE_PHYSICS.md) for the test cuts that would settle most of them.

Wire:

- `wire.air_loss`: 0.0001 W/(mm K). Test cuts at several speeds and powers.
- `wire.heat_capacity`: 0.000185 J/(mm K). Final wire.
- `wire.tension`: 10 N. Measure the spring.

XPS:

- `materials.xps.melt_energy`: 0.0069 J/mm³. Test cuts.
- `materials.xps.melt_temperature`: 160 °C. Compare with the measured wire temperature.
- `materials.xps.gap_conductance`: 0.0002 W/K. Test cuts at low speed.
- `materials.xps.drag`: 0.0001 N/mm. Measure how far the wire lags in a fast cut.

EPS:

- `materials.eps.melt_energy`: 0.0042 J/mm³. Test cuts.
- `materials.eps.melt_temperature`: 160 °C. Compare with the measured wire temperature.
- `materials.eps.gap_conductance`: 0.0002 W/K. Test cuts at low speed.
- `materials.eps.drag`: 0.0001 N/mm. Measure how far the wire lags in a fast cut.
- How wide the melted gap is for each foam, at which speed and power, and how it grows when the
  wire is slower. The slicer uses the value of the material and an exponent of 0.78 until test
  cuts give better ones.
- Whether cutting the top first, and 20 % less power below 10 mm of thickness, really keep thin
  parts straighter. Cut the same wing in both orders, with and without less power, and compare.
- How the gap narrows with less power. The slicer uses an exponent of 1.9 until test cuts give a
  better one.
- How thin foam may be before it melts through. The slicer warns below 1.5 mm.
