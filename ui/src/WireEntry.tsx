// Where the wire comes into the part, and where it cuts through the part to reach a hole.
import { useRef, useState } from 'react';
import type { PointerEvent } from 'react';
import { mdiLocationEnter, mdiRestore } from '@mdi/js';
import type { Job, JobSpec, Point } from './api';
import { Fold, Icon } from './parts';

/** The way into the part, or to the hole with this number in `Job.target`. */
export type Way = 'part' | number;

export interface EntryProps {
  spec: JobSpec;
  job: Job | null;
  picked: Way | null;
  onPick: (way: Way) => void;
  onChange: (changes: Partial<JobSpec>) => void;
}

const holesOf = (job: Job | null): number[] => (job?.target ?? []).flatMap((ring, i) => (ring.hole ? [i] : []));

const chosen = (spec: JobSpec, way: Way): Point | null =>
  (way === 'part' ? spec.entry : spec.hole_entries?.find((entry) => entry.hole === way)?.start) ?? null;

/** The change that lets this way start at a point, or null for automatic. */
function starting(spec: JobSpec, way: Way, start: Point | null): Partial<JobSpec> {
  if (way === 'part') return { entry: start };
  const others = (spec.hole_entries ?? []).filter((entry) => entry.hole !== way);
  return { hole_entries: start ? [...others, { hole: way, start }] : others };
}

/** A click changes a hole first, because that cut stays visible in the part. */
const current = (job: Job | null, picked: Way | null): Way => {
  const holes = holesOf(job);
  return picked === 'part' || (picked !== null && holes.includes(picked)) ? picked : holes[0] ?? 'part';
};

export function EntryPanel({ spec, job, picked, onPick, onChange, show }: EntryProps & { show: boolean }) {
  const now = current(job, picked);
  const ways: [Way, string][] = [['part', 'Into the part'], ...holesOf(job).map((hole, i): [Way, string] => [hole, `To hole ${i + 1}`])];
  return (
    <section className="panel" aria-label="Wire entry">
      <Fold id="entry" show={show} title={<span className="row"><Icon path={mdiLocationEnter} />Wire entry</span>} summary={ways.some(([way]) => chosen(spec, way)) ? 'Chosen' : 'Automatic'}>
      <div>
        {ways.map(([way, name]) => (
          <div className="row" key={way}>
            <button className="li" style={{ flex: 1, minWidth: 0 }} aria-pressed={way === now} disabled={!job} onClick={() => onPick(way)}>
              <span className="name">{name}</span>
              <span className="mut small">{chosen(spec, way) ? 'Chosen' : 'Automatic'}</span>
            </button>
            <button
              className="ib" title="Choose automatically" aria-label={`${name}: choose automatically`} disabled={!chosen(spec, way)}
              onClick={() => onChange(starting(spec, way, null))}
            ><Icon path={mdiRestore} /></button>
          </div>
        ))}
      </div>
      </Fold>
    </section>
  );
}

const draw = (points: Point[], close = true) => (points.length ? `M${points.map(([x, z]) => `${x} ${-z}`).join('L')}${close ? 'Z' : ''}` : '');

function middle(points: Point[]): Point {
  const [xs, zs] = [points.map((p) => p[0]), points.map((p) => p[1])];
  return [(Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...zs) + Math.max(...zs)) / 2];
}

function closest([x, z]: Point, outlines: Point[][]): Point {
  let best: Point = [x, z];
  let least = Infinity;
  for (const outline of outlines) {
    outline.forEach(([ax, az], i) => {
      const [bx, bz] = outline[(i + 1) % outline.length]!;
      const [dx, dz] = [bx - ax, bz - az];
      const part = Math.min(1, Math.max(0, ((x - ax) * dx + (z - az) * dz) / (dx * dx + dz * dz || 1)));
      const at: Point = [ax + dx * part, az + dz * part];
      const distance = Math.hypot(at[0] - x, at[1] - z);
      if (distance < least) [best, least] = [at, distance];
    });
  }
  return best;
}

