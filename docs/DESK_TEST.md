# Desk test: one board, one driver, one motor

The first run on real hardware. Nothing here has been done yet, so expect surprises and write down what
differs. **The hot wire and its supply stay disconnected in all steps.** Stop at the first step that
fails.

## You need

- the board (Octopus Pro **V1.1**, chip **H723**; not the F446), one TMC5160 driver, one motor
- a 24 V supply with a fuse, about 2 A. USB alone is not enough
- a USB cable, a multimeter, a small screwdriver
- four push buttons that are normally closed, for the home switches, and one switch that is normally
  closed, for the emergency stop. Pieces of wire that you pull out also work, but are fiddly
- a computer with HeatCut and `dfu-util`

Read the motor's label first and note its current. Above 3 A it does not suit a TMC5160 Pro.
**Never plug in or pull out a driver or a motor while the supply is on.** This destroys drivers.

## 1. The board alone

1. No driver, no motor. Set the board's jumpers for SPI drivers and for power from the supply, as its
   manual shows.
2. Build the firmware ([how](../firmware/README.md)), without `sensor`.
3. Put the board into DFU mode (BOOT0 jumper, then reset, see its manual) and write the firmware:
   `dfu-util -a 0 -s 0x08000000:leave -D heatcut-octopus-pro.bin`. This replaces the boot loader that
   the board came with. Remove the jumper and press reset.
4. Connect the four buttons between ground and the first four endstop inputs, and the emergency stop
   switch between ground and TB.
5. `ls /dev/serial/by-id/` shows the board.

*Right if:* the port appears, also after switching off and on ten times.

## 2. Settings and inputs

1. `python -m heatcut.backend.board --device /dev/ttyACM0`. Run it again: it says that everything was
   already right.
2. Switch the board off and on and run it once more. Still right?
3. In HeatCut choose *Real machine*, *USB*. It connects and shows that the machine is not homed.
4. Open the emergency stop switch: HeatCut shows the emergency stop at once.
5. Disconnect HeatCut, open a serial terminal and send `$PINS`. Compare the connectors with the table
   in the firmware's README.

## 3. The driver

There are open reports that TMC5160 drivers do not answer on this board. So this comes before any motion.

1. Supply off. Plug the driver into motor 1, the right way round, and connect the motor.
2. Supply on. In the serial terminal send `$338=1` (only this one driver is there), then `$140=500` for
   0.5 A, then switch the board off and on.
3. Send `M122`. *Right if* it lists the driver's values. *Wrong if* it says `Could not communicate with
   stepper driver!`: check the SPI jumpers and the driver's seat. If it stays that way, stop here. This
   would be a reason for another board or for external drivers.
4. Raise `$140` towards the motor's rated current only as far as needed. The driver needs a fan above
   about 1 A.

## 4. Homing and moving

The motor on motor 1 is the left tower's horizontal axis (X). The others are missing; the board does not notice.

1. Connect HeatCut and start homing. The two vertical axes come first and have no motor: press the second
   and third button together for a moment and let go when the board backs off (half a second). It
   then approaches slowly once more: press again.
2. The same with the first and fourth button. This time the motor turns.
3. If a button is held too long or pressed too late, HeatCut reports a switch that was not found or not
   released. Reset and try again; this also tests those two messages.
4. Mark the shaft. Jog X by 40 mm in both directions, slowly and then fast. *Right if* the mark comes back to
   its place and the motor turns the calculated amount. With 80 steps per mm and 3200 steps per turn, 40 mm
   is one turn.
5. Hold a jog button and pull out the USB cable. *Right if* the motor stops within about a second.

## 5. Heat output, without the wire

1. Measure the voltage between plus and minus of FAN0. It is 0 V now, and it must stay 0 V when the
   board is switched on, reset, and in DFU mode. **If it does not, tell Claude before any wire is
   connected.**
2. In HeatCut switch the heat on by hand at 30 W. The multimeter shows about 53 % of FAN0's supply (about
   12.6 V of 24 V), because 30 W needs that share of 36 V.
3. Watch the voltage go to 0 V in each of these cases: heat off, emergency stop, USB cable pulled out,
   HeatCut stopped, and by itself when the machine stands still for long.

## 6. A cut in the air

1. Send a small circle from Prepare with the motor running and the multimeter on FAN0.
2. Pause and resume. Pull the cable in the middle: the motor stops and the voltage goes to 0 V. Plug it in
   again: the job is shown as paused and continues when you press resume.
3. Press STOP in the middle: the motor stops, the voltage goes to 0 V, and the shaft cannot be turned by hand,
   also a minute later. *Continue* goes on, and the mark on the shaft ends at the same place as without STOP.
4. Let a long job run for an hour, and feel whether driver and motor stay below about 60 °C.

## After that

Only when all of this works: the current sensor (compare it with a multimeter), then the external MOSFET with a
lamp in place of the wire, then the contactor. The emergency stop must switch the wire's supply off through
the contactor **without** the board: test this with the board unplugged. If the board's program hangs
while the wire is hot, this contactor is the only thing that switches it off.
