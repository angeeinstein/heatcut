import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { Line2 } from 'three/addons/lines/Line2.js';
import { LineGeometry } from 'three/addons/lines/LineGeometry.js';
import { LineMaterial } from 'three/addons/lines/LineMaterial.js';
import { mdiArrowExpandAll, mdiCubeOutline, mdiVectorCurve } from '@mdi/js';
import type { Block, Foam, Job, MachineInfo, Mesh, Point, Position, Ring } from './api';
import { AXES } from './api';
import { Icon } from './parts';
import { useStore } from './store';

// Machine x (travel), y (along the wire) and z (up) in mm. The scene is rotated once so that
// machine coordinates can be used everywhere; nothing is mirrored.

const css = (name: string) =>
  new THREE.Color(getComputedStyle(document.documentElement).getPropertyValue(name).trim());

function label(text: string, color: THREE.Color): THREE.Sprite {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 64;
  const context = canvas.getContext('2d')!;
  context.font = '500 44px Roboto, sans-serif';
  context.textAlign = 'center';
  context.textBaseline = 'middle';
  context.fillStyle = `#${color.getHexString()}`;
  context.fillText(text, 32, 34);
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(canvas) }));
  sprite.scale.setScalar(110);
  return sprite;
}

function dispose(object: THREE.Object3D): void {
  object.traverse((child) => {
    if (child instanceof THREE.Mesh || child instanceof THREE.Line || child instanceof THREE.Sprite) {
      child.geometry.dispose();
      const material = child.material as THREE.Material & { map?: THREE.Texture | null };
      material.map?.dispose();
      material.dispose();
    }
  });
}

interface Path {
  times: number[];
  lines: { points: (readonly [number, number, number])[]; cut: THREE.Line }[];
}

type Corner = readonly [number, number, number];
interface Outline { hole: boolean; points: Corner[] }

/** The finished part. `near` is where the block begins along the wire. */
function partBody(job: Job, near: number): THREE.Mesh {
  const { block, target, part_left_y: first, part_width: width, spec } = job;
  /** Where the straight line from a to b meets the left or the right end, with the block as for the shape. */
  const meets = (side: 0 | 1, a: Point, b: Point): Corner => {
    const end = job.ends[side];
    const [dx, dz] = [b[0] - a[0], b[1] - a[1]];
    const t = end ? (end.offset + end.by_x * a[0] + end.by_z * a[1] - first) / (width - end.by_x * dx - end.by_z * dz) : side;
    const [x, y, z] = [a[0] + dx * t, first + width * t, a[1] + dz * t];
    return spec.cut === 'ends' ? [block.x + y, near + spec.block.x + spec.block.length - x, z] : [x, near + y, z];
  };
  const outlines = (side: 0 | 1) => target.map(({ left, right, hole }) => ({ hole, points: left.map((a, i) => meets(side, a, right[i]!)) }));
  return between(outlines(0), outlines(1), spec.cut === 'ends' ? 1 : 0);
}

/** The body between flat outlines at two places along the wire. */
function body(rings: Ring[], near: number, far: number): THREE.Mesh {
  const at = (side: 'left' | 'right', y: number) => rings.map((ring) => ({ hole: ring.hole, points: ring[side].map(([x, z]): Corner => [x, y, z]) }));
  return between(at('left', near), at('right', far), 0);
}

