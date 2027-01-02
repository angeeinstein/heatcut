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

## 2026-12-28: HeatCut is the main program, the simulator an add-on

Owner's decision. HeatCut starts and stops the simulator and owns settings and updates. The
simulator stays a separate process that is reached only over the network connection, so nothing
in HeatCut can depend on what only a simulator knows. The user chooses between simulator and real
machine in the interface.

## 2026-12-28: One loop sends the heartbeat and reads the status

If the application hangs or the status stops coming, the heartbeat stops as well, and the
controller turns the heater off.

## 2026-12-28: A held jog button must be confirmed all the time

The browser repeats the command while the button is held. If the repeats stop for 0.5 s, the
server stops the motion, so a lost connection or a closed browser cannot leave it moving.

## 2026-12-28: The wire heated by hand switches off when it stands still

After `heater.max_stationary_hot` without motion the application turns it off, because it cannot
know whether the wire is in foam.

## 2026-12-28: Shapes are defined on the foam faces

The path of the wire holders is the straight continuation of the wire beyond the foam. The
cutting speed applies to the faster of the two foam faces. The kerf is not compensated yet.

## 2026-12-28: Installed with one command and Ansible, like the owner's other projects

Owner's requirement. `install.sh`, the `heatcut` command and the roles follow photo-booth and
windtunnel-controller: the repository describes the whole machine, and installing, updating and
repairing are the same step. Debian 13 only, as there. Left out until needed: a screen at the
machine (kiosk) and network setup.

## 2026-12-28: The update button starts the installer through systemd

HeatCut has no root rights. It only creates a request file; a systemd path unit then runs the
update as root in a service of its own, which survives the restart of HeatCut. This replaces the
root agent of the other projects, because updating is the only thing HeatCut needs root for.

## 2026-12-29: Update progress, log and check, like windtunnel-controller

Owner's request. `tools/update_job.py` runs the installer for HeatCut and writes the step, the full
output and the result to `/run/heatcut-update`, which HeatCut only reads. Steps are the tasks of the
playbook, so the bar shows how many are done, not how much time is left. Looking for updates is a
second request file for the same service, because the checkout does not belong to HeatCut's account.
It compares with the version that runs, not with the checkout, which is newer after a failed update.

## 2026-12-29: The interface follows Mainsail

Owner's decision, after two other drafts: dark by default, a dashboard for control, a place for
settings, and an advanced page for G-code and fine moves. Normal use needs no G-code. This
replaces the look taken from windtunnel-controller; the technical stack stays the same.

## 2026-12-29: Typed G-code becomes checked moves

The console and the quick actions accept G0, G1, G4, G28, G90, G91, M3 and M5. HeatCut turns each
line into the same commands as the buttons, so travel, wire stretch and heater limits always
apply. A typed move that breaks a limit is refused, not shortened, because a different end point
than the typed one would surprise. F is in mm per minute of the faster tower.

## 2026-12-29: Machine values changed in the interface are kept apart from the defaults

Only the differences to `machine.toml` are saved, in `machine-values.json` in the data directory,
so an update can still improve the other defaults. The simulator reads the same file. Saving
connects again, so the machine must be homed. The motor settings inside a real controller are not
changed by this.

## 2026-12-29: Speed and power of a running cut can be changed by half

From 50 to 150 % with the real-time overrides of grblHAL, never above what the axes and the
heater allow. HeatCut repeats the change until the controller reports it. Every cut starts at 100 %.
## 2026-12-29: Foam is followed on three cross-sections

The simulator keeps exact outlines on the left face, in the middle and on the right face of the
block and joins them for display. A hot wire is almost straight, so three sections describe what
it cuts, and outlines are far more accurate than a volume of small cubes at this size.

## 2026-12-29: Ideal cutting and wire physics are two modes

Ideal cutting (straight wire, fixed slot width) checks geometry, for example the slicer. The
physics mode shows what heat and lag may do to a cut. It is an energy balance with textbook
values; WIRE_PHYSICS.md explains it, and nothing in it is calibrated yet.

## 2026-12-29: HeatCut may put foam on the simulated table, but not look at it

`PUT /api/foam` on the simulator's page port plays the person who places the block. HeatCut must
not read anything back, because a real machine cannot report it. New foam also replaces a wire
that broke from being pulled too long.

## 2026-12-29: One slicer for everything that is cut

Projects hold the request to the slicer, also for wings and simple shapes, so every cut gets the
same checks and the same compensation of the melted gap. `plan_job` in `jobs.py` stays for tests
and examples. Projects saved before are converted when they are read, with a gap of 0, so they
cut as before until the user enters one.

