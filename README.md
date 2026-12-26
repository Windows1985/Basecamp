# Basecamp

Basecamp is a passive overnight sleep monitoring system that runs on a Raspberry Pi 4 sitting on a bedside table. It combines WiFi channel state information from two ESP32-S3 nodes, 24GHz mmWave radar, an I2S microphone, and four environmental sensors to estimate sleep quality and produce a personalised recovery score each morning. Nothing touches the body. The system was built to answer a specific question: whether next-day cognitive performance is predictable from raw radio and acoustic signals, and which overnight conditions matter most for a specific person's physiology.

Four kinds of sensing work in parallel during the night. Two ESP32-S3 nodes on the far side of the bed measure the WiFi path to the Pi on the near side, 100 times a second on 52 subcarriers. The sleeper lies in that path, so each breath changes it slightly, and the system finds the breathing rhythm in 30-second windows. A HLK-LD2410C 24GHz mmWave radar tracks bed entry, bed exit, and micro-motion throughout the night but does not output a respiration waveform, so breathing rate comes from CSI and audio only. An I2S microphone captures breathing sounds and snoring, and four I2C environmental sensors monitor CO2, VOC, temperature, humidity, and light. The modalities were chosen because they are complementary: CSI measures fine respiratory displacement, radar provides reliable bed presence detection, audio catches acoustic breathing signatures, and environmental sensors capture conditions that affect sleep quality independently of body physiology.

The goal is a personalised recovery model, not a replacement for clinical sleep study. Sleep staging accuracy is approximately 72 to 78 percent across three classes, which is an estimate from published work and well below polysomnography. Heart rate from CSI is trend-level and not reliable enough for HRV derivation. What the system does well is measure breathing rate more directly than wrist-based wearables (which infer it from optical heart rate), build a model calibrated to one person's physiology rather than population averages, and run continuously without any contact with the body.

## Hardware

The main components are listed below. See `hardware/bom.md` for the full list with cables, alternatives and prices.

| Component | Quantity | Notes |
|-----------|----------|-------|
| Raspberry Pi 4 Model B | 1 | 2 GB or more; runs all daemons and the morning pipeline |
| ESP32-S3-DevKitC-1 | 2 | Both on the side of the bed opposite the Pi, at mattress height |
| High-endurance microSD, 64 GB | 1 | All data is stored locally in SQLite |
| ICS-43434 (or INMP441) | 1 | I2S digital microphone; connected to GPIO 18, 19, 20 |
| HLK-LD2410C | 1 | 24GHz mmWave radar; UART at 256000 baud on hardware UART |
| SHT45 (or SHT40) | 1 | Temperature and humidity; I2C address 0x44 |
| BH1750 | 1 | Light sensor; I2C address 0x23 |
| SCD-41 (or SCD40) | 1 | CO2 sensor; I2C address 0x62; must have a real Sensirion chip |
| SGP40 | 1 | VOC index sensor; I2C address 0x59 |
| 2.8 inch IPS SPI touchscreen | 1 | MSP2807 with ILI9341 driver, 240x320 pixels |
| DS3231 RTC module | 1 | Battery-backed real-time clock; maintains timestamps during offline power cycles |

The enclosure is 3D printed in matte black PLA at 96 x 136 x 49mm assembled (pod peak 74mm). The v4 magnetic-lid design lifts off tool-free for daily access; two M3x45 travel screws thread through the rear posts for transport only. Both ESP32 nodes power directly from the Pi's rear USB-A ports (no hub required). Networking uses a hotspot-first architecture: wlan0 runs as an isolated AP for the ESP32 nodes (the WiFi link exists solely because CSI is a property of a WiFi association), and eth0 provides internet and dashboard access. See `hardware/wiring.md` for GPIO assignments, `hardware/bom.md` for the complete component list, and `docs/networking.md` for the wlan0/eth0 architecture.

## Architecture

Six services run on the Pi, each as its own systemd unit with a watchdog. The sensor logger reads the I2C environmental sensors every 30 seconds. The presence watcher records what the radar sees once a second. The audio chunker processes microphone input in 30-second chunks, classifying each as silence, ambient, or snoring, and stores the chunks worth keeping as Opus files. The CSI ingest process receives CSI over UDP from the ESP32 nodes and writes four signals per node, which do not depend on the receiver's gain, to the database at 20 Hz. The sleep mode service runs the touchscreen, decides when a night starts and ends, and fires the morning batch job after at least four hours in bed. The web service hosts the log form, the API and the dashboard. Nothing runs during the night beyond lightweight logging; all analysis runs in the morning.

```
hardware/       parts list, wiring, placement, assembly guide, enclosure models
firmware/       ESP32 node firmware, prebuilt, and the script that flashes it
server/         overnight daemons: sensor logger, presence watcher, audio chunker, CSI ingest, sleep mode and screen
pipeline/       morning batch: CSI extraction, feature engineering, staging, scoring, attribution, anomaly detection, insights, report
dashboard/      React web app for sleep and recovery visualisation
morning/        Flask API and form for the morning ratings and the evening log
analysis/       Jupyter notebooks for MESA transfer learning and model evaluation
docs/adr/       architecture decision records for every major design choice
systemd/        service units, installed by pi_setup.sh
tests/          regression tests that span modules
docs/build-log/ weekly entries covering what was built, what changed, and what failed
```

## Try it without hardware

