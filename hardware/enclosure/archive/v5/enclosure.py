"""
Basecamp enclosure v5: parametric CAD for FDM printing (ADR-016).

    pip install cadquery
    python enclosure.py            # writes print/*.stl and step/*.step
    python validate.py             # fit and printability checks; run after every change

Parts
    box_body, box_cover   main box: Pi, clock and radar below; screen, microphone and LED above
    screen_clip (x4)      hold the screen in the cover
    pod_base, pod_lid     sensor pod: temperature, CO2, VOC and light, away from the Pi's heat
    node_base, node_lid   case for one ESP32 node (print two)

Axes: x = width, y = 0 at the front (towards the bed) to the rear, z up. The cover is modelled
flat in its own frame: x, s = up the slope, n = outwards, with n = 0 on its underside.
"""
import math
import pathlib

import cadquery as cq

import parts
from parts import box

HERE = pathlib.Path(__file__).resolve().parent

WALL = 3.0
FIT = 0.3                      # gap between printed parts
PILOT_M25, PILOT_M3 = 2.1, 2.6  # self-tapping holes

# ── Main box ──────────────────────────────────────────────────────────────────
W = 85.0
SLOPE = 30.0                   # cover angle: reads well for someone sitting on the bed
FRONT_H = 28.0                 # height of the front wall
R = 7.0

FRONT_ROOM = 20.0              # radar, and a finger for the SD card
STANDOFF = 5.0
PI_X1 = W / 2 - WALL - 2.9     # USB-C edge of the Pi; the audio socket sticks out 2.6 mm
PI_Y0 = WALL + FRONT_ROOM      # SD end
PI_Z = WALL + STANDOFF
D = PI_Y0 + parts.PI_L + WALL  # the ports end flush with the rear wall

SIN, COS = math.sin(math.radians(SLOPE)), math.cos(math.radians(SLOPE))
REAR_H = FRONT_H + D * math.tan(math.radians(SLOPE))
COVER_L = D / COS
COVER_T = 3.0
IN_X = W / 2 - WALL

RADAR_X = -21.0
# 24 GHz: half a wavelength of air between antenna and cover (12.4 mm / 2) keeps the echo of
# the front wall from cancelling the signal.
RADAR_GAP = 6.2

CLOCK_X, CLOCK_Y = -32.0, 62.0
CABLE_X, CABLE_W = -24.5, 7.0  # sensor cable, through a notch under the cover

# Magnets sit in the cover and pull on steel M3 screws, so there is no polarity to get wrong.
MAGNET_D, MAGNET_H, MAGNET_POCKET = 6.0, 3.0, 2.2
CORNERS = [(side * (W / 2 - 7.5), y) for y in (7.5, 103.5) for side in (-1, 1)]
POST = 9.0
SCREW_HEAD = 2.2

# On the cover, in (x, s)
SCREEN_S = 57.5                # centre of the picture
SCREEN_POCKET = (51.0, 91.0, 1.6)   # 5 mm longer than the module: slide until centred
WINDOW = (45.6, 60.0)
CLIP_X, CLIP_S = 30.5, (32.0, 83.0)
CLIP_BOSS, CLIP_HEEL = 3.4, 4.0
CLIP = (15.0, 8.0, 2.5)
LED_S = 8.3
MIC_S = 114.9                  # sound port
MIC_PAD = 3.0


def cover_frame():
    """Location of the cover's (x, s, n) frame in the box."""
    return cq.Location(cq.Plane(origin=(0, 0, FRONT_H), xDir=(1, 0, 0), normal=(0, -SIN, COS)))


def on_box(workplane):
    return workplane.newObject([workplane.val().moved(cover_frame())])


def on_cover(workplane):
    return workplane.newObject([workplane.val().moved(cover_frame().inverse)])


def cyl(x, y, z0, z1, d, d1=None):
    solid = cq.Workplane("XY").center(x, y).circle(d / 2)
    if d1 is None:
        return solid.extrude(z1 - z0).translate((0, 0, z0))
    return (solid.workplane(offset=z1 - z0).circle(d1 / 2).loft(combine=True)
            .translate((0, 0, z0)))


