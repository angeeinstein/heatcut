import * as THREE from "three";
import { OrbitControls } from "./vendor/OrbitControls.js";

const AXES = { left_x: "Left horizontal", left_z: "Left vertical", right_x: "Right horizontal", right_z: "Right vertical" };
const STATES = {
  idle: "Ready", homing: "Homing", jogging: "Moving by hand", running: "Running job",
  pausing: "Slowing down", paused: "Paused", reheating: "Reheating the wire",
};
const ALARMS = {
  8: "Alarm: home switch does not release", 9: "Alarm: home switch not found",
  10: "Emergency stop", 11: "Not homed", 100: "Alarm: wire broken",
};
const FACTORS = [1, 5, 20, 100];
const MAX_POINTS = 50000;
const HOT = new THREE.Color(0xff8a1f);
const COLD = new THREE.Color(0xd5dce1);
const GLOW_FROM = 100;
const GLOW_FULL = 250;
const WIRE_PARTS = 24;

const $ = (id) => document.getElementById(id);
const geometry = await loadGeometry();
const [xMin, xMax] = geometry.x;
const [, zMax] = geometry.z;
const span = geometry.span;
const middle = new THREE.Vector3((xMin + xMax) / 2, span / 2, 0);

async function loadGeometry() {
  for (;;) {
    try {
      const response = await fetch("api/geometry");
      if (response.ok) return await response.json();
    } catch { /* the simulator is not up yet */ }
    $("offline").hidden = false;
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
}

// --- Scene, in machine coordinates: x along the travel, y along the wire, z up, all in mm ---

const container = $("scene");
const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
container.prepend(renderer.domElement);

const scene = new THREE.Scene();
scene.background = new THREE.Color(0x121212);
scene.add(new THREE.HemisphereLight(0xffffff, 0x55616a, 2.2));
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(-800, -1500, 2500);
scene.add(sun);

const camera = new THREE.PerspectiveCamera(35, 1, 10, 20000);
camera.up.set(0, 0, 1);
const controls = new OrbitControls(camera, renderer.domElement);

function box(sizeX, sizeY, sizeZ, color) {
  return new THREE.Mesh(new THREE.BoxGeometry(sizeX, sizeY, sizeZ), new THREE.MeshLambertMaterial({ color }));
}

const table = box(xMax - xMin + 200, span - 60, 30, 0x23282c);
table.position.set(middle.x, middle.y, -16);
scene.add(table);

const gridPoints = [];
for (let x = Math.ceil(xMin / 100) * 100; x <= xMax; x += 100) gridPoints.push(x, 40, 0, x, span - 40, 0);
for (let y = 40; y <= span - 40; y += 100) gridPoints.push(xMin, y, 0, xMax, y, 0);
scene.add(new THREE.LineSegments(
  new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(gridPoints, 3)),
  new THREE.LineBasicMaterial({ color: 0x3b444b }),
));

function label(text, x, y, z) {
  const canvas = document.createElement("canvas");
  canvas.width = 512;
  canvas.height = 96;
  const context = canvas.getContext("2d");
  context.font = "600 56px system-ui, sans-serif";
  context.textAlign = "center";
  context.textBaseline = "middle";
  context.fillStyle = "#b9c2c9";
  context.fillText(text, 256, 48);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, depthTest: false }));
  sprite.scale.set(320, 60, 1);
  sprite.position.set(x, y, z);
  scene.add(sprite);
}
label("0", xMin, -170, 0);
label(`${xMax} mm`, xMax, -170, 0);

function tower(y, name) {
  const outside = y === 0 ? -1 : 1;
  const rail = box(xMax - xMin + 200, 24, 24, 0x4b565e);
  rail.position.set(middle.x, y + outside * 45, -20);
  scene.add(rail);
  const group = new THREE.Group();
  const column = box(44, 44, zMax + 110, 0x87929b);
  column.position.set(0, outside * 45, (zMax + 110) / 2 - 10);
  const carriage = box(74, 60, 44, 0x59646c);
  carriage.position.y = outside * 40;
  group.add(column, carriage);
  group.position.y = y;
  scene.add(group);
  label(name, middle.x, y + outside * 170, 0);
  return { group, carriage };
}
const towers = [tower(0, "Left"), tower(span, "Right")];

