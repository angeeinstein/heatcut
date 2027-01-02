// Parts that take more than one cut: large ones in several blocks, and slanted ends.
import { useState } from 'react';
import { mdiCheckCircleOutline, mdiPrinter, mdiViewSequentialOutline } from '@mdi/js';
import type { FoamSize, Job, JobSpec, PanelInfo, Pin, Project } from './api';
import { Dialog, Icon, NumberField } from './parts';
import { useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';

export type CutKind = NonNullable<JobSpec['cut']>;
interface Step { panel: number; cut: CutKind; name: string }

const mm = (value: number) => Number(value.toFixed(1));
const slanted = (panel: PanelInfo) => panel.left_slant > 0 || panel.right_slant > 0;

/** All cuts of a part, in the order they are made. */
export function stepsOf(panels: PanelInfo[]): Step[] {
  return panels.flatMap((info, panel) => {
    const block = panels.length > 1 ? `Block ${panel + 1}` : 'Block';
    const both = info.left_slant > 0 && info.right_slant > 0;
    return [
      ...(slanted(info) ? [{ panel, cut: 'ends' as const, name: `${block}, slanted ${both ? 'ends' : 'end'}` }] : []),
      { panel, cut: 'shape' as const, name: slanted(info) ? `${block}, shape` : block },
    ];
  });
}

/** The first cut after this one that is still to be made, or before it if there is none. */
export function useNext(project: Project | undefined, job: Job | null): Step | null {
  const finished = useFinished(project);
  if (!project || !job || job.spec.others?.length || job.spec.gcode) return null;
  const steps = stepsOf(job.panels);
  const at = steps.findIndex(({ panel, cut }) => panel === job.spec.panel && cut === (job.spec.cut ?? 'shape'));
  return [...steps.slice(at + 1), ...steps.slice(0, at)].find((step) => !finished(step)) ?? null;
}

/** Whether this cut of the project as it is now was finished on the chosen machine. */
function useFinished(project: Project | undefined): (step: Step) => boolean {
  const cuts = useStore((s) => s.library?.cuts);
  const target = useStore((s) => s.live?.target);
  const part = ({ shape, foam, others, placement: { turn, flip, mirror } }: JobSpec) =>
    JSON.stringify([shape, foam ?? null, others ?? [], turn ?? 0, !!flip, !!mirror]);
  const wanted = project && part(project.spec);
  const done = new Set(
    cuts?.filter((c) => c.project === project?.id && c.target === target && c.result === 'finished' && part(c.spec) === wanted)
      .map((c) => `${c.spec.panel} ${c.spec.cut ?? 'shape'}`),
  );
  return ({ panel, cut }) => done.has(`${panel} ${cut}`);
}

export function BlocksPanel({ project, spec, job, onPick }: {
  project: Project; spec: JobSpec; job: Job | null; onPick: (panel: number, cut: CutKind) => void;
}) {
  const [plan, setPlan] = useState(false);
  const finished = useFinished(project);
  const steps = stepsOf(job?.panels ?? []);
  if (!job || steps.length < 2) return null;
  const count = steps.filter(finished).length;
  const now = spec.cut ?? 'shape';
  const several = job.panels.length > 1;
  return (
    <section className="panel" aria-label="Cuts">
      <header className="ph">
        <Icon path={mdiViewSequentialOutline} /><h2>Cuts</h2><span className="sp" />
        <span className="mut small" style={{ paddingRight: 12 }}>{count} of {steps.length} done</span>
      </header>
      <div style={{ marginTop: -1, maxHeight: 300, overflow: 'auto' }}>
        {steps.map((step) => (
          <button
            className="li" key={step.name} aria-pressed={step.panel === spec.panel && step.cut === now}
            onClick={() => onPick(step.panel, step.cut)}
          >
            <span className="name">{step.name}</span>
            {finished(step)
              ? <span className="ok row small" style={{ gap: 4 }}><Icon path={mdiCheckCircleOutline} />Done</span>
              : <span className="mut small n">{mm(job.panels[step.panel]!.width)} mm</span>}
          </button>
        ))}
      </div>
      {slanted(job.panels[spec.panel] ?? job.panels[0]!) && <p className="pad mut small bt">{now === 'ends' ? ENDS : BACK}</p>}
      {several && <div className="pad bt"><button className="btn" style={{ width: '100%' }} onClick={() => setPlan(true)}>Assembly plan</button></div>}
      {plan && <AssemblyPlan name={spec.name} panels={job.panels} onClose={() => setPlan(false)} />}
    </section>
  );
}

const ENDS = 'Lay the block a quarter turn clockwise, seen from above, so that its left end points to x = 0. Leave the offcuts in place afterwards; a thin skin holds them.';
const BACK = 'Cut the slanted ends first. Then turn the block back, so that its left end is at the left tower.';

/** How the block has to lie, for the person who puts it on the table. */
export function placing(job: Job): string {
  const { block, pins } = job;
  const panel = job.parts.length === 1 && job.panels[job.spec.panel];
  const side = job.spec.cut === 'ends' ? ` ${ENDS}` : panel && slanted(panel) ? ` ${BACK}` : '';
  return `Place the block on the table from x = ${mm(block.x)} to ${mm(block.x + block.length)} mm, centred between the towers.${against(pins)}${side}`;
}

const against = (pins: Pin[]) =>
  pins.length ? ` Push it against pins in row ${pins[0]!.row}, holes ${pins.map((pin) => pin.hole).join(' and ')}, then take the pins out.` : '';

const SHEETS = { xps: [1250, 600], eps: [1000, 500] } as const;
const DEFAULT_HEIGHT = 100;

/** The foam that blocks are cut from. */
export function FoamFields({ foam, onChange }: { foam: FoamSize | null; onChange: (foam: FoamSize | null) => void }) {
  const sheet = foam && (Object.entries(SHEETS).find(([, [length, width]]) => foam.length === length && foam.width === width)?.[0] ?? 'own');
  const [own, setOwn] = useState(sheet === 'own');
  const [typed, setTyped] = useState(foam);
  const shown = foam && own ? 'own' : sheet ?? 'any';
  const set = (changes: Partial<FoamSize>) => {
    const next = { ...(typed ?? { length: 1250, width: 600, height: DEFAULT_HEIGHT }), ...changes };
    setTyped(next);
    if ([next.length, next.width, next.height].every((size) => size > 0)) onChange(next);
  };
  const choose = (value: string) => {
    setOwn(value === 'own');
    if (value === 'any') onChange(null);
    else if (value === 'own') set({});
    else {
      const [length, width] = SHEETS[value as keyof typeof SHEETS];
      set({ length, width });
    }
  };
  return (
    <>
      <label className="fd" style={{ gridColumn: '1/3' }}>
        <span>Your foam</span>
        <select value={shown} onChange={(e) => choose(e.target.value)}>
          <option value="any">Any size</option>
          <option value="xps">Sheet 1250 × 600 mm</option>
          <option value="eps">Sheet 1000 × 500 mm</option>
          <option value="own">Own size</option>
        </select>
      </label>
      {shown === 'own' && typed && (
        <>
          <NumberField label="Foam length" unit="mm" value={typed.length} onChange={(length) => set({ length })} />
          <NumberField label="Foam width" unit="mm" value={typed.width} onChange={(width) => set({ width })} />
        </>
      )}
      {foam && typed && <div style={{ gridColumn: '1/3' }}><NumberField label="Foam thickness" unit="mm" value={typed.height} onChange={(height) => set({ height })} /></div>}
    </>
  );
}

function AssemblyPlan({ name, panels, onClose }: { name: string; panels: PanelInfo[]; onClose: () => void }) {
  const ends = (panel: PanelInfo) =>
    [['left', panel.left_slant], ['right', panel.right_slant]].filter(([, angle]) => Number(angle) > 0)
      .map(([side, angle]) => `${side} end slanted by ${mm(Number(angle))}°`).join(', ');
  return (
    <Dialog title={`Assembly plan, ${name}`} className="sheet" onClose={onClose}>
      <FromAbove panels={panels} />
      <p>Write the number and L on the left end of each block before it is cut. The right end of each piece meets the left end of the next one.</p>
      <div className="scr">
        <table className="tbl n">
          <thead><tr><th>Piece</th><th>Length</th><th>Smallest foam block</th><th>Joins</th></tr></thead>
          <tbody>
            {panels.map((panel, i) => (
              <tr key={i}>
                <td>{i + 1}</td>
                <td>{mm(panel.width)} mm</td>
                <td>{panel.block && `${mm(panel.block.width)} × ${panel.block.length} × ${panel.block.height} mm`}</td>
                <td>{[i > 0 && `left to ${i}`, i < panels.length - 1 && `right to ${i + 2}`, ends(panel)].filter(Boolean).join(', ')}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="row noprint">
        <span className="sp" />
        <button className="btn txt" onClick={onClose}>Close</button>
        {!TOUCHSCREEN && <button className="btn pri" onClick={() => window.print()}><Icon path={mdiPrinter} />Print</button>}
      </div>
    </Dialog>
  );
}

/** All pieces side by side, seen from above, with the left end on the left. */
function FromAbove({ panels }: { panels: PanelInfo[] }) {
  const total = Math.max(...panels.map((p) => p.starts_at + p.width));
  const gap = total / 80;
  const xs = panels.flatMap((p) => p.seen_from_above.map(([x]) => x));
  const [low, high] = [Math.min(...xs), Math.max(...xs)];
  const width = total + gap * (panels.length - 1);
  const size = Math.min(width / 28, (high - low) / 2);
  return (
    <svg viewBox={`${-gap} ${-gap} ${width + 2 * gap} ${high - low + 2 * gap}`} className="v" style={{ maxHeight: 320 }} role="img" aria-label="The pieces from above">
      {panels.map((panel, i) => {
        const points = panel.seen_from_above.map(([x, y]) => [y + i * gap, high - x] as const);
        const middle = (k: 0 | 1) => points.reduce((sum, p) => sum + p[k], 0) / points.length;
        return (
          <g key={i}>
            <path className="fm" d={`M${points.map((p) => p.join(' ')).join('L')}Z`} />
            <text x={middle(0)} y={middle(1)} fontSize={size} textAnchor="middle" dominantBaseline="central" fill="#111">{i + 1}</text>
          </g>
        );
      })}
    </svg>
  );
}