/** Joins the outlines of both ends and closes them. `across` is the coordinate that spans the ends together with z. */
function between(left: Outline[], right: Outline[], across: 0 | 1): THREE.Mesh {
  const vertices: number[] = [];
  const add = (...points: Corner[]) => { for (const point of points) vertices.push(...point); };
  left.forEach(({ points }, k) => {
    const others = right[k]!.points;
    points.forEach((a, i) => {
      const next = (i + 1) % points.length;
      add(a, others[i]!, points[next]!, points[next]!, others[i]!, others[next]!);
    });
  });
  for (const outlines of [left, right]) {
    const border = ({ points }: Outline) => points.map((p): Point => [p[across], p[2]]);
    const flat = (outline: Outline) => border(outline).map(([x, z]) => new THREE.Vector2(x, z));
    for (const outer of outlines.filter((ring) => !ring.hole)) {
      const holes = outlines.filter((ring) => ring.hole && inside(border(ring)[0]!, border(outer)));
      const all = [...outer.points, ...holes.flatMap((ring) => ring.points)];
      for (const triangle of THREE.ShapeUtils.triangulateShape(flat(outer), holes.map(flat))) add(...triangle.map((i) => all[i]!));
    }
  }
  const geometry = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
  geometry.computeVertexNormals();
  return new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ color: css('--fm'), side: THREE.DoubleSide, roughness: 0.75 }));
}

type Piece = Foam['pieces'][number];

/** The free pieces in the places of the wanted parts, as far as they have been cut out already. */
const partsIn = (foam: Foam, job: Job | null): Set<Piece> =>
  new Set((job && job.spec.cut !== 'ends' ? job.target : []).flatMap((ring) => (ring.hole ? [] : pieceLike(foam, ring.left) ?? [])));

function pieceLike(foam: Foam, outline: Point[]): Piece | null {
  const box = (points: Point[]) => {
    const [xs, zs] = [points.map((p) => p[0]), points.map((p) => p[1])];
    return [Math.min(...xs), Math.max(...xs), Math.min(...zs), Math.max(...zs)];
  };
  const wanted = box(outline);
  const off = (piece: Piece) => Math.max(...box(piece.solids[0]!.a[0]!).map((edge, i) => Math.abs(edge - wanted[i]!)));
  const limit = 0.25 * Math.max(wanted[1]! - wanted[0]!, wanted[3]! - wanted[2]!);
  const free = foam.pieces.filter((piece) => !piece.on_table && piece.solids.length > 0 && off(piece) < limit);
  return free.sort((a, b) => off(a) - off(b))[0] ?? null;
}

function inside([x, z]: Point, outline: Point[]): boolean {
  let result = false;
  outline.forEach(([ax, az], i) => {
    const [bx, bz] = outline[(i + 1) % outline.length]!;
    if (az > z !== bz > z && x < ((bx - ax) * (z - az)) / (bz - az) + ax) result = !result;
  });
  return result;
}

type Look = 'machine' | 'block' | 'end';

class Scene {
  private readonly renderer: THREE.WebGLRenderer;
  private readonly scene = new THREE.Scene();
  private readonly camera = new THREE.PerspectiveCamera(35, 1, 10, 20000);
  private readonly controls: OrbitControls;
  private readonly machine = new THREE.Group();
  private readonly towers: { post: THREE.Object3D; head: THREE.Object3D }[] = [];
  private readonly wire: Line2;
  private jobGroup: THREE.Group | null = null;
  private foamGroup: THREE.Group | null = null;
  private parts: THREE.Object3D[] = [];
  private lift = 0; // mm the parts should be above their places
  private path: Path | null = null;
  private shown: Position | null = null;
  private target: Position | null = null;
  private dirty = true;
  private state = '';
  private readonly observer: ResizeObserver;

  constructor(private readonly host: HTMLElement, private readonly info: MachineInfo) {
    const value = (path: string) => info.params[path]!.value;
    const span = value('wire.span');
    const x0 = value('horizontal.min_position');
    const x1 = value('horizontal.max_position');
    const height = value('vertical.max_position');

    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    host.append(this.renderer.domElement);
    this.machine.rotation.x = -Math.PI / 2;
    this.scene.add(this.machine, new THREE.HemisphereLight(0xffffff, 0x8899aa, 2.2));
    const sun = new THREE.DirectionalLight(0xffffff, 1.6);
    sun.position.set(600, 2500, 1500);
    this.scene.add(sun);

    const muted = css('--tw');
    const solid = (color: string) => new THREE.MeshStandardMaterial({ color: css(color), roughness: 0.8 });
    const table = new THREE.Mesh(new THREE.BoxGeometry(x1 - x0 + 80, span - 120, 30), solid('--tb'));
    table.position.set((x0 + x1) / 2, span / 2, -16);
    this.machine.add(table);

    // A line every 100 mm along the travel, with the zero marked
    const lines: number[] = [];
    for (let x = x0; x <= x1; x += 100) lines.push(x, 60, 0, x, span - 60, 0);
    const grid = new THREE.LineSegments(
      new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(lines, 3)),
      new THREE.LineBasicMaterial({ color: css('--gr') }),
    );
    this.machine.add(grid);