const wireMaterial = new THREE.MeshBasicMaterial({ color: COLD });
const wire = new THREE.InstancedMesh(new THREE.CylinderGeometry(1, 1, 1, 8), wireMaterial, WIRE_PARTS);
wire.frustumCulled = false;
scene.add(wire);
const reportedWire = new THREE.Line(
  new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(6, 3)),
  new THREE.LineBasicMaterial({ color: 0x2196f3, depthTest: false }),
);
reportedWire.frustumCulled = false;
reportedWire.renderOrder = 1;
scene.add(reportedWire);

const Y_AXIS = new THREE.Vector3(0, 1, 0);
const matrix = new THREE.Matrix4();
const turn = new THREE.Quaternion();
const size = new THREE.Vector3();
function placeWire([leftX, leftZ, rightX, rightZ], [bowX, bowZ]) {
  const center = new THREE.Vector3((leftX + rightX) / 2, span / 2, (leftZ + rightZ) / 2);
  // The lagging wire is drawn as a parabola, like the simulation assumes.
  const at = (share) => {
    const lag = 4 * share * (1 - share);
    return new THREE.Vector3(
      leftX + (rightX - leftX) * share - bowX * lag, span * share, leftZ + (rightZ - leftZ) * share - bowZ * lag,
    );
  };
  // Much thicker than the real 0.25 mm, or it would not be visible.
  const radius = Math.max(0.6, camera.position.distanceTo(center) / 1400);
  let from = at(0);
  for (let i = 0; i < WIRE_PARTS; i += 1) {
    const to = at((i + 1) / WIRE_PARTS);
    const direction = to.clone().sub(from);
    const length = direction.length();
    turn.setFromUnitVectors(Y_AXIS, direction.normalize());
    wire.setMatrixAt(i, matrix.compose(from.clone().add(to).multiplyScalar(0.5), turn, size.set(radius, length, radius)));
    from = to;
  }
  wire.instanceMatrix.needsUpdate = true;
  towers[0].group.position.x = leftX;
  towers[0].carriage.position.z = leftZ;
  towers[1].group.position.x = rightX;
  towers[1].carriage.position.z = rightZ;
}

// Surface the hot wire has swept
const cutGeometry = new THREE.BufferGeometry();
const cutPositions = new THREE.BufferAttribute(new Float32Array(MAX_POINTS * 6), 3);
const cutIndex = new THREE.BufferAttribute(new Uint32Array(MAX_POINTS * 6), 1);
cutGeometry.setAttribute("position", cutPositions);
cutGeometry.setIndex(cutIndex);
const cut = new THREE.Mesh(cutGeometry, new THREE.MeshBasicMaterial({
  color: 0xff8a1f, transparent: true, opacity: 0.4, side: THREE.DoubleSide, depthWrite: false,
}));
cut.frustumCulled = false;
scene.add(cut);
let cutPoints = 0;
let cutIndices = 0;
let cutConnected = false;

function resetCut() {
  cutPoints = cutIndices = 0;
  cutConnected = false;
  cutGeometry.setDrawRange(0, 0);
}
resetCut();

function extendCut(points) {
  if (!points.length) return;
  for (const point of points) {
    if (!point) { cutConnected = false; continue; }
    if (cutPoints >= MAX_POINTS) break;
    const v = cutPoints * 2;
    cutPositions.setXYZ(v, point[0], 0, point[1]);
    cutPositions.setXYZ(v + 1, point[2], span, point[3]);
    if (cutConnected) {
      cutIndex.array.set([v - 2, v - 1, v, v, v - 1, v + 1], cutIndices);
      cutIndices += 6;
    }
    cutPoints += 1;
    cutConnected = true;
  }
  cutPositions.needsUpdate = true;
  cutIndex.needsUpdate = true;
  cutGeometry.setDrawRange(0, cutIndices);
}

// Foam: joined cross-sections, sent by the simulator whenever the wire has removed something
const foam = new THREE.Group();
scene.add(foam);
const foamMaterial = new THREE.MeshLambertMaterial({ color: 0xa9b8c2, flatShading: true, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 });
const freeMaterial = foamMaterial.clone();
freeMaterial.color.setHex(0x66bb9a);
const edgeMaterial = new THREE.LineBasicMaterial({ color: 0x1b2226 });
let shownFoam = -1;
let foamRequest = false;
let foamWidth = 0;

