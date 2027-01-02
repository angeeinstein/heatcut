// Asks which bodies of a STEP file shall be cut, if it holds more than one.
import { useEffect, useRef, useState } from 'react';
import type { Mesh, StepFile } from './api';
import { Dialog } from './parts';
import { useStore } from './store';

/** The numbers of the chosen bodies, or none if the file shall not be opened. */
export const askForBodies = (name: string, bodies: StepFile['bodies']): Promise<number[]> =>
  new Promise((resolve) => {
    useStore.setState({ choosing: { name, bodies, answer: (chosen) => { useStore.setState({ choosing: null }); resolve(chosen); } } });
  });

const mm = (value: number) => Number(value.toFixed(1));

/** Belongs once on the page. */
export function BodiesDialog() {
  const choosing = useStore((s) => s.choosing);
  return choosing && <Choose key={choosing.name} {...choosing} />;
}

function Choose({ name, bodies, answer }: { name: string; bodies: StepFile['bodies']; answer: (chosen: number[]) => void }) {
  const cuttable = bodies.map((body) => body.directions.some((d) => d.cuttable));
  const [chosen, setChosen] = useState(() => new Set(bodies.flatMap((_, i) => (cuttable[i] ? [i] : []))));
  const toggle = (i: number) => setChosen((old) => {
    const next = new Set(old);
    if (!next.delete(i)) next.add(i);
    return next;
  });
  const count = chosen.size;
  return (
    <Dialog title="Which parts do you want to cut?" onClose={() => answer([])}>
      <p style={{ overflowWrap: 'anywhere' }}>{name} holds {bodies.length} bodies. Each one becomes a part, and all of them go into the same block.</p>
      <div className="bodies">
        {bodies.map((body, i) => (
          <label className="li" key={i}>
            <input type="checkbox" checked={chosen.has(i)} onChange={() => toggle(i)} />
            <Picture mesh={body.mesh} />
            <span style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
              {body.name}<br />
              <span className="mut small n">{body.size.map(mm).join(' × ')} mm</span>
              {!cuttable[i] && <><br /><span className="heat small">A straight wire cannot cut it</span></>}
            </span>
          </label>
        ))}
      </div>
      <div className="row">
        <button className="btn txt" onClick={() => setChosen(new Set(count === bodies.length ? [] : bodies.keys()))}>{count === bodies.length ? 'None' : 'All'}</button>
        <span className="sp" />
        <button className="btn txt" onClick={() => answer([])}>Cancel</button>
        <button className="btn pri" disabled={!count} onClick={() => answer([...chosen].sort((a, b) => a - b))}>{count === 1 ? 'Open 1 part' : `Open ${count} parts`}</button>
      </div>
    </Dialog>
  );
}

const SIZE = [168, 120] as const;
type V = [number, number, number];

/** A small drawing of the body, seen from above at an angle. A 3D view for each would be too much for a tablet. */
function Picture({ mesh }: { mesh: Mesh }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const draw = canvas.current!.getContext('2d')!;
    const { positions, indices } = mesh;
    const [a, b] = [Math.PI / 5, Math.PI / 6];
    // To the right, up, and towards the viewer.
    const seen = (i: number): V => {
      const [x, y, z] = [positions[3 * i]!, positions[3 * i + 1]!, positions[3 * i + 2]!];
      const [right, away] = [x * Math.cos(a) + y * Math.sin(a), y * Math.cos(a) - x * Math.sin(a)];
      return [right, z * Math.cos(b) + away * Math.sin(b), z * Math.sin(b) - away * Math.cos(b)];
    };
    const points = Array.from({ length: positions.length / 3 }, (_, i) => seen(i));
    const range = (k: 0 | 1) => points.reduce(([low, high], p) => [Math.min(low, p[k]), Math.max(high, p[k])], [Infinity, -Infinity]) as [number, number];
    const [[x0, x1], [y0, y1]] = [range(0), range(1)];
    const scale = Math.min((SIZE[0] - 12) / (x1 - x0), (SIZE[1] - 12) / (y1 - y0));
    const at = ([x, y]: V) => [SIZE[0] / 2 + (x - (x0 + x1) / 2) * scale, SIZE[1] / 2 - (y - (y0 + y1) / 2) * scale] as const;
    const faces = Array.from({ length: indices.length / 3 }, (_, i) => [0, 1, 2].map((k) => points[indices[3 * i + k]!]!) as [V, V, V]);
    faces.sort((f, g) => f[0][2] + f[1][2] + f[2][2] - g[0][2] - g[1][2] - g[2][2]);
    draw.clearRect(0, 0, ...SIZE);
    for (const [p, q, r] of faces) {
      const [u, v] = [q.map((c, k) => c - p[k]!) as V, r.map((c, k) => c - p[k]!) as V];
      const normal: V = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
      const light = Math.abs(0.3 * normal[0] + 0.8 * normal[1] + 0.5 * normal[2]) / (Math.hypot(...normal) || 1);
      draw.fillStyle = draw.strokeStyle = `hsl(204 12% ${34 + 42 * light}%)`; // the stroke closes the seams
      draw.beginPath();
      for (const corner of [p, q, r]) draw.lineTo(...at(corner));
      draw.closePath();
      draw.fill();
      draw.stroke();
    }
  }, [mesh]);
  return <canvas ref={canvas} width={SIZE[0]} height={SIZE[1]} aria-hidden="true" />;
}
