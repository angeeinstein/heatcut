import { useEffect, useRef, useState } from 'react';
import type { Job, JobSpec, Shape } from './api';
import { get, post } from './api';
import { Choice, NumberField, duration } from './parts';
import { run, useStore } from './store';

const DEFAULT_SHAPES: { [K in Shape['kind']]: Extract<Shape, { kind: K }> } = {
  wing: { kind: 'wing', airfoil: '2412', left_chord: 250, right_chord: 180, sweep: 30 },
  rectangle: { kind: 'rectangle', length: 200, height: 40 },
  circle: { kind: 'circle', diameter: 60 },
};

const DEFAULT_JOB: JobSpec = {
  name: 'Wing',
  shape: DEFAULT_SHAPES.wing,
  block: { x: 300, length: 350, height: 80, width: 600 },
  speed: 2.5, // the reference cut: 150 mm/min at about 33 W
  power: 33,
};

const NAMES = { wing: 'Wing', rectangle: 'Rectangle', circle: 'Circle' };
const STORAGE = 'heatcut.job';

function savedJob(): JobSpec {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE) ?? '') as Partial<JobSpec>;
    if (saved.shape && saved.shape.kind in DEFAULT_SHAPES && saved.block) return { ...DEFAULT_JOB, ...saved };
  } catch { /* nothing usable stored */ }
  return DEFAULT_JOB;
}

export function CutPanel() {
  const machine = useStore((s) => s.live?.machine ?? null);
  const active = machine !== null && ['running', 'pausing', 'paused', 'resuming'].includes(machine.state);
  return active ? <Running /> : <Prepare />;
}

function Running() {
  const machine = useStore((s) => s.live?.machine);
  const job = useStore((s) => s.job);
  const setJob = useStore((s) => s.setJob);

  // Show what is really being cut, also on a screen that did not start it.
  useEffect(() => {
    get<Job | null>('/job').then((current) => current && setJob(current), () => undefined);
  }, [setJob]);

  if (!machine) return null;
  const { program, state } = machine;
  const heading = {
    running: 'Cutting', pausing: 'Pausing', paused: 'Paused', resuming: 'Heating the wire',
  }[state as 'running'] ?? '';
  return (
    <section>
      <h2>{heading}</h2>
      <p className="muted">{job?.spec.name ?? program?.name}</p>
      {program && (
        <>
          <progress value={program.line} max={program.total_lines} aria-label="Progress" />
          <p className="num">Step {program.line} of {program.total_lines}</p>
        </>
      )}
      {state === 'paused' && <p>The wire is off. It is heated again before the cut continues.</p>}
      <div className="buttons">
        {state === 'paused'
          ? <button className="primary" onClick={() => run(() => post('/job/resume'))}>Continue</button>
          : <button className="primary" disabled={state !== 'running'} onClick={() => run(() => post('/job/pause'))}>Pause</button>}
        <button onClick={() => run(() => post('/cancel'))}>Cancel job</button>
      </div>
      <p className="muted small">After cancelling, the wire is still in the foam and cold. Move it out by hand.</p>
    </section>
  );
}

