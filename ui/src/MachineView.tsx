import { useEffect, useRef } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import type { Job, MachineInfo, Position } from './api';
import { AXES } from './api';
import { useStore } from './store';

// Machine x (travel), y (along the wire) and z (up) in mm. The scene is rotated once so that
// machine coordinates can be used everywhere; nothing is mirrored.

const css = (name: string) =>
  new THREE.Color(getComputedStyle(document.documentElement).getPropertyValue(name).trim());

function label(text: string, color: THREE.Color): THREE.Sprite {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 64;
  const context = canvas.getContext('2d')!;
  context.font = '600 44px Barlow, sans-serif';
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

class Scene {
  private readonly renderer: THREE.WebGLRenderer;
  private readonly scene = new THREE.Scene();
  private readonly camera = new THREE.PerspectiveCamera(35, 1, 10, 20000);
  private readonly controls: OrbitControls;
  private readonly machine = new THREE.Group();
  private readonly towers: { post: THREE.Object3D; head: THREE.Object3D }[] = [];
  private readonly wire: THREE.Mesh<THREE.CylinderGeometry, THREE.MeshBasicMaterial>;
  private jobGroup: THREE.Group | null = null;
  private shown: Position | null = null;
  private target: Position | null = null;
  private dirty = true;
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

    const muted = css('--muted');
    const solid = (color: string) => new THREE.MeshStandardMaterial({ color: css(color), roughness: 0.8 });
    const table = new THREE.Mesh(new THREE.BoxGeometry(x1 - x0 + 80, span - 120, 30), solid('--line'));
    table.position.set((x0 + x1) / 2, span / 2, -16);
    this.machine.add(table);

    // A line every 100 mm along the travel, with the zero marked
    const lines: number[] = [];
    for (let x = x0; x <= x1; x += 100) lines.push(x, 60, 0, x, span - 60, 0);
    const grid = new THREE.LineSegments(
      new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(lines, 3)),
      new THREE.LineBasicMaterial({ color: css('--faint') }),
    );
    this.machine.add(grid);

    [0, span].forEach((y, side) => {
      const rail = new THREE.Mesh(new THREE.BoxGeometry(x1 - x0 + 160, 30, 20), solid('--faint'));
      const outside = side === 0 ? y - 45 : y + 45;
      rail.position.set((x0 + x1) / 2, outside, -20);
      const post = new THREE.Group();
      const column = new THREE.Mesh(new THREE.BoxGeometry(50, 40, height + 80), new THREE.MeshStandardMaterial({
        color: css('--muted'), transparent: true, opacity: 0.4, depthWrite: false, // never hide the wire
      }));
      column.position.set(0, outside, height / 2 + 10);
      const sign = label(side === 0 ? 'L' : 'R', muted);
      sign.position.set(0, outside, height + 120);
      const head = new THREE.Mesh(new THREE.BoxGeometry(70, 70, 40), solid('--accent'));
      head.position.set(0, side === 0 ? y - 35 : y + 35, 0);
      post.add(column, sign, head);
      this.machine.add(rail, post);
      this.towers.push({ post, head });
    });

    const cylinder = new THREE.CylinderGeometry(2.5, 2.5, 1, 8);
    this.wire = new THREE.Mesh(cylinder, new THREE.MeshBasicMaterial({ color: css('--fg') }));
    this.machine.add(this.wire);

    // Seen from the left tower and above: x runs to the right and z up, like the jog buttons.
    this.camera.position.set((x0 + x1) / 2 + 650, 1750, 2350);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.target.set((x0 + x1) / 2, height / 4, -span / 2);
    this.controls.maxPolarAngle = Math.PI / 2;
    this.controls.minDistance = 200;
    this.controls.maxDistance = 8000;
    this.controls.addEventListener('change', () => (this.dirty = true));
    this.controls.update();

    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(host);
    this.resize();
    this.renderer.setAnimationLoop(() => this.frame());
  }

  setMachine(position: Position | null, hot: boolean): void {
    this.target = position;
    if (!this.shown && position) this.shown = { ...position };
    this.wire.material.color = css(hot ? '--hot' : '--fg');
    this.wire.scale.x = this.wire.scale.z = hot ? 1.6 : 1;
    this.wire.visible = position !== null;
    for (const { post } of this.towers) post.visible = position !== null;
    this.dirty = true;
  }

  setJob(job: Job | null): void {
    if (this.jobGroup) {
      this.machine.remove(this.jobGroup);
      dispose(this.jobGroup);
      this.jobGroup = null;
    }
    if (job) {
      const { block } = job.spec;
      const middle = this.info.params['wire.span']!.value / 2;
      const near = middle - block.width / 2;
      const far = middle + block.width / 2;
      const group = new THREE.Group();

      const box = new THREE.BoxGeometry(block.length, block.width, block.height);
      const foam = new THREE.Mesh(
        box,
        new THREE.MeshStandardMaterial({ color: css('--foam'), transparent: true, opacity: 0.28, depthWrite: false }),
      );
      const edges = new THREE.LineSegments(
        new THREE.EdgesGeometry(box),
        new THREE.LineBasicMaterial({ color: css('--foam') }),
      );
      for (const part of [foam, edges]) {
        part.position.set(block.x + block.length / 2, middle, block.height / 2);
      }

      const vertices: number[] = [];
      const index: number[] = [];
      job.left_face.forEach(([x, z], i) => {
        const [rx, rz] = job.right_face[i]!;
        vertices.push(x, near, z, rx, far, rz);
        if (i > 0) index.push(2 * i - 2, 2 * i - 1, 2 * i, 2 * i - 1, 2 * i + 1, 2 * i);
      });
      const surface = new THREE.BufferGeometry();
      surface.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
      surface.setIndex(index);
      surface.computeVertexNormals();
      const cut = new THREE.Mesh(
        surface,
        new THREE.MeshStandardMaterial({ color: css('--cut'), side: THREE.DoubleSide, roughness: 0.7 }),
      );
      group.add(cut, foam, edges);
      for (const [face, y] of [[job.left_face, near], [job.right_face, far]] as const) {
        const points = face.map(([x, z]) => new THREE.Vector3(x, y, z));
        group.add(new THREE.Line(
          new THREE.BufferGeometry().setFromPoints(points),
          new THREE.LineBasicMaterial({ color: css('--fg') }),
        ));
      }
      this.jobGroup = group;
      this.machine.add(group);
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
    const along = ends[1].clone().sub(ends[0]);
    this.wire.position.copy(ends[0]).addScaledVector(along, 0.5);
    this.wire.scale.y = along.length();
    this.wire.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), along.normalize());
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

export function MachineView() {
  const host = useRef<HTMLDivElement>(null);
  const scene = useRef<Scene | null>(null);
  const info = useStore((s) => s.info);
  const machine = useStore((s) => s.live?.machine ?? null);
  const job = useStore((s) => s.job);

  useEffect(() => {
    if (!host.current || !info) return;
    const created = new Scene(host.current, info);
    scene.current = created;
    created.setJob(useStore.getState().job);
    return () => {
      created.destroy();
      scene.current = null;
    };
  }, [info]);

  useEffect(() => {
    scene.current?.setMachine(machine?.position ?? null, (machine?.heater.commanded_power ?? 0) > 0);
  }, [machine, info]);

  useEffect(() => scene.current?.setJob(job), [job]);

  return <div className="view3d" ref={host} role="img" aria-label="3D view of the towers, the wire and the foam block" />;
}