function solidGeometry({ y0, y1, a, b }) {
  const positions = [];
  const index = [];
  const edges = [[], []];
  const starts = [];
  a.forEach((ring, r) => {
    starts.push(positions.length / 3);
    ring.forEach((point, i) => {
      positions.push(point[0], y0, point[1], b[r][i][0], y1, b[r][i][1]);
      const next = (i + 1) % ring.length;
      edges[0].push(point[0], y0, point[1], ring[next][0], y0, ring[next][1]);
      edges[1].push(b[r][i][0], y1, b[r][i][1], b[r][next][0], y1, b[r][next][1]);
    });
    const start = starts[r];
    for (let i = 0; i < ring.length; i += 1) {
      const p = start + 2 * i;
      const q = start + 2 * ((i + 1) % ring.length);
      index.push(p, q, p + 1, p + 1, q, q + 1);
    }
  });
  // Ends use their own points, so that the shading keeps a sharp edge there.
  for (const [rings, y] of [[a, y0], [b, y1]]) {
    const base = positions.length / 3;
    const flat = rings.map((ring) => ring.map(([x, z]) => new THREE.Vector2(x, z)));
    for (const point of flat.flat()) positions.push(point.x, y, point.y);
    for (const triangle of THREE.ShapeUtils.triangulateShape(flat[0], flat.slice(1))) index.push(...triangle.map((i) => base + i));
  }
  const body = new THREE.BufferGeometry();
  body.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  body.setIndex(index);
  body.computeVertexNormals();
  const outlines = edges.map((points) => new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(points, 3)));
  return [body, outlines];
}

function showCut(visible) {
  $("show-cut").checked = visible;
  cut.visible = visible;
}

function arrangePieces() {
  for (const piece of foam.children) piece.position.y = $("pull-out").checked && piece.userData.free ? -foamWidth * 0.7 : 0;
}

async function showFoam() {
  if (foamRequest) return;
  foamRequest = true;
  try {
    const response = await fetch("api/foam");
    if (!response.ok) throw new Error(response.statusText);
    const data = await response.json();
    shownFoam = data.changes;
    foam.traverse((part) => part.geometry?.dispose());
    foam.clear();
    // The swept surface would cover the foam, so it starts hidden when a block appears.
    if (!foamWidth && data.block) showCut(false);
    if (foamWidth && !data.block) showCut(true);
    foamWidth = data.block?.width ?? 0;
    for (const { on_table: onTable, solids } of data.pieces) {
      const group = new THREE.Group();
      group.userData.free = !onTable;
      const ends = [Math.min(...solids.map(({ y0 }) => y0)), Math.max(...solids.map(({ y1 }) => y1))];
      solids.forEach((solid) => {
        const [body, outlines] = solidGeometry(solid);
        group.add(new THREE.Mesh(body, onTable ? foamMaterial : freeMaterial));
        // Lines only on the two faces of the foam, not on the section in the middle.
        if (solid.y0 === ends[0]) group.add(new THREE.LineSegments(outlines[0], edgeMaterial));
        if (solid.y1 === ends[1]) group.add(new THREE.LineSegments(outlines[1], edgeMaterial));
      });
      foam.add(group);
    }
    arrangePieces();
    showDeviations(data.deviations);
  } catch {
    shownFoam = -1;
  } finally {
    // At most about once per second while cutting.
    setTimeout(() => { foamRequest = false; }, 800);
  }
}

function showDeviations(deviations) {
  $("result").hidden = !deviations;
  $("deviations").replaceChildren();
  for (const [face, values] of Object.entries(deviations ?? {})) {
    const row = $("deviations").insertRow();
    const heading = document.createElement("th");
    heading.scope = "row";
    heading.textContent = face[0].toUpperCase() + face.slice(1);
    row.append(heading);
    for (const key of ["too_large", "too_small", "mean"]) row.insertCell().textContent = values[key].toFixed(2);
  }
}

// Path of the job at both holders
const pathMaterial = new THREE.LineBasicMaterial({ color: 0x87929b });
const paths = [0, span].map(() => {
  const line = new THREE.Line(new THREE.BufferGeometry(), pathMaterial);
  scene.add(line);
  return line;
});
let shownJob = -1;
async function showJobPath(jobId) {
  shownJob = jobId;
  try {
    const { points, job_id: received } = await (await fetch("api/job-path")).json();
    if (received !== shownJob) return;
    paths.forEach((line, side) => {
      line.geometry.dispose();
      line.geometry = new THREE.BufferGeometry().setFromPoints(
        points.map((p) => new THREE.Vector3(p[side * 2], side * span, p[side * 2 + 1])),
      );
    });
  } catch {
    shownJob = -1;
  }
}

