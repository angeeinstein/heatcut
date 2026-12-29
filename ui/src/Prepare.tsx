import { useEffect, useMemo, useState } from 'react';
import {
  mdiAlertOutline, mdiAirplane, mdiCheckCircleOutline, mdiCubeOutline, mdiCubeScan, mdiInformationOutline, mdiShapeOutline,
  mdiShieldCheckOutline, mdiVectorPolyline,
} from '@mdi/js';
import type { Job, JobSpec, Material, Position, Project, Shape } from './api';
import { AXES, post, put } from './api';
import { CutDialog, reasonNotReady } from './CutDialog';
import { MachineView } from './MachineView';
import { Field, Icon, NumberField, Seg, clock, duration } from './parts';
import { DEFAULT_SHAPES, NewButtons } from './Projects';
import { run, useStore } from './store';

const LAST = 'heatcut.project';

export function Prepare({ id }: { id: string }) {
  const projects = useStore((s) => s.library?.projects);
  const wanted = id || localStorage.getItem(LAST);
  const project = projects?.find((p) => p.id === wanted);
  useEffect(() => { if (project) localStorage.setItem(LAST, project.id); }, [project]);
  if (!projects) return null;
  if (project) return <Editor key={project.id} project={project} />;
  return (
    <section className="panel" aria-label="Prepare">
      <header className="ph"><Icon path={mdiVectorPolyline} /><h2>Prepare</h2><span className="sp" /><NewButtons /></header>
      <p className="pad mut">Open a project, or start with a wing or a simple shape.</p>
    </section>
  );
}

type View = 'shape' | 'cut' | 'code';