    [0, span].forEach((y, side) => {
      const rail = new THREE.Mesh(new THREE.BoxGeometry(x1 - x0 + 160, 30, 20), solid('--gr'));
      const outside = side === 0 ? y - 45 : y + 45;
      rail.position.set((x0 + x1) / 2, outside, -20);
      const post = new THREE.Group();
      const column = new THREE.Mesh(new THREE.BoxGeometry(50, 40, height + 80), new THREE.MeshStandardMaterial({
        color: css('--tw'), transparent: true, opacity: 0.4, depthWrite: false, // never hide the wire
      }));
      column.position.set(0, outside, height / 2 + 10);
      const sign = label(side === 0 ? 'L' : 'R', muted);
      sign.position.set(0, outside, height + 120);
      const head = new THREE.Mesh(new THREE.BoxGeometry(70, 70, 40), solid('--ac'));
      head.position.set(0, side === 0 ? y - 35 : y + 35, 0);
      post.add(column, sign, head);
      this.machine.add(rail, post);
      this.towers.push({ post, head });
    });

    // As thin on the screen from near as from far, so that it never hides the outline it follows
    this.wire = new Line2(new LineGeometry(), new LineMaterial({ color: css('--w'), linewidth: 1.5 }));
    this.wire.frustumCulled = false;
    this.machine.add(this.wire);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.maxPolarAngle = Math.PI / 2;
    this.controls.minDistance = 200;
    this.controls.maxDistance = 8000;
    this.controls.addEventListener('change', () => (this.dirty = true));
    this.look('machine');

    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(host);
    this.resize();
    this.renderer.setAnimationLoop(() => this.frame());
  }

  setMachine(position: Position | null, hot: boolean, instant: boolean): void {
    // This comes several times a second, also while the machine stands still. Drawing the same picture
    // again would keep a computer without a graphics card busy all the time.
    const state = JSON.stringify([position && AXES.map((axis) => position[axis]), hot]);
    if (state === this.state) return;
    this.state = state;
    this.target = position;
    if (position && (!this.shown || instant)) this.shown = { ...position };
    this.wire.material.color = css(hot ? '--hot' : '--w');
    this.wire.material.linewidth = hot ? 2 : 1.5;
    this.wire.visible = position !== null;
    for (const { post } of this.towers) post.visible = position !== null;
    this.dirty = true;
  }

  /** Shows the foam that is really on the table. The parts can be held above the rest of the block. */
  setFoam(foam: Foam | null, job: Job | null, lifted: boolean): void {
    const height = this.parts[0]?.position.z ?? 0;
    if (this.foamGroup) {
      this.machine.remove(this.foamGroup);
      dispose(this.foamGroup);
      this.foamGroup = null;
      this.parts = [];
    }
    this.foamBlock = foam?.block ?? null;
    if (foam?.block) {
      const wanted = partsIn(foam, job);
      this.foamGroup = new THREE.Group();
      for (const piece of foam.pieces) {
        const group = new THREE.Group();
        const first = Math.min(...piece.solids.map((solid) => solid.y0));
        const last = Math.max(...piece.solids.map((solid) => solid.y1));
        for (const { y0, y1, a, b } of piece.solids) {
          const mesh = body(a.map((left, i) => ({ left, right: b[i]!, hole: i > 0 })), y0, y1);
          const material = mesh.material as THREE.MeshStandardMaterial;
          if (!wanted.has(piece)) material.color = css('--waste');
          Object.assign(material, { polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 });
          group.add(mesh);
          for (const [rings, y, outside] of [[a, y0, y0 === first], [b, y1, y1 === last]] as const) {
            if (!outside) continue;
            for (const ring of rings) {
              group.add(new THREE.LineLoop(
                new THREE.BufferGeometry().setFromPoints(ring.map(([x, z]) => new THREE.Vector3(x, y, z))),
                new THREE.LineBasicMaterial({ color: css('--bg') }),
              ));
            }
          }
        }
        if (wanted.has(piece)) this.parts.push(group);
        this.foamGroup.add(group);
      }
      for (const part of this.parts) part.position.z = height;
      this.machine.add(this.foamGroup);
    }
    this.lift = lifted && foam?.block ? foam.block.height + 40 : 0;
    this.dirty = true;
  }

  /** `solid` shows the part by itself; otherwise also the cut and how the wire enters the block. */
  setJob(job: Job | null, solid: boolean, focus: boolean, foam: boolean, model: Mesh[] | null): void {
    if (this.jobGroup) {
      this.machine.remove(this.jobGroup);
      dispose(this.jobGroup);
      this.jobGroup = this.path = null;
    }
    this.block = job?.block ?? null;
    if (!job && model?.length) {
      this.jobGroup = this.asInFile(model);
      this.machine.add(this.jobGroup);
      if (focus && this.block) this.focusOn(this.block);
    }
    if (job) {
      const { block } = job;
      const span = this.info.params['wire.span']!.value;
      const near = (span - block.width) / 2;
      const far = (span + block.width) / 2;
      const group = new THREE.Group();

      const box = new THREE.BoxGeometry(block.length, block.width, block.height);
      const box3d = new THREE.Mesh(
        box,
        new THREE.MeshStandardMaterial({ color: css('--bk'), transparent: true, opacity: 0.16, depthWrite: false }),
      );
      const edges = new THREE.LineSegments(
        new THREE.EdgesGeometry(box),
        new THREE.LineBasicMaterial({ color: css('--bk') }),
      );
      for (const part of [box3d, edges]) {
        part.position.set(block.x + block.length / 2, span / 2, block.height / 2);
      }

      // The wire is straight, so its points on the foam faces follow from the holders.
      const on = (y: number) => job.holders.map((p) => new THREE.Vector3(
        p.left_x + ((p.right_x - p.left_x) * y) / span, y, p.left_z + ((p.right_z - p.left_z) * y) / span,
      ));
      const faces = [on(near), on(far)] as const;
      if (!foam) group.add(box3d, edges);
      if (!foam && job.parts.length > 1) for (const part of job.parts) group.add(body(part.rings, near + part.left_y, near + part.left_y + part.width));
      else if (!foam && job.target.length) group.add(partBody(job, near));
      const pinRadius = (this.info.params['table.pin_diameter']?.value ?? 0) / 2;
      for (const { x, y } of job.pins) {
        const pin = new THREE.Mesh(new THREE.CylinderGeometry(pinRadius, pinRadius, 30, 16), new THREE.MeshStandardMaterial({ color: css('--ac') }));
        pin.rotation.x = Math.PI / 2;
        pin.position.set(x, y, 15);
        group.add(pin);
      }

      if (!solid && job.times.length > 1) {
        const lines = faces.map((points, side) => {
          const y = side === 0 ? near - 1 : far + 1; // just outside, so that the part does not cover it
          const line = new THREE.Line(
            new THREE.BufferGeometry().setFromPoints(points.map((p) => new THREE.Vector3(p.x, y, p.z))),
            new THREE.LineBasicMaterial({ color: css('--w'), transparent: true, opacity: 0.45 }),
          );
          const cut = new THREE.Line(
            new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(points.length * 3 + 3), 3)),
            new THREE.LineBasicMaterial({ color: css('--hot') }),
          );
          cut.frustumCulled = false;
          group.add(line, cut);
          return { points: points.map((p) => [p.x, y, p.z] as const), cut };
        });
        this.path = { times: job.times, lines };
      }
      this.jobGroup = group;
      this.machine.add(group);
      if (focus) this.focusOn(block);
    }
    this.dirty = true;
  }

  /** The bodies of a file on the middle of the table, where a block will probably be. Sets `block` to their size. */
  private asInFile(model: Mesh[]): THREE.Group {
    const group = new THREE.Group();
    for (const { positions, indices } of model) {
      const geometry = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(positions, 3)).setIndex(indices);
      geometry.computeVertexNormals();
      group.add(new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ color: css('--fm'), side: THREE.DoubleSide, roughness: 0.75 })));
    }
    const box = new THREE.Box3().setFromObject(group);
    const size = box.getSize(new THREE.Vector3());
    const x = 300; // as for new projects
    group.position.set(x - box.min.x, (this.info.params['wire.span']!.value - size.y) / 2 - box.min.y, -box.min.z);
    this.block = { x, length: size.x, width: size.y, height: size.z };
    return group;
  }

  private focused = '';
  private block: Block | null = null;
  private foamBlock: Block | null = null;

  /** Look at the block from the front left. Stays put while only the shape changes. */
  private focusOn(block: Block): void {
    const key = JSON.stringify(block);
    if (key === this.focused) return;
    this.focused = key;
    this.look('block');
  }

  /** x runs to the right and z up in every view, like the jog buttons. */
  look(view: Look): void {
    const value = (path: string) => this.info.params[path]!.value;
    const [x0, x1, span] = [value('horizontal.min_position'), value('horizontal.max_position'), value('wire.span')];
    const { target } = this.controls;
    const from = new THREE.Vector3();
    const block = this.block ?? this.foamBlock;
    if (view === 'machine' || !block) {
      target.set((x0 + x1) / 2, value('vertical.max_position') / 4, -span / 2);
      from.set(650, 1625, 2890);
    } else {
      const { x, length, width, height } = block;
      const size = Math.max(length, width, height * 2);
      target.set(x + length / 2, height / 2, -span / 2);
      if (view === 'block') from.set(size * 0.75, size * 0.95, size * 1.7);
      else {
        // Along the wire, so that the block fills the picture
        const half = Math.tan((this.camera.fov * Math.PI) / 360);
        const across = Math.max(height, length / Math.max(this.camera.aspect, 0.1)) * 0.65;
        from.set(0, 0, width / 2 + across / half);
      }
    }
    this.camera.position.copy(target).add(from);
    this.controls.update();
    this.dirty = true;
  }

  /** Colours the part of the path that is cut after `time` seconds. */
  setDone(time: number): void {
    if (!this.path) return;
    const { times, lines } = this.path;
    let last = times.findIndex((t) => t > time) - 1;
    if (last < 0) last = time <= 0 ? 0 : times.length - 1;
    const next = Math.min(last + 1, times.length - 1);
    const part = next === last ? 0 : Math.max(0, (time - times[last]!) / (times[next]! - times[last]!));
    for (const { points, cut } of lines) {
      const position = cut.geometry.getAttribute('position') as THREE.BufferAttribute;
      for (let i = 0; i <= last; i++) position.setXYZ(i, ...points[i]!);
      const [a, b] = [points[last]!, points[next]!];
      position.setXYZ(last + 1, a[0] + (b[0] - a[0]) * part, a[1], a[2] + (b[2] - a[2]) * part);
      position.needsUpdate = true;
      cut.geometry.setDrawRange(0, time <= 0 ? 0 : last + 2);
    }
    this.dirty = true;
  }

  private resize(): void {
    const { clientWidth: width, clientHeight: height } = this.host;
    if (!width || !height) return;
    this.renderer.setSize(width, height);
    this.camera.aspect = width / height;
    // Keep the whole length in view on narrow screens
    this.camera.fov = Math.min(75, Math.max(32, 48 / Math.max(this.camera.aspect, 0.5)));
    this.camera.updateProjectionMatrix();
    this.dirty = true;
  }

  private frame(): void {
    const { shown, target } = this;
    if (shown && target) {
      for (const axis of AXES) {
        const rest = target[axis] - shown[axis];
        if (rest === 0) continue;
        shown[axis] = Math.abs(rest) < 0.05 ? target[axis] : shown[axis] + rest * 0.25;
        this.dirty = true;
      }
      if (this.dirty) this.place(shown);
    }
    for (const part of this.parts) {
      const rest = this.lift - part.position.z;
      if (rest !== 0) {
        part.position.z = Math.abs(rest) < 0.5 ? this.lift : part.position.z + rest * 0.12;
        this.dirty = true;
      }
    }
    if (!this.dirty) return;
    this.dirty = false;
    this.renderer.render(this.scene, this.camera);
  }

  private place(position: Position): void {
    const span = this.info.params['wire.span']!.value;
    const ends = [
      new THREE.Vector3(position.left_x, 0, position.left_z),
      new THREE.Vector3(position.right_x, span, position.right_z),
    ] as const;
    this.towers.forEach(({ post, head }, side) => {
      post.position.x = ends[side]!.x;
      head.position.z = ends[side]!.z;
    });
    this.wire.geometry.setPositions([...ends[0].toArray(), ...ends[1].toArray()]);
  }

  destroy(): void {
    this.renderer.setAnimationLoop(null);
    this.observer.disconnect();
    this.controls.dispose();
    dispose(this.scene);
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }
}

