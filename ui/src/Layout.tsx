// The block seen from the left, where the parts can be moved.
import { useRef, useState } from 'react';
import type { PointerEvent } from 'react';
import type { Job, JobSpec, Placement, Point } from './api';
import { partsOf } from './api';

const draw = (points: Point[]) => (points.length ? `M${points.map(([x, z]) => `${x} ${-z}`).join('L')}Z` : '');

export function LayoutView({ spec, job, active, onActive, onMove }: {
  spec: JobSpec; job: Job | null; active: number; onActive: (part: number) => void; onMove: (part: number, to: Partial<Placement>) => void;
}) {
  const svg = useRef<SVGSVGElement>(null);
  const [drag, setDrag] = useState<{ part: number; from: Point; by: Point } | null>(null);
  if (!job) return <div className="view3d tall" />;
  const { block } = spec;
  const wanted = partsOf(spec);
  const drawn = partsOf(job.spec);
  const middle = (b: JobSpec['block']): Point => [b.x + b.length / 2, b.height / 2];
  const [now, before] = [middle(block), middle(job.spec.block)];
  const edge = Math.max(block.length, block.height) * 0.05 + 16;
  const view = [block.x - edge, -block.height - edge, block.length + 2 * edge, block.height + 2 * edge];

  const at = (e: PointerEvent): Point => {
    const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.current!.getScreenCTM()!.inverse());
    return [p.x, -p.y];
  };
  /** The last answer of the slicer may be older than what was moved since. */
  const shift = (i: number): Point => {
    const [a, b] = [wanted[i]!.placement, drawn[i]!.placement];
    const by = drag?.part === i ? drag.by : [0, 0];
    return [a.x - b.x + now[0] - before[0] + by[0]!, a.z - b.z + now[1] - before[1] + by[1]!];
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
        {job.parts.map(({ rings }, i) => {
          if (!wanted[i] || !drawn[i]) return null;
          const [x, z] = shift(i);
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
              {job.parts.length > 1 && (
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
