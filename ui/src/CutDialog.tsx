import { useEffect, useMemo, useState } from 'react';
import type { Job, JobSpec, Setting } from './api';
import { post } from './api';
import { PaceChoice, Photo } from './paces';
import { placing } from './Blocks';
import { Dialog, duration } from './parts';
import { go, run, useStore } from './store';

export interface Cut { spec: JobSpec; project: string | null }

/** Last question before the towers move and the wire gets hot. */
export function CutDialog({ spec: planned, project, onClose }: Cut & { onClose: () => void }) {
  const [setting, setSetting] = useState<Setting | null>(null); // chosen for this cut only
  const spec = useMemo(() => (setting ? { ...planned, cutting: { ...planned.cutting, ...setting } } : planned), [planned, setting]);
  const library = useStore((s) => s.library);
  const materialId = library?.projects.find((p) => p.id === project)?.material;
  const material = library?.materials.find((m) => m.id === materialId);
  const test = spec.shape.kind === 'foam_test' ? spec.shape : null;
  const state = useStore((s) => s.live?.machine?.state);
  const action = useStore((s) => s.live?.action ?? null);
  const simulated = useStore((s) => s.live?.target === 'simulator');
  const position = useStore((s) => JSON.stringify(s.live?.machine?.position));
  const [sliced, setSliced] = useState<{ job: Job; from: JobSpec } | null>(null);
  const job = sliced?.from === spec ? sliced.job : null;
  const [problem, setProblem] = useState<string | null>(null);
  const [placed, setPlaced] = useState(false);
  const [starting, setStarting] = useState(false);

  useEffect(() => {
    let current = true;
    const old = new AbortController();
    setProblem(null);
    Promise.all([
      post<Job>('/job/preview', spec, old.signal), post<{ blocked: string | null }>('/job/ready', spec, old.signal),
    ]).then(
      ([preview, { blocked }]) => {
        if (!current) return;
        setSliced({ job: preview, from: spec });
        setProblem(blocked);
      },
      (error: Error) => current && setProblem(error.message),
    );
    return () => { current = false; old.abort(); };
  }, [spec, state, position]);

  const block = job?.block ?? spec.block;
  const wait = action !== null ? `Wait until “${action}” has ended.` : reasonNotReady(state);
  // Why the button cannot be used yet. It stands beside it, so that nothing moves when it goes away.
  const hint = problem ?? wait ? '' : !job ? 'Working out the cut…' : !placed && !simulated ? 'Tick the box first' : '';
  const start = async () => {
    setStarting(true);
    const query = project ? `?project=${project}` : '';
    if (await run(() => post(`/job/start${query}`, spec))) {
      onClose();
      go('dashboard');
    } else setStarting(false);
  };
  return (
    <Dialog title={`Cut ${spec.name}`} onClose={onClose}>
      {simulated ? <p>The simulator puts a block of {block.length} × {block.width} × {block.height} mm on its table and cuts it.</p> : <p>
        {job && placing(job)} It must be {block.length} mm long, {block.width} mm wide and {block.height} mm high. The towers will move, and the wire gets hot.
      </p>}
      {material && !test && !spec.gcode && (
        <div className="row" style={{ alignItems: 'flex-start' }}>
          <Photo material={material} />
          <div style={{ flex: 1, minWidth: 0 }}><PaceChoice material={material} cutting={spec.cutting} onChange={setSetting} /></div>
        </div>
      )}
      <p className="mut n">{test ? `${test.strips.length} strips at different speeds` : `${spec.cutting.speed} mm/s at ${spec.cutting.power} W`}{job && `, about ${duration(job.cutting_time)}`}{job && job.panels.length > 1 && `. This is piece ${spec.panel + 1} of ${job.panels.length}.`}</p>
      {(problem ?? wait) && <p className="er" role="alert">{problem ?? wait}</p>}
      {!simulated && <label className="row" style={{ minHeight: 40, cursor: 'pointer' }}>
        <input type="checkbox" checked={placed} onChange={(e) => setPlaced(e.target.checked)} />
        The block is in place and the table is clear
      </label>}
      <div className="row">
        <span className="mut" role="status" style={{ flex: 1 }}>{hint}</span>
        <button className="btn txt" onClick={onClose}>Back</button>
        <button className="btn pri" disabled={(!placed && !simulated) || !job || !!problem || !!wait || starting} onClick={start}>
          {starting ? 'Starting…' : 'Start cut'}
        </button>
      </div>
    </Dialog>
  );
}

export const reasonNotReady = (state: string | undefined) =>
  state === 'idle' ? null
  : state === undefined ? 'The machine is not connected.'
  : state === 'not_homed' ? 'Home the machine first.'
  : state === 'homing' || state === 'jogging' ? 'Wait until the machine stands still.'
  : state === 'alarm' || state === 'emergency_stop' ? 'Reset the machine first.'
  : 'A cut is running.';
