# Setting up the CSI nodes

Two ESP32-S3 boards measure the WiFi channel across the bed. Setting up both takes about
10 minutes. The firmware is prebuilt, so you need only Python and a USB-C **data** cable.

## 1. Install the flashing tools

On your computer, in a copy of this repository:

```bash
pip install esptool esp-idf-nvs-partition-gen
```

## 2. Flash each board

Set up the Pi first (`sudo bash pi_setup.sh`); it generates the network password. Read it on the
Pi with `grep AP_PASSWORD basecamp.env`.

```bash
python firmware/flash.py --port COM7 --node-id 1 --password THE_PASSWORD
```

Then connect the other board and use `--node-id 2`. Write the number on each case.

- **Port:** `COM7` on Windows (Device Manager → Ports), `/dev/ttyUSB0` or `/dev/ttyACM0` on Linux,
  `/dev/cu.usbserial-*` or `/dev/cu.usbmodem*` on a Mac. Either USB socket on the board works.
- **On the Pi itself** you can leave out `--password`; it is read from `basecamp.env`.
- **"Failed to connect":** hold **BOOT**, press **RESET**, let go of **BOOT**, run it again.
- **New password later:** add `--settings-only`, which leaves the firmware alone.

## 3. Check

Put both nodes in place (`hardware/placement.md`), power them, and open
`http://<pi>:5000/health` after a minute. The `csi` line should read like this:

```
node_1: 100/s -48 dBm, node_2: 99/s -55 dBm
```

| You see | Meaning | Do |
|---|---|---|
| about 100/s for both | working | nothing |
| 80/s or less, or "lost" | weak or crowded radio link | move the node, or try another `AP_CHANNEL` (1, 6, 11) in `pi_setup.sh` |
| signal weaker than -70 dBm | something metal in between | move the node |
| one node missing | no power, wrong password, or both have the same ID | see its log below |
| `no CSI packets` | the access point is not up | on the Pi: `systemctl status hostapd` |

**A node's own log:** connect it by USB and run `python -m serial.tools.miniterm PORT 115200`.

```
csi_node: Basecamp CSI node 1: network Basecamp-Node, sending to 192.168.4.1:5500
csi_node: connected as 192.168.4.12
csi_node: 100 frames/s, signal -48 dBm
```

`not connected (reason 15)` or `(reason 204)` means a wrong password, `(reason 201)` that the
network is not in the air.

---

## How it works

Each node pings the Pi 100 times a second. Every answer crosses the bed, and the ESP32 measures how
the channel changed it: amplitude and phase on 52 subcarriers. The node sends each measurement to
the Pi in a 144-byte datagram (`csi_node/main/packet.h`). It reconnects by itself and restarts when
nothing got through for two minutes.

`server/csi_ingest.py` turns each packet into four numbers that do not depend on the receiver's gain
(`pipeline/csi_signal.py`). In the morning `pipeline/csi.py` finds breathing and movement in them.

**What has been tested:** the firmware builds with ESP-IDF 5.4.2. In Espressif's emulator the image
starts and reads its settings, and the ping and sending code, with an emulated network card and
made-up CSI, delivered 99 packets a second into the Pi's database. The radio itself cannot be
emulated, so the first real node is the first test of the CSI capture, which follows Espressif's
`csi_recv_router` example.

## Changing the firmware

```bash
bash firmware/csi_node/build.sh      # uses ESP-IDF 5.4 if active, otherwise Docker
```

It refreshes `csi_node/prebuilt/`, which `flash.py` writes to the boards.
