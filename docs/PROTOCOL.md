# Control connection

What HeatCut and the controller say to each other. The simulator speaks this protocol, and a
real board speaks the same with grblHAL and [HeatCut's plugin](../firmware/README.md) for it. Most of
it is standard grblHAL; the parts marked **HeatCut** come from the plugin. It has run in grblHAL's
PC simulator and has been compiled for a board, but none of it has been tried on a real board yet.

## Connection

- Plain TCP or a USB serial port, one client at a time. The simulator listens on `127.0.0.1:2323`
  by default. Everything below is the same on both.
- Text lines ending in `\n` (`\r\n` is accepted). Lines are ASCII, at most 255 characters.
- After connecting over TCP, the controller sends `GrblHAL 1.1f ['$' or '$HELP' for help]`.
- A second client gets `[MSG:Err: controller already in use]` and is disconnected.
- Each command line is answered by exactly one `ok` or `error:<code>`, in order. If there is
  something to explain, a `[MSG:Err: ...]` line comes directly before the `error:` line.
- `[MSG:...]`, `ALARM:<code>` and status reports can arrive at any time, also between a command
  and its answer.
- Closing the connection does not stop the machine by itself; the heartbeat rule below does.

**On USB** the board may have been running for hours, and it cannot always tell that the port was
opened. So HeatCut waits up to 2.5 s for a greeting, then goes on without one. It sends a line
with only `$` and ignores what comes back within 0.3 s: if the board still holds the beginning of a
line from before the cable was pulled out, the `$` spoils that line. HeatCut never resets the board
when it connects, so a paused job keeps its position. The speed is set to 115200 baud, which only
matters for boards with a separate USB chip.

The board needs its own power supply. If it lives on the USB cable alone, it goes off with the
cable, and nothing but the wiring of the heater decides what the wire does then.

## Axes

Always in the order X, Y, Z, A, in mm. The default mapping (`gcode_letters`) is X = `left_x`,
Y = `right_z`, Z = `left_z`, A = `right_x`.

## Real-time bytes

Acted on at once, anywhere in the stream, never answered with `ok`. The bytes `?`, `!` and `~`
must therefore not appear in uploaded files; strip comments before uploading.

| Byte | Meaning |
|---|---|
| `?` or 0x80 | Send a status report |
| `!` or 0x82 | Pause: slow down along the path, then apply `pause_power_fraction` |
| `~` or 0x81 | Resume: reheat for `reheat_time`, then continue on the same path |
| 0x18 | Reset: stop at once, heater off, drop the job and any unfinished upload. The greeting is sent again and homing is always required afterwards. Also ends homing |
| 0x19 | Stop: heater off, slow down along the path, drop the job or jog. Position is kept. Does not end homing |
| 0x85 | Cancel a jog. Position is kept |
| 0x9F | Emergency stop: stop at once, heater off, alarm 10. Leave it with 0x18 |
| 0x90 | Cutting speed back to 100 %. Only during a job, and only for cuts, not for `G0` |
| 0x91, 0x92, 0x93, 0x94 | Cutting speed +10, -10, +1, -1 percent of what the job says |
| 0x99 | Heater power back to 100 %. Only during a job |
| 0x9A, 0x9B, 0x9C, 0x9D | Heater power +10, -10, +1, -1 percent, never above the heater's limit |
| 0xC0 | **HeatCut** heartbeat |
| 0xC1 | **HeatCut** STOP: heater off at once, whatever `pause_power_fraction` says, and slow down along the path. A job is then paused and can be resumed with `~`; a jog is dropped. Position is kept. Does not end homing |

Both percentages stay within 50 to 150 and start at 100 with every job. The bytes are grblHAL's
feed and spindle overrides.

## Heartbeat (HeatCut)

Send 0xC0 at least three times per `heater.link_timeout` (default 1 s, always real time, also
when the simulator runs faster). Only this byte counts; status requests do not. If it is missing
while a job is active, the controller pauses the job, which turns the heater off. If it is
missing while the heater is on manually, the heater is turned off, and a jog is stopped. Nothing
resumes by itself.

## Lines

| Line | Meaning |
|---|---|
| `$I` | Information, including `[AXS:4:XYZA]` and `[HEATCUT:3]` (version of this protocol) |
| `$H` | Home all axes. Answered when accepted, not when finished |
| `$X` | Answered with `error:46`: alarms can only be left by reset and homing |
| `$J=G91 G21 X.. Y.. Z.. A.. F..` | Jog. `G90` is allowed as well. Only when idle; before homing see below |
| `M3 S<watts>`, `M5` | Heater on and off, by hand, only when idle, also before homing. `M5` also while jogging |
| `$HCU=<name>,<lines>,<crc>` | **HeatCut** upload a job, see below |
| `$F=<name>` | Run the uploaded job. Only when idle and homed |

G-code motion lines sent directly are refused with `error:9`; motion comes from jogs and jobs.

**Before homing** (`Alarm:11`, also after an alarm and its reset) a wire may still be in the foam, and
homing would pull it down through it. So the heater and jogs work, but only relative jogs (`G91`)
that move both towers by the same distance, which cannot stretch the wire. Anything else gets `error:46`.
The position means nothing then, so no travel limit is checked. Afterwards the state is `Alarm:11` again.

**Feed.** As in grblHAL with all axes linear, `F` with `G94` is the speed in mm/min along the
four-axis path, `sqrt(dX² + dY² + dZ² + dA²) / t`. This is true for jogs as well. With both towers
moving together, each one moves at `F / sqrt(2)`. Jobs should use `G93`, where `F` is 1 / minutes
for the move and has no such ambiguity.

## Uploading a job (HeatCut)

1. Send `$HCU=<name>,<lines>,<crc>`. The name is 1 to 64 characters of `A-Z a-z 0-9 _ . -`. The
   CRC-32 (as in zip files, 8 small hex digits) covers all lines with a `\n` after each. Wait for `ok`. Only when idle or not homed.
2. Send exactly that many lines. Each is answered with `ok`, whatever is in it. Never have more than
   512 bytes unanswered, unless a single line is longer: boards keep about 1000 bytes and lose
   what comes on top.
3. With the last line the whole job is checked: CRC (`error:61`), syntax, travel limits, distance between the towers, heater
   power and hot dwells. The answer to that line is `ok`, or `[MSG:Err: line 12: ...]` and `error:<code>`.

One job is stored at a time, and a failed upload leaves none. An upload is given up after 5 s
without data (`error:61`). An alarm during an upload does not abort it. The travel check assumes the current position as the start and is
repeated by `$F=`.

## Status report

`<Run|MPos:500.000,100.000,100.000,500.000|FS:212.1,33|Pn:X|H:1,15|HC:33.0,27.37,1.206,0|HCJ:12,85,circle.nc>`

| Field | Meaning |
|---|---|
| State | See below |
| `MPos` | Position the controller believes in, X, Y, Z, A |
| `FS` | Current four-axis speed in mm/min, commanded heater power in W |
| `Pn` | Axis letters whose home switch is triggered. Left out if none |
| `H` | `1` if all axes are homed, then a bit mask (X = 1, Y = 2, Z = 4, A = 8) |
| `HC` | **HeatCut** commanded W, measured V, measured A, `1` while reheating after a pause. V or A is empty if it cannot be measured |
| `Ov` | Cutting speed, fast moves (always 100) and heater power in percent. Only while a job is active |
| `HCJ` | **HeatCut** current line (from 1), number of lines, name. Only while a job is active, including pauses |

| State | `MachineState` |
|---|---|
| `Idle` | `IDLE` |
| `Run` | `RUNNING` |
| `Jog` | `JOGGING` |
| `Home` | `HOMING` |
| `Hold:1` | `PAUSING`, still slowing down |
| `Hold:0` | `PAUSED`, or `RESUMING` if the last `HC` value is 1 |
| `Alarm:11` | `NOT_HOMED` |
| `Alarm:10` | `EMERGENCY_STOP` |
| `Alarm:<other>` | `ALARM` |

The end of a job is reported as `[MSG:Job finished: <name>]` and the state `Idle`.

## Alarms

| Code | Meaning |
|---|---|
| 3 | Reset while moving. Sent as `ALARM:3`; the state is then `Alarm:11` |
| 8 | A home switch did not release after backing off |
| 9 | A home switch was not found |
| 10 | Emergency stop, by button or 0x9F |
| 11 | Homing required |
| 100 | **HeatCut** the heater is on but no current flows: wire broken or disconnected |
| 101 | **HeatCut** current flows although the heater is off: its switch is stuck. Only the supply can switch the wire off now |

Every alarm stops motion and heater at once and discards homing. Send 0x18, then `$H`. While the
emergency stop button is still pressed, 0x18 has no effect.

## Errors

| Code | Meaning |
|---|---|
| 1, 2, 3 | Malformed line, bad number, unknown `$` command |
| 8 | Not possible in this state |
| 9 | Direct G-code motion is not accepted |
| 15 | Jog or job would leave the travel or put the towers too far apart |
| 20 | Unsupported G-code |
| 22 | Feed missing |
| 39 | Value out of range, for example too much heater power |
| 46 | Homing required |
| 50 | Emergency stop active |
| 61 | Upload failed |
| 84 | No job of that name |

## What a grblHAL board does without the plugin

HeatCut refuses to work with it and says why. It could not do so safely: standard grblHAL has no
heartbeat, so a pulled cable would leave the wire hot. Besides the parts marked **HeatCut**,
standard grblHAL differs in these points, found by reading its source:

- `$H` is answered when homing has finished, not when it starts.
- `$X` ends an alarm without homing, and G-code sent directly moves the machine.
- `H` in the status report is not in every report.

## What a board with the plugin does differently from the simulator

- It passes grblHAL's settings (`$100=80`), its lists such as `$$` and `$PINS`, `$DFU`, `$REBOOT` and
  `M122` (state of Trinamic drivers) on to grblHAL. HeatCut itself does not send them, except
  `python -m heatcut.backend.board`, which stores the machine's values on the board.
- A job must fit in its memory (64 KB, about 2700 cuts). A larger one is refused with error 61.
- A remark inside a number, such as `X1(a)0`, is refused.
- Without a current sensor, voltage and current in the `HC` field are empty, and alarms 100 and 101
  do not exist.

## G-code in jobs

`G0`, `G1`, `G4 P<seconds>`, `G21`, `G90`, `G91`, `G92`, `G92.1`, `G93`, `G94`, `M3 S<watts>`,
`M5`, `M2`, `M30`, `N` line numbers, comments. Anything else is an error.

- `S` on a `G1` line changes the power without stopping, as in grblHAL's laser mode. `M3` and `M5`
  lines stop the motion briefly.
- `G92` offsets and modes last until the end of the job.
- A `G4` with the heater on may not be longer than `max_stationary_hot`, except before the first
  `G1`, where the wire is expected to preheat outside the foam.
