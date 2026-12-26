# Enclosure v6

Three small cases: the bedside unit, the sensor puck, and one case for each of the two nodes. The reasons
are in [ADR-016](../../docs/adr/ADR-016-enclosure-v6.md), the build in [`assembly.md`](../assembly.md).

![All cases](images/all.png)

![Section through the bedside unit](images/unit-inside.png)

| Case | Size | Printed parts |
|---|---|---|
| Bedside unit | 67 × 103 × 54 mm | shell, base, black screen frame, 4 screen tabs |
| Sensor puck | 60 mm round, 21 mm high | shell, foot |
| Node (print two) | 33 × 19 × 68 mm | sleeve, carrier |

## Print

The files in [`print/`](print) already lie the right way up. **No supports**, on any part.

- **PETG**, 0.4 mm nozzle, 0.2 mm layers, 3 walls, 20–25 % infill.
- White for shells and sleeves, light grey for base, foot and carriers, black for the screen frame.
- The shells stand on their visible top. A smooth or finely textured bed gives them their finish.
- A service can print the same files in PA12 (SLS or MJF).

**Print one node case first.** It takes the least plastic and tests what matters: the sleeve should slide
on by hand, the screw should bite. If it is tight, set your slicer's horizontal expansion to -0.1 mm.

**Measure these before printing the bedside unit**, because sellers differ:

- Screen board 50 × 86 mm, and where the picture sits on the glass. The black frame can be printed again
  on its own if it is off centre.
- ESP32 board: 63 mm long with its antenna. 60-69 mm fits; `board_long` sets the
  length of the case.

## Change it

The [3D Builds page](https://claude.ai/artifact/66VaYA5wWftJioCnSs6KJK) shows the model with sliders
for the main sizes, the build steps and a try-out. It is private to its owner until shared. The same
sources are in [`source/`](source) as text, and [`step/`](step) opens in any CAD program.

## Status

Checked in the computer: no overlaps between any parts, closing and inserting the Pi step by step, wall
thickness, and printing without supports. **Not printed yet**, so have someone who knows 3D printing look
it over before you pay for a set, and expect to adjust a fit or two. The tightest spots: the plugs behind the
screen have about 4.6 mm above the Pi's USB sockets, and screw heads may be at most 2 mm high.

Older versions are in [`archive/`](archive).
