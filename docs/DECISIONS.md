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
protocol was open at first; see the next entry.

## 2026-12-28: grblHAL protocol over TCP, with a few additions

grblHAL is open-source firmware for many boards, and most of what we need is standard there. Job
upload, heartbeat and heater measurements are not, and need a plugin on a real board. A Duet
would need its own backend instead. Details are in PROTOCOL.md.

## 2026-12-28: The simulator's page has no machine controls

HeatCut is the main program and starts and stops the simulator as a separate process. All control
goes through the machine connection, so the simulator is used exactly like the real machine. Its
own page shows the true state and causes faults, which HeatCut must not see.

## 2026-12-28: Both towers home together

Their positions are unknown before homing, so homing one after the other could overstretch the
wire. Homing vertically and then horizontally, always with both towers, never increases the
distance they started with. A switch that is stuck on is found before anything moves far.

## 2026-12-28: three.js is included in the repository

The simulator page works without internet access and without a build step. Version 0.180.0, MIT
licence, in `src/heatcut/simulator/static/vendor`.
