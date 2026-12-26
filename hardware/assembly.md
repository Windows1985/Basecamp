# Assembly

From a box of parts to the first night. Test the electronics on the table first, then put them in the
cases: a wrong wire takes a minute to fix now and ten later.

**You need:** a small Phillips screwdriver, a soldering iron (for the LED resistors and, if your boards
come without them, pin headers), a computer with a card reader, and the parts in [`bom.md`](bom.md).

## 1. Prepare the Pi

1. In [Raspberry Pi Imager](https://www.raspberrypi.com/software/) choose **Raspberry Pi OS Lite
   (64-bit)**. In its settings set the host name `basecamp`, a user name and password, and turn on SSH.
2. Put the card into the Pi. Connect the **Ethernet cable** and the power supply.
3. From your computer:

   ```bash
   ssh YOUR_USER@basecamp.local
   ```

   ```bash
   git clone https://github.com/Windows1985/Basecamp.git basecamp
   ```

   ```bash
   cd basecamp && sudo bash pi_setup.sh
   ```

   It takes 10–15 minutes and stops if there is no Ethernet cable, because the Pi's WiFi becomes the
   nodes' network. No cable at all? See the options in [`networking.md`](../docs/networking.md).
4. It ends with a list: the notification topic for the ntfy app, the nodes' network and the password
   for the web page. All of it is also in `basecamp.env`.
5. Switch off with `sudo poweroff`, wait 20 seconds and pull the plug. After the first restart the Pi's
   own lights stay off, so that nothing glows at night.

## 2. Flash the nodes

On your computer, 5 minutes per board: [`firmware/ESP32_SETUP.md`](../firmware/ESP32_SETUP.md), steps
1 and 2. Write 1 and 2 on the boards.

## 3. Wire and test on the table

Add one part at a time, with the **Pi switched off** while you touch wires. The pins are in
[`wiring.md`](wiring.md). After each part, switch on, wait a minute and run its test:

```bash
venv/bin/python3 server/selftest.py NAME
```

| Order | Part | NAME |
|---|---|---|
| 1 | nothing but the Pi and its supply | `power` |
| 2 | clock board, with its battery | `clock` |
| 3 | puck sensors, one behind the other | `climate light voc co2` |
| 4 | radar | `radar` |
| 5 | microphone | `microphone` |
| 6 | glow LED, with a resistor in each colour leg | `led` |
| 7 | screen | `screen` |
| 8 | both nodes, on any USB power | `nodes` |

`ok` means done. `FAIL` comes with what to look at:

```
ok   climate     22.4 °C, 47 % humidity
FAIL radar       no data on /dev/ttyAMA0
                 -> Swap the radar's TX and RX wires (TX goes to pin 10), and check that it gets 5 V.
```

At the end run it without a name; it should say `Everything works.`

## 4. Put it into the cases

Print the parts first: [`enclosure/README.md`](enclosure/README.md). All screws are **M2.5 × 6**, 18 in
total. They cut their own thread; stop when they are snug.

Run `venv/bin/python3 server/selftest.py` once more before you close the unit: the memory card is
inside and can only be reached by opening it again. The steps with pictures are on the "Build it" tab of
the [3D Builds page](https://claude.ai/artifact/66VaYA5wWftJioCnSs6KJK).

**Bedside unit** (10 screws)

1. Lay the shell upside down on a cloth. Put the black frame into the window, then the screen, glass
   down, with its pin header toward the high back end. Check that the picture sits centred.
2. Hold the screen with the four tabs: one screw each, turn the tab over the board's edge, tighten.
3. Slide the radar (antenna side to the front, pins up) and the microphone (sound hole to the front) into
   their rails at the front, and the clock board into the rails at the side. Push the LED into its hole.
4. Put the Pi on the base: hold it about 4 mm forward and 2 mm to the left, lower it, move it right under
   the small arm, then back until the sockets fill the openings. Four screws.
5. Connect the wires, flat and to the sides. Lay the puck's cable into the slot at the top of the port
   panel.
6. Hold the shell tilted, front up, about 1 mm high. Hang it over the two hooks at the back, fold the
   front down, and turn in the two screws from below. Nothing should resist: if it does, a wire is in
   the way.
7. Stick on the four rubber feet.

**Sensor puck** (6 screws)

1. On the grey foot: the CO₂ board left, the temperature board right, chips up. Each goes over a pin
   and gets one screw.
2. In the shell: the light board under the round window, the air quality board beside it, chips toward
   the top.
3. Link the four boards with the short cables, in any order. Lead the long cable through the notch at the
   back and fix it to the foot with a small cable tie, so that a tug never reaches the plug.
4. Close it, two screws from below.

**Nodes** (1 screw each)

1. Stand the board in the groove of the grey carrier, USB sockets down through the openings.
2. Slide the white sleeve over it, one screw from below.
3. Stick a VHB pad on the back, below the vents.

Then switch everything on and run the test one last time.

## 5. Set it up in the bedroom

1. Place the parts as in [`placement.md`](placement.md) and do the check at its end.
2. **Calibrate CO₂** once: hang the puck out of the window on its cable, or carry everything outside,
   and wait 5 minutes.

   ```bash
   sudo systemctl stop basecamp-logger
   ```

   ```bash
   venv/bin/python3 server/calibrate_scd40.py
   ```

   ```bash
   sudo systemctl start basecamp-logger
   ```

   It only calibrates when the reading is near outdoor air. If it refuses, the chip is probably a fake.
3. Compare the temperature with a thermometer you trust. If it is off, put the difference into
   `basecamp.env` as `BASECAMP_TEMP_OFFSET_C` (reading minus truth).
4. Set the clock once while online, and check that it survives without the internet: pull the Ethernet
   cable, restart, and look at the time on the screen.

   ```bash
   sudo hwclock -w
   ```

## 6. The first night

Go to bed. The unit notices when you lie down and when you get up; the screen shows both. In the
morning, after at least four hours in bed, the result comes to your phone. Rate the night at
`http://basecamp.local:5000`; the dashboard is at `http://basecamp.local:5000/dashboard/`.

- The air quality index needs 24 hours before it means something.
- Personal thresholds start after 7 nights, habits and staging after 14.

## If something is wrong

`venv/bin/python3 server/selftest.py` finds nearly every wiring fault. For the rest:

| Symptom | Likely cause | Do |
|---|---|---|
| A service keeps restarting | see its log | `journalctl -u basecamp-NAME -n 50` |
| `clock` or `microphone` fails right after the setup | not rebooted yet | `sudo reboot` |
| Picture upside down | screen turned round | `BASECAMP_SCREEN_ROTATION=180` in `basecamp.env`, reboot |
| No breathing in the morning | nodes on the wrong side | [`placement.md`](placement.md) |
| `power` reports low voltage | weak supply or cable | the official supply; nodes on their own charger |
| Wrong time after a power cut | clock battery empty | replace it, then `sudo hwclock -w` |
| No notification | wrong topic in the app | `grep NTFY basecamp.env` |
| The page asks for a password | normal | any user name, password from `grep APP_PASSWORD basecamp.env` |