## 2026-12-29: The melted gap belongs to the material

It is an estimate from textbook values until the user measures it: HeatCut makes a test project
with a rectangle, and the difference between its wanted and measured length corrects the gap.

## 2026-12-29: STEP files stay as long as something needs them

An uploaded file is deleted with its last project, unless the history has a cut made from it,
because "Cut again" must keep working.
## 2026-12-29: STEP files are read with OpenCascade, then sliced as fine triangles

`cadquery-ocp-novtk` is OpenCascade without the display parts, about 80 MB to download. Bodies
are turned into triangles with 0.02 mm accuracy, and the slicer works on those. Cutting the exact
surfaces with planes has many special cases, and the melted gap varies much more than 0.02 mm.

## 2026-12-29: The slicer runs in a process of its own

A damaged STEP file can crash OpenCascade, and slicing can take many seconds. Neither may
disturb the process that watches over the hot wire.

## 2026-12-29: What a straight wire can cut is measured, not guessed from the file

The slicer compares cross-sections with the straight lines between both ends. Up to 0.2 mm of
difference counts as straight. Parts with kinks are split there, and curved parts into several
panels, each cut from a block of its own.

## 2026-12-29: All outlines are cut in one go

The wire cannot leave the foam in between. It goes from one outline to the nearest next one and
returns through the same gap. A hole therefore leaves a thin cut in the part; the user is told.

## 2026-12-29: The gap is wider where the wire is slower

The slicer gets the gap at one speed from the material and widens it for the slower end of a
tapered part: kerf * (speed / local speed) ^ 0.78. The exponent is a fit to the uncalibrated
model in WIRE_PHYSICS.md. The slicer does not compensate the lag of the wire.

## 2026-12-29: The user can choose where the wire enters the part and its holes

Owner's wish. The places are points on the left end, measured from the middle of the part, so they
stay valid when the block or the placement changes. Without a choice the slicer takes the front
and the shortest way to each hole. A choice that would cut into something else is an error and is
never replaced silently.

## 2026-12-29: Edited G-code is read and written again

Owner's wish: the program of a cut can be edited. HeatCut reads the edited text itself
(`src/heatcut/edited.py`), checks it, and sends the controller a program it writes from what it
understood. So the travel, the wire's stretch, the heater, a cold wire near the foam and a hot
wire standing still are checked as for every other cut, and the preview and the progress work the
same way. Whether the part comes out right is not checked. The text belongs to the project, whose
shape and settings are locked until the edits are discarded, because the two would no longer
match. The first two moves must lift the wire and go to the start, since nobody knows where the
wire is when a cut begins.

## 2026-12-29: Bows in the waste keep sharp corners sharp

Owner's idea. At sharp outer corners the wire runs on into the waste, turns in a small bow and
comes back in line with the next edge, so it passes the corner straight and at full speed. In the
simulator's uncalibrated physics the error at the corners of a box falls from 0.07 to 0.01 mm. It
needs a larger block and a little more time. New projects use 5 mm, existing ones stay as they
were. Inner corners are not changed, because a bow there would cut into the part.

## 2026-12-29: The towers run ahead to make up for the lag of the wire

The wire follows the towers like a delay, so HeatCut puts them ahead of the wanted path by the lag,
in the direction of travel. In curves they swing out, and at corners they jump to the new direction.
Slowing down instead would widen the gap and cost time. In the simulator, with foam that holds the
wire back ten times more than the uncalibrated default (1.6 mm of lag), the error at the corners of
a box falls from 0.7 to below 0.05 mm, apart from the corner where the wire comes in. There the
towers do not run ahead, because the wire is hotter than usual and would cut into the part. 0.2 mm
of foam stays instead. Without a value for the lag, nothing is corrected.

## 2026-12-29: HeatCut shows the simulated foam and can speed up simulated time

This changes the rule that nothing is ever read back from the simulator. HeatCut asks the
simulator's own page for the foam that is left, to draw it and, after a test cut, to measure it like calipers would, and sets how fast simulated time
runs. Moves, checks and progress still use only the machine connection, so the simulator cannot
hide what a real machine would not tell. Elapsed and cutting time are counted in the machine's
time. With a real machine none of this is offered.

## 2026-12-29: One interface for phone, tablet, touchscreen and desktop

Owner's wish: the cutter can be operated from the own device as well as from a touchscreen of
about 15 inches. STOP is always in the top bar. Below 900 px width everything is in one column,
the state of the machine and the preview come first, and tables become lists.