/** The left end of the part with the way of the wire. A click or a drag moves the start of the picked way. */
export function EntryView({ spec, job, picked, onPick, onChange }: EntryProps) {
  const svg = useRef<SVGSVGElement>(null);
  const [dragged, setDragged] = useState<{ way: Way; at: Point } | null>(null);
  if (!job) return <div className="view3d tall" />;
  const { block } = job.spec;
  const holes = holesOf(job);
  const now = current(job, picked);
  const [cx, cz] = middle(job.target.flatMap((ring) => ring.left));
  const inwards = job.part_left_y / block.width; // the path is known on the foam faces
  const path = job.path_left.map(([x, z], i): Point => {
    const [rx, rz] = job.path_right[i]!;
    return [x + (rx - x) * inwards, z + (rz - z) * inwards];
  });
  const edge = Math.max(block.length, block.height) * 0.05 + 16;
  const view = [block.x - edge, -block.height - edge, block.length + 2 * edge, block.height + 2 * edge] as const;
  const mark = Math.max(view[2], view[3]) / 130;

  const snap = (e: PointerEvent, way: Way): Point => {
    const at = new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.current!.getScreenCTM()!.inverse());
    return closest([at.x, -at.y], job.target.filter((ring, i) => (way === 'part' ? !ring.hole : i !== way)).map((ring) => ring.left));
  };
  const down = (e: PointerEvent, way: Way) => {
    e.stopPropagation();
    svg.current!.setPointerCapture(e.pointerId);
    onPick(way);
    setDragged({ way, at: snap(e, way) });
  };
  const start = (way: Way): Point => {
    if (dragged?.way === way) return dragged.at;
    const wish = chosen(spec, way);
    if (wish) return [wish[0] + cx, wish[1] + cz];
    return (way === 'part' ? job.entry[0] : job.slits.find((slit) => slit.hole === way)?.left[0]) ?? [cx, cz];
  };
  const reached = holes.filter((hole) => chosen(spec, hole) || job.slits.some((slit) => slit.hole === hole));

  return (
    <>
      <svg
        ref={svg} className="view3d tall end" style={spec.gcode ? { pointerEvents: 'none' } : undefined} viewBox={view.join(' ')} role="img" aria-label="Left end of the block with the way of the wire"
        onPointerDown={(e) => down(e, now)}
        onPointerMove={(e) => { if (dragged) setDragged({ way: dragged.way, at: snap(e, dragged.way) }); }}
        onPointerUp={() => {
          if (dragged) onChange(starting(spec, dragged.way, [dragged.at[0] - cx, dragged.at[1] - cz]));
          setDragged(null);
        }}
        onPointerCancel={() => setDragged(null)}
      >
        <rect x={block.x} y={-block.height} width={block.length} height={block.height} fill="var(--bk)" fillOpacity={0.12} stroke="var(--bk)" vectorEffect="non-scaling-stroke" />
        <path className="fm" fillRule="evenodd" d={job.target.map((ring) => draw(ring.left)).join('')} />
        <path className="wh" d={draw(path, false)} strokeWidth={1.5} vectorEffect="non-scaling-stroke" />
        {holes.map((hole, i) => {
          const [x, z] = middle(job.target[hole]!.left);
          return <text key={hole} x={x} y={-z} fontSize={mark * 3} fill="var(--t)" textAnchor="middle" dominantBaseline="central">{i + 1}</text>;
        })}
        {(['part', ...reached] as Way[]).map((way) => {
          const [x, z] = start(way);
          return (
            <g key={way} className="hole" onPointerDown={(e) => down(e, way)}>
              <circle cx={x} cy={-z} r={mark * 3} fill="transparent" />
              <circle cx={x} cy={-z} r={mark} fill={way === now ? 'var(--ac)' : 'var(--b)'} stroke="var(--t)" strokeWidth={1.5} vectorEffect="non-scaling-stroke" />
            </g>
          );
        })}
      </svg>
      <p className="pad bt mut small">
        Seen from the left. {spec.gcode ? 'The way of the wire comes from the edited G-code.' : now === 'part'
          ? 'Click on the outline where the wire should come into the part.'
          : `Click on an outline where the cut to hole ${holes.indexOf(now) + 1} should start.`}
      </p>
    </>
  );
}