export function MachineView(props: {
  position: Position | null; hot: boolean; job: Job | null;
  model?: Mesh[] | null; // bodies of a file, shown while there is no job
  done: number; // seconds of the cut that are done
  className?: string;
  solid?: boolean;
  focus?: boolean; // look at the block instead of the whole machine
  instant?: boolean; // do not smooth the motion
  foam?: Foam | null; // what is really on the table, shown instead of the plan
  lifted?: boolean; // hold the finished parts above the block
}) {
  const { position, hot, job, done, solid = false, focus = false, instant = false, foam = null, lifted = false, model = null } = props;
  const host = useRef<HTMLDivElement>(null);
  const scene = useRef<Scene | null>(null);
  const [missing, setMissing] = useState(false);
  const info = useStore((s) => s.info);
  const theme = useStore((s) => s.theme); // the scene reads its colours only once

  useEffect(() => {
    if (!host.current || !info) return;
    let created: Scene;
    try {
      created = new Scene(host.current, info);
    } catch {
      setMissing(true); // no 3D graphics in this browser; everything else must go on working
      return;
    }
    scene.current = created;
    return () => {
      created.destroy();
      scene.current = null;
    };
  }, [info, theme]);

  useEffect(() => scene.current?.setMachine(position, hot, instant), [position, hot, instant, info, theme]);
  useEffect(() => scene.current?.setJob(job, solid, focus, !!foam, model), [job, solid, focus, !!foam, model, info, theme]);
  useEffect(() => scene.current?.setFoam(foam, job, lifted), [foam, job, lifted, info, theme]);
  useEffect(() => scene.current?.setDone(done), [done, job, solid, !!foam, info, theme]);

  const looks: [Look, string, string][] = [
    ['machine', mdiArrowExpandAll, 'Whole machine'], ['block', mdiCubeOutline, 'Foam block'], ['end', mdiVectorCurve, 'Along the wire'],
  ];
  return (
    <div className={`view3d ${props.className ?? ''}`}>
      <div className="canvas" ref={host} role="img" aria-label="3D view of the towers, the wire and the foam block" />
      {missing && <p className="mut pad" style={{ position: 'relative', maxWidth: 'calc(100% - 150px)' }}>This device cannot show the 3D view. Everything else works.</p>}
      <div className="looks" role="group" aria-label="View from">
        {looks.map(([look, icon, name]) => (
          <button className="ib" key={look} title={name} aria-label={name} disabled={missing || (look !== 'machine' && !job && !foam && !model)} onClick={() => scene.current?.look(look)}><Icon path={icon} /></button>
        ))}
      </div>
    </div>
  );
}
