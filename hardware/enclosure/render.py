"""
Pictures of the enclosure for the assembly guide.

    pip install cadquery trimesh
    python render.py               # writes images/*.png, drawn by Chromium through Playwright
"""
import base64
import json
import pathlib
import subprocess
import sys
import tempfile

import numpy as np

import assembly
import enclosure as e

HERE = pathlib.Path(__file__).resolve().parent

COLORS = {"body": "#3a3f4a", "cover": "#565d6b", "clip": "#8a93a6", "pcb": "#1f7a4d",
          "metal": "#b9bfc9", "header": "#22252b", "glass": "#10141c", "picture": "#2fb68a",
          "heatsink": "#8f98a8"}


def mesh(solid, color, opacity=1.0):
    vertices, faces = solid.val().tessellate(0.08, 0.25)
    points = np.array([v.toTuple() for v in vertices], dtype="float32")[np.array(faces)]
    return {"points": base64.b64encode(points.tobytes()).decode(), "color": color,
            "opacity": opacity}


def scene(items, shift=lambda name, group: (0, 0, 0), skip=(), ghost=()):
    meshes = []
    for name, group, solids in items:
        if name in skip:
            continue
        for kind, solid in solids.items():
            meshes.append(mesh(solid.translate(shift(name, group)), COLORS[kind],
                               0.22 if name in ghost else 1.0))
    return meshes


def views():
    """picture name -> (meshes, camera direction, up)"""
    box = assembly.main_box()
    pod, node = assembly.sensor_pod(), assembly.node()
    open_box = [i for i in box if i[1] == "body" and "steel" not in i[0]]
    cover_only = [(n, g, {k: e.on_cover(s) for k, s in solids.items()})
                  for n, g, solids in box if g == "cover"]

    def lift(height):
        return lambda _, group: (0, 0, height) if group == "cover" else (0, 0, 0)

    return {
        "box": (scene(box), (-0.75, -1.5, 0.95), (0, 0, 1)),
        "box_rear": (scene(box), (1.1, 1.5, 0.8), (0, 0, 1)),
        "box_open": (scene(open_box), (-0.7, -1.1, 1.7), (0, 0, 1)),
        "box_exploded": (scene(box, lift(75)), (-1.0, -1.6, 0.6), (0, 0, 1)),
        "cover_inside": (scene(cover_only), (0.35, -0.5, -1.6), (0, 1, 0)),
        "pod_exploded": (scene(pod, lift(35)), (-1.2, -1.3, 0.9), (0, 0, 1)),
        "node_exploded": (scene(node, lift(28)), (-1.0, -1.4, 0.9), (0, 0, 1)),
    }


PAGE = """<!doctype html><body style="margin:0;background:#fff"><script type="module">
import * as THREE from './three.module.js';
const {meshes, direction, up, size} = JSON.parse(await (await fetch('./scene.json')).text());
const renderer = new THREE.WebGLRenderer({antialias: true, preserveDrawingBuffer: true});
renderer.setPixelRatio(2); renderer.setSize(size[0], size[1]);
document.body.appendChild(renderer.domElement);
const scene = new THREE.Scene(); scene.background = new THREE.Color('#ffffff');
const group = new THREE.Group(); scene.add(group);
for (const m of meshes) {
  const raw = Uint8Array.from(atob(m.points), c => c.charCodeAt(0));
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(raw.buffer), 3));
  g.computeVertexNormals();
  const mat = new THREE.MeshStandardMaterial({color: m.color, roughness: 0.75, metalness: 0.05,
    side: THREE.DoubleSide, transparent: m.opacity < 1, opacity: m.opacity,
    polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1});
  group.add(new THREE.Mesh(g, mat));
  group.add(new THREE.LineSegments(new THREE.EdgesGeometry(g, 28),
    new THREE.LineBasicMaterial({color: '#0d1117', transparent: true, opacity: 0.55})));
}
const ball = new THREE.Box3().setFromObject(group).getBoundingSphere(new THREE.Sphere());
const dir = new THREE.Vector3(...direction).normalize();
const camera = new THREE.PerspectiveCamera(26, size[0] / size[1], 1, 5000);
camera.up.set(...up);
const distance = ball.radius / Math.sin(13 * Math.PI / 180) * 1.02;
camera.position.copy(ball.center).addScaledVector(dir, distance);
camera.lookAt(ball.center);
scene.add(new THREE.HemisphereLight('#ffffff', '#9aa3b5', 2.2));
const key = new THREE.DirectionalLight('#ffffff', 2.4);
key.position.copy(camera.position).add(new THREE.Vector3(-150, -60, 260)); scene.add(key);
renderer.render(scene, camera); document.title = 'done';
</script>"""

SHOOT = """
const {chromium} = require('playwright');
const http = require('http'), fs = require('fs'), path = require('path');
(async () => {
  const [folder, out] = process.argv.slice(2);
  const types = {'.html': 'text/html', '.js': 'text/javascript', '.json': 'application/json'};
  const server = http.createServer((q, r) => {
    const file = path.join(folder, path.normalize(q.url));
    if (!fs.existsSync(file)) { r.writeHead(404); return r.end(); }
    r.writeHead(200, {'Content-Type': types[path.extname(file)] || 'text/plain'});
    fs.createReadStream(file).pipe(r);
  }).listen(0);
  const browser = await chromium.launch({args: ['--use-gl=swiftshader',
    '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist']});
  for (const name of fs.readdirSync(folder, {withFileTypes: true})
       .filter(d => d.isDirectory()).map(d => d.name)) {
    const page = await browser.newPage({viewport: {width: 800, height: 640}});
    page.on('pageerror', e => { console.error(name, e.message); process.exitCode = 1; });
    await page.goto(`http://localhost:${server.address().port}/${name}/index.html`);
    await page.waitForFunction(() => document.title === 'done', null, {timeout: 60000});
    await page.screenshot({path: path.join(out, name + '.png')});
    await page.close();
  }
  await browser.close(); server.close();
})();
"""


def main():
    out = HERE / "images"
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        subprocess.run(["npm", "pack", "three@0.170.0", "--silent"], cwd=root, check=True,
                       stdout=subprocess.DEVNULL)
        subprocess.run(["tar", "xzf", "three-0.170.0.tgz", "package/build"], cwd=root, check=True)
        script = (root / "package/build/three.module.js").read_text()
        pages = root / "pages"
        for name, (meshes, direction, up) in views().items():
            page = pages / name
            page.mkdir(parents=True)
            (page / "three.module.js").write_text(script)
            for extra in (root / "package/build").glob("three.core.js"):
                (page / extra.name).write_text(extra.read_text())
            (page / "index.html").write_text(PAGE)
            (page / "scene.json").write_text(json.dumps(
                {"meshes": meshes, "direction": direction, "up": up, "size": [800, 640]}))
        (root / "shoot.js").write_text(SHOOT)
        sys.exit(subprocess.run(["node", str(root / "shoot.js"), str(pages), str(out)]).returncode)


if __name__ == "__main__":
    main()
