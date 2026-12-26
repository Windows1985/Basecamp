# Sensor Notes

Calibration quirks, known offsets, and environmental effects for the Basecamp sensor suite.

---

## CO2 lag

The puck is open on both sides and below, so it follows the room within a few minutes. CO2 in a bedroom changes over hours, so that does not matter. What does matter is a second source: breath from less than half a metre away shows up as spikes. Keep the puck out of it.

---

## Temperature offset

The sensors are in their own case, away from the Pi, so the reading should be close to the room's. The CO2 and air quality sensors next to it give off well under 0.1 W together.

Compare with a thermometer you trust after an hour. If there is a steady difference, set `BASECAMP_TEMP_OFFSET_C` in `basecamp.env`. The value is subtracted from the reading: if the puck shows 21.8 and the thermometer 21.0, set 0.8.

---

## SGP40 burn-in

The SGP40 VOC sensor requires approximately 24 hours of continuous operation before readings stabilise. The sensor runs a conditioning algorithm during this period. Ignore the VOC index for the first day. The logger does not mark these readings.

The index is relative: 100 is the average of roughly the past day in this room and higher is worse than usual. It is not a concentration.

---

## Screen rotation

The screen lies in the sloped top with its long side from front to back. If the picture is upside down after assembly, set `BASECAMP_SCREEN_ROTATION=180` in `basecamp.env` (valid values: 0 and 180; the layout is portrait). If taps land in the wrong place, adjust `TOUCH_SWAP_XY`, `TOUCH_INVERT_X` and `TOUCH_INVERT_Y` the same way.

---

## Air purifier interference

If a HEPA air purifier runs in the room, it will reduce CO2 variation (the purifier recirculates air but does not change CO2 levels -- this is fine) and may introduce acoustic noise in the 60-500 Hz band that overlaps with snore detection. If the purifier is running, check the snore detection threshold; you may need to raise `BASECAMP_SNORE_THRESHOLD` in `basecamp.env` to avoid false positives.

---

## Ventilation

The bedside unit holds only the Pi and parts that do not mind warmth. Air enters through the floor, passes the Pi and leaves through the slots at the top of the back. Keep both free: do not push the unit against a wall and do not stand it on a cloth. `vcgencmd measure_temp` on the Pi should stay below 75 °C.

---

## DS3231 RTC and timestamps

The Pi 4 has no battery-backed real-time clock. Without the DS3231, an offline Pi loses time on every power cycle. Corrupted timestamps break session attribution (every reading is matched to its night by time) and make multi-night trend analysis unreliable.

The DS3231 provides hardware-backed time that survives offline power cycles. It is enabled by `dtoverlay=i2c-rtc,ds3231` in `config.txt` and sits on I2C address 0x68.

**fake-hwclock must be disabled.** The fake-hwclock service saves the system clock to a file on shutdown and restores it on boot, but it will overwrite the DS3231 time if both are active. `pi_setup.sh` disables it. By hand:

```bash
sudo systemctl disable fake-hwclock
sudo systemctl stop fake-hwclock
```

After disabling fake-hwclock, verify the RTC is providing correct time after an offline reboot:

```bash
sudo hwclock -r       # read RTC time directly
timedatectl           # confirm system clock matches
```

If the RTC time drifts more than a few minutes per week, the CR2032 battery may be low. Replace it; the DS3231 draws microamps from the battery and a CR2032 should last several years.

---

## Radar behind the wall

The radar looks through the full front wall. Plastic a few millimetres thick costs less than 1 dB at 24 GHz; what matters more is the distance between the two, because the wall's reflection can disturb the receiver. The rails hold the radar 6.2 mm behind the wall, half a wavelength, where that is smallest. Do not paint the front with metallic paint.

---

## Microphone opening

A pinhole in the front leads through a small horn to the sound port. The board slides in with its port against the horn. If recordings are very quiet, look whether the pinhole is clear.
