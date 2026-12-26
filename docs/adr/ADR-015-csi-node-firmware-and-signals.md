# ADR-015: Own CSI node firmware, and signals that survive the receiver gain

## Context
ESP32-CSI-Tool, chosen in ADR-009, prints CSI to the serial port. The Pi expected UDP packets, and
settings per node in flash. Nothing connected the two, so no node could have worked.

Checking the Pi's side against Espressif's documentation and against public recordings from real
ESP32-S3 boards (the [ESPectre](https://github.com/francescopace/espectre) data set: 27 recordings,
three boards, empty rooms, a still person, a moving person) showed two more problems:

- **Wrong subcarriers.** The ESP32 stores subcarriers as 0..31, -32..-1, so the empty guard band is
  in the *middle* of the buffer. The Pi read the first 56 of 64 values. That included 8 empty ones
  and left out 8 good ones.
- **The gain drowned the breath.** The receiver changes its gain from packet to packet. In the
  recordings the raw amplitude varies by 4-36 % for that reason. The Pi tracked the variance of the
  raw amplitude, which follows the gain squared.

## Decision
1. **Own firmware**, `firmware/csi_node/`: about 250 lines on ESP-IDF 5.4. It joins the Pi's access
   point, pings it at 100 Hz and sends each CSI frame as one binary UDP packet with node ID, sequence
   number, signal strength and receiver gain. Prebuilt images are in the repository, so flashing
   needs no toolchain. A test compiles the packet header and checks it against the Python parser.
2. **Four signals per packet** instead of the variance: `level` (amplitude minus reported gain) and
   `shape1..3` (the slowest cosine components of the amplitude relative to its mean). Shape needs no
   gain at all. They are stored at 20 Hz in the new table `csi_signals`. For each 30 s window
   `pipeline/csi.py` uses whichever shows breathing more clearly.
3. **Movement from shape**, not from the variance.

## Evidence

Share of 30 s windows with the breathing rate within 1 BPM. Simulated geometry (access point and
node on opposite sides of a 1.1 m bed, 12 reflectors, 50 windows):

| | exact gain | reported gain off by 0.3 dB |
|---|---|---|
| variance (before) | 20-30 % | 20-28 % |
| level | 80-90 % | 58-66 % |

Movement measure on the recordings, one value per 30 s window:

| | empty or still person | moving person |
|---|---|---|
| variance (before) | 0.03-0.69 | 0.34-2.5: overlaps |
| shape | 0.02-0.12 | 0.22-0.70: no overlap |

The recordings have no reference for breathing. In one of a still person, five of six windows gave
14.4-15.1 BPM where the old signal gave anything from 7 to 19.

## Consequences
- Expect fewer usable breathing windows than earlier documents implied. In the recordings only part
  of the windows of a still person are clear. Those were made in ordinary rooms; the bed layout in
  `hardware/placement.md` puts the sleeper right in the path, which should help.
- `level` relies on two undocumented bytes for the gain. If they are wrong, `shape` takes over.
- The old table `csi_variance` stays in existing databases but nothing reads it.
- `MOVEMENT_SCALE` maps the new measure onto the old thresholds; both are replaced by personal
  calibration after 7 nights.