## 2026-12-29: An admin PIN protects the settings

Owner's wish, modelled on their wind tunnel controller: everybody may see everything and cut, but
changing configuration and calibration values needs a PIN of 4 digits, so that nobody does it by
accident. It covers the machine values, the connection, materials, quick actions, updates and the
PIN itself. Projects, cuts, notes and "wire changed" stay open. The PIN is no security: it is
stored as it is, attempts are not limited, and there is no login. It is asked for on the server, so
a new setting needs one word in its route (`src/heatcut/app/admin.py`), and the interface asks for
the PIN by itself. An unlocked browser locks again 10 minutes after its last change.

## 2026-12-29: Large parts are split into blocks along the wire

Owner's wish, simple for the start. A part longer than the wire can cut, or than the chosen foam,
is split into equal pieces, after the splits at its kinks. Each block is a cut of its own, and the
history tells which ones are done. The sheet sizes offered (1250 x 600 and 1000 x 500 mm) are usual
in hardware stores. Pieces have flat ends and nothing that joins them. Not there: splits in height
or along the travel, moving a split by hand, holes for rods.

## 2026-12-29: Slanted ends are cut first, with the block turned a quarter turn

The wire runs along the part, so it cannot cut an end while the block lies as for the shape. Turned
by exactly 90 degrees, the block still rests with straight sides against pins or marks. The wire
then goes down in the plane of the end, with one tower ahead if the end is slanted as seen from
above; the stretch of the wire limits that to about 15 degrees. How much an end leans is not limited
by this. The wire stops 1 mm above the table and comes up again beside the good face, so the offcut
stays in place and the block keeps its sides when it is turned back. The shape is cut as if the
part went on to a square end. The simulator puts a fresh block on its table for each cut, so it
never shows both cuts in one block. Rounded ends cannot be cut.

## 2026-12-29: Pins in the table are a machine setting, off by default

Owner's idea: holes in the table for pins that foam is pushed against. The table has none yet, so
the distance between the holes is 0 and HeatCut gives the place of a block in mm. With a distance,
HeatCut puts blocks where they touch a row of pins and names the row and holes. Pins fix the block
along the travel and its angle; along the wire it is still centred by hand. The pins must be taken
out before the cut, because the wire may come close to the table there.

## 2026-12-29: Long parts are read less finely

Triangles for parts over 0.8 m may be up to 0.05 mm off instead of 0.02 mm. Reading a wing of 2.4 m
took 36 s, and takes about 5 s now.

## 2026-12-29: Several parts in a block are sliced as one shape

Owner's wish. The first part stays where it was in the request, more of them are in `others`, so
saved projects need no change. All outlines are continued to the two foam faces, and from there
the slicer treats them as one shape with several outlines: one cut, the same checks. Parts that are
narrower than the block come out longer and are trimmed by hand.

## 2026-12-29: Parts are arranged by comparing pictures of them

`slicer/arrange.py` tests all positions of a part at once with a Fourier transform, on three
sections along the wire, so tapered parts can lie nose to tail. It places parts one by one and
tries other orders and block heights for 1.5 seconds on coarse pictures, then places the four
best arrangements again on fine ones (since 2026-12-30). That is not always the best arrangement, but
close, and it works for every outline. Exact methods need a large library or much more time.

## 2026-12-29: Text and drawings are flat shapes

Five fonts are included, so that a project looks the same everywhere and works without internet.
One of them joins its letters, so a word stays in one piece. Drawings are DXF (`ezdxf`) or SVG
(`svgelements`) files. HeatCut keeps the outlines in the project, not the file. An outline inside
another one is a hole, and lines whose ends are within 0.05 mm are joined, because CAD programs
export single lines.

## 2026-12-29: The top is cut first, and thin places get less heat

Owner's wish: a choice of the cutting order with an automatic default, gentler heat where the part
is thin, and a warning where it is probably too thin. Bridges are left out as too complex for now,
and a correction for warping waits for tests on the real machine.

**None of these defaults is tested.** The simulator knows neither warping nor sagging, so it shows
only that the part keeps its shape, not that it warps less. The reasons:

- The automatic order cuts the top of every outer outline first. The part then still rests on the
  foam below it, and nothing heavy hangs over a finished cut. The wire comes in at the thin end if
  one end is less than half as thick as the other, so the thin end is also set free last.