def footprint(inset=0.0, height=200.0):
    return (box(-W / 2 + inset, W / 2 - inset, inset, D - inset, 0, height)
            .edges("|Z").fillet(R - inset))


def below_cover(offset=0.0):
    """Everything under the cover's underside, lowered by offset along its normal."""
    return on_box(box(-W, W, -100, 300, -300, -offset))


def pi_xy(along, across):
    """Position on the Pi (from its SD end, from its USB-C edge) in box coordinates."""
    return PI_X1 - across, PI_Y0 + along


def box_body():
    body = footprint().faces("<Z").edges().chamfer(1.0)
    body = body.cut(footprint(WALL).translate((0, 0, WALL)))

    for x, y in CORNERS:       # corner posts; the rear ones float above the Pi, on a 45° wedge
        sx = 1 if x > 0 else -1
        x0, x1 = sorted((x - sx * POST / 2, sx * (W / 2 - 1)))
        y0, y1 = (1, y + POST / 2) if y < D / 2 else (y - POST / 2, D - 1)
        post = box(x0, x1, y0, y1, 1, 200)
        if y > D / 2:
            z = 62.0
            wedge = (cq.Workplane("YZ")
                     .polyline([(y0, z + (y1 - y0)), (y1, z), (y1, 200), (y0, 200)]).close()
                     .extrude(x1 - x0).translate((x0, 0, 0)))
            post = post.intersect(wedge)
        body = body.union(post.intersect(footprint()))

    # Pi standoffs
    for along, across in parts.PI_HOLES:
        x, y = pi_xy(along, across)
        body = body.union(cyl(x, y, WALL - 0.5, PI_Z, 6.5))

    # Radar: slides down between two grooved posts
    y = WALL + RADAR_GAP
    for side in (-1, 1):
        edge = RADAR_X + side * (parts.RADAR_W / 2 + 0.2)
        x0, x1 = sorted((edge - side * 1.2, edge + side * 2.6))
        g0, g1 = sorted((edge - side * 2, edge))
        rail = box(x0, x1, y - 2.0, y + 1.9 + 2.0, 1, WALL + 19)
        body = body.union(rail.cut(box(g0, g1, y - 0.05, y + 1.85, WALL, 50)))

    # Clock: stands on its long edge in a groove
    rib = box(-2.0, parts.PCB + 2.2, -7, 7, 1, WALL + 3.6)
    rib = rib.cut(box(-0.1, parts.PCB + 0.2, -8, 8, WALL, 20))
    body = body.union(rib.translate((CLOCK_X, CLOCK_Y, 0)))

    body = body.intersect(below_cover())

    # Openings in the rear wall: one per connector, so nothing has to bridge far
    for across, half, top in ((9, 8.0, 17.2), (27, 8.0, 17.2), (45.75, 8.5, 15.0)):
        x, _ = pi_xy(0, across)
        z = PI_Z + parts.PI_T
        body = body.cut(box(x - half, x + half, D - WALL - 1, D + 1, z - 1.2, z + top))
    # USB-C: the plug's grip goes into the wall
    x, y = pi_xy(11.2, 0)
    z = PI_Z + parts.PI_T + 1.6
    body = body.cut(box(W / 2 - WALL - 1, W / 2 + 1, y - 6.7, y + 6.7, z - 4, z + 4)
                    .edges("|X").fillet(1.0))
    # Air: in through the floor, up past the Pi, out at the top of the rear wall
    for i in range(7):
        x = -10.5 + 6.3 * i
        body = body.cut(box(x - 1.6, x + 1.6, 33, 78, -1, WALL + 1))
    for i in range(9):
        x = -14 + 5.5 * i
        if x < 27:
            body = body.cut(box(x - 1.5, x + 1.5, D - WALL - 1, D + 1, 38, 80))
    # Sensor cable: laid in from above, no plug to thread
    body = body.cut(box(CABLE_X - CABLE_W / 2, CABLE_X + CABLE_W / 2, D - WALL - 1, D + 1,
                        REAR_H - 10, REAR_H + 5))

    for along, across in parts.PI_HOLES:
        x, y = pi_xy(along, across)
        body = body.cut(cyl(x, y, 1.0, PI_Z + 1, PILOT_M25))

    # Room for the steel screws under the magnets
    drop = COVER_T - (COVER_T - MAGNET_POCKET) - MAGNET_H     # magnet stands proud by -drop
    clear = SCREW_HEAD - drop + 0.2
    for x, y in CORNERS:
        s = y / COS
        body = body.cut(on_box(cyl(x, s, -clear, 5, 8.0)))
        body = body.cut(on_box(cyl(x, s, -clear - 9, 0, PILOT_M3)))
    # A fingertip fits under the edge of the cover
    body = body.cut(on_box(cyl(W / 2 + 6, COVER_L / 2, -2.5, 1, 20)))
    body = body.cut(on_box(cyl(-W / 2 - 6, COVER_L / 2, -2.5, 1, 20)))
    return body


