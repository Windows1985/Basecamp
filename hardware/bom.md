# Parts list

Everything for one system. The **Buy** column is what I would order today; **Also works** is what
fits the same software, so parts you already have are not wasted. ADR-017 has the reasons.

## Electronics

| Part | Buy | Also works | Qty |
|---|---|---|---|
| Computer | Raspberry Pi 4 Model B, 2 GB | 4 or 8 GB | 1 |
| Power | Official Raspberry Pi 5.1 V / 3 A USB-C supply | – | 1 |
| Card | 64 GB high-endurance microSD | Any 32 GB class 10 card, but plan to replace it | 1 |
| CO₂ | SCD-41 on a STEMMA QT board (Adafruit 5190) | SCD40 boards with a real Sensirion chip | 1 |
| Temperature, humidity | SHT45 STEMMA QT (Adafruit 5665) | SHT40, SHT41 | 1 |
| Air quality | SGP40 STEMMA QT (Adafruit 4829) | Any SGP40 board. **Not** SGP41: other commands | 1 |
| Light | BH1750 STEMMA QT (Adafruit 4681) | Any BH1750 (GY-302), see below | 1 |
| Clock | DS3231 STEMMA QT (Adafruit 5188) | Any DS3231 with a CR2032 or CR1220 holder | 1 |
| Clock battery | CR1220 for the board above | What the board takes | 1 |
| Microphone | ICS-43434 I2S (Adafruit 6049) | INMP441 | 1 |
| Radar | HLK-LD2410C with its pin header | – | 1 |
| Screen | 2.8" 240 × 320 SPI touch, **MSP2807** (ILI9341 + XPT2046) | Other ILI9341 boards of 50 × 86 mm | 1 |
| Glow light | 5 mm RGB LED, common cathode, diffused, + 3 resistors 330 Ω | – | 1 |
| Nodes | ESP32-S3-DevKitC-1 (N8R8 or N16R8) | Any ESP32-S3 board; the case fits the DevKitC-1 | 2 |

## Cables

| Part | For | Qty |
|---|---|---|
| STEMMA QT to 4 female sockets, 150 mm (Adafruit 4397) | Pi header → clock board | 1 |
| STEMMA QT cable, 50 mm | Between the boards inside the puck | 3 |
| STEMMA QT cable, 400 mm (or longest up to 500 mm) | Clock board → sensor puck | 1 |
| Female–female jumper wires, thin, 10–15 cm | Radar, microphone, screen, LED | 25 |
| USB-A to USB-C cable, 2–3 m | Node power | 2 |
| USB charger, 5 V, 1 A or more per socket | Both nodes, on their side of the bed | 1 |
| Ethernet cable | Pi → router. The Pi's WiFi is busy with the nodes | 1 |

**Generic sensor boards** have pin headers instead of STEMMA QT sockets. They work, but need four
wires each to the same four Pi pins (a small I2C splitter board helps), and they do not fit the puck's
seats, which are made for the STEMMA QT boards.

**Powering a node from the Pi** also works, through a USB-A to USB-C cable of up to 5 m with 20 AWG
power wires. Thinner ones drop too much voltage when the node transmits and it restarts. A charger
beside the nodes avoids the question and a cable across the room.

## Cases

| Part | For | Qty |
|---|---|---|
| Printed parts, PETG, about 125 g | See [`enclosure/README.md`](enclosure/README.md) | 1 set |
| Self-tapping screws for plastic, M2.5 × 6 mm, pan head | Everything; buy 25 | 18 |
| Rubber feet, 8 mm, self-adhesive | Under the bedside unit | 4 |
| Cable tie, 2.5 mm wide | Holds the cable in the puck | 1 |
| VHB pad or strip, 20 mm wide | Sticks a node to a wall or furniture | 2 |

## Prices I could check

December 2026, without shipping and tax. The rest are common parts for a few dollars each.

| Part | Price | Source |
|---|---|---|
| Raspberry Pi 4, 2 GB | $67.50 | [The Register](https://www.theregister.com/personal-tech/2026/10/02/once-a-35-computer-the-2-gb-raspberry-pi-4-now-costs-6750/5300774) |
| SCD-41 board | $49.95 | [Mouser](https://www.mouser.com/ProductDetail/485-5190) |
| SHT45 board | $13.50 | [Adafruit](https://www.adafruit.com/categories/1005) |
| ICS-43434 board | £4.80 | [The Pi Hut](https://thepihut.com/products/adafruit-i2s-mems-microphone-breakout-ics-43434) |

## Where not to save

- **CO₂ sensor.** Cheap boards often carry no real Sensirion chip, or an "eCO₂" sensor that guesses
  from other gases. It is the largest part of the environment score. Test any board outdoors:
  `server/calibrate_scd40.py` should read about 425 ppm there and refuses to calibrate a board that is
  more than 100 ppm off.
- **Memory card.** The Pi writes to it all night, every night. High-endurance cards are made for that.
- **Pi supply.** A phone charger sags below 5 V under load; the Pi then slows down or restarts at
  night. `server/selftest.py power` tells you.

## Worth considering later

- **A 60 GHz radar** (Seeed MR60BHA2) reports breathing and heart rate itself. I left it out: I found
  no independent test of it on sleeping people, and [users](https://smarthomescene.com/reviews/seeed-studio-60ghz-mmwave-sensors-review/)
  report values that stay frozen or are wrong during sleep. It would make an interesting second
  source once there are nights to compare it with.
- **ESP32 boards with an external antenna**, which Espressif [recommends](https://github.com/espressif/esp-csi)
  for CSI. Try this if a node's signal stays weaker than -70 dBm where you need it.
