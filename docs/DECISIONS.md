# Decisions

Newest last. One entry per decision, with the reason.

## 2026-12-28: Sensible defaults instead of old Mach3 settings

The owner does not want to depend on the old configuration, because the mechanics may change.
Defaults follow the owner's cut volume of about 1 m x 2 m x 500 mm. The old travel limits in
SPEC.md stay as background only.

## 2026-12-28: The distance between the towers is limited

The specification only limits each axis. The wire gets longer when the towers move apart, and
only the spring can supply that length, so `limits.py` also checks the wire extension. Checking
the end points of straight moves is enough, because the extension is a convex function.

## 2026-12-28: The controller side runs whole jobs and guards the heater

Jobs are transferred completely before they start, so a slow connection cannot stall a hot wire
in the foam. The controller side turns the heater off when heartbeats stop, because the
application cannot do that after a crash.

## 2026-12-28: Pause turns the heater off, resume reheats first

This follows the rule that a hot wire must not stand still in foam. It is a proposal the owner
has not commented on yet. `heater.pause_power_fraction` and `heater.reheat_time` change it.

## 2026-12-28: Simple motion planning in the simulator

The real board does its own planning, and at cutting speeds of a few mm/s acceleration hardly
affects the result. Effort goes into limits, homing, faults and the heater first.

## 2026-12-28: The simulator uses the same control connection as the real machine

Owner's requirement. The simulator runs as its own program with a graphical view of everything
that moves, and HeatCut reaches it over the network exactly as it will reach the real board. The
protocol is still open, because it depends on which controller board is chosen.