def box_cover():
    """In its own flat frame."""
    outline = on_cover(footprint().translate((0, 0, -50)))
    plate = box(-W, W, -20, COVER_L + 20, 0, COVER_T).intersect(outline)
    plate = plate.faces(">Z").edges().chamfer(0.8)

    # Tabs that keep the cover from sliding; bounded by the body's vertical inner faces
    inside = on_cover(footprint(WALL + FIT).translate((0, 0, -50)))
    tabs = (box(-5, 24, 0, 6, -3, 0.5)
            .union(box(-IN_X, -IN_X + 2, 18, 27, -3, 0.5))
            .union(box(IN_X - 2, IN_X, 18, 27, -3, 0.5))
            .union(box(-IN_X, -IN_X + 2, 92, 104, -3, 0.5))
            .union(box(IN_X - 2, IN_X, 92, 104, -3, 0.5)))
    tabs = tabs.intersect(inside).cut(box(-9, 28, 5.2, 9, -4, 0))
    cover = plate.union(tabs)

    w, length, depth = SCREEN_POCKET
    cover = cover.cut(box(-w / 2, w / 2, SCREEN_S - length / 2, SCREEN_S + length / 2, -1, depth))
    window = (cq.Workplane("XY").workplane(offset=depth).center(0, SCREEN_S).rect(*WINDOW)
              .workplane(offset=COVER_T - depth + 0.01)
              .rect(WINDOW[0] + 2.8, WINDOW[1] + 2.8).loft(combine=True))
    cover = cover.cut(window).cut(box(-WINDOW[0] / 2, WINDOW[0] / 2, SCREEN_S - WINDOW[1] / 2,
                                      SCREEN_S + WINDOW[1] / 2, 0, depth + 0.01))
    for side in (-1, 1):
        for s in CLIP_S:
            cover = cover.union(cyl(side * CLIP_X, s, -CLIP_BOSS, 0.5, 6.5))
            heel = side * (CLIP_X + 5.4)
            cover = cover.union(box(heel - 1, heel + 1, s - 4, s + 4, -CLIP_HEEL, 0.5))
            cover = cover.cut(cyl(side * CLIP_X, s, -CLIP_BOSS - 1, 2.0, PILOT_M25))

    # Microphone: flat pad, a horn to the sound port
    hole_s = MIC_S + parts.MIC_HOLES_Y - parts.MIC_PORT[1]
    cover = cover.union(box(-9.5, 9.5, MIC_S - 2.4, MIC_S + 7, -MIC_PAD, 0.5))
    cover = cover.cut(cyl(0, MIC_S, -MIC_PAD - 0.01, COVER_T + 0.01, 2.0, 5.0))
    for x in parts.MIC_HOLES_X:
        cover = cover.cut(cyl(x - parts.MIC_PORT[0], hole_s, -MIC_PAD - 1, 2.0, PILOT_M25))

    cover = cover.cut(cyl(0, LED_S, -5, 10, 5.2))
    for x, y in CORNERS:
        cover = cover.cut(cyl(x, y / COS, -1, MAGNET_POCKET, MAGNET_D + 0.2))
    return cover


def screen_clip():
    """Lever: the outer end rests on the cover's heel, the inner end holds the screen's board."""
    length, width, thick = CLIP
    clip = box(-length / 2, length / 2, -width / 2, width / 2, 0, thick).edges("|Z").fillet(1.5)
    return clip.cut(cyl(CLIP_CENTER, 0, -1, thick + 1, 2.9))


