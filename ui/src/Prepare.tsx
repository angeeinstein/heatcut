import type { ReactNode } from 'react';
import { Suspense, lazy, useEffect, useMemo, useState } from 'react';
import {
  mdiAlertOutline, mdiAirplane, mdiCheckCircleOutline, mdiCubeOutline, mdiCubeScan, mdiInformationOutline, mdiPencil, mdiShapeOutline,
  mdiShieldCheckOutline, mdiVectorPolyline,
} from '@mdi/js';
import type { Job, JobSpec, Material, Position, Project } from './api';
import { AXES, post, put } from './api';
import { CutDialog, reasonNotReady } from './CutDialog';
import { MachineView } from './MachineView';
import { Confirm, Icon, NumberField, Seg, clock, duration, sketch } from './parts';
import { DEFAULT_SHAPES, NewButtons, cuttingOf } from './Projects';
import { BlocksPanel, FoamFields, type CutKind } from './Blocks';
import { ShapeFields, StepFields } from './ShapeFields';
import { OpenButton, roomy } from './step';
import { run, useStore } from './store';
import { EntryPanel, EntryView, type EntryProps, type Way } from './WireEntry';

// The text editor is large and rarely needed, so it is loaded when it is opened.
const CodeText = lazy(() => import('./CodeEditor').then((m) => ({ default: m.CodeText })));
const CodeEditor = lazy(() => import('./CodeEditor').then((m) => ({ default: m.CodeEditor })));

const programOf = async (spec: JobSpec) => (await post<{ gcode: string }>('/job/program', spec)).gcode;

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
      <header className="ph"><Icon path={mdiVectorPolyline} /><h2>Prepare</h2><span className="sp" /><NewButtons /><span style={{ marginRight: 4 }}><OpenButton /></span></header>
      <p className="pad mut">Open a project or a STEP file, or start with a wing or a simple shape.</p>
    </section>
  );
}

type View = 'shape' | 'entry' | 'cut' | 'code';

