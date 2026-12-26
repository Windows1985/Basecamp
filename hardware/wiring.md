# Wiring

Which pin goes where, and why. The order of assembly is in `assembly.md`. After wiring a part, run
`venv/bin/python3 server/selftest.py NAME` on the Pi: it says whether the part works and, if not,
which wire to look at. Always switch the Pi off before changing a wire.

## Header map

Pin 1 is the corner nearest the memory card, in the inner row. Odd pins are the inner row, even pins
the outer one.

| Part | Its pin | Pi header pin | GPIO |
|---|---|---|---|
| **I2C cable** (clock and puck) | red, 3.3 V | 1 | |
| | blue, SDA | 3 | 2 |
| | yellow, SCL | 5 | 3 |
| | black, GND | 9 | |
| **Radar** | VCC (5 V!) | 2 | |
| | GND | 6 | |
| | RX | 8 | 14 (TXD) |
| | TX | 10 | 15 (RXD) |
| **Microphone** | 3V / VDD | 17 | |
| | GND | 14 | |
| | BCLK / SCK | 12 | 18 |
| | LRCL / WS | 35 | 19 |
| | DOUT / SD | 38 | 20 |
| | SEL / L/R | 39 (GND) | |
| **Screen** | VCC | 4 (5 V) | |
| | GND | 20 | |
| | CS | 24 | 8 |
| | RESET | 22 | 25 |
| | DC | 18 | 24 |
| | SDI (MOSI) and T_DIN | 19 | 10 |
| | SCK and T_CLK | 23 | 11 |
| | LED | 15 | 22 |
| | SDO (MISO) and T_DO | 21 | 9 |
| | T_CS | 26 | 7 |
| | T_IRQ | 11 | 17 |
| **Glow LED** | red, through 330 Ω | 31 | 6 |
| | green, through 330 Ω | 32 | 12 |
| | blue, through 330 Ω | 33 | 13 |
| | cathode (longest leg) | 34 (GND) | |
| Button, optional | to GND | 37 | 26 |

**Leave pins 36 and 40 empty** (GPIO 16 and 21): the microphone driver uses them.

Three screen pins share a Pi pin with a touch pin. Bridge each pair **at the screen** with a short
wire on the back of its pin header, or use Y jumper wires. The Pi then needs eleven wires for the screen.

Check every wire against the table before the first power-on. The mistakes that destroy something are
5 V on a 3.3 V part and a swapped VCC and GND; everything else only fails to work.

## Notes per part

**I2C.** All five boards share the two data lines; each has its own address: BH1750 0x23, SHT4x 0x44,
SGP40 0x59, SCD4x 0x62, DS3231 0x68 (`UU` in `i2cdetect -y 1` once its driver runs). With STEMMA QT
boards the cable goes Pi → clock → puck, and from board to board inside the puck, in any order. The
plugs only fit one way. Keep the whole chain under about a metre.

**Microphone.** `pi_setup.sh` enables `dtoverlay=googlevoicehat-soundcard`, which ships with
Raspberry Pi OS and exposes a plain I2S microphone as a sound card. SEL on GND makes it the left
channel, which the software records.

**Radar.** It talks at 256000 baud, which needs the Pi's full UART. That one normally serves
Bluetooth, so the setup turns Bluetooth off (`dtoverlay=disable-bt`) and takes the login console off
the serial port. The radar is then `/dev/ttyAMA0`. Its data pins use 3.3 V levels although it is
powered with 5 V. It reports presence, movement and distance, not breathing.

**Screen.** The MSP2807 has its own 3.3 V regulator, hence 5 V on VCC. If yours is another board and
says 3.3 V only, use pin 17 together with the microphone. The backlight pin switches the light off at
night; if your board has no transistor there and draws more than 16 mA, add one.

**Glow LED.** One resistor per colour. Earlier versions of this document used GPIO 16, 20 and 21,
which clash with the microphone.

## Nodes

The two ESP32 boards have no wires to the Pi. They need 5 V through either USB socket and join the
Pi's hotspot. See `firmware/ESP32_SETUP.md` and `placement.md`.

## Power

The sensors, clock and microphone together peak at about 0.25 A on the Pi's 3.3 V pins, nearly all of
it the CO₂ sensor's short pulses; about 0.5 A is available. Radar and screen take about 0.2 A from 5 V.

## GPIO pin summary

| GPIO | Function |
|------|----------|
| 2 | I2C SDA (all environmental sensors) |
| 3 | I2C SCL (all environmental sensors) |
| 7 | SPI CE1 (touchscreen touch) |
| 8 | SPI CE0 (touchscreen display) |
| 9 | SPI MISO |
| 10 | SPI MOSI |
| 11 | SPI SCLK |
| 14 | UART TXD (radar RX) |
| 15 | UART RXD (radar TX) |
| 6 | Glow LED red (header pin 31) |
| 12 | Glow LED green (header pin 32) |
| 13 | Glow LED blue (header pin 33) |
| 16 | Leave free: claimed by the microphone overlay |
| 17 | Touch IRQ (optional) |
| 18 | I2S BCK (microphone) |
| 19 | I2S LRCK (microphone) |
| 20 | I2S DIN (microphone) |
| 21 | Leave free: I2S data out of the microphone overlay |
| 22 | Screen backlight |
| 24 | SPI DC (touchscreen) |
| 25 | SPI RESET (touchscreen) |
| 26 | Button to GND (optional) |

## config.txt changes required

The file is `/boot/firmware/config.txt` on Raspberry Pi OS Bookworm and later, `/boot/config.txt` before. `pi_setup.sh` adds these lines; they are listed for reference:

```
dtparam=i2c_arm=on
dtparam=spi=on
enable_uart=1
dtoverlay=disable-bt
dtoverlay=googlevoicehat-soundcard
dtoverlay=i2c-rtc,ds3231
dtparam=pwr_led_trigger=default-on
dtparam=pwr_led_activelow=off
dtparam=act_led_trigger=none
dtparam=act_led_activelow=off
dtparam=eth_led0=4
dtparam=eth_led1=4
```

The last six switch off the Pi's own lights, which would glow through the white case at night.

The script also turns off the serial console. Reboot before testing any sensors.
