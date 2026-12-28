# HeatCut: Specification

Integrated software for a CNC hot-wire cutter: slicer, machine control and a digital twin in one application.

## 0. How to read this document

- **Section 2 (core principles) is binding.** Change it only after agreement with the project owners.
- **Everything else describes current ideas**, not fixed requirements. Details are expected to change during development. If something else turns out better, propose it or do it, and note the reason briefly in `docs/DECISIONS.md`.
- The owners' current instructions always take precedence over this document. Never refuse or argue against a reasonable request only because this document describes something different.
- Work phase by phase (section 5) and stop after each phase for review.

## 1. Goal

Today the machine is run with Profili (airfoil G-code), Mach3 on Windows XP and a manually operated lab power supply. HeatCut replaces all of that with one application that is about as easy to use as a modern consumer 3D printer:

1. choose a STEP file, or define a shape such as a wing directly in the application
2. check the preview and choose the material
3. start the cut

The machine is used mainly for wing and fuselage cores, but it can cut any shape a hot wire can produce (for example large foam letters). Do not tie the design to wings only.

## 2. Core principles (binding)

1. **One application.** Slicing, preview, manual control, homing, wire heating and job control live in one system with one user interface. No separate CAM tool, no separate machine-control program, no Windows desktop software in the loop. Background services are fine.
2. **G-code is an internal detail.** It may be visible for diagnostics, but normal use never requires handling it.
3. **The controller board is replaceable.** All board-specific code sits behind one small backend interface. The board's own interface, if it has one, is not part of the user workflow. The first backend is the simulator. The final board is not decided (candidates: Duet 3, a grblHAL board).
4. **Reported state versus ground truth.** The control software may use only what a real controller could report. The simulator's internal truth (true position after lost steps, wire bow, wire temperature, foam shape) is available only to its own visualisation and to tests.
5. **Safe wire heating.** The heater is switched off on emergency stop, alarm, cancel, job end and loss of connection. A hot wire must not stay on a stationary spot in the foam for long. The real machine additionally gets a hardware emergency stop that cuts motor and heater power independently of software.
6. **No invented machine data.** Unknown values go into configuration with a confidence marker and into `docs/OPEN_QUESTIONS.md`.
7. **English** for all code, identifiers, comments and documentation.

## 3. The machine (current knowledge)

Store these values in configuration, never hard-coded.

| Item | Value | Confidence |
|---|---|---|
| Layout | two towers left and right of a flat table, each moving horizontally and vertically, independently | known |
| Footprint | approx. 2 x 3 m | approximate |
| Wire span between holders | approx. 1080 mm | measured |
| Usable cutting length | up to approx. 1000 mm | approximate |
| Planned cut volume | approx. 1 m x 2 m, 500 mm high | approximate, from the owner; wire across the 1 m side, towers travel along the 2 m side |
| Horizontal travel | approx. -10 to 1400 mm | from old Mach3 soft limits |
| Vertical travel | approx. -5 to 940 mm | from old Mach3 soft limits |
| Drives | steppers; horizontal probably belt, vertical lead screw | from photos |
| Wire tension | spring at one holder | known, force unknown |
| Wire | 22.7 ohm over full span, probably NiCr 0.25 mm | measured / estimated |
| Reference cut | XPS, 27.0 V, 1.24 A, programmed feed 150 mm/min, good result | measured |
| Limit switches | sensors present and apparently wired, never used | to verify |
| Speeds, accelerations, steps/mm, motor current | unknown | placeholders |

Note on the reference cut: how the old controller interpreted feed with four moving axes is unknown, so the real wire speed was roughly 106 to 150 mm/min.

Suggested conventions: `x` horizontal travel, `y` along the wire (left tower at `y = 0`), `z` up from the table; axes `left_x`, `left_z`, `right_x`, `right_z`. The mapping to G-code letters is configuration (the old machine used X/Z and A/Y). Units mm, s, W, degrees C.

## 4. Current architecture idea

```
 Browser UI  (screen at the machine and/or laptop/tablet)
      |
 Application backend: jobs, machine state, safety logic, slicer, materials
      |
 MachineBackend interface
   |- SimulatorBackend     (first)
   |- board backend        (later: Duet, grblHAL, ...)
```

- The simulator runs as its own process, reached like a real board. For tests it can also run in-process with a virtual clock (faster than real time, deterministic).
- Whether there will be a screen or touchscreen at the machine is open. The UI should work well on touch and on a normal laptop.
- Suggested stack: Python backend (FastAPI), React + TypeScript UI, three.js for 3D, OpenCascade (build123d or OCP) for STEP later. The owner's repository `angeeinstein/windtunnel-controller` uses a similar stack; follow its conventions where sensible, do not modify it.
- Target: Linux on an ordinary office mini PC; development also on Windows.

## 5. Phases

### Phase 1: Virtual hot-wire cutter (build this first)

A simulator that accepts G-code and behaves like controller plus mechanics, with a simple 3D view. Ideas for its scope:

- **G-code:** the subset a hot-wire job needs (linear moves, dwell, absolute/relative, inverse-time feed, homing, offsets, heater on/off, program end). Clear errors for unknown commands.
- **Feed definition:** make the meaning of F with four moving axes explicit and configurable.
- **Motion planning:** coordinated four-axis moves with acceleration limits and look-ahead, so that a profile of hundreds of short segments runs smoothly. Feed hold and resume.
- **Mechanics:** end stops, lost steps, random misaligned start position.
- **Switches and homing:** per-axis home switches with some repeatability noise; homing squares the wire; soft limits after homing; jobs checked against limits before they start.
- **States and faults:** a clear state machine (not homed, homing, idle, running, paused, alarm, emergency stop ...), and faults that can be injected (switch stuck, lost steps, wire broken, connection lost, emergency stop).
- **3D view and test panel:** table, towers, wire; true position and reported position distinguishable; jog with both towers together as the normal case and single tower as a separate mode; load and run G-code; time factor.

Suggested checks as automated tests (adjust tolerances if they prove unrealistic): moves end on target and all axes finish together; trapezoid timing matches the analytical result; a many-segment circle holds its feed; homing from random misalignment ends square; out-of-limit jobs are rejected before motion; hold/resume gives the same path; lost steps are invisible to the control side until re-homing; a broken switch ends in an alarm, not endless motion; emergency stop always stops motion and heater; same seed gives same result.

Include example jobs: rectangle, circle, symmetric airfoil, tapered wing with different left and right paths.

**Stop after Phase 1 and wait for review.**

### Later phases (sketches, to be refined when we get there)

2. **Foam and ideal cutting:** foam block on the table, kerf, separated pieces, comparison of the result with the target shape.
3. **Wire physics:** wire lag, temperature and kerf as functions of speed and power, clearly marked as uncalibrated, plus a way to fit parameters to real test cuts.
4. **Application and UI:** the simple main workflow (file, preview, cut), manual control, pre-cut checks, diagnostics, material profiles.
5. **Slicer:** STEP import and parametric shapes (for example a wing from two airfoils with chord, span, sweep, twist); check whether a shape can be cut with a straight wire; kerf compensation; projection to the two towers; speed and heater power per segment. Main regression test: slice, cut in the simulator, compare with the original.
6. **Real hardware:** backend for the chosen board, same tests against the real board.

Ideas that may come later: camera to check the block position, wire contact sensing for zeroing, load cells at the wire holders, automatic material calibration cut.

## 6. Open questions

Motor rated current, steps per mm, achievable speed and acceleration, type and wiring of the existing sensors, spring force and wire diameter, final controller board, whether there will be a screen at the machine.
