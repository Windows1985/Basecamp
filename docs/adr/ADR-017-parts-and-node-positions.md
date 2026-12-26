# ADR-017: Parts for the first build, and where the nodes go

**Status:** Accepted. Replaces the node position in ADR-001, the microphone in ADR-008 and the
node power in ADR-012.

## Context
Nothing has been built yet, so every part choice could still be reviewed. The first list was made
for the lowest price: generic boards from Taobao, joined with about 45 jumper wires. Two problems
stood out. Some boards are likely not what they claim (the CO₂ sensor above all), and one node sat
in the same box as the Pi, where its radio path does not cross the bed.

## Decisions

1. **Both nodes on the far side of the bed**, the Pi on the near side. CSI describes the path
   between the Pi and a node. With one node beside the Pi, half the hardware measured the bedside
   table. ADR-001's reason for two nodes stays: when the sleeper turns, one path is usually still good.
2. **Node power from a charger beside them**, not over a 5 m cable from the Pi. That removes the
   20 AWG cable, the voltage drop and up to 0.8 A of load from the Pi. The cable still works.
3. **Sensors with plug-in cables (STEMMA QT)** from a maker that names the chip: SCD-41, SHT45,
   SGP40, BH1750, DS3231. Five boards then need one 4-wire cable at the Pi instead of twenty wires.
4. **Air sensors in their own case**, away from the Pi. A Pi warms a small case by about 10 °C, and
   no baffle inside the same case hides that from a sensor that should notice 0.5 °C.
5. **ICS-43434 microphone** in place of the INMP441, which is
   [discontinued](https://www.digikey.com/en/products/detail/tdk-invensense/INMP441ACEZ-R7/2606606). The wiring and
   the software are the same. TDK lists this one as [end of life](https://invensense.tdk.com/products/ics-43434/) too,
   but boards are in stock, and any I2S microphone can follow it.
6. **Kept:** Pi 4, LD2410C, SGP40, ESP32-S3-DevKitC-1, the 2.8" screen.

## Considered and left out

| Option | Why not |
|---|---|
| Pi Zero 2 W (much smaller) | 512 MB is tight for the morning analysis, and it has no Ethernet: its WiFi is taken by the nodes |
| Pi 5 | Twice the heat, needs a fan and a stronger supply; the work takes minutes on a Pi 4 |
| Seeed MR60BHA2 60 GHz radar, reports breathing | No independent test on sleepers found; [users report](https://smarthomescene.com/reviews/seeed-studio-60ghz-mmwave-sensors-review/) frozen and wrong values. Later, as a second source to compare with |
| ESP32-C5 or C6 nodes | Espressif [ranks](https://docs.espressif.com/projects/esp-techpedia/en/latest/esp-friends/solution-introduction/esp-csi/esp-csi-solution.html) them above the S3 for CSI. The signals and tests in ADR-015 are based on S3 recordings; a change is worth it only if S3 nodes disappoint |
| SGP41 (adds NOx) | Different commands, and nothing in the score uses NOx |

## Consequences
- The new boards cost more: about $50 for the CO₂ board alone. Existing generic boards still work and fit.
- Both nodes need an outlet on the far side of the bed.
- Nothing here has been measured on a real build. `server/selftest.py` and the first nights will show
  whether the choices hold.