- Below 10 mm of thickness the power falls, down to the chosen share at 3 mm. The speed stays the
  same. The path allows for the narrower gap: gap * (power share) ** 1.9, a fit to the
  uncalibrated wire physics. The power never falls so far that the gap would be narrower than 1.4
  wire diameters, because a colder wire gets stuck. New projects use 20 % less, existing ones stay
  as they were.
- The warning comes when the part is thinner than 1.5 mm over more than 10 mm. Every trailing edge
  ends thin, so a shorter area does not count.

## 2026-12-29: A guided test cut works out three settings for a foam

Owner's wish: careful, normal and fast, easy to choose, and a test cut that finds them. The test
replaces the rectangle that measured only the gap at one setting.

- Flat strips are cut into the block, each in one go at its own speed and power. The block stays in
  one piece, and a strip is thinner than planned by just the melted gap, which calipers show well.
  Scrap size is free as long as three strips fit; wasting a sheet is fine, once per foam.
- The kerf model is fitted to the strips. Every setting then aims at a gap of 2.8 wire diameters,
  like the reference cut on the old machine. Careful and fast are the slowest and fastest speed
  that came out clean, normal lies between them. The fit also gives the power for speeds that were
  not cut.
- A slit that ends in the foam keeps the bow of the wire. Its depth at the side and in the middle
  gives the lag, in blocks from 400 mm of width. On the simulator, 2.1 mm of lag were found to
  within 30 %. A lag of 0.2 mm, as the simulator has with its usual values, is below what a ruler shows.
- Settings are saved with the material, so the PIN protects them. Projects keep a copy of the
  values. When a cut is started, another setting can be chosen for that cut alone.
- Old materials get estimated careful and fast settings when HeatCut starts.

The slicer uses the lag of the material everywhere, also where thin places get less heat and the
wire is held more. Scaling it there was tried: at ten times the usual lag, the surface of a wing got
better by 0.01 mm and its thin edge worse by 0.15 mm, so it was left out.

## 2026-12-29: Photos of foams are kept in the library file

Owner's wish, mainly to see the colour. The browser cuts out the middle and shrinks it to 256
pixels, about 30 kB, so no file storage is needed.

## 2026-12-29: USB sticks are opened read-only by the system

Owner's wish: STEP files from a USB stick, also at the machine without a network. As in the wind
tunnel controller, the software has no administrator rights, so a small service opens the stick.
Here it is only ever read, so there is no "Eject" and nothing can be damaged by pulling it out. udev
starts the service, systemd ends it with the stick, and HeatCut only looks into a folder. The
browser fetches the file and sends it back like one of its own, so every place that opens a file
works with sticks without a second way through the program. HeatCut lists and sends only the kinds
of files it can open, because everybody on the network could ask for them.

## 2026-12-29: The touchscreen runs Chromium in Cage, without a desktop

Owner's wish, optional. The wind tunnel controller uses the desktop of Raspberry Pi OS. HeatCut is
installed on a plain Debian, so Cage shows the one program and there is nothing to get lost in.
Chromium may open HeatCut only. The computer's own page is the same interface with `?screen=touch`,
which adds a keyboard and hides what needs another window. The keyboard types into the field itself
instead of a dialog of its own, so the checks of the G-code editor stay visible. Its OK key does not
send Enter, because Enter moves the machine in some fields.

## 2026-12-29: Prepare folds away what is rarely changed

Prepare had grown with every feature. Name, material, careful/normal/fast, parts and problems stay
in sight. Position, block size, fine-tuning, wire entry, how to arrange and the older STEP options
are folded, with their current values in the closed line. The browser remembers what was opened.

- Nothing was removed. A fold opens by itself where it is needed: wire entry in the Entry view,
  fine-tuning without a material. "Fit the block" appears outside the fold when the block is too small.
- Checks list only problems; what is fine is one line that opens.
- After a finished cut of a part in several blocks, the Dashboard leads to the next block.

## 2026-12-29: The controller can be connected by USB

Agreed with the owner. The board we would probably buy has USB and no network. The protocol is the same on
both, so only opening the connection differs.

- A pulled cable is handled like a lost network: HeatCut notices at once, and the board pauses the
  job with the wire off because the heartbeat is missing. After plugging in again, the machine is
  shown as paused with its position kept, and nothing moves by itself.
- The board is found by the name Linux gives it, not by its port number, which can change with every
  plugging in. With only one USB device, nothing has to be chosen.
- A job is now sent in portions of 512 bytes, each line is answered, and a checksum covers it all.
  Before, it was sent in one go, which only works where the network holds data back. A board on USB can
  lose characters, and a coordinate without its last digit is still a valid one. This changed the
  protocol, so its version is 2.