Everything runs on simulated data on a normal computer.

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python pipeline/simulate.py --nights 30        # synthetic nights, morning and evening logs
python pipeline/batch.py --all --no-notify     # score every night
(cd dashboard && npm ci && npm run build)
python morning/app.py                          # open http://localhost:5000/dashboard/
```

On the Pi, `sudo bash pi_setup.sh` installs and configures everything; see `hardware/assembly.md`. Settings such as the notification topic go in `basecamp.env`, which is not committed.

On the Pi, other devices need the password that the setup script prints. It travels unencrypted, so do not forward the port to the internet. Without `APP_PASSWORD`, as in the example above, there is no login.

## Signal processing

The CSI breathing rate extraction treats four signals from each ESP32 node as 20 Hz time series: the overall level, corrected for the receiver's gain, and three that describe the shape across the subcarriers. In every window it uses whichever shows breathing most clearly. For each 30-second window (600 samples), the pipeline applies a 4th-order Butterworth bandpass filter from 0.10 to 0.50 Hz, which corresponds to 6 to 30 breaths per minute and covers the full physiological range for sleeping adults. The dominant frequency within that band is extracted via an 8192-point zero-padded FFT, giving a frequency resolution of 0.0024 Hz, which is approximately 0.06 BPM. In a simulated bed the rate is within 1 BPM in 58 to 90 percent of the windows, depending on how well the receiver reports its gain (ADR-015). Real-world accuracy depends on signal quality, mattress thickness, and sleeping position, and has not yet been measured on real overnight data. Movement power is extracted from the same signal using a complementary high-pass filter above 0.50 Hz.

## Sleep staging

The sleep stage classifier produces three classes: wake, deep sleep, and a combined light and REM class. N1 and N2 are not distinguished because the respiratory and motion differences between them are not detectable from radio or acoustic signals without EEG; any system claiming to separate N1 from N2 using WiFi CSI alone is overclaiming. Wake is detected by movement power above threshold in the CSI signal, either as a clear burst or as restlessness that lasts several minutes, or by the radar seeing an empty bed. Sleep onset is the first sleep that lasts five minutes. Deep sleep is characterised by sustained low movement, slow and regular breathing in the 10 to 15 BPM range, and long uninterrupted windows. REM is estimated probabilistically within the light and REM class via breathing irregularity and snoring detection, and is stored as a flag rather than a separate stage. Expected accuracy is around 88 percent for wake, 75 percent for deep sleep, and 65 percent for the combined light and REM class, for an overall three-class accuracy of approximately 72 to 78 percent. These estimates come from the published literature on similar sensor configurations and should be treated as approximate until measured on real data. A Random Forest personalisation layer activates after 14 nights and is trained on heuristic labels, not EEG ground truth. A planned Phase 3 upgrade will pretrain on the MESA Sleep dataset (actigraphy plus PSG annotations) and fine-tune on personal data, which published work suggests improves three-class accuracy by 5 to 8 percentage points.

## Recovery score

The morning recovery score is a weighted composite across four components.

| Component | Weight | What it measures |
|-----------|--------|-----------------|
| Sleep architecture | 40% | Deep sleep proportion, REM estimate, total duration, and sleep efficiency |
| Continuity | 25% | Awakening count, sleep onset latency, and fragmentation |
| Breathing quality | 20% | Breathing regularity, snoring duration, and estimated apnea events |
| Environment | 15% | Peak CO2, VOC index, temperature deviation from optimal, and light intrusion |

The fixed weights reflect published sleep science on which factors most reliably predict next-day cognitive performance. Something that was not measured, for example breathing on a night when both nodes were offline, is left out and the remaining weights are scaled up. When less than half the weight was measured the night gets no score.

A plain-language explanation of each night names the factors that moved the score. Each factor's contribution is 100 x component weight x share within the component x (factor score - 0.75). For example, a CO2 factor score of 0.25 with a 40% share of the environment component contributes 100 x 0.15 x 0.40 x (0.25 - 0.75) = -3 points.

After 14 nights with logs, the insights view compares evening habits and bedroom conditions with the nights that followed, and reports how closely the score tracks the morning ratings. These are correlations for one person, not causes. Learning the score weights from the morning ratings is planned but not implemented; the weights are fixed.

## Known limitations

- Concrete walls between the ESP32 nodes and the bed will substantially degrade CSI signal quality; both nodes must be in the same room as the sleep area.
- Heart rate variability cannot be derived from CSI at the accuracy needed for HRV analysis; the system does not attempt HRV measurement.
- No SpO2 measurement is included; oxygen saturation monitoring requires a contact sensor.
- Sleep staging accuracy is limited by the absence of EEG ground truth; the three-class classifier is trained on heuristic labels, not PSG-validated annotations.
- Heart rate from CSI is trend-level only and is not reported as a precise per-beat measurement.
- The Pi's single radio chip cannot simultaneously run as an AP (for the ESP32 nodes) and a station client; internet access requires eth0.
- Two people in the bed cannot be told apart; expect no useful breathing rate from CSI then.
- The staging personalisation layer needs 14 nights before it activates. It learns from the heuristic's own labels, so it smooths them but cannot correct a systematic error.
- The SGP40 VOC sensor requires approximately 24 hours of burn-in before its readings are reliable.

## Status

The software pipeline is complete and tested against simulated data. Hardware assembly and first real-world data collection have not yet started. All tests pass with simulated sensor data. No real sleep data has been collected, so staging thresholds and accuracy figures are untested on a real person.

## Acknowledgements

Sleep staging transfer learning uses the MESA Sleep dataset from the National Sleep Research Resource. Required acknowledgement: "NSRR R24 HL114473: NHLBI National Sleep Research Resource."
