"""
Fit and printability checks for the enclosure. Exact solids, not meshes.

    pip install cadquery trimesh numpy
    python validate.py

Exits with 1 if anything fails. A missing library is an error, never a skipped check.
"""
import itertools
import math
import sys
from concurrent.futures import ProcessPoolExecutor

import cadquery as cq
import numpy as np
import trimesh

import assembly
import enclosure as e
import parts

PRINTED = {"box_body", "box_cover", "pod_base", "pod_lid", "node_base", "node_lid"}
BED = 180.0                    # smallest common printer
CONTACT = 0.5                  # mm3 of overlap that counts as touching


def is_printed(name):
    return name in PRINTED or name.startswith("screen_clip")


def overlap(a, b):
    """Volume two solids share, in mm3."""
    one, two = a.val().BoundingBox(), b.val().BoundingBox()
    if (one.xmin > two.xmax or two.xmin > one.xmax or one.ymin > two.ymax
            or two.ymin > one.ymax or one.zmin > two.zmax or two.zmin > one.zmax):
        return 0.0
    return sum(s.Volume() for s in a.intersect(b).solids().vals())


def clashes(items):
    """Every pair of different items that would have to share space."""
    found = []
    for (name_a, _, a), (name_b, _, b) in itertools.combinations(items, 2):
        if "screw" in name_a + name_b and (is_printed(name_a) or is_printed(name_b)):
            continue           # screws cut their thread into the plastic
        for (kind_a, solid_a), (kind_b, solid_b) in itertools.product(a.items(), b.items()):
            volume = overlap(solid_a, solid_b)
            if volume > CONTACT:
                found.append(f"{name_a}.{kind_a} and {name_b}.{kind_b} overlap by {volume:.1f} mm3")
    return found


def check_main_box():
    return clashes(assembly.main_box())


def check_pod():
    return clashes(assembly.sensor_pod())


def check_node():
    found = []
    for width, length, pins in ((25.4, 63, True), (28.0, 69, True), (25.4, 63, False)):
        found += [f"{width} mm board, pins {pins}: {c}"
                  for c in clashes(assembly.node(width, length, pins))]
    return found


def check_cover_opens():
    """The cover and all that hangs on it must lift straight off."""
    items = assembly.main_box()
    moving = [i for i in items if i[1] == "cover" and "magnet" not in i[0]]
    fixed = [i for i in items if i[1] == "body" and "screw" not in i[0]]
    found = []
    for lift in (2, 6, 12, 25, 45):
        for (name_a, _, a), (name_b, _, b) in itertools.product(moving, fixed):
            for solid_a, solid_b in itertools.product(a.values(), b.values()):
                volume = overlap(solid_a.translate((0, 0, lift)), solid_b)
                if volume > CONTACT:
                    found.append(f"lifted {lift} mm: {name_a} hits {name_b} ({volume:.1f} mm3)")
    return found


def check_pi_goes_in():
    """Tilted, connectors first, slid out of the rear openings, then lowered."""
    body = e.box_body()
    pi = parts.raspberry_pi()
    solid = pi["pcb"].union(pi["metal"]).union(pi["heatsink"])
    solid = assembly.move({"pi": solid}, *assembly.pi_steps())["pi"]
    rear = (0, e.D - 6, e.PI_Z)
    found = []
    angle = 30
    steps = [(0, 2, 0), (0, 4, 0)] + [(a, 4 + a / 6, a / 15) for a in (5, 10, 20, angle)]
    away = [(angle, 9 + d * math.cos(math.radians(angle)), 2 + d * math.sin(math.radians(angle)))
            for d in (15, 40, 70)]
    for tilt, forward, up in steps + away:
        moved = (solid.rotate(rear, (1, rear[1], rear[2]), -tilt).translate((0, -forward, up)))
        volume = overlap(moved, body)
        if volume > CONTACT:
            found.append(f"tilt {tilt}, forward {forward:.0f}, up {up:.0f}: {volume:.1f} mm3")
    return found