- A grblHAL board without HeatCut's plugin is refused. A mode only for moving, without the wire, was
  not built.

## 2026-12-29: Restart and shut down from the interface, like windtunnel-controller

Owner's request. They use the way of the updates: a request file, and `tools/update_job.py` as root.

- They need the admin PIN and a confirmation, and are refused while the machine moves or an update
  runs, also one from a terminal. From the request on, nothing can be started.
- A request that nobody picked up for a minute is dropped, so it cannot switch the computer off later.
- The log of an earlier update is folded and dated. Before, it opened as soon as an update was
  confirmed, before the PIN, and looked like a running one.

## 2026-12-29: A grblHAL plugin that keeps the G-code to itself

Agreed with the owner. The plugin uses nothing that belongs to one board, except for the optional driver of
the INA228 current sensor, which uses grblHAL's I2C functions.

- Everything sent to the board goes through the plugin first. It reads and checks jobs with its own
  reader and gives grblHAL finished moves. grblHAL's own G-code reader never sees a line, so there is no
  way around the checks. The reader is compared with HeatCut's own in `tests/test_firmware_job.py`.
- One function decides about the heat, from the state, the job and the heartbeat. The heartbeat is
  checked in the main loop and in the interrupt that makes the steps, so it also works while the
  program waits for something.
- What is not covered: if the board's program hangs completely while the wire is hot and nothing
  moves, nothing in the software switches the wire off. The emergency stop therefore has to cut the
  wire's supply in hardware, through the contactor.
- The settings that the plugin depends on are forced at every start, whatever is stored.
- It is tested in grblHAL's own PC simulator, with a pretended cutter around it and HeatCut's real
  connection in front of it. That simulator loses interrupts which a real chip keeps, and is slow to read
  its serial port while nothing moves, so our build script repairs both in its copy.

## 2026-12-30: Only the newest settings are worked out

Owner's report: *Start cut* stayed grey after changing between careful, normal and fast.

- The pop-up asked two questions at once, and each worked out the whole cut. Every further change
  added two more, and the newest had to wait for all of them. Now equal questions share one
  calculation, and one that nobody waits for any more is skipped before its turn.
- A calculation that already runs is finished, not stopped: starting the slicer's process again
  takes seconds, and its result is kept in case the user goes back to those settings.
- The pop-up says why the button cannot be used yet.

## 2026-12-30: Several files opened together share one block

Agreed with the owner, who had looked for this in *Open file* and found the small *Add* late.

- *Open file*, *Add parts*, the USB stick and dropping files anywhere on the window all take several
  files. In Prepare, *Open file* asks whether they join the block or become a new project; dropped files
  join it. Parts that are already in the block stay where they are.
- A file that cannot be cut does not stop the others. A dialog names it. If it is the only one, it is
  still opened as a project, because the settings there may help.
- Parts without room stay in the project's list (`Project.waiting`), marked "doesn't fit", and are not
  cut. They are not in the request for the slicer, so nothing else has to know about them.
  *Arrange to save foam* tries them again, and one button puts them into a new project. Spreading
  parts over several blocks automatically may come later.
- To find them, the parts are placed once in the highest possible block (`leave_out`), before the
  search for a good arrangement. So a new part never pushes out an older one, unless more parts fit
  that way.

## 2026-12-30: The simulator describes the foam in a thread

Owner's report: a cut with three parts paused by itself from about 84 % on and then lost the
connection, at normal speed as well.

- With every cut, the outlines get more points. Describing the foam for the 3D view took up to 0.9 s
  on a fast computer, and nothing else ran meanwhile: no heartbeat was read and no status answered.
  Above `heater.link_timeout` this looks like a lost connection, so the cut stopped as it should.
- The timeout stays as it is. The description now runs in a thread on a copy of the foam, so the view
  may be a moment behind the wire, but the machine connection never waits for it.
- Most of the time went into looking for slits, which only the test cut needs. It now works on
  outlines simplified to 0.01 mm.
- Cut slots are taken out of the foam 50 at a time. One by one, they slowed the simulated machine down
  when its time runs faster.

## 2027-01-02: Something to see while a file is opened

Owner's report: after opening a project the preview stays empty for seconds, and looks broken.

- Nearly all of that time goes into the fine mesh and the search for cutting directions. Reading the
  file and a coarse mesh take a fraction of it. So `POST /files` now answers with the coarse bodies,
  and `GET /files/{file}` is asked afterwards how they can be cut.