CLIP_CENTER = 0.8              # screw position along the clip, towards the heel


# ── Sensor pod ────────────────────────────────────────────────────────────────
# Boards stand on edge in combs, 1.9 mm slots for 1.6 mm boards. x of each board's chip side:
POD_WALL = 2.0
POD_IN = (45.0, 48.0, 27.0)    # inner size
SLOT = 1.9
POD_BOARDS = [("bh1750", 5.0, parts.QT_H, (4, 4, 1.5)),
              ("sht4x", 14.0, parts.QT_H, (3, 3, 1.5)),
              ("sgp40", 23.0, parts.QT_H, (3, 3, 1.5)),
              ("scd4x", 36.0, parts.SCD_H, (10.1, 10.1, 6.5))]
COMB_Y = 7.0                   # half length: leaves the plugs at both ends free


def comb(x, z0, z1):
    ribs = box(x - 1.6, x + SLOT + 1.45, -COMB_Y, COMB_Y, z0, z1)
    return ribs.cut(box(x - 0.15, x + SLOT - 0.15, -COMB_Y - 1, COMB_Y + 1, z0 - 1, z1 + 1))


def pod_shell(size, wall, radius):
    x, y, z = size
    outer = box(-wall, x + wall, -y / 2 - wall, y / 2 + wall, -wall, z).edges("|Z").fillet(radius)
    outer = outer.faces("<Z").edges().chamfer(0.8)
    return outer.cut(box(0, x, -y / 2, y / 2, 0, z + 1).edges("|Z").fillet(max(radius - wall, 0.6)))


def friction_lid(size, wall, radius, grip=True):
    """Lid at z = 0 .. 2 with a skirt; small ribs on the skirt grip the walls."""
    x, y, _ = size
    lid = (box(-wall, x + wall, -y / 2 - wall, y / 2 + wall, 0, 2.0).edges("|Z").fillet(radius)
           .faces(">Z").edges().chamfer(0.8))
    gap = 0.2
    skirt = (box(gap, x - gap, -y / 2 + gap, y / 2 - gap, -4, 0.2).edges("|Z").fillet(radius - wall)
             .cut(box(gap + 1.4, x - gap - 1.4, -y / 2 + gap + 1.4, y / 2 - gap - 1.4, -5, 0)))
    lid = lid.union(skirt)
    for sx in (0.25, 0.75) if grip else ():
        for side in (-1, 1):
            rib = cq.Workplane("XY").center(x * sx, side * (y / 2 - gap + 0.02)).circle(0.32)
            lid = lid.union(rib.extrude(-3.4))
    return lid


def pod_base(with_comb=True):
    size_x, size_y, size_z = POD_IN
    base = pod_shell(POD_IN, POD_WALL, 5.0)
    if with_comb:
        for _, x, _, _ in POD_BOARDS:
            base = base.union(comb(x, -0.5, 2.5))
    # Slots on both long sides and in the floor: the air in the pod is the air in the room
    for i in range(7):
        x = 4.5 + 6.0 * i
        for y in (-size_y / 2 - POD_WALL, size_y / 2):
            base = base.cut(box(x - 1.5, x + 1.5, y - 1, y + POD_WALL + 1, 4, 19.5))
    for x in (9.8, 18.8, 28.5):
        for y0, y1 in ((-20, -9), (-6, 6), (9, 20)):
            base = base.cut(box(x - 1.2, x + 1.2, y0, y1, -POD_WALL - 1, 1))
    base = base.cut(box(-POD_WALL - 1, 1, -8, 8, 3, 15))             # light sensor's window
    # Cable
    return base.cut(box(size_x - 1, size_x + POD_WALL + 1, -4, 4, size_z - 7.5, size_z + 1))