function Prepare() {
  const [spec, setSpec] = useState(savedJob);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const info = useStore((s) => s.info);
  const state = useStore((s) => s.live?.machine?.state);
  const job = useStore((s) => s.job);
  const setJob = useStore((s) => s.setJob);
  const [previewed, setPreviewed] = useState<JobSpec | null>(null);

  useEffect(() => {
    localStorage.setItem(STORAGE, JSON.stringify(spec));
    let current = true;
    const timer = setTimeout(async () => {
      try {
        const preview = await post<Job>('/job/preview', spec);
        if (!current) return;
        setJob(preview);
        setPreviewed(spec);
        setError(null);
      } catch (reason) {
        if (current) setError(reason instanceof Error ? reason.message : String(reason));
      }
    }, 200);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [spec, setJob]);

  const { shape, block } = spec;
  const change = (changes: Partial<JobSpec>) => setSpec((s) => ({ ...s, ...changes }));
  const changeShape = (changes: Partial<Shape>) => change({ shape: { ...shape, ...changes } as Shape });
  const changeBlock = (changes: Partial<JobSpec['block']>) => change({ block: { ...block, ...changes } });
  const ready = state === 'idle' && !error && previewed === spec;

  const start = async () => {
    dialog.current?.close();
    setStarting(true);
    await run(() => post('/job/start', spec));
    setStarting(false);
  };

  return (
    <section>
      <h2>New cut</h2>
      <Choice
        label="Shape" value={shape.kind}
        options={(['wing', 'rectangle', 'circle'] as const).map((kind) => [kind, NAMES[kind]])}
        onChange={(kind) => change({ shape: DEFAULT_SHAPES[kind], name: NAMES[kind] })}
      />
      <div className="fields">
        {shape.kind === 'wing' && (
          <>
            <div className="field">
              <label htmlFor="airfoil">Airfoil</label>
              <div className="with-unit">
                <span>NACA</span>
                <input
                  id="airfoil" inputMode="numeric" maxLength={4} value={shape.airfoil}
                  onChange={(e) => changeShape({ airfoil: e.target.value.replace(/\D/g, '') })}
                />
              </div>
            </div>
            <NumberField label="Sweep" unit="mm" value={shape.sweep} onChange={(sweep) => changeShape({ sweep })} />
            <NumberField label="Left chord" unit="mm" min={1} value={shape.left_chord} onChange={(left_chord) => changeShape({ left_chord })} />
            <NumberField label="Right chord" unit="mm" min={1} value={shape.right_chord} onChange={(right_chord) => changeShape({ right_chord })} />
          </>
        )}
        {shape.kind === 'rectangle' && (
          <>
            <NumberField label="Length" unit="mm" min={1} value={shape.length} onChange={(length) => changeShape({ length })} />
            <NumberField label="Height" unit="mm" min={1} value={shape.height} onChange={(height) => changeShape({ height })} />
          </>
        )}
        {shape.kind === 'circle' && (
          <NumberField label="Diameter" unit="mm" min={1} value={shape.diameter} onChange={(diameter) => changeShape({ diameter })} />
        )}
      </div>

      <h3>Foam block</h3>
      <div className="fields">
        <NumberField label="Starts at x" unit="mm" min={0} value={block.x} onChange={(x) => changeBlock({ x })} />
        <NumberField label="Length" unit="mm" min={1} value={block.length} onChange={(length) => changeBlock({ length })} />
        <NumberField label="Height" unit="mm" min={1} value={block.height} onChange={(height) => changeBlock({ height })} />
        <NumberField label="Width along wire" unit="mm" min={1} value={block.width} onChange={(width) => changeBlock({ width })} />
      </div>

      <h3>Cutting</h3>
      <div className="fields">
        <NumberField label="Speed" unit="mm/s" min={0.1} step={0.1} value={spec.speed} onChange={(speed) => change({ speed })} />
        <NumberField
          label="Wire power" unit="W" min={1} step={1} max={info?.max_wire_power}
          value={spec.power} onChange={(power) => change({ power })}
        />
      </div>

      <div className="footer">
      {error
        ? <p className="notice crit" role="alert">{error}</p>
        : <p className="muted">Cutting time about {job ? duration(job.cutting_time) : '…'}. The melted gap is not compensated yet.</p>}
      <button className="primary wide" disabled={!ready || starting} onClick={() => dialog.current?.showModal()}>
        {starting ? 'Starting…' : 'Start cut'}
      </button>
      {!ready && !error && state !== 'idle' && <p className="muted small">{reasonNotReady(state)}</p>}
      </div>

      <dialog ref={dialog} aria-labelledby="start-title">
        <h2 id="start-title">Is the block in place?</h2>
        <p>
          It must lie on the table from x = {block.x} to {block.x + block.length} mm, up to {block.height} mm
          high, centred between the towers. The towers will move, and the wire gets hot.
        </p>
        <div className="buttons">
          <button onClick={() => dialog.current?.close()}>Back</button>
          <button className="primary" onClick={start}>Start cut</button>
        </div>
      </dialog>
    </section>
  );
}

const reasonNotReady = (state: string | undefined) =>
  state === undefined ? 'The machine is not connected.'
  : state === 'not_homed' ? 'Home the machine first.'
  : state === 'homing' || state === 'jogging' ? 'Wait until the machine stands still.'
  : 'Reset the machine first.';
