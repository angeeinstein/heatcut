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
const HOT = 0xd9480f;
const COLD = 0x3c4a54;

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
scene.background = new THREE.Color(0xe9edf0);
scene.add(new THREE.HemisphereLight(0xffffff, 0x9aa7b0, 2.4));
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(-800, -1500, 2500);
scene.add(sun);

const camera = new THREE.PerspectiveCamera(35, 1, 10, 20000);
camera.up.set(0, 0, 1);
const controls = new OrbitControls(camera, renderer.domElement);

function box(sizeX, sizeY, sizeZ, color) {
  return new THREE.Mesh(new THREE.BoxGeometry(sizeX, sizeY, sizeZ), new THREE.MeshLambertMaterial({ color }));
}

const table = box(xMax - xMin + 200, span - 60, 30, 0xf6f8f9);
table.position.set(middle.x, middle.y, -16);
scene.add(table);

const gridPoints = [];
for (let x = Math.ceil(xMin / 100) * 100; x <= xMax; x += 100) gridPoints.push(x, 40, 0, x, span - 40, 0);
for (let y = 40; y <= span - 40; y += 100) gridPoints.push(xMin, y, 0, xMax, y, 0);
scene.add(new THREE.LineSegments(
  new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(gridPoints, 3)),
  new THREE.LineBasicMaterial({ color: 0xc3ccd3 }),
));

function label(text, x, y, z) {
  const canvas = document.createElement("canvas");
  canvas.width = 512;
  canvas.height = 96;
  const context = canvas.getContext("2d");
  context.font = "600 56px system-ui, sans-serif";
  context.textAlign = "center";
  context.textBaseline = "middle";
  context.fillStyle = "#55636e";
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
  const rail = box(xMax - xMin + 200, 24, 24, 0x8796a1);
  rail.position.set(middle.x, y + outside * 45, -20);
  scene.add(rail);
  const group = new THREE.Group();
  const column = box(44, 44, zMax + 110, 0x5d6d79);
  column.position.set(0, outside * 45, (zMax + 110) / 2 - 10);
  const carriage = box(74, 60, 44, 0x2b3942);
  carriage.position.y = outside * 40;
  group.add(column, carriage);
  group.position.y = y;
  scene.add(group);
  label(name, middle.x, y + outside * 170, 0);
  return { group, carriage };
}
const towers = [tower(0, "Left"), tower(span, "Right")];

const wireMaterial = new THREE.MeshBasicMaterial({ color: COLD });
const wire = new THREE.Mesh(new THREE.CylinderGeometry(1, 1, 1, 8), wireMaterial);
scene.add(wire);
const reportedWire = new THREE.Line(
  new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(6, 3)),
  new THREE.LineBasicMaterial({ color: 0x1769aa, depthTest: false }),
);
reportedWire.frustumCulled = false;
reportedWire.renderOrder = 1;
scene.add(reportedWire);

const Y_AXIS = new THREE.Vector3(0, 1, 0);
function placeWire([leftX, leftZ, rightX, rightZ]) {
  const direction = new THREE.Vector3(rightX - leftX, span, rightZ - leftZ);
  const length = direction.length();
  wire.position.set((leftX + rightX) / 2, span / 2, (leftZ + rightZ) / 2);
  wire.quaternion.setFromUnitVectors(Y_AXIS, direction.normalize());
  // Much thicker than the real 0.25 mm, or it would not be visible.
  const radius = Math.max(1, camera.position.distanceTo(wire.position) / 1400);
  wire.scale.set(radius, length, radius);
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
  color: 0xe8834f, transparent: true, opacity: 0.45, side: THREE.DoubleSide, depthWrite: false,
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

// Path of the job at both holders
const pathMaterial = new THREE.LineBasicMaterial({ color: 0x7b8a95 });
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
  socket.addEventListener("open", () => { $("offline").hidden = true; traceId = -1; shownJob = -1; });
  socket.addEventListener("close", () => { $("offline").hidden = false; setTimeout(connect, 1000); });
  socket.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    if (message.error) { $("error").textContent = message.error; return; }
    const first = latest === null;
    latest = message;
    if (first) setView("overview");
    if (message.trace_id !== traceId || message.trace_from === 0) { resetCut(); traceId = message.trace_id; }
    extendCut(message.trace);
    if (message.job_id !== shownJob) showJobPath(message.job_id);
    showStatus(message);
  });
}
connect();

renderer.setAnimationLoop(() => {
  controls.update();
  if (latest) {
    placeWire(latest.true);
    wire.visible = !latest.wire_broken;
    wireMaterial.color.setHex(latest.power > 0 ? HOT : COLD);
    const [leftX, leftZ, rightX, rightZ] = latest.reported;
    const position = reportedWire.geometry.attributes.position;
    position.setXYZ(0, leftX, 0, leftZ);
    position.setXYZ(1, rightX, span, rightZ);
    position.needsUpdate = true;
    reportedWire.visible = latest.homed;
  }
  renderer.render(scene, camera);
});