function Editor({ project }: { project: Project }) {
  const [spec, setSpec] = useState(project.spec);
  const [materialId, setMaterialId] = useState(project.material);
  const [job, setJob] = useState<Job | null>(null); // the last one without a mistake
  const [checked, setChecked] = useState<JobSpec | null>(null); // what `job` was made from
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<View>('shape');
  const [asking, setAsking] = useState(false);
  const materials = useStore((s) => s.library!.materials);
  const revision = useStore((s) => s.info); // limits may have changed
  const material = materials.find((m) => m.id === materialId);

  // Check every change, and save it once it can be cut.
  useEffect(() => {
    let current = true;
    const timer = setTimeout(async () => {
      try {
        const preview = await post<Job>('/job/preview', spec);
        if (!current) return;
        setJob(preview);
        setChecked(spec);
        setError(null);
        if (spec !== project.spec || materialId !== project.material) {
          await run(() => put('/projects', { id: project.id, spec, material: materialId }));
        }
      } catch (reason) {
        if (current) setError(reason instanceof Error ? reason.message : String(reason));
      }
    }, 250);
    return () => {
      current = false;
      clearTimeout(timer);
    };
    // `project` changes after every save. What is on the screen counts, so do not start again then.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [spec, materialId, revision]);

  const change = (changes: Partial<JobSpec>) => setSpec((s) => ({ ...s, ...changes }));
  const changeBlock = (changes: Partial<JobSpec['block']>) => setSpec((s) => ({ ...s, block: { ...s.block, ...changes } }));
  const { block } = spec;

  return (
    <div className="prep">
      <div className="stack">
        <section className="panel" aria-label="Shape">
          <header className="ph" style={{ paddingRight: 12 }}>
            <Icon path={spec.shape.kind === 'wing' ? mdiAirplane : mdiShapeOutline} />
            <input className="plain" aria-label="Project name" maxLength={80} value={spec.name} onChange={(e) => change({ name: e.target.value })} />
          </header>
          <div className="pad stack">
            <Seg
              label="Shape" value={spec.shape.kind} onChange={(kind) => change({ shape: DEFAULT_SHAPES[kind] })}
              options={[['wing', 'Wing'], ['rectangle', 'Rectangle'], ['circle', 'Circle']]}
            />
            <ShapeFields shape={spec.shape} onChange={(shape) => change({ shape })} />
          </div>
        </section>
        <section className="panel" aria-label="Foam block">
          <header className="ph"><Icon path={mdiCubeOutline} /><h2>Foam block</h2></header>
          <div className="pad g2" style={{ gap: '14px 10px' }}>
            <NumberField label="Length" unit="mm" value={block.length} onChange={(length) => changeBlock({ length })} />
            <NumberField label="Width" unit="mm" value={block.width} onChange={(width) => changeBlock({ width })} />
            <NumberField label="Height" unit="mm" value={block.height} onChange={(height) => changeBlock({ height })} />
            <NumberField label="Starts at x" unit="mm" value={block.x} onChange={(x) => changeBlock({ x })} />
          </div>
        </section>
      </div>
      <Preview spec={spec} job={job} current={checked === spec && !error} view={view} setView={setView} />
      <div className="stack">
        <section className="panel" aria-label="Cutting">
          <header className="ph"><Icon path={mdiCubeOutline} /><h2>Cutting</h2></header>
          <div className="pad stack">
            <label className="fd">
              <span>Material</span>
              <select
                value={materialId ?? ''} onChange={(e) => {
                  const chosen = materials.find((m) => m.id === e.target.value);
                  setMaterialId(chosen?.id ?? null);
                  if (chosen) change({ speed: chosen.speed, power: chosen.power });
                }}
              >
                {!material && <option value="">None</option>}
                {materials.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
              </select>
            </label>
            <div className="g2">
              <NumberField label="Speed" unit="mm/s" value={spec.speed} onChange={(speed) => change({ speed })} />
              <NumberField label="Wire power" unit="W" value={spec.power} onChange={(power) => change({ power })} />
            </div>
            {material && <Differs material={material} spec={spec} onUse={() => change({ speed: material.speed, power: material.power })} />}
          </div>
        </section>
        <Checks spec={spec} job={job} error={error} busy={checked !== spec} onCut={() => setAsking(true)} />
      </div>
      {asking && <CutDialog spec={spec} project={project.id} onClose={() => setAsking(false)} />}
    </div>
  );
}

function Differs({ material, spec, onUse }: { material: Material; spec: JobSpec; onUse: () => void }) {
  if (material.speed === spec.speed && material.power === spec.power) return null;
  return (
    <div className="row mut small">
      <span style={{ flex: 1 }}>{material.name} is set to {material.speed} mm/s and {material.power} W.</span>
      <button className="btn txt" onClick={onUse}>Use</button>
    </div>
  );
}

function ShapeFields({ shape, onChange }: { shape: Shape; onChange: (shape: Shape) => void }) {
  if (shape.kind === 'circle') {
    return <NumberField label="Diameter" unit="mm" value={shape.diameter} onChange={(diameter) => onChange({ ...shape, diameter })} />;
  }
  return (
    <div className="g2" style={{ gap: '14px 10px' }}>
      {shape.kind === 'rectangle' ? (
        <>
          <NumberField label="Length" unit="mm" value={shape.length} onChange={(length) => onChange({ ...shape, length })} />
          <NumberField label="Height" unit="mm" value={shape.height} onChange={(height) => onChange({ ...shape, height })} />
        </>
      ) : (
        <>
          <Field label="Airfoil, NACA" maxLength={4} numeric value={shape.airfoil} onChange={(code) => onChange({ ...shape, airfoil: code.replace(/\D/g, '') })} />
          <NumberField label="Sweep" unit="mm" value={shape.sweep} onChange={(sweep) => onChange({ ...shape, sweep })} />
          <NumberField label="Left chord" unit="mm" value={shape.left_chord} onChange={(left_chord) => onChange({ ...shape, left_chord })} />
          <NumberField label="Right chord" unit="mm" value={shape.right_chord} onChange={(right_chord) => onChange({ ...shape, right_chord })} />
        </>
      )}
    </div>
  );
}

function stretch(p: Position, span: number): number {
  return Math.hypot(span, p.right_x - p.left_x, p.right_z - p.left_z) - span;
}

function Checks(props: { spec: JobSpec; job: Job | null; error: string | null; busy: boolean; onCut: () => void }) {
  const { job, error } = props;
  const state = useStore((s) => s.live?.machine?.state);
  const params = useStore((s) => s.info?.params);
  const most = useMemo(() => {
    const span = params?.['wire.span']?.value;
    return job && span ? Math.max(...job.holders.map((p) => stretch(p, span))) : 0;
  }, [job, params]);
  const machine = reasonNotReady(state);
  const lines: [string, string, string][] = error
    ? [[mdiAlertOutline, 'er', error]]
    : [
        [mdiCheckCircleOutline, 'ok', 'The shape fits into the block'],
        [mdiCheckCircleOutline, 'ok', `Wire stretch up to ${most.toFixed(1)} of ${params?.['wire.max_extension']?.value ?? '–'} mm`],
        [mdiCheckCircleOutline, 'ok', `Cutting time about ${job ? duration(job.cutting_time) : '–'}`],
        [mdiInformationOutline, 'mut', 'The part gets a little smaller: the melted gap is not made up for yet'],
        machine ? [mdiAlertOutline, 'heat', machine] : [mdiCheckCircleOutline, 'ok', 'The machine is ready'],
      ];
  return (
    <section className="panel" aria-label="Checks">
      <header className="ph"><Icon path={mdiShieldCheckOutline} /><h2>Checks</h2></header>
      <div style={{ marginTop: -1 }}>
        {(job || error) && lines.map(([icon, tone, text]) => (
          <div className="li" style={{ minHeight: 42 }} key={text} role={tone === 'er' ? 'alert' : undefined}>
            <span className={tone}><Icon path={icon} /></span><span>{text}</span>
          </div>
        ))}
      </div>
      <div className="pad bt">
        <button className="btn pri" style={{ width: '100%', height: 40 }} disabled={!!error || props.busy || !!machine} onClick={props.onCut}>Cut this block</button>
      </div>
    </section>
  );
}

/** Position of the wire after `time` seconds of cutting. */
function wireAt(job: Job, time: number): { position: Position; index: number } {
  let index = job.times.findIndex((t) => t > time) - 1;
  if (index < 0) index = time <= 0 ? 0 : job.times.length - 2;
  const [from, to] = [job.times[index]!, job.times[index + 1]!];
  const part = Math.min(1, Math.max(0, (time - from) / (to - from)));
  const [a, b] = [job.holders[index]!, job.holders[index + 1]!];
  return { index, position: Object.fromEntries(AXES.map((x) => [x, a[x] + (b[x] - a[x]) * part])) as Position };
}

function Preview(props: { spec: JobSpec; job: Job | null; current: boolean; view: View; setView: (view: View) => void }) {
  const { job, view } = props;
  const [time, setTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const params = useStore((s) => s.info?.params);
  const total = job?.times.at(-1) ?? 0;

  useEffect(() => { setTime(0); setPlaying(false); }, [job]);

  // Play the whole cut in about 20 seconds.
  useEffect(() => {
    if (!playing || view !== 'cut') return;
    let last = performance.now();
    let frame = requestAnimationFrame(function step(now) {
      const passed = ((now - last) / 20_000) * total;
      last = now;
      setTime((t) => Math.min(total, t + passed));
      frame = requestAnimationFrame(step);
    });
    return () => cancelAnimationFrame(frame);
  }, [playing, view, total]);
  useEffect(() => { if (playing && time >= total) setPlaying(false); }, [playing, time, total]);

  const at = useMemo(() => (job ? wireAt(job, time) : null), [job, time]);
  const span = params?.['wire.span']?.value ?? 1;
  const speed = (side: 'left' | 'right') => {
    if (!job || !at) return 0;
    const [a, b] = [job.holders[at.index]!, job.holders[at.index + 1]!];
    const face = (span - job.spec.block.width) / 2 / span;
    const on = (p: Position, d: 'x' | 'z') => {
      const part = side === 'left' ? face : 1 - face;
      return p[`left_${d}`] + (p[`right_${d}`] - p[`left_${d}`]) * part;
    };
    return Math.hypot(on(b, 'x') - on(a, 'x'), on(b, 'z') - on(a, 'z')) / (job.times[at.index + 1]! - job.times[at.index]!);
  };

  return (
    <section className="panel" aria-label="Preview">
      <header className="ph">
        <Icon path={mdiCubeScan} /><h2>Preview</h2><span className="sp" />
        <div style={{ width: 250, paddingRight: 8 }}>
          <Seg label="View" value={view} onChange={props.setView} options={[['shape', 'Shape'], ['cut', 'Cut'], ['code', 'G-code']]} />
        </div>
      </header>
      {view === 'code' ? <Code spec={props.spec} ready={props.current} /> : (
        <MachineView
          className="tall" focus solid={view === 'shape'} job={job} hot instant
          position={view === 'cut' ? at?.position ?? null : null} done={view === 'cut' ? time : 0}
        />
      )}
      {view === 'cut' && job && at && (
        <div className="pad bt">
          <div className="row">
            <button className="btn" style={{ width: 72 }} onClick={() => { if (time >= total) setTime(0); setPlaying(!playing); }}>{playing ? 'Pause' : 'Play'}</button>
            <input
              type="range" min={0} max={total} step="any" value={time} aria-label="Position in the cut" style={{ flex: 1, minWidth: 0 }}
              onChange={(e) => { setPlaying(false); setTime(e.target.valueAsNumber); }}
            />
            <span className="n mut">{clock(time)} / {clock(total)}</span>
          </div>
          <div className="row wrap n mut" style={{ gap: '4px 22px', marginTop: 6 }}>
            <span>Left face {speed('left').toFixed(1)} mm/s</span>
            <span>Right face {speed('right').toFixed(1)} mm/s</span>
            <span>Wire stretch {stretch(at.position, span).toFixed(1)} of {params?.['wire.max_extension']?.value} mm</span>
          </div>
        </div>
      )}
    </section>
  );
}

function Code({ spec, ready }: { spec: JobSpec; ready: boolean }) {
  const [code, setCode] = useState('');
  useEffect(() => {
    if (ready) void run(async () => setCode((await post<{ gcode: string }>('/job/program', spec)).gcode));
  }, [spec, ready]);
  const download = () => {
    const url = URL.createObjectURL(new Blob([code], { type: 'text/plain' }));
    const link = Object.assign(document.createElement('a'), { href: url, download: `${spec.name.replace(/[^\w-]+/g, '_')}.nc` });
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return (
    <>
      <pre className="code" style={{ height: 'calc(100dvh - 250px)', minHeight: 320 }}>{code}</pre>
      <div className="row pad bt">
        <span className="mut">Made from the shape. You never need to edit it.</span><span className="sp" />
        <button className="btn" disabled={!code} onClick={download}>Download</button>
      </div>
    </>
  );
}
