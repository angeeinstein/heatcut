// The block seen from the left, where the parts can be moved.
import { useMemo, useRef, useState } from 'react';
import type { PointerEvent } from 'react';
import type { BlockPart, Job, JobSpec, Placement, Point, Ring } from './api';
import { partsOf } from './api';

const draw = (points: Point[]) => (points.length ? `M${points.map(([x, z]) => `${x} ${-z}`).join('L')}Z` : '');

/** Middle of the box around both ends, which is what a placement moves. */
function middleOf(rings: Ring[]): Point {
  const points = rings.flatMap((ring) => [...ring.left, ...ring.right]);
  const half = (k: 0 | 1) => {
    const values = points.map((p) => p[k]);
    return (values.reduce((a, b) => Math.min(a, b)) + values.reduce((a, b) => Math.max(a, b))) / 2;
  };
  return [half(0), half(1)];
}

/** Outlines that lie as `from` says, turned as `to` says, with their middle at `middle`.
 *  The same as `turned_panel` in the slicer. */
function posed(rings: Ring[], from: Placement, to: Placement, middle: Point): Ring[] {
  const turned = (points: Point[]): Point[] => {
    const [a, b] = [((from.turn ?? 0) * Math.PI) / 180, ((to.turn ?? 0) * Math.PI) / 180];
    const side = (!from.mirror === !from.flip) === (!to.mirror === !to.flip) ? 1 : -1;
    return points.map(([x, z]) => {
      const x0 = side * (x * Math.cos(a) + z * Math.sin(a));
      const z0 = z * Math.cos(a) - x * Math.sin(a);
      return [x0 * Math.cos(b) - z0 * Math.sin(b), x0 * Math.sin(b) + z0 * Math.cos(b)];
    });
  };
  const swap = !from.flip !== !to.flip;
  const result = rings.map((ring) => ({
    ...ring, left: turned(swap ? ring.right : ring.left), right: turned(swap ? ring.left : ring.right),
  }));
  const [x, z] = middleOf(result);
  const move = (points: Point[]) => points.map((p): Point => [p[0] + middle[0] - x, p[1] + middle[1] - z]);
  return result.map((ring) => ({ ...ring, left: move(ring.left), right: move(ring.right) }));
}

const sameShape = (a: BlockPart, b: BlockPart) => a.panel === b.panel && JSON.stringify(a.shape) === JSON.stringify(b.shape);

export function LayoutView({ spec, job, active, onActive, onMove }: {
  spec: JobSpec; job: Job | null; active: number; onActive: (part: number) => void; onMove: (part: number, to: Partial<Placement>) => void;
}) {
  const svg = useRef<SVGSVGElement>(null);
  const [drag, setDrag] = useState<{ part: number; from: Point; by: Point } | null>(null);
  /** The last answer of the slicer may be older than what was moved, turned, added or removed since. */
  const shown = useMemo(() => {
    if (!job) return [];
    const wanted = partsOf(spec);
    const drawn = partsOf(job.spec);
    const middle = (b: JobSpec['block']): Point => [b.x + b.length / 2, b.height / 2];
    const [now, before] = [middle(spec.block), middle(job.spec.block)];
    return wanted.map((part, i) => {
      const same = drawn[i] && sameShape(part, drawn[i]) ? i : drawn.findIndex((other) => sameShape(part, other));
      const k = same < 0 ? i : same;
      const rings = job.parts[k]?.rings;
      const old = drawn[k]?.placement;
      if (!rings?.length || !old) return null;
      const { x, z } = part.placement;
      const [cx, cz] = middleOf(rings);
      // Only with several parts do places count from the middle of the block.
      const at: Point = wanted.length > 1 ? [now[0] + x, now[1] + z] : [cx + x - old.x + now[0] - before[0], cz + z - old.z + now[1] - before[1]];
      return posed(rings, old, part.placement, at);
    });
  }, [spec, job]);
  if (!job) return <div className="view3d tall" />;
  const { block } = spec;
  const wanted = partsOf(spec);
  const edge = Math.max(block.length, block.height) * 0.05 + 16;
  const view = [block.x - edge, -block.height - edge, block.length + 2 * edge, block.height + 2 * edge];

  const at = (e: PointerEvent): Point => {
    const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.current!.getScreenCTM()!.inverse());
    return [p.x, -p.y];
  };
  const drop = () => {
    if (drag && Math.hypot(...drag.by) > 0.05) {
      const { x, z } = wanted[drag.part]!.placement;
      const round = (value: number) => Math.round(value * 10) / 10;
      onMove(drag.part, { x: round(x + drag.by[0]), z: round(z + drag.by[1]) });
    }
    setDrag(null);
  };

  return (
    <>
      <svg
        ref={svg} className="view3d tall end parts" viewBox={view.join(' ')} role="img" aria-label="Left side of the block with its parts"
        style={spec.gcode ? { pointerEvents: 'none' } : undefined}
        onPointerMove={(e) => {
          if (!drag) return;
          const [x, z] = at(e);
          setDrag({ ...drag, by: [x - drag.from[0], z - drag.from[1]] });
        }}
        onPointerUp={drop} onPointerCancel={() => setDrag(null)}
      >
        <rect x={block.x} y={-block.height} width={block.length} height={block.height} fill="var(--bk)" fillOpacity={0.12} stroke="var(--bk)" vectorEffect="non-scaling-stroke" />
        {shown.map((rings, i) => {
          if (!rings) return null;
          const [x, z] = drag?.part === i ? drag.by : [0, 0];
          const outer = rings.filter((ring) => !ring.hole).flatMap((ring) => ring.left);
          const [xs, zs] = [outer.map((p) => p[0]), outer.map((p) => p[1])];
          const size = Math.max(view[2]!, view[3]!) / 40;
          return (
            <g
              key={i} className="hole" transform={`translate(${x} ${-z})`}
              onPointerDown={(e) => {
                svg.current!.setPointerCapture(e.pointerId);
                onActive(i);
                setDrag({ part: i, from: at(e), by: [0, 0] });
              }}
            >
              <path className="fm" fillRule="evenodd" d={rings.map((ring) => draw(ring.left)).join('')} stroke={i === active ? 'var(--ac)' : 'none'} strokeWidth={2.5} vectorEffect="non-scaling-stroke" />
              <path d={rings.map((ring) => draw(ring.right)).join('')} fill="transparent" stroke="var(--t)" strokeOpacity={0.45} vectorEffect="non-scaling-stroke" />
              {shown.length > 1 && (
                <text
                  x={(Math.min(...xs) + Math.max(...xs)) / 2} y={-(Math.min(...zs) + Math.max(...zs)) / 2} fontSize={size}
                  fill="var(--t)" stroke="var(--bg)" strokeWidth={size / 5} paintOrder="stroke" textAnchor="middle" dominantBaseline="central"
                >{i + 1}</text>
              )}
            </g>
          );
        })}
      </svg>
      <p className="pad bt mut small">
        Seen from the left. The thin line is the right end of the part.{spec.gcode ? '' : ' Drag a part to move it.'}
      </p>
    </>
  );
}