def check_plugs():
    """Room for the plugs and the fingers that are used after assembly."""
    body, cover = e.box_body(), e.on_box(e.box_cover())
    x, y = e.pi_xy(11.2, 0)
    z = e.PI_Z + parts.PI_T + 1.6
    spaces = {"USB-C plug": parts.box(e.PI_X1, e.W / 2 + 30, y - 6.2, y + 6.2, z - 3.5, z + 3.5)}
    for name, across, width, height, middle in (("USB-A right", 9, 15, 15.5, 8.2),
                                                ("USB-A left", 27, 15, 15.5, 8.2),
                                                ("ethernet", 45.75, 15, 13, 7)):
        x, _ = e.pi_xy(0, across)
        z = e.PI_Z + parts.PI_T + middle
        spaces[name] = parts.box(x - width / 2, x + width / 2, e.D - 4, e.D + 30,
                                 z - height / 2, z + height / 2)
    x, y = e.pi_xy(0, 28)
    spaces["pulling the SD card"] = parts.box(x - 6, x + 6, y - 17, y, e.PI_Z - 1.9, e.PI_Z - 0.2)
    spaces["sensor cable"] = parts.box(e.CABLE_X - 2.5, e.CABLE_X + 2.5, e.D - 10, e.D + 5,
                                       e.REAR_H - 9.8, e.REAR_H - 6.8)
    spaces["picture"] = e.on_box(
        parts.box(-21.6, 21.6, e.SCREEN_S - 28.8, e.SCREEN_S + 28.8, 1.7, 40))
    return [f"{name} is blocked by {volume:.1f} mm3" for name, space in spaces.items()
            if (volume := overlap(space, body) + overlap(space, cover)) > 0.01]


def check_print(name):
    """Solid, printable without supports, and small enough."""
    solid, _ = e.printable()[name]
    found = []
    if solid.solids().size() != 1:
        found.append(f"{solid.solids().size()} separate pieces")
    if not solid.val().isValid():
        found.append("not a valid solid")
    size = solid.val().BoundingBox()
    if max(size.xlen, size.ylen) > BED:
        found.append(f"larger than a {BED:.0f} mm bed")

    vertices, faces = solid.val().tessellate(0.05, 0.2)
    mesh = trimesh.Trimesh([v.toTuple() for v in vertices], faces)
    if not mesh.is_watertight:
        found.append("mesh is not watertight")
    # Faces that look down by more than 45 degrees and lie above the bed need something below
    # them. Flat ones are bridges: fine if they are narrow.
    down = (mesh.face_normals[:, 2] < -math.sin(math.radians(46))) & (
        mesh.triangles_center[:, 2] > 0.3)
    if down.any():
        part = mesh.submesh([np.nonzero(down)[0]], append=True)
        for patch in part.split(only_watertight=False):
            width, depth = sorted(patch.extents[:2])
            if width > 18.5 or (width > 3 and patch.extents[2] > 0.5):
                found.append(f"unsupported {width:.0f} x {depth:.0f} mm at height "
                             f"{patch.bounds[0][2]:.0f}")
    return found


def check_radar():
    """Half a wavelength of air (6.2 mm at 24.125 GHz) between the antenna and the front wall."""
    radar = assembly.move(parts.radar(), ("t", (e.RADAR_X, e.WALL + e.RADAR_GAP, e.WALL)))
    gap = radar["pcb"].val().BoundingBox().ymin - e.WALL
    half_wave = 299.792 / 24.125 / 2
    return [] if abs(gap - half_wave) < 0.3 else [f"gap is {gap:.1f} mm, not {half_wave:.1f}"]


def check_exported():
    """print/ and step/ hold what enclosure.py makes now."""
    found = []
    for name, (solid, _) in e.printable().items():
        for path, load in ((e.HERE / "print" / f"{name}.stl", lambda p: trimesh.load(p).volume),
                           (e.HERE / "step" / f"{name}.step",
                            lambda p: cq.importers.importStep(str(p)).val().Volume())):
            if not path.exists():
                found.append(f"{path.name} is missing")
            elif abs(load(path) / solid.val().Volume() - 1) > 0.002:
                found.append(f"{path.name} is out of date")
    return found + (["run: python enclosure.py"] if found else [])


CHECKS = {
    "nothing overlaps in the main box": (check_main_box,),
    "nothing overlaps in the sensor pod": (check_pod,),
    "both board sizes fit the node case": (check_node,),
    "the cover lifts off": (check_cover_opens,),
    "the Pi goes in": (check_pi_goes_in,),
    "plugs, SD card and picture are free": (check_plugs,),
    "radar distance to the front wall": (check_radar,),
    "print/ and step/ are up to date": (check_exported,),
    **{f"{name} prints without supports": (check_print, name) for name in (
        "box_body", "box_cover", "screen_clip", "pod_base", "pod_lid", "pod_base_plain",
        "pod_lid_plain", "node_base", "node_lid")},
}


def main():
    failed = 0
    with ProcessPoolExecutor() as pool:
        jobs = {title: pool.submit(*check) for title, check in CHECKS.items()}
        for title, job in jobs.items():
            problems = job.result()
            failed += bool(problems)
            print(f"{'FAIL' if problems else 'ok  '} {title}")
            for problem in problems:
                print(f"       {problem}")
    print("\nAll checks passed." if not failed else f"\n{failed} checks failed: do not print yet.")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
