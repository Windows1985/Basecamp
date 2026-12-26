"""Where every part and component sits in the finished device. Used by validate.py and render.py.

The lids are taken without their grip ribs, which are meant to be squeezed."""
import cadquery as cq

import enclosure as e
import parts


def move(solids, *steps):
    """Apply ("r", axis end, angle) and ("t", offset) steps to every solid of a component."""
    moved = {}
    for name, solid in solids.items():
        for kind, vector, *angle in steps:
            solid = (solid.translate(vector) if kind == "t"
                     else solid.rotate((0, 0, 0), vector, *angle))
        moved[name] = solid
    return moved


def on_box(solids):
    return {name: e.on_box(solid) for name, solid in solids.items()}


def pi_steps():
    # Pi x (from the SD end) -> box y; Pi y (from the USB-C edge) -> box -x
    return [("r", (0, 0, 1), 90), ("t", (e.PI_X1, e.PI_Y0, e.PI_Z))]


def screws(diameter=5.4, height=2.0, length=6.0, shaft=2.5):
    """Head on top of z = 0."""
    return {"metal": cq.Workplane("XY").circle(diameter / 2).extrude(height)
            .union(cq.Workplane("XY").circle(shaft / 2 - 0.25).extrude(-length))}


def main_box():
    """(name, group, solids): group "body" stays put, group "cover" lifts off with the cover."""
    items = [("box_body", "body", {"body": e.box_body()}),
             ("raspberry_pi", "body", move(parts.raspberry_pi(), *pi_steps())),
             ("radar", "body", move(parts.radar(),
                                    ("t", (e.RADAR_X, e.WALL + e.RADAR_GAP, e.WALL)))),
             ("clock", "body", move(parts.qt_board(back=4.7),
                                    ("t", (e.CLOCK_X, e.CLOCK_Y, e.WALL))))]
    for i, (along, across) in enumerate(parts.PI_HOLES):
        x, y = e.pi_xy(along, across)
        items.append((f"pi_screw_{i}", "body",
                      move(screws(5.0), ("t", (x, y, e.PI_Z + parts.PI_T)))))
    head = -(e.MAGNET_H - e.MAGNET_POCKET) - 0.05
    for i, (x, y) in enumerate(e.CORNERS):
        spot = ("t", (x, y / e.COS, 0))
        magnet = (cq.Workplane("XY").circle(e.MAGNET_D / 2).extrude(-e.MAGNET_H)
                  .translate((0, 0, e.MAGNET_POCKET)))
        items.append((f"magnet_{i}", "cover", on_box(move({"metal": magnet}, spot))))
        steel = screws(6.0, e.SCREW_HEAD, 8, 3.0)
        items.append((f"steel_screw_{i}", "body",
                      on_box(move(steel, ("t", (0, 0, head - e.SCREW_HEAD)), spot))))

    items.append(("box_cover", "cover", {"cover": e.on_box(e.box_cover())}))
    items.append(("screen", "cover", on_box(move(
        parts.screen(), ("t", (0, e.SCREEN_S, e.SCREEN_POCKET[2]))))))
    items.append(("microphone", "cover", on_box(move(
        parts.microphone(), ("t", (0, e.MIC_S, -e.MIC_PAD))))))
    items.append(("led", "cover", on_box(move(parts.led(), ("t", (0, e.LED_S, -0.02))))))
    back = e.SCREEN_POCKET[2] - parts.GLASS_T - parts.PCB
    for i, (side, s) in enumerate((side, s) for side in (-1, 1) for s in e.CLIP_S):
        clip = e.screen_clip().rotate((0, 0, 0), (0, 0, 1), 0 if side > 0 else 180)
        x = side * (e.CLIP_X - e.CLIP_CENTER)
        level = min(back, -e.CLIP_HEEL)
        items.append((f"screen_clip_{i}", "cover", on_box(
            {"clip": clip.translate((x, s, level - e.CLIP[2]))})))
        items.append((f"clip_screw_{i}", "cover", on_box(move(
            screws(5.0), ("r", (1, 0, 0), 180),
            ("t", (side * e.CLIP_X, s, level - e.CLIP[2]))))))
    return items


def sensor_pod():
    boards = {name: (x, height, chip) for name, x, height, chip in e.POD_BOARDS}
    items = [("pod_base", "body", {"body": e.pod_base()})]
    for name, (x, height, chip) in boards.items():
        items.append((name, "body", move(parts.qt_board(height, chip), ("t", (x, 0, 0)))))
    lid = e.pod_lid(grip=False).translate((0, 0, e.POD_IN[2]))
    items.append(("pod_lid", "cover", {"cover": lid}))
    return items


def node(width=25.4, length=63.0, pins=True):
    size_x, size_y, size_z = e.NODE_IN
    board = move(parts.esp32_devkit(width, length, pins),
                 ("t", (size_x / 2, -size_y / 2 + 1.3, e.NODE_BOARD_Z)))
    return [("node_base", "body", {"body": e.node_base()}), ("esp32", "body", board),
            ("node_lid", "cover", {"cover": e.node_lid(grip=False).translate((0, 0, size_z))})]
