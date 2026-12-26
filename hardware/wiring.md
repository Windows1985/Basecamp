# Wiring reference

All connections are on the Raspberry Pi 4. The prototype uses an 830-point breadboard with Dupont jumper wires. All sensors are purchased as breakout boards with pre-soldered headers.

## I2C bus (GPIO 2 and GPIO 3)

Four environmental sensors and the clock module share a single I2C bus. No additional wiring complexity beyond connecting each sensor to the same two data pins.

| Sensor | VCC | GND | SDA | SCL |
|--------|-----|-----|-----|-----|
| SHT40 | 3.3V | GND | GPIO 2 | GPIO 3 |
| BH1750 | 3.3V | GND | GPIO 2 | GPIO 3 |
| SCD40 | 3.3V | GND | GPIO 2 | GPIO 3 |
| SGP40 | 3.3V | GND | GPIO 2 | GPIO 3 |
| DS3231 RTC | 3.3V | GND | GPIO 2 | GPIO 3 |

All of them can share the same physical SDA and SCL lines because I2C is an addressable bus. Each sensor has a unique I2C address so there are no conflicts.

I2C addresses for reference:
- SHT40: 0x44
- BH1750: 0x23 (or 0x5C if ADDR pin is high)
- SCD40: 0x62
- SGP40: 0x59
- DS3231: 0x68 (shows as `UU` in i2cdetect once the kernel driver uses it)

## I2S (INMP441 microphone)

| INMP441 pin | Pi GPIO | Notes |
|-------------|---------|-------|
| VDD | 3.3V | |
| GND | GND | |
| SCK | GPIO 18 | Bit clock |
| WS | GPIO 19 | Word select (left/right clock) |
| SD | GPIO 20 | Serial data out |
| L/R | GND | Sets microphone to left channel |

`pi_setup.sh` enables `dtoverlay=googlevoicehat-soundcard`, an overlay that ships with Raspberry Pi OS and exposes a generic I2S microphone as a sound card. It also claims GPIO 16 and 21, so leave both unconnected.

## UART (HLK-LD2410C radar)

| LD2410C pin | Pi GPIO | Notes |
|-------------|---------|-------|
| VCC | 5V | Radar requires 5V, not 3.3V |
| GND | GND | |
| TX | GPIO 15 (RXD) | Radar TX to Pi RX |
| RX | GPIO 14 (TXD) | Radar RX to Pi TX |

The LD2410C outputs presence detection, moving and still target states, distance per gate, and energy levels over UART. It does not output a respiration waveform. Its role in this project is bed presence detection, bed entry and exit timestamps, and gross micro-motion detection. Breathing rate is derived from CSI and audio only.

The default baud rate is 256000, which is non-standard and requires the Pi's full hardware UART rather than the mini-UART. The Pi 4 maps the full hardware UART to Bluetooth by default, so you have two options. The simpler option is to disable Bluetooth entirely by adding dtoverlay=disable-bt to config.txt, which is what `pi_setup.sh` does. The alternative is to remap the hardware UART away from Bluetooth using dtoverlay=miniuart-bt, which keeps Bluetooth functional but on the less reliable mini-UART.

In addition to the baud rate setup, disable the Pi serial console so the UART is free for the radar: run sudo raspi-config, go to Interface Options, Serial Port, disable login shell over serial, enable the serial port hardware. The radar will then be available at /dev/ttyAMA0.

## SPI (2.8 inch touchscreen)

| Screen pin | Pi GPIO | Notes |
|------------|---------|-------|
| VCC | 3.3V | |
| GND | GND | |
| CS | GPIO 8 (CE0) | Chip select |
| RESET | GPIO 25 | |
| DC | GPIO 24 | Data/command select |
| MOSI | GPIO 10 (MOSI) | |
| SCK | GPIO 11 (SCLK) | |
| LED | GPIO 22 | Backlight; switched off at night. Use a transistor if the module draws more than 16 mA here |
| MISO | GPIO 9 (MISO) | Touch input only |
| T_CS | GPIO 7 (CE1) | Touch chip select |
| T_CLK | GPIO 11 (SCLK) | Shared with display |
| T_DIN | GPIO 10 (MOSI) | Shared with display |
| T_DO | GPIO 9 (MISO) | Shared with display |
| T_IRQ | GPIO 17 | Touch interrupt (optional) |

Enable SPI in config.txt by adding: dtparam=spi=on (`pi_setup.sh` does this)

The display and touch controller share the MOSI, MISO, and SCLK lines, using CE0 and CE1 as separate chip selects. If adding another SPI device in future, a third chip select pin will be needed and careful chip select management is required to avoid bus conflicts.

## ESP32-S3 nodes

The ESP32 nodes do not connect to the Pi via GPIO. They join the Pi's own hotspot (Basecamp-Node) and stream CSI data to it via UDP. Both are powered from the Pi's rear USB-A ports.

Node 1 (left): inside the enclosure on the bedside table, 25cm cable
Node 2 (right): ledge at mattress height, 5m 20AWG cable

See `docs/networking.md` for the network and `firmware/ESP32_SETUP.md` for flashing.

## Recovery glow LED

A common-cathode RGB LED shows the colour of the morning score.

| LED pin | Pi GPIO | Header pin |
|---------|---------|------------|
| Red | GPIO 6 | 31 |
| Green | GPIO 12 | 32 |
| Blue | GPIO 13 | 33 |
| Cathode | GND | 34 |

Put a resistor in each colour line (220 to 330 ohm). Earlier versions used GPIO 16, 20 and 21, which clash with the microphone.

## Power

All sensors run on 3.3V from the Pi's 3.3V pin except the LD2410C radar which requires 5V. The Pi's 3.3V rail can comfortably supply all four I2C sensors and the INMP441 simultaneously. Total current draw from the 3.3V rail is well within the Pi 4's 500mA limit.

The Pi is powered from the official 5V/3A USB-C supply. Both ESP32 nodes draw from the Pi's USB-A ports; there is no hub (ADR-012).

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

dtparam=i2c_arm=on
dtparam=spi=on
enable_uart=1
dtoverlay=disable-bt
dtoverlay=googlevoicehat-soundcard
dtoverlay=i2c-rtc,ds3231

The script also turns off the serial console. Reboot before testing any sensors.