function setView(name) {
  // Seen from the side, the near tower would hide the cut.
  for (const part of towers[0].group.children) {
    part.material.transparent = name === "side";
    part.material.opacity = name === "side" ? 0.2 : 1;
    part.material.depthWrite = name !== "side";
  }
  const x = latest ? (latest.true[0] + latest.true[2]) / 2 : middle.x;
  const z = latest ? (latest.true[1] + latest.true[3]) / 2 : zMax / 2;
  if (name === "overview") {
    controls.target.set(middle.x, middle.y, zMax * 0.25);
    camera.position.set(xMin - 900, -2050, 1750);
  } else if (name === "side") {
    controls.target.set(x + 60, span / 2, z);
    camera.position.set(x + 60, -1200, z);
  } else {
    controls.target.set(x + 60, span / 2, z);
    camera.position.set(x - 600, -500, z + 520);
  }
  const narrow = Math.max(1, 1.2 / camera.aspect);
  camera.position.sub(controls.target).multiplyScalar(narrow).add(controls.target);
  controls.update();
}

new ResizeObserver(() => {
  const { clientWidth: width, clientHeight: height } = container;
  if (!width || !height) return;
  renderer.setSize(width, height);
  camera.aspect = width / height;
  camera.updateProjectionMatrix();
}).observe(container);

// --- Panel ---

for (const button of document.querySelectorAll("[data-view]")) {
  button.addEventListener("click", () => setView(button.dataset.view));
}
for (const factor of FACTORS) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = `${factor}×`;
  button.dataset.factor = factor;
  button.addEventListener("click", () => send({ action: "time_factor", value: factor }));
  $("factors").append(button);
}
for (const [key, name] of Object.entries(geometry.materials)) document.querySelector("#foam select").add(new Option(name, key));
async function changeFoam(method, body) {
  $("error").textContent = "";
  try {
    const response = await fetch("api/foam", { method, body: body && JSON.stringify(body), headers: { "Content-Type": "application/json" } });
    if (!response.ok) throw new Error();
  } catch {
    $("error").textContent = "The foam could not be changed. Check the sizes and the connection.";
  }
}
$("foam").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  const block = { material: form.get("material") };
  for (const key of ["x", "length", "width", "height"]) block[key] = Number(form.get(key));
  changeFoam("PUT", block);
});
$("remove-foam").addEventListener("click", () => changeFoam("DELETE"));
$("physics").addEventListener("click", () => send({ action: "kerf", value: null }));
$("ideal").addEventListener("click", () => send({ action: "kerf", value: Number($("kerf").value) || 1 }));
$("kerf").addEventListener("change", (event) => {
  if (event.target.checkValidity() && event.target.value) send({ action: "kerf", value: Number(event.target.value) });
});
$("pull-out").addEventListener("change", arrangePieces);
$("show-cut").addEventListener("change", (event) => showCut(event.target.checked));
$("clear-trace").addEventListener("click", () => send({ action: "clear_trace" }));
for (const input of document.querySelectorAll("[data-flag]")) {
  input.addEventListener("change", () => send({ action: input.dataset.flag, value: input.checked }));
}
const rows = {};
const switchSelects = {};
for (const [axis, name] of Object.entries(AXES)) {
  const row = $("axes").insertRow();
  const heading = document.createElement("th");
  heading.scope = "row";
  heading.textContent = name;
  row.append(heading);
  rows[axis] = [row.insertCell(), row.insertCell(), row.insertCell()];
  document.querySelector("#lose-steps select").add(new Option(name.toLowerCase(), axis));

  const select = document.createElement("select");
  for (const [value, text] of [["", "Works"], ["false", "Stuck off"], ["true", "Stuck on"]]) select.add(new Option(text, value));
  select.addEventListener("change", () => send({ action: "switch", axis, stuck: select.value ? select.value === "true" : null }));
  const row2 = document.createElement("label");
  row2.append(name, select);
  $("switches").append(row2);
  switchSelects[axis] = select;
}
$("lose-steps").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  send({ action: "lose_steps", axis: form.get("axis"), distance: Number(form.get("distance")) });
});

function setText(id, text) {
  const element = $(id);
  if (element.textContent !== text) element.textContent = text;
}