- Prepare opens as soon as a file was chosen, and shows the bodies as they lie in the file. They may
  turn once the best direction is known.
- The last answer of the slicer is kept for each project (`pictures/` in the data directory), because
  the memory of the slicer is empty after every restart. It is only shown, never cut: the cut is
  worked out again before it can be started. It is used only if it belongs to exactly the saved project.
- The preview says what it waits for, large while there is nothing to see. Short waits after a change
  of a value show nothing, so that the preview does not flicker.

## 2027-01-02: Prepare leads through four steps

Owner's wish: the tabs should guide from one to the next, without getting in the way of somebody who
knows what to do.

- Foam, Parts, Entry, Simulate. Foam comes first because it is hard to change. As a part is always
  open by then, the step names it and a block size that is enough.
- All steps can be opened at any time. *Next* is only outlined; the blue *Cut this block* exists
  only in the last step, so nothing is cut without having seen the simulation page.
- Each step shows only its own settings. Checks are always visible. G-code is a view, not a step.
- A step pulses only after it was skipped, never before one gets there, and a warning about the wire
  entry is not mentioned before that step either. Errors show at once, but do not pulse.
- A project opens at the last step once that was reached (`Project.unfinished`), on every device.
  Before, it continues where it was left, or at Foam after the page was loaded again.
- Slanted ends have no step Entry, because nothing can be chosen there. The test cut keeps its tabs
  (changed the same day, see below).

## 2027-01-02: STOP over dialogs, undo, and other findings of a usability review

- An open dialog makes the rest of the page inert, so STOP in the top bar could not be clicked. Every
  dialog now has its own STOP at the same place, and dialogs stay below the top bar. A new dialog must
  use `Dialog`, or hold a `StopButton` like the G-code editor.
- Undo and redo in Prepare work on whole states of the project in the browser (`ui/src/undo.ts`),
  because every change already goes through a few values there. Typing into one field is one step.
  They are kept until the page is loaded again, unless another device changed the project.
- A STEP file with several bodies asks which ones to cut. All that a straight wire can cut are ticked.
  Each becomes a part of its own in the same block.
- The history opens the project of a cut. If that was changed or deleted since, it offers a new project
  as it was cut, because every cut keeps everything it was made from.
- Changed machine values are not lost silently: leaving their page asks first.
- An empty number field is marked, and nothing is sent to the slicer until it is filled. Fields that may
  stay empty need `optional`.

## 2027-01-02: The test cut of a foam leads through four steps

Owner's wish: guide through the test like through Prepare. It uses the same stepper and bar.

- Scrap, Cut, Measure, Save. All of them can be opened at any time, and G-code stays a view.
- A step is ticked when its work is done, not when it was seen: the history has a finished cut of
  exactly this test, two strips are measured, the material has the new settings.
- Once the test was cut, its project opens at Measure. *Cut this block* then becomes *Cut again*.
- A drawing of the block shows where each numbered strip lies, because they look alike.
- The settings are worked out when Save is opened, next to those that were saved until now.
- What was measured belongs to one plan. Another scrap size that changes the strips clears it.

## 2027-01-02: STOP holds the machine, and a cut can go on

Owner's wish: a stopped cut should not ruin the block. For real emergencies there is the emergency stop
button at the machine, so STOP on the screen may be gentler. Agreed with the owner.

- STOP brakes along the path, switches the heat off and leaves the motors on. A cut is then paused, with
  the choice between *Continue*, *Free the wire* and *End the cut*. A normal pause offers the same.
- It is one new byte of the protocol (0xC1, version 3), not a pause followed by "heat off", because it must do
  the right thing in every state at once, even if HeatCut's view of the machine is a moment old.
- If the machine still moves or heats about a second later, HeatCut sends the emergency stop. It also does so
  if the machine no longer answers. Homing has no known position to keep, so STOP ends it with a reset.
- After an emergency stop or alarm the position is not certain, so the cut cannot go on.
- *Free the wire*: while an arrow is held, the wire is heated for `heater.reheat_time` and then moved, with the speed
  and power of the cut. Heating and moving are one button, because a cold wire tears and a hot one must not
  stand still.
- Homing lowers the wire first, so a wire in the foam has to be freed before homing. Therefore the
  controller now allows heat and slow moves of both towers together while it is not homed. Only the home
  switches limit them; at the other ends the user has to watch.
- The plugin forces grblHAL's setting that keeps the motors on at standstill.