function Editor({ project }: { project: Project }) {
  const [spec, setSpec] = useState(project.spec);
  const [materialId, setMaterialId] = useState(project.material);
  const [job, setJob] = useState<Job | null>(null); // the last one that could be sliced
  const [checked, setChecked] = useState<JobSpec | null>(null); // what `job` was made from
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<View>('shape');
  const [asking, setAsking] = useState(false);
  const [question, setQuestion] = useState<'edit' | 'discard' | null>(null);
  const [editing, setEditing] = useState<string | null>(null); // the text the editor starts with
  const materials = useStore((s) => s.library!.materials);
  const revision = useStore((s) => s.info); // limits may have changed
  const material = materials.find((m) => m.id === materialId);

  // Slice after every change, and save it unless the values make no sense.
  useEffect(() => {
    let current = true;
    const timer = setTimeout(async () => {
      try {
        const preview = await post<Job>('/job/preview', spec);
        if (!current) return;
        setJob(preview);
        setChecked(spec);
        setError(null);
        if (spec !== project.spec || materialId !== project.material || !project.sketch.length) {
          await run(() => put('/projects', { id: project.id, spec, material: materialId, source: project.source, sketch: sketch(preview) }));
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

  // Another shape has other holes, so the choices for the old ones make no sense.
  const change = (changes: Partial<JobSpec>) =>
    setSpec((s) => ({ ...s, ...changes, ...(changes.shape || changes.panel !== undefined ? { entry: null, hole_entries: [] } : {}) }));
  const [picked, setPicked] = useState<Way | null>(null); // the way of the wire that a click changes
  const changeBlock = (changes: Partial<JobSpec['block']>) => setSpec((s) => ({ ...s, block: { ...s.block, ...changes } }));
  const changeCutting = (changes: Partial<JobSpec['cutting']>) => setSpec((s) => ({ ...s, cutting: { ...s.cutting, ...changes } }));
  const { block, shape, cutting } = spec;
  /** Changes that need another block, which is made to fit. */
  const refit = async (changes: Partial<JobSpec>) => {
    const next = { ...spec, ...changes, placement: { x: 0, z: 0 } };
    const found = await post<Job>('/job/preview', { ...next, cut: 'shape', block: null, entry: null, hole_entries: [] }).catch(() => null);
    change({ ...changes, placement: next.placement, ...(found ? { block: roomy(found.smallest_block, block.x, next.foam) } : {}) });
  };
  const pickCut = (panel: number, cut: CutKind) => {
    if (cut === 'ends') setView((v) => (v === 'entry' ? 'shape' : v));
    if (panel === spec.panel) change({ cut });
    else void refit({ panel, cut });
  };
  const splits = shape.kind === 'step' || shape.kind === 'wing_panel';
  const edited = !!spec.gcode;
  const edit = () => run(async () => setEditing(await programOf(spec)));

  return (
    <>
    {edited && (
      <div className="banner">
        <span>The G-code of this project was edited by hand, so the shape and the settings are locked.</span>
        <button className="btn" onClick={edit}>Edit G-code</button>
        <button className="btn" onClick={() => setQuestion('discard')}>Discard my edits</button>
      </div>
    )}
    <div className="prep">
      <fieldset className="stack" disabled={edited}>
        <section className="panel" aria-label="Shape">
          <header className="ph" style={{ paddingRight: 12 }}>
            <Icon path={shape.kind === 'wing_panel' ? mdiAirplane : shape.kind === 'step' ? mdiCubeOutline : mdiShapeOutline} />
            <input className="plain" aria-label="Project name" maxLength={80} value={spec.name} onChange={(e) => change({ name: e.target.value })} />
          </header>
          <div className="pad stack">
            {shape.kind === 'step' ? <StepFields shape={shape} source={project.source} change={change} /> : (
              <>
                <Seg
                  label="Shape" value={shape.kind} onChange={(kind) => change({ shape: DEFAULT_SHAPES[kind], panel: 0, cut: 'shape' })}
                  options={[['wing_panel', 'Wing'], ['rectangle', 'Rectangle'], ['circle', 'Circle']]}
                />
                <ShapeFields key={shape.kind} shape={shape} onChange={(changed) => change({ shape: changed, panel: 0, cut: 'shape' })} />
              </>
            )}
          </div>
        </section>
        <section className="panel" aria-label="Foam block">
          <header className="ph"><Icon path={mdiCubeOutline} /><h2>Foam block</h2></header>
          <div className="pad g2" style={{ gap: '14px 10px' }}>
            {splits && <FoamFields foam={spec.foam ?? null} onChange={(foam) => void refit({ foam, panel: 0, cut: 'shape' })} />}
            <NumberField label="Length" unit="mm" value={block.length} onChange={(length) => changeBlock({ length })} />
            <NumberField label="Width" unit="mm" value={block.width} onChange={(width) => changeBlock({ width })} />
            <NumberField label="Height" unit="mm" value={block.height} onChange={(height) => changeBlock({ height })} />
            <NumberField label="Starts at x" unit="mm" value={block.x} onChange={(x) => changeBlock({ x })} />
            <NumberField label="Move part in x" unit="mm" value={spec.placement.x} onChange={(x) => change({ placement: { ...spec.placement, x } })} />
            <NumberField label="Move part in z" unit="mm" value={spec.placement.z} onChange={(z) => change({ placement: { ...spec.placement, z } })} />
            <button className="btn" style={{ gridColumn: '1/3' }} disabled={!job} onClick={() => change({ block: roomy(job!.smallest_block, block.x, spec.foam), placement: { x: 0, z: 0 } })}>Fit the block to the part</button>
          </div>
        </section>
        {spec.cut !== 'ends' && <EntryPanel spec={spec} job={job} picked={picked} onPick={(way) => { setPicked(way); setView('entry'); }} onChange={change} />}
      </fieldset>
      <Preview spec={spec} job={job} current={checked === spec && !error} view={view} setView={setView} picked={picked} onPick={setPicked} onChange={change} onEdit={() => (edited ? edit() : setQuestion('edit'))}>
        <CutBar job={job} error={error} busy={checked !== spec} onCut={() => setAsking(true)} />
      </Preview>
      <div className="stack">
        <fieldset disabled={edited}><BlocksPanel project={project} spec={spec} job={job} onPick={pickCut} /></fieldset>
        <section className="panel" aria-label="Cutting">
          <header className="ph"><Icon path={mdiCubeOutline} /><h2>Cutting</h2></header>
          <fieldset className="pad stack" disabled={edited}>
            <label className="fd">
              <span>Material</span>
              <select
                value={materialId ?? ''} onChange={(e) => {
                  const chosen = materials.find((m) => m.id === e.target.value);
                  setMaterialId(chosen?.id ?? null);
                  if (chosen) changeCutting(cuttingOf(chosen));
                }}
              >
                {!material && <option value="">None</option>}
                {materials.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
              </select>
            </label>
            <div className="g2" style={{ gap: '14px 10px' }}>
              <NumberField label="Speed" unit="mm/s" value={cutting.speed} onChange={(speed) => changeCutting({ speed })} />
              <NumberField label="Wire power" unit="W" value={cutting.power} onChange={(power) => changeCutting({ power })} />
              <NumberField label="Melted gap" unit="mm" value={cutting.kerf} onChange={(kerf) => changeCutting({ kerf })} />
              <NumberField
                label="Less power if slow" unit="%" value={Math.round((cutting.power_follows_speed ?? 0) * 100)}
                onChange={(percent) => changeCutting({ power_follows_speed: percent / 100 })}
              />
              <NumberField label="Bow at corners" unit="mm" value={spec.corner_bow ?? 0} onChange={(corner_bow) => change({ corner_bow })} />
            </div>
            {material && <Differs material={material} spec={spec} onUse={() => changeCutting(cuttingOf(material))} />}
          </fieldset>
        </section>
        <Checks spec={spec} job={job} error={error} busy={checked !== spec} />
      </div>
      {asking && <CutDialog spec={spec} project={project.id} onClose={() => setAsking(false)} />}
      {question === 'edit' && (
        <Confirm
          title="Edit the G-code?" action="Edit" onYes={edit} onClose={() => setQuestion(null)}
          text="The shape and the settings of this project stay locked while it has edited G-code. HeatCut keeps the wire within the travel, stretch and power limits, but cannot tell whether the part still comes out right."
        />
      )}
      {question === 'discard' && (
        <Confirm
          title="Discard your edits?" action="Discard" onYes={() => change({ gcode: null })} onClose={() => setQuestion(null)}
          text="The G-code is made from the shape again. Your edits cannot be brought back."
        />
      )}
      {editing !== null && (
        <Suspense><CodeEditor spec={spec} text={editing} onSave={(gcode) => change({ gcode })} onClose={() => setEditing(null)} /></Suspense>
      )}
    </div>
    </>
  );
}

function Differs({ material, spec, onUse }: { material: Material; spec: JobSpec; onUse: () => void }) {
  const { speed, power, kerf } = spec.cutting;
  if (material.speed === speed && material.power === power && material.kerf === kerf) return null;
  return (
    <div className="row mut small">
      <span style={{ flex: 1 }}>{material.name} is set to {material.speed} mm/s, {material.power} W and {material.kerf} mm.</span>
      <button className="btn txt" onClick={onUse}>Use</button>
    </div>
  );
}

function stretch(p: Position, span: number): number {
  return Math.hypot(span, p.right_x - p.left_x, p.right_z - p.left_z) - span;
}

function Checks(props: { spec: JobSpec; job: Job | null; error: string | null; busy: boolean }) {
  const { job, error, spec } = props;
  const state = useStore((s) => s.live?.machine?.state);
  const params = useStore((s) => s.info?.params);
  const most = useMemo(() => {
    const span = params?.['wire.span']?.value;
    return job?.holders.length && span ? Math.max(...job.holders.map((p) => stretch(p, span))) : 0;
  }, [job, params]);
  const machine = reasonNotReady(state);
  const icons = { ok: [mdiCheckCircleOutline, 'ok'], warning: [mdiAlertOutline, 'heat'], error: [mdiAlertOutline, 'er'] } as const;
  const lines: [string, string, string][] = error
    ? [[mdiAlertOutline, 'er', error]]
    : [
        ...(job?.checks ?? []).map(({ level, text }): [string, string, string] => [...icons[level], text]),
        ...(job?.holders.length ? [
          [mdiCheckCircleOutline, 'ok', `Wire stretch up to ${most.toFixed(1)} of ${params?.['wire.max_extension']?.value ?? '–'} mm`],
          [mdiInformationOutline, 'mut', `Cutting time about ${job ? duration(job.cutting_time) : '–'}`],
        ] as [string, string, string][] : []),
        spec.gcode ? [mdiAlertOutline, 'heat', 'The G-code was edited by hand. HeatCut cannot tell whether the part comes out right'] : spec.cutting.kerf > 0
          ? [mdiInformationOutline, 'mut', job?.expected_deviation != null ? `The part should be within ${Math.max(0.1, job.expected_deviation).toFixed(1)} mm of its shape, if the melted gap is right` : 'The melted gap is made up for']
          : [mdiAlertOutline, 'heat', 'The part gets smaller by the melted gap. Enter its width to make up for it'],
        machine ? [mdiAlertOutline, 'heat', machine] : [mdiCheckCircleOutline, 'ok', 'The machine is ready'],
      ];
  return (
    <section className="panel" aria-label="Checks">
      <header className="ph">
        <Icon path={mdiShieldCheckOutline} /><h2>Checks</h2><span className="sp" />
        {props.busy && !error && <span className="mut small" role="status" style={{ paddingRight: 12 }}>Working out the cut…</span>}
      </header>
      <div style={{ marginTop: -1 }}>
        {(job || error) && lines.map(([icon, tone, text]) => (
          <div className="li" style={{ minHeight: 42 }} key={text} role={tone === 'er' ? 'alert' : undefined}>
            <span className={tone}><Icon path={icon} /></span><span>{text}</span>
          </div>
        ))}
      </div>
    </section>
  );
}

/** Stays below the preview, so that starting the cut never needs scrolling. */
function CutBar({ job, error, busy, onCut }: { job: Job | null; error: string | null; busy: boolean; onCut: () => void }) {
  const machine = reasonNotReady(useStore((s) => s.live?.machine?.state));
  const problem = error ?? job?.checks.find((check) => check.level === 'error')?.text;
  const warnings = job?.checks.filter((check) => check.level === 'warning').length ?? 0;
  const [icon, tone, text] = problem ? [mdiAlertOutline, 'er', problem]
    : busy || !job ? [mdiInformationOutline, 'mut', 'Working out the cut…']
    : machine ? [mdiAlertOutline, 'heat', machine]
    : [mdiCheckCircleOutline, 'ok', `Ready, about ${duration(job.cutting_time)}${warnings ? `. ${warnings === 1 ? 'One warning' : `${warnings} warnings`} under Checks` : ''}`];
  return (
    <div className="row pad bt cutbar">
      <span className={tone}><Icon path={icon} /></span><span className="two" style={{ flex: 1 }}>{text}</span>
      <button className="btn pri" disabled={!!problem || busy || !!machine} onClick={onCut}>Cut this block</button>
    </div>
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

function Preview(props: { spec: JobSpec; job: Job | null; current: boolean; view: View; setView: (view: View) => void; onEdit: () => void; children: ReactNode } & Omit<EntryProps, 'spec' | 'job'>) {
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

  const at = useMemo(() => (job && job.times.length > 1 ? wireAt(job, time) : null), [job, time]);
  const span = params?.['wire.span']?.value ?? 1;
  const speed = (side: 'left' | 'right') => {
    if (!job || !at) return 0;
    const [a, b] = [job.holders[at.index]!, job.holders[at.index + 1]!];
    const face = (span - job.block.width) / 2 / span;
    const on = (p: Position, d: 'x' | 'z') => {
      const part = side === 'left' ? face : 1 - face;
      return p[`left_${d}`] + (p[`right_${d}`] - p[`left_${d}`]) * part;
    };
    return Math.hypot(on(b, 'x') - on(a, 'x'), on(b, 'z') - on(a, 'z')) / (job.times[at.index + 1]! - job.times[at.index]!);
  };

  return (
    <section className="panel" aria-label="Preview">
      <header className="ph">
        <Icon path={mdiCubeScan} className="hs" /><h2 className="hs">Preview</h2><span className="sp hs" />
        <div className="views">
          <Seg label="View" value={view} onChange={props.setView} options={([['shape', 'Shape'], ['entry', 'Entry'], ['cut', 'Cut'], ['code', 'G-code']] as const).filter(([id]) => id !== 'entry' || props.spec.cut !== 'ends')} />
        </div>
      </header>
      {view === 'code' ? <Code spec={props.spec} ready={props.current && !job?.checks.some((check) => check.level === 'error')} onEdit={props.onEdit} />
        : view === 'entry' ? <EntryView spec={props.spec} job={job} picked={props.picked} onPick={props.onPick} onChange={props.onChange} /> : (
        <MachineView
          className={view === 'cut' ? 'tall less' : 'tall'} focus solid={view === 'shape'} job={job} hot instant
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
      {props.children}
    </section>
  );
}

function Code({ spec, ready, onEdit }: { spec: JobSpec; ready: boolean; onEdit: () => void }) {
  const [code, setCode] = useState('');
  useEffect(() => {
    if (ready || spec.gcode) void run(async () => setCode(await programOf(spec)));
  }, [spec, ready]);
  const download = () => {
    const url = URL.createObjectURL(new Blob([code], { type: 'text/plain' }));
    const link = Object.assign(document.createElement('a'), { href: url, download: `${spec.name.replace(/[^\w-]+/g, '_')}.nc` });
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return (
    <>
      <div className="view3d tall code-view"><Suspense><CodeText text={code} /></Suspense></div>
      <div className="row pad bt">
        <span className="mut">{spec.gcode ? 'Edited by hand.' : 'Made from the shape.'}</span><span className="sp" />
        <button className="btn" disabled={!code} onClick={download}>Download</button>
        <button className="btn" disabled={!code || (!ready && !spec.gcode)} onClick={onEdit}><Icon path={mdiPencil} />Edit</button>
      </div>
    </>
  );
}
