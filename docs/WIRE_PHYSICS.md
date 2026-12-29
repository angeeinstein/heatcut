# Wire physics

**Not calibrated.** All values come from general material properties. The model shows the right
tendencies, but do not trust its numbers for a real cut before it is fitted to test cuts.

Code: `src/heatcut/kerf.py` (steady cut), `src/heatcut/simulator/cutting.py` (over time). Values:
`src/heatcut/config/materials.toml`.

## Kerf and wire temperature

The kerf is the full width of the slot. For each mm of wire, the electrical power goes into the
air and into melting foam:

    power = air_loss * (T - ambient) + speed * kerf * melt_energy

Heat reaches the foam only through the gap, and a wider gap conducts worse:

    speed * kerf * melt_energy = gap_conductance / kerf * (T - melt_temperature)

Together they give kerf and wire temperature for a power and a speed. For XPS with the default
values, at the power of the reference cut (33.5 W over 1080 mm):

| Speed in mm/s | Kerf in mm | Wire in degrees C |
|---|---|---|
| 1.0 | 1.44 | 231 |
| 1.77 | 0.95 | 215 |
| 2.5 | 0.72 | 205 |
| 4.0 | 0.49 | 194 |
| 6.0 | 0.35 | 185 |

The kerf depends on the local speed, so the slower side of a tapered wing gets a wider slot.
Above about 8.8 mm/s the wire can no longer melt its own width, and below about 15 W it never
gets hot enough.

In the simulator the wire also takes time to heat up and cool down, and a wire that stands still
keeps widening its hole.

## Wire lag

Code: `src/heatcut/lag.py` (shape of the bow), `src/heatcut/slicer/lag.py` (making up for it).

The foam holds the wire back, so its middle trails behind the towers and rounds off corners. The
bow is a parabola inside the foam and straight outside, and deeper in a wider block. Spring tension pulls it straight; the foam resists with

    drag * u / (fastest - u)

where `u` is the wire speed and `fastest` the speed at which the slot is only as wide as the
wire. A wire that is too cold or too fast is stretched until it breaks.

The slicer moves the towers ahead of the wire to make up for this, if the material has a value for
the lag. A straight correction cannot remove a bow: it is right for the mean of the middle and the
faces of the block, so a part of the lag remains, more in a wide block. The lag of a material is
given for foam along the whole wire, and converted to the width of the block.

## Left out

- different temperatures along the wire, other than on the three cross-sections
- spring force changing with the length, thermal expansion and vibration
- foam melting further after the wire has passed, and residue on the wire
- resistance changing with temperature

## Test cuts that would calibrate it

For a single foam, use Test a foam under Materials in HeatCut. It plans the cuts, asks for the
measurements, and saves settings for the foam, with the lag. To calibrate the simulator itself:

1. Take one block of each foam and move both towers together, straight through it.
2. Cut at three speeds (for example 1.5, 2.5 and 4 mm/s) with each of two or three powers.
3. Write down the electrical power (volts times amps) and measure the slot width in the middle.
4. Put them into a CSV file with the columns `power_w,speed_mm_s,kerf_mm` and run

       uv run python -m heatcut.calibration cuts.csv --material xps

It prints how well the model matches and the values to enter. A single cut already helps; six or
more at different speeds and powers are better. The lag of the simulated wire is
not fitted from this file.
