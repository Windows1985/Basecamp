"""
Simplified solids of the bought components, for fit checks and pictures.

Every solid is the space a component takes up, a little generous rather than too small.
Dimensions: Raspberry Pi 4 from its mechanical drawing, STEMMA QT boards from Adafruit's
published CAD and board files, the rest from the makers' data sheets.
"""
import cadquery as cq

PCB = 1.6
JUMPER = 16.5          # pin header base (2.5) plus a female jumper housing (14)

PI_W, PI_L, PI_T = 56.0, 85.0, 1.4
PI_HOLES = [(3.5, 3.5), (3.5, 52.5), (61.5, 3.5), (61.5, 52.5)]   # (from SD end, from USB-C edge)

SCREEN_W, SCREEN_L = 50.0, 86.0
SCREEN_ACTIVE = (43.2, 57.6)
GLASS_L, GLASS_T = 69.2, 4.0

QT_L, QT_H = 25.4, 17.78           # SHT4x, SGP40, BH1750, DS3231
SCD_H = 22.86
QT_PLUG = 9.0                      # cable plug and bend beyond the end of a board

MIC_W, MIC_H = 16.51, 12.70        # ICS-43434; port and holes measured from its header edge
MIC_PORT, MIC_HOLES_Y, MIC_HOLES_X, MIC_HEADER_Y = (8.255, 7.1), 10.16, (2.54, 13.97), 2.54

RADAR_W, RADAR_H = 16.0, 22.0


def box(x0, x1, y0, y1, z0, z1):
    return cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


def raspberry_pi():
    """x along the board from the SD end, y from the USB-C edge, z = 0 at the underside."""
    top = PI_T
    pcb = box(0, PI_L, 0, PI_W, 0, top)
    for x, y in PI_HOLES:
        pcb = pcb.cut(cq.Workplane("XY").center(x, y).circle(1.35).extrude(top))
    metal = (box(66.5, 88.0, 9 - 7.5, 9 + 7.5, top, top + 16)
             .union(box(66.5, 88.0, 27 - 7.5, 27 + 7.5, top, top + 16))
             .union(box(66.0, 88.0, 45.75 - 8, 45.75 + 8, top, top + 13.6))
             .union(box(11.2 - 4.5, 11.2 + 4.5, -1.3, 6.2, top, top + 3.2))
             .union(box(26 - 3.5, 26 + 3.5, -1.3, 6.5, top, top + 3.0))
             .union(box(39.5 - 3.5, 39.5 + 3.5, -1.3, 6.5, top, top + 3.0))
             .union(box(54 - 3.5, 54 + 3.5, -2.6, 12, top, top + 6))
             .union(box(-2.6, 12, 22, 34, -1.9, 0)))
    heatsink = box(22, 37, 25, 40, top, top + 10)
    header = box(7.1, 57.9, 50.0, 55.0, top, top + JUMPER)
    solder = box(7.1, 57.9, 50.0, 55.0, -1.8, 0)
    return {"pcb": pcb, "metal": metal, "heatsink": heatsink, "header": header.union(solder)}


def screen():
    """MSP2807, 2.8 inch ILI9341. Centred, glass front at z = 0, back towards -z."""
    w, length = SCREEN_W / 2, SCREEN_L / 2
    back = -(GLASS_T + PCB)
    glass = box(-w, w, -GLASS_L / 2, GLASS_L / 2, -GLASS_T, 0)
    picture = box(-SCREEN_ACTIVE[0] / 2, SCREEN_ACTIVE[0] / 2,
                  -SCREEN_ACTIVE[1] / 2, SCREEN_ACTIVE[1] / 2, 0, 0.05)
    pcb = box(-w, w, -length, length, back, -GLASS_T)
    sd = box(-14, 14, -20, 8, back - 3, back)
    header = box(-18, 18, length - 4.5, length - 2, back - JUMPER, back)
    return {"pcb": pcb, "glass": glass, "picture": picture, "metal": sd, "header": header}


def qt_board(height=QT_H, chip=(6, 6, 2.5), back=0.0):
    """STEMMA QT board standing on its long edge: x = thickness (chips towards -x),
    y = length (centred), z = height."""
    length = QT_L / 2
    mid = height / 2
    pcb = box(0, PCB, -length, length, 0, height)
    plugs = (box(-3.2, 0, length - 5, length + QT_PLUG, mid - 3.2, mid + 3.2)
             .union(box(-3.2, 0, -length - QT_PLUG, -length + 5, mid - 3.2, mid + 3.2)))
    chips = box(-chip[2], 0, -chip[0] / 2, chip[0] / 2, mid - chip[1] / 2, mid + chip[1] / 2)
    if back:
        chips = chips.union(box(PCB, PCB + back, -9.5, 9.5, 3.9, 15.9))
    return {"pcb": pcb, "header": plugs, "metal": chips}


def microphone():
    """ICS-43434 board, port side at z = 0, sound port at the origin, header towards -y."""
    px, py = MIC_PORT
    pcb = box(-px, MIC_W - px, -py, MIC_H - py, -PCB, 0)
    for x in MIC_HOLES_X:
        hole = cq.Workplane("XY").center(x - px, MIC_HOLES_Y - py).circle(1.25)
        pcb = pcb.cut(hole.extrude(-PCB))
    y = MIC_HEADER_Y - py
    header = box(-7.6, 7.6, y - 1.27, y + 1.27, -PCB - JUMPER, -PCB)
    tails = box(-7.0, 7.0, y - 0.8, y + 0.8, 0, 1.6)
    return {"pcb": pcb, "header": header.union(tails)}


def radar():
    """HLK-LD2410C upright, antenna side at y = 0 facing -y, pins at the top pointing back."""
    pcb = box(-RADAR_W / 2, RADAR_W / 2, 0, PCB, 0, RADAR_H)
    parts = box(-5.5, 5.5, PCB, PCB + 2, 4, 18)
    header = box(-6.5, 6.5, PCB, PCB + JUMPER, RADAR_H - 2.6, RADAR_H)
    return {"pcb": pcb, "metal": parts, "header": header}


def led():
    """5 mm LED pointing up, flange at z = 0."""
    lens = cq.Workplane("XY").circle(2.5).extrude(5.5)
    flange = cq.Workplane("XY").circle(2.95).extrude(-1.2)
    leads = box(-2.6, 2.6, -0.5, 0.5, -12, -1.2)
    return {"glass": lens, "metal": flange.union(leads)}


def esp32_devkit(width=25.4, length=63.0, pins=True):
    """ESP32-S3-DevKitC-1: y from the USB end, z = 0 at the underside of the board."""
    w = width / 2
    pcb = box(-w, w, 0, length - 6, 0, PCB)
    usb = (box(-11, -2, -1.2, 6.5, PCB, PCB + 3.3).union(box(2, 11, -1.2, 6.5, PCB, PCB + 3.3)))
    module = box(-9, 9, length - 25.5, length, PCB, PCB + 3.3)
    solids = {"pcb": pcb, "metal": usb.union(module)}
    if pins:
        row = w - 1.27
        solids["header"] = (box(row - 1.27, row + 1.27, 1, length - 8, -8.6, 0)
                            .union(box(-row - 1.27, -row + 1.27, 1, length - 8, -8.6, 0)))
    return solids
