# ADR-016: Enclosure v6, three small cases

**Status:** Accepted. Replaces ADR-011 and both ADR-012 documents for the enclosure. The hotspot network of
ADR-012 stays.

## Context
v4 put everything into one box: the Pi, a node, the sensors, the screen. Checked against the real
dimensions of the parts, several things did not work:

- The node sat beside the Pi, so its radio path never crossed the bed (ADR-017).
- The temperature sensor shared the case with a computer that gives off about 4 W.
- The screen module is 50 × 86 mm, and female jumper plugs need 16 mm behind it. Neither fitted the pod.
- Twelve magnets had to be glued with the right side up. One mistake could not be undone.

A first redesign (v5, a wedge of 85 × 111 × 92 mm) solved these but was large and looked like a
project box.

## Decision
Three cases, each only as large as its parts:

| Case | Size | Holds |
|---|---|---|
| Bedside unit | 67 × 103 mm, 32 mm high at the front, 54 at the back | Pi, screen, radar, microphone, clock, glow light |
| Sensor puck | 60 mm round, 21 mm high | CO₂, temperature and humidity, air quality, light |
| Node, two of them | 33 × 19 × 68 mm | One ESP32 board |

**What makes the unit small:** the Pi lies flat with its sockets flush in the back, the screen lies
directly above it on a 12° slope, and the higher back end is where the Pi's tall sockets are. Radar,
microphone and clock stand in the space in front and beside, in rails without screws.

**One look:** a white shell without visible screws, a light grey base set back behind a shadow gap, soft
vertical corners. The glow light shines through a thin spot in the front and is invisible when off.

**One screw size:** M2.5 × 6 everywhere, always from below or inside. No glue, magnets or inserts.

**Printing without supports.** Every shell prints with its outer end on the bed. That is why each top
edge starts as a 45° bevel before it turns round: a plain rounding would hang in the air.

**24 GHz radar behind the wall.** The front wall stays full thickness. The radar sits 6.2 mm (half a
wavelength) behind it, where the reflection from the wall disturbs it least. The loss through a few
millimetres of plastic is below 1 dB.

## Consequences
- The memory card is reached by opening the unit (two screws). That happens rarely.
- The puck and nodes need their own cables. In return the temperature is that of the room, and the
  radio paths cross the bed.
- PETG instead of PLA: it stays stiff in a warm car, which matters because the system travels.
- White plastic lets some light through, so `pi_setup.sh` switches off the Pi's own LEDs. The sensor
  boards' small power LEDs have a jumper on the back that can be cut if they show at night.
- The air around the Pi is estimated to be 18-20 °C warmer than the room. The Pi tolerates that, the
  climate sensors would not: they are in the puck.
- Nothing has been printed yet. Fits use 0.2-0.3 mm of play; print the node case first as a test.