def pod_lid(with_comb=True, grip=True):
    """z = 0 on top of the walls."""
    size_x, _, size_z = POD_IN
    lid = friction_lid(POD_IN, POD_WALL, 5.0, grip)
    if with_comb:
        for _, x, height, _ in POD_BOARDS:
            lid = lid.union(comb(x, height + 0.4 - 2.2 - size_z, 0.2))
    lid = lid.cut(box(size_x - 3, size_x + 0.5, -4, 4, -5, 0))
    for x in (9.8, 18.8, 28.5):
        for y0, y1 in ((-20, -9), (-6, 6), (9, 20)):
            lid = lid.cut(box(x - 1.2, x + 1.2, y0, y1, -1, 5))
    return lid


# ── ESP32 node case ───────────────────────────────────────────────────────────
NODE_WALL = 2.0
NODE_IN = (29.0, 71.0, 20.0)   # boards are 25.4 to 28 mm wide and up to 69 mm long
NODE_BOARD_Z = 10.0            # room for soldered header pins


def node_base():
    size_x, size_y, size_z = NODE_IN
    base = pod_shell(NODE_IN, NODE_WALL, 4.0)
    y0 = -size_y / 2
    cx = size_x / 2
    # The board rests on a spine between its two pin rows
    base = base.union(box(cx - 9.5, cx + 9.5, y0 + 9, y0 + 50, -0.5, NODE_BOARD_Z)
                      .cut(box(cx - 7.5, cx + 7.5, y0 + 11, y0 + 48, 0, 30)))
    z = NODE_BOARD_Z + parts.PCB
    base = base.cut(box(cx - 12.2, cx + 12.2, y0 - NODE_WALL - 1, y0 + 1, z - 2.2, z + 5.2))
    for i in range(4):
        y = y0 + 14 + 6 * i
        for x in (-NODE_WALL, size_x):
            base = base.cut(box(x - 1, x + NODE_WALL + 1, y - 1.5, y + 1.5, 3, 14))
    return base


def node_lid(grip=True):
    size_x, size_y, size_z = NODE_IN
    lid = friction_lid(NODE_IN, NODE_WALL, 4.0, grip)
    y0, cx = -size_y / 2, size_x / 2
    # Presses on the radio module's shield, with a strip of foam tape in between
    shield = NODE_BOARD_Z + parts.PCB + 3.3
    lid = lid.union(box(cx - 6, cx + 6, y0 + 46, y0 + 49, shield + 1.0 - size_z, 0.2))
    # Arrow on the outside: this end carries the antenna
    arrow = (cq.Workplane("XY").workplane(offset=1.4)
             .polyline([(cx - 6, y0 + 52), (cx + 6, y0 + 52), (cx, y0 + 62)]).close().extrude(2))
    return lid.cut(arrow)


# ── Output ────────────────────────────────────────────────────────────────────

def printable():
    """name -> (solid as it lies on the print bed, how many to print)"""
    flip = ((0, 0, 0), (1, 0, 0), 180)
    result = {
        "box_body": (box_body(), 1),
        "box_cover": (box_cover().rotate(*flip), 1),
        "screen_clip": (screen_clip(), 4),
        "pod_base": (pod_base(), 1),
        "pod_lid": (pod_lid().rotate(*flip), 1),
        "pod_base_plain": (pod_base(with_comb=False), 0),
        "pod_lid_plain": (pod_lid(with_comb=False).rotate(*flip), 0),
        "node_base": (node_base(), 2),
        "node_lid": (node_lid().rotate(*flip), 2),
    }
    on_bed = {}
    for name, (solid, count) in result.items():
        bounds = solid.val().BoundingBox()
        on_bed[name] = (solid.translate((-bounds.center.x, -bounds.center.y, -bounds.zmin)), count)
    return on_bed


def main():
    for folder in ("print", "step"):
        (HERE / folder).mkdir(exist_ok=True)
    for name, (solid, count) in printable().items():
        cq.exporters.export(solid, str(HERE / "print" / f"{name}.stl"),
                            tolerance=0.05, angularTolerance=0.2)
        cq.exporters.export(solid, str(HERE / "step" / f"{name}.step"))
        size = solid.val().BoundingBox()
        print(f"{name:15} x{count}  {size.xlen:5.1f} x {size.ylen:5.1f} x {size.zlen:5.1f} mm  "
              f"{solid.val().Volume() / 1000:5.1f} cm3")


if __name__ == "__main__":
    main()
