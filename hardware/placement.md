# Placement

Where the parts stand decides more about the data than which parts they are. It takes ten minutes
with a tape measure.

## The rule

**You lie between the bedside unit and both nodes.** The nodes measure the radio path to the Pi, so
breathing shows only on a path that crosses your chest. A node next to the Pi, on the same side of
the bed, measures the air between the two.

```
        head end
   ┌──────────────────┐
 U │ ··················│·· 1     U = bedside unit, on the left table
   │     you ·         │         1 = node 1, right side at chest height
   │         ·         │         2 = node 2, right side at hip height
   │           ·       │
   │             ······│·· 2     the dotted lines are the two radio paths
   │                  │
   └──────────────────┘
        foot end
```

If your table is on the right, mirror everything.

## Each part

| Part | Where | Why |
|---|---|---|
| **Bedside unit** | On the table, 30–80 cm from your chest, front edge toward the bed, nothing in front of it | The radar and the microphone look out of the front |
| **Node 1** | Far side of the bed, level with your chest, at mattress height up to 20 cm above it | Its path crosses the chest |
| **Node 2** | Far side, 50–70 cm further down, same height | A second path: when you turn over, at least one is usually still good |
| **Sensor puck** | On the table or a shelf at bed height, 40 cm or more from the unit, not in your breath, not beside a window, heater or purifier | It should feel the air of the room, not the warmth of the Pi |

- Stand the nodes upright with the antenna end (the end without USB sockets) up. Stick them to the
  bed frame, a chair or the wall with the VHB pads.
- Keep metal out of the paths: bed frames, a radiator, a laptop, a mirror. A slatted wooden frame and
  the mattress foam do not matter; a mattress with springs does if it is in the way, which is why the
  nodes sit above its edge.
- Cables may cross behind the bed, not between the parts.
- **Then leave everything where it is.** The personal thresholds learn your room over 7 nights. After
  moving a part by more than a hand's width, the next few nights compare badly with the ones before.

## Worked example

A bed 1.1 m wide with the left table 10 cm away, sleeping in the middle:

- Unit to chest: 10 cm + half of 1.1 m = **65 cm**. The radar's reach is several metres, so it is close.
- Node 1 on the right edge, level with the chest: the path is 1.2 m long and crosses the chest halfway.
- Node 2 60 cm lower: √(1.2² + 0.6²) = **1.34 m**. Halfway along, it passes 30 cm below node 1's
  path, so over the belly, where breathing moves the body most when you lie on your back.

## Check

1. Open `http://<pi>:5000/health` a minute after powering everything. Both nodes should show about
   100/s and a signal stronger than -70 dBm.
2. Lie down as you sleep and have somebody run `venv/bin/python3 server/selftest.py radar` on the Pi:
   it should say `sees somebody at 65 cm` or so. Leave the room and run it again: `sees nobody`. If it
   still sees somebody, that is a fan, a curtain or the bed's other side: turn the unit a little.

If the morning log warns that many CSI windows had a low confidence, move the nodes by 10 cm and
compare the next night.

## Two people in the bed

The nodes cannot tell two people apart. Expect no useful breathing rate from CSI; presence, sound and
the room sensors still work.

## Other rooms

The Pi brings its own network on a fixed channel, so nothing needs setting up elsewhere. Measure the
distances once and use the same ones in the next room, then the numbers stay comparable.