function showStatus(s) {
  const alarm = s.alarm !== null;
  setText("state", alarm ? ALARMS[s.alarm] ?? `Alarm ${s.alarm}` : STATES[s.state] ?? s.state);
  $("state").classList.toggle("bad", alarm && s.alarm !== 11);
  setText("client", s.link_blocked ? "Cable unplugged" : s.client_connected ? "Connected" : "Not connected");
  setText("heater", s.power ? `${s.power.toFixed(0)} W, ${s.voltage.toFixed(1)} V, ${s.current.toFixed(2)} A` : "Off");
  $("heater").classList.toggle("hot", s.power > 0);
  setText("job", s.job ? `${s.job.name}, line ${s.job.line} of ${s.job.lines}` : "None");
  setText("temperature", `${s.wire_temperature} °C`);
  setText("lag", `${Math.hypot(...s.bow).toFixed(2)} mm`);
  setText("slots", s.slots.length ? `${s.slots.map((slot) => slot.toFixed(2)).join(", ")} mm` : "No foam");
  $("pushed-cold").hidden = !s.pushed_cold;
  $("physics").setAttribute("aria-pressed", String(s.kerf === null));
  $("ideal").setAttribute("aria-pressed", String(s.kerf !== null));
  $("physics-note").hidden = s.kerf !== null;
  $("kerf-field").hidden = s.kerf === null;
  if (s.kerf !== null && document.activeElement !== $("kerf")) $("kerf").value = s.kerf;
  setText("extension", s.wire_broken ? "Wire broken" : `${s.extension.toFixed(1)} of ${geometry.max_extension} mm`);
  const seconds = Math.floor(s.time);
  setText("time", `${Math.floor(seconds / 60)} min ${String(seconds % 60).padStart(2, "0")} s`);

  Object.keys(AXES).forEach((axis, i) => {
    const [real, controller, trigger] = rows[axis];
    real.textContent = s.true[i].toFixed(2);
    controller.textContent = s.homed ? s.reported[i].toFixed(2) : "unknown";
    controller.classList.toggle("off", s.homed && Math.abs(s.true[i] - s.reported[i]) > 0.25);
    trigger.textContent = s.switches[axis] ? "on" : "off";
    const select = switchSelects[axis];
    if (document.activeElement !== select) select.value = s.stuck[axis] === null ? "" : String(s.stuck[axis]);
  });
  for (const button of $("factors").children) button.setAttribute("aria-pressed", String(Number(button.dataset.factor) === s.time_factor));
  for (const input of document.querySelectorAll("[data-flag]")) input.checked = s[input.dataset.flag];
}

// --- Live data ---

let socket;
let latest = null;
let traceId = -1;

function send(message) {
  if (socket?.readyState === WebSocket.OPEN) {
    $("error").textContent = "";
    socket.send(JSON.stringify(message));
  }
}

function connect() {
  const address = new URL("ws", location.href);
  address.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  socket = new WebSocket(address);
  socket.addEventListener("open", () => { $("offline").hidden = true; traceId = -1; shownJob = -1; shownFoam = -1; });
  socket.addEventListener("close", () => { $("offline").hidden = false; setTimeout(connect, 1000); });
  socket.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    if (message.error) { $("error").textContent = message.error; return; }
    const first = latest === null;
    latest = message;
    if (first) setView("overview");
    if (message.trace_id !== traceId || message.trace_from === 0) { resetCut(); traceId = message.trace_id; }
    extendCut(message.trace);
    if (message.foam_changes !== shownFoam) showFoam();
    if (message.job_id !== shownJob) showJobPath(message.job_id);
    showStatus(message);
  });
}
connect();

renderer.setAnimationLoop(() => {
  controls.update();
  if (latest) {
    placeWire(latest.true, latest.bow);
    wire.visible = !latest.wire_broken;
    const glow = THREE.MathUtils.clamp((latest.wire_temperature - GLOW_FROM) / (GLOW_FULL - GLOW_FROM), 0, 1);
    wireMaterial.color.lerpColors(COLD, HOT, glow);
    const [leftX, leftZ, rightX, rightZ] = latest.reported;
    const position = reportedWire.geometry.attributes.position;
    position.setXYZ(0, leftX, 0, leftZ);
    position.setXYZ(1, rightX, span, rightZ);
    position.needsUpdate = true;
    reportedWire.visible = latest.homed;
  }
  renderer.render(scene, camera);
});
