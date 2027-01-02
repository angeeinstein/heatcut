import { Suspense, lazy, useEffect, useMemo, useRef, useState } from 'react';
import {
  mdiAlertOutline, mdiAirplane, mdiFormatText, mdiCheckCircleOutline, mdiCubeOutline, mdiCubeScan, mdiInformationOutline, mdiPencil, mdiShapeOutline,
  mdiShieldCheckOutline, mdiVectorPolyline,
} from '@mdi/js';
import type { BlockPart, FoamTest, Job, JobSpec, Library, Mesh, Placement, Position, Project, Shape } from './api';
import { AXES, get, partsOf, post, put } from './api';
import { CutDialog, reasonNotReady } from './CutDialog';
import { FoamTestEditor } from './FoamTest';
import { LayoutView } from './Layout';
import { MachineView } from './MachineView';
import { Confirm, Fold, Icon, NumberField, Seg, clock, duration, sketch } from './parts';
import { PartsPanel, PlacementFields, arrange, lies, type Contents } from './BlockParts';
import { DEFAULT_SHAPES, type SimpleKind, NewButtons } from './Projects';
import { PaceChoice, Photo, cuttingOf, paceOf } from './paces';
import { BlocksPanel, FoamFields, type CutKind, stepsOf } from './Blocks';
import { ShapeFields, StepFields } from './ShapeFields';
import { OpenButton, moveToNewProject, readParts, roomy } from './step';
import { run, showError, useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';
import { EntryPanel, EntryView, type EntryProps, type Way } from './WireEntry';

// The text editor is large and rarely needed, so it is loaded when it is opened.
const CodeText = lazy(() => import('./CodeEditor').then((m) => ({ default: m.CodeText })));
const CodeEditor = lazy(() => import('./CodeEditor').then((m) => ({ default: m.CodeEditor })));

const programOf = async (spec: JobSpec) => (await post<{ gcode: string }>('/job/program', spec)).gcode;

const LAST = 'heatcut.project';

export function Prepare({ id }: { id: string }) {
  const projects = useStore((s) => s.library?.projects);
  const waited = useStore((s) => s.waited);
  const wanted = (id !== 'opening' && id) || localStorage.getItem(LAST);
  const project = projects?.find((p) => p.id === wanted);
  useEffect(() => { if (project) localStorage.setItem(LAST, project.id); }, [project]);
  const incoming = useStore((s) => s.incoming);
  if (!projects) return null;
  if (incoming && (incoming.project ? id === incoming.project && !project : id === 'opening')) return <Opening />;
  if (project?.spec.shape.kind === 'foam_test') return <FoamTestEditor key={project.id} project={project} test={project.spec.shape} />;
  if (project) return <Editor key={`${project.id} ${waited}`} project={project} />;
  return (
    <section className="panel" aria-label="Prepare">
      <header className="ph"><Icon path={mdiVectorPolyline} /><h2>Prepare</h2><span className="sp" /><NewButtons /><span style={{ marginRight: 4 }}><OpenButton /></span></header>
      <p className="pad mut">Open a project, or one or more STEP files and drawings{TOUCHSCREEN ? '' : ', which you can also drop here'}. Several files are put into one block. Or start with a wing, a text or a simple shape.</p>
    </section>
  );
}

/** Until a new project is there. Looks like the project, so that only what is missing appears later. */
function Opening() {
  const name = useStore((s) => s.incoming?.name);
  const model = useStore((s) => s.incoming?.model ?? null);
  const opening = useStore((s) => s.opening);
  return (
    <div className="prep">
      <section className="panel" aria-label="Project"><header className="ph" style={{ paddingRight: 12 }}><Icon path={mdiVectorPolyline} /><h2>{name}</h2></header></section>
      <section className="panel" aria-label="Preview">
        <header className="ph"><Icon path={mdiCubeScan} /><h2>Preview</h2></header>
        <div className="stage">
          <MachineView className="tall" focus solid job={null} model={model} hot instant position={null} done={0} />
          <Waiting text={opening || 'Opening the project…'} empty={!model} />
        </div>
        <div className="row pad bt cutbar" />
      </section>
    </div>
  );
}

/** What the preview waits for: large while there is nothing to see, otherwise in a corner. */
function Waiting({ text, empty }: { text: string; empty: boolean }) {
  return <div className={empty ? 'wait' : 'wait small'} role="status"><i /><span>{text}</span></div>;
}

export type View = 'shape' | 'layout' | 'entry' | 'cut' | 'code';

function Editor({ project }: { project: Project }) {
  const [spec, setSpec] = useState(project.spec);
  const [materialId, setMaterialId] = useState(project.material);
  const [source, setSource] = useState(project.source); // file name of the first part
  const [waiting, setWaiting] = useState(project.waiting); // parts without room in the block
  const [active, setActive] = useState(0); // the part whose shape is shown
  const [working, setWorking] = useState(false); // parts are being arranged
  const [job, setJob] = useState<Job | null>(null); // the last one that could be sliced
  const [model, setModel] = useState<Mesh[] | null>(() => {
    const { incoming } = useStore.getState();
    return incoming?.project === project.id ? incoming.model : null;
  }); // the file as it is, until there is a `job`
  const [checked, setChecked] = useState<JobSpec | null>(null); // what `job` was made from
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<View>('shape');
  const [asking, setAsking] = useState(false);
  const [question, setQuestion] = useState<'edit' | 'discard' | null>(null);
  const [editing, setEditing] = useState<string | null>(null); // the text the editor starts with
  const materials = useStore((s) => s.library!.materials);
  const revision = useStore((s) => s.info); // limits may have changed
  const material = materials.find((m) => m.id === materialId);

  // Show what was worked out last time, or at least the file, until the cut is worked out again.
  useEffect(() => {
    let current = true;
    const { shape, others } = project.spec;
    get<Job | null>(`/projects/${project.id}/picture`).then(async (picture) => {
      if (!current) return;
      if (picture) setJob((newer) => newer ?? picture);
      else if (!model && shape.kind === 'step' && !others?.length) {
        const { bodies } = await get<{ bodies: Mesh[] }>(`/files/${shape.file}/look`);
        if (current) setModel(bodies.slice(shape.body, shape.body + 1));
      }
    }).catch(() => undefined); // working out the cut tells what is wrong
    return () => { current = false; };
    // Only when the project is opened.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Slice after every change, and save it unless the values make no sense.
  useEffect(() => {
    let current = true;
    const old = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const preview = await post<Job>(`/job/preview?project=${project.id}`, spec, old.signal);
        if (!current) return;
        setJob(preview);
        setChecked(spec);
        setError(null);
        if (spec !== project.spec || materialId !== project.material || waiting !== project.waiting || !project.sketch.length) {
          await run(() => put('/projects', { id: project.id, spec, material: materialId, source, waiting, sketch: sketch(preview) }));
        }
      } catch (reason) {
        if (current) setError(reason instanceof Error ? reason.message : String(reason));
      }
    }, 250);
    return () => {
      current = false;
      clearTimeout(timer);
      old.abort();
    };
    // `project` changes after every save. What is on the screen counts, so do not start again then.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [spec, materialId, waiting, revision]);

  const change = (changes: Partial<JobSpec>) => setSpec((s) => ({ ...s, ...changes }));
  const parts = partsOf(spec, source);
  const part = parts[active]!;
  /** Another shape has other holes, and moved parts lie elsewhere, so old choices for the wire make no sense. */
  const changePart = (changes: Partial<BlockPart>, index = active) => setSpec((s) => {
    const keep = changes.placement && !s.others?.length && samePose(changes.placement, s.placement);
    const wire = keep ? {} : { entry: null, hole_entries: [] };
    const piece = changes.shape ? { panel: 0 } : {}; // another shape is split differently
    if (index === 0) return { ...s, ...(changes.shape ? { cut: 'shape' as const } : {}), ...piece, ...changes, ...wire };
    return { ...s, others: s.others!.map((other, i) => (i === index - 1 ? { ...other, ...piece, ...changes } : other)), ...wire };
  });
  const changePlacement = (changes: Partial<Placement>, index = active) =>
    changePart({ placement: { ...partsOf(spec)[index]!.placement, ...changes } }, index);
  const removePart = (index: number) => {
    const { name, ...first } = parts.filter((_, i) => i !== index)[0]!;
    if (index === 0) setSource(name);
    change({ ...first, others: parts.filter((_, i) => i !== index).slice(1), entry: null, hole_entries: [] });
    setActive(Math.max(0, active > index || active === parts.length - 1 ? active - 1 : active));
  };
  const latest = useRef({ spec, source, waiting, materialId });
  latest.current = { spec, source, waiting, materialId };
  const shown = useRef(true);
  useEffect(() => { shown.current = true; return () => { shown.current = false; }; }, []);
  const work = async (job: () => Promise<Contents>, next?: number) => {
    setWorking(true);
    await run(async () => {
      const done = await job();
      const { cut, shape, panel, placement, others, block, entry, hole_entries } = done.spec;
      // Speed, name and so on may have been changed in the meantime.
      const all = { ...latest.current.spec, cut, shape, panel, placement, others, block, entry, hole_entries };
      if (!shown.current) {
        // Another page was opened in the meantime. The work is kept all the same.
        await put('/projects', { id: project.id, spec: all, material: latest.current.materialId, source: done.source, waiting: done.waiting, sketch: [] });
        const library = await get<Library>('/library');
        useStore.setState((s) => ({ library, waited: s.waited + 1 }));
        return;
      }
      setSpec(all);
      setSource(done.source);
      setWaiting(done.waiting);
      setActive((a) => Math.min(next ?? a, others?.length ?? 0));
      if (parts.length > 1 || next !== undefined) setView((v) => (v === 'shape' || v === 'layout' ? v : 'layout'));
    });
    setWorking(false);
  };
  /** What is already in the block stays where it is. */
  const addFiles = (files: File[]) => {
    if (working) {
      showError('The parts are still being arranged. Try again when that is done.');
      return;
    }
    setWorking(true);
    void readParts(files, (found) => work(() => {
      const now = latest.current;
      const old = partsOf(now.spec, now.source);
      return arrange({ ...now.spec, cut: 'shape' }, [...old, ...found], { parts: found.map((_, i) => old.length + i), leave_out: true })
        .then((done) => ({ ...done, waiting: [...now.waiting, ...done.waiting] }));
    }, parts.length)).finally(() => setWorking(false));
  };
  const add = useRef(addFiles);
  add.current = addFiles;
  const locked = !!spec.gcode;
  useEffect(() => {
    useStore.setState({ adding: { locked, add: (files) => add.current(files) } });
    return () => useStore.setState({ adding: null });
  }, [locked]);
  const moveWaiting = () => moveToNewProject(waiting, () =>
    put('/projects', { id: project.id, spec, material: materialId, source, waiting: [], sketch: job ? sketch(job) : [] }));
  const [picked, setPicked] = useState<Way | null>(null); // the way of the wire that a click changes
  const changeBlock = (changes: Partial<JobSpec['block']>) => setSpec((s) => ({ ...s, block: { ...s.block, ...changes } }));
  const changeCutting = (changes: Partial<JobSpec['cutting']>) => setSpec((s) => ({ ...s, cutting: { ...s.cutting, ...changes } }));
  const { block, cutting } = spec;
  const shape = part.shape as Exclude<Shape, FoamTest>; // a test cut has a page of its own
  const single = parts.length === 1;
  /** Changes that need another block, which is made to fit. */
  const refit = async (changes: Partial<JobSpec>) => {
    const next = { ...spec, ...changes, placement: { ...spec.placement, x: 0, z: 0 } };
    const found = await post<Job>('/job/preview', { ...next, cut: 'shape', block: null, entry: null, hole_entries: [] }).catch(() => null);
    change({ ...changes, placement: next.placement, ...(found ? { block: roomy(found.smallest_block, block.x, next.foam) } : {}) });
  };
  const pickCut = (panel: number, cut: CutKind) => {
    if (cut === 'ends') setView((v) => (v === 'entry' || v === 'layout' ? 'shape' : v));
    if (panel === spec.panel) change({ cut });
    else void refit({ panel, cut });
  };
  useEffect(() => {
    const { next } = useStore.getState();
    if (next?.project !== project.id) return;
    useStore.setState({ next: null });
    if (!spec.gcode && (next.panel !== spec.panel || next.cut !== (spec.cut ?? 'shape'))) pickCut(next.panel, next.cut);
    // Only when the project is opened.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  /** Other foam splits the parts differently, so they start with their first piece again. */
  const pickFoam = (foam: JobSpec['foam']) => {
    if (single) void refit({ foam, panel: 0, cut: 'shape' });
    else change({ foam, panel: 0, others: spec.others!.map((other) => ({ ...other, panel: 0 })), entry: null, hole_entries: [] });
  };
  const splits = parts.some((p) => p.shape.kind === 'step' || p.shape.kind === 'wing_panel');
  const pieces = single ? [] : job?.parts[active]?.panels ?? []; // a single part has its list of cuts
  const edited = !!spec.gcode;
  const tight = !!job?.checks.some((check) => check.id === 'block' && check.level === 'error');
  const fit = (
    <button className="btn" style={{ gridColumn: '1/3' }} disabled={!job} onClick={() => {
      if (!single) void work(async () => ({ ...await arrange(spec, parts, { parts: [] }), waiting }));
      else change({ block: roomy(job!.smallest_block, block.x, spec.foam), placement: { ...spec.placement, x: 0, z: 0 } });
    }}>{single ? 'Fit the block to the part' : 'Fit the block to the parts'}</button>
  );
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
      <fieldset className="stack" disabled={edited || working}>
        <section className="panel" aria-label="Project">
          <header className="ph" style={{ paddingRight: 12 }}>
            <Icon path={mdiVectorPolyline} />
            <input className="plain" aria-label="Project name" maxLength={80} value={spec.name} onChange={(e) => change({ name: e.target.value })} />
          </header>
        </section>
        <PartsPanel spec={spec} source={source} waiting={waiting} active={active} busy={working} onActive={setActive} onWork={work} onRemove={removePart}
          onFiles={addFiles} onDrop={(index) => setWaiting(waiting.filter((_, i) => i !== index))} onMove={moveWaiting} />
        <section className="panel" aria-label="Shape">
          <header className="ph">
            <Icon path={shape.kind === 'wing_panel' ? mdiAirplane : shape.kind === 'step' ? mdiCubeOutline : shape.kind === 'text' ? mdiFormatText : mdiShapeOutline} />
            <h2>{parts.length > 1 ? `Part ${active + 1}` : 'Shape'}</h2>
          </header>
          <div className="pad stack">
            {shape.kind === 'step' ? <StepFields key={`${active} ${shape.file}`} shape={shape} source={part.name} change={changePart} ready={checked !== null || error !== null} /> : (
              <>
                <label className="fd">
                  <span>Shape</span>
                  <select value={shape.kind} onChange={(e) => changePart({ shape: DEFAULT_SHAPES[e.target.value as SimpleKind] })}>
                    {shape.kind === 'outline' && <option value="outline">Drawing</option>}
                    <option value="wing_panel">Wing</option><option value="text">Text</option>
                    <option value="rectangle">Rectangle</option><option value="circle">Circle</option>
                  </select>
                </label>
                <ShapeFields key={`${active} ${shape.kind}`} shape={shape} onChange={(changed) => changePart({ shape: changed })} />
              </>
            )}
            {pieces.length > 1 && (
              <label className="fd">
                <span>Piece</span>
                <select value={part.panel} onChange={(e) => changePart({ panel: Number(e.target.value) })}>
                  {pieces.map((piece, i) => <option key={i} value={i}>{i + 1} of {pieces.length}, {Number(piece.width.toFixed(1))} mm wide</option>)}
                </select>
              </label>
            )}
          </div>
          <Fold id="position" title="Position" summary={lies(part.placement, single)}>
            <div className="pad stack"><PlacementFields key={active} placement={part.placement} set={changePlacement} /></div>
          </Fold>
        </section>
        <section className="panel" aria-label="Foam block">
          <header className="ph"><Icon path={mdiCubeOutline} /><h2>Foam block</h2></header>
          {(splits || tight) && (
            <div className="pad g2" style={{ gap: '14px 10px' }}>
              {splits && <FoamFields foam={spec.foam ?? null} onChange={pickFoam} />}
              {tight && fit}
            </div>
          )}
          <Fold id="block" show={!splits} title="Size" summary={`${block.length} × ${block.width} × ${block.height} mm`}>
            <div className="pad g2" style={{ gap: '14px 10px' }}>
              <NumberField label="Length" unit="mm" value={block.length} onChange={(length) => changeBlock({ length })} />
              <NumberField label="Width" unit="mm" value={block.width} onChange={(width) => changeBlock({ width })} />
              <NumberField label="Height" unit="mm" value={block.height} onChange={(height) => changeBlock({ height })} />
              <NumberField label="Starts at x" unit="mm" value={block.x} onChange={(x) => changeBlock({ x })} />
              {!tight && fit}
            </div>
          </Fold>
        </section>
        {spec.cut !== 'ends' && <EntryPanel show={view === 'entry'} spec={spec} job={job} picked={picked} onPick={(way) => { setPicked(way); setView('entry'); }} onChange={change} />}
      </fieldset>
      <Preview spec={spec} job={job} model={model} arranging={working} project={project.id} error={error} busy={checked !== spec} onCut={() => setAsking(true)} view={view} setView={setView} picked={picked} onPick={setPicked} onChange={change} onEdit={() => (edited ? edit() : setQuestion('edit'))} active={active} onActive={setActive} onMove={(index, to) => changePlacement(to, index)} />
      <div className="stack">
        {single && stepsOf(job?.panels ?? []).length > 1 && <fieldset disabled={edited}><BlocksPanel project={project} spec={spec} job={job} onPick={pickCut} /></fieldset>}
        <section className="panel" aria-label="Cutting">
          <header className="ph"><Icon path={mdiCubeOutline} /><h2>Cutting</h2></header>
          <fieldset disabled={edited}>
            <div className="pad stack">
            <div className="row">
            <Photo material={material} />
            <label className="fd" style={{ flex: 1 }}>
              <span>Material</span>
              <select
                value={materialId ?? ''} onChange={(e) => {
                  const chosen = materials.find((m) => m.id === e.target.value);
                  setMaterialId(chosen?.id ?? null);
                  if (chosen) changeCutting(cuttingOf(chosen, (material && paceOf(material, cutting)) ?? 'normal'));
                }}
              >
                {!material && <option value="">None</option>}
                {materials.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
              </select>
            </label>
            </div>
            {material && <PaceChoice material={material} cutting={cutting} onChange={changeCutting} />}
            </div>
            <Fold id="cutting" show={!material} title="Fine-tuning" summary={`${cutting.speed} mm/s, ${cutting.power} W`}>
            <div className="pad stack">
            <div className="g2" style={{ gap: '14px 10px' }}>
              <NumberField label="Speed" unit="mm/s" value={cutting.speed} onChange={(speed) => changeCutting({ speed })} />
              <NumberField label="Wire power" unit="W" value={cutting.power} onChange={(power) => changeCutting({ power })} />
              <NumberField label="Melted gap" unit="mm" value={cutting.kerf} onChange={(kerf) => changeCutting({ kerf })} />
              <NumberField label="Wire lag" unit="mm" value={cutting.lag ?? 0} onChange={(lag) => changeCutting({ lag })} />
              <NumberField
                label="Less power if slow" unit="%" value={Math.round((cutting.power_follows_speed ?? 0) * 100)}
                onChange={(percent) => changeCutting({ power_follows_speed: percent / 100 })}
              />
              <NumberField
                label="Less power if thin" unit="%" value={Math.round((cutting.less_power_if_thin ?? 0) * 100)}
                onChange={(percent) => changeCutting({ less_power_if_thin: percent / 100 })}
              />
              <NumberField label="Bow at corners" unit="mm" value={spec.corner_bow ?? 0} onChange={(corner_bow) => change({ corner_bow })} />
            </div>
            <label className="fd">
              <span>Cut first</span>
              <select value={spec.first_side ?? 'auto'} onChange={(e) => change({ first_side: e.target.value as JobSpec['first_side'] })}>
                <option value="auto">Automatic (top)</option>
                <option value="top">Top</option>
                <option value="underside">Underside</option>
              </select>
            </label>
            <div className="mut small">The order and the lower power in thin places are not tested on a real machine yet.</div>
            </div>
            </Fold>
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

/** Whether only the place differs, not how the part is turned. */
const samePose = (a: Placement, b: Placement) => (a.turn ?? 0) === (b.turn ?? 0) && !a.flip === !b.flip && !a.mirror === !b.mirror;

function stretch(p: Position, span: number): number {
  return Math.hypot(span, p.right_x - p.left_x, p.right_z - p.left_z) - span;
}

export function Checks(props: { spec: JobSpec; job: Job | null; error: string | null; busy: boolean }) {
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
        ...(spec.shape.kind === 'foam_test' ? [] : [spec.gcode ? [mdiAlertOutline, 'heat', 'The G-code was edited by hand. HeatCut cannot tell whether the part comes out right'] : spec.cutting.kerf > 0
          ? [mdiInformationOutline, 'mut', job?.expected_deviation != null ? `The part should be within ${Math.max(0.1, job.expected_deviation).toFixed(1)} mm of its shape, if the melted gap is right` : 'The melted gap is made up for']
          : [mdiAlertOutline, 'heat', 'The part gets smaller by the melted gap. Enter its width to make up for it']] as [string, string, string][]),
        machine ? [mdiAlertOutline, 'heat', machine] : [mdiCheckCircleOutline, 'ok', 'The machine is ready'],
      ];
  const fine = (tone: string) => tone === 'ok' || tone === 'mut';
  const line = ([icon, tone, text]: [string, string, string]) => (
    <div className="li" style={{ minHeight: 42 }} key={text} role={tone === 'er' ? 'alert' : undefined}>
      <span className={tone}><Icon path={icon} /></span><span>{text}</span>
    </div>
  );
  const good = lines.filter(([, tone]) => fine(tone));
  return (
    <section className="panel" aria-label="Checks">
      <header className="ph">
        <Icon path={mdiShieldCheckOutline} /><h2>Checks</h2><span className="sp" />
        {props.busy && !error && <span className="mut small" role="status" style={{ paddingRight: 12 }}>Working out the cut…</span>}
      </header>
      <div className={props.busy && !error ? 'old' : undefined} style={{ marginTop: -1 }}>
        {(job || error) && lines.filter(([, tone]) => !fine(tone)).map(line)}
      {job && !error && good.length > 0 && (
        <Fold id="checks" title={<span className="row"><span className="ok"><Icon path={mdiCheckCircleOutline} /></span>{good.length < lines.length ? 'The rest is fine' : 'Everything is fine'}</span>}>
          <div>{good.map(line)}</div>
        </Fold>
      )}
      </div>
    </section>
  );
}

/** Stays below the preview, so that starting the cut never needs scrolling. */
function CutBar({ job, error, busy, warned, onCut, onSimulate }: {
  job: Job | null; error: string | null; busy: boolean; warned: boolean; onCut: () => void; onSimulate?: () => void;
}) {
  const machine = reasonNotReady(useStore((s) => s.live?.machine?.state));
  const problem = error ?? job?.checks.find((check) => check.level === 'error')?.text;
  const [icon, tone, text] = problem ? [mdiAlertOutline, 'er', problem]
    : busy || !job ? [mdiInformationOutline, 'mut', 'Working out the cut…']
    : machine ? [mdiAlertOutline, 'heat', machine]
    : [...(warned ? [mdiAlertOutline, 'heat'] : [mdiCheckCircleOutline, 'ok']), `Ready, ${duration(job.cutting_time)}`];
  return (
    <div className="row pad bt cutbar">
      <span className={tone}><Icon path={icon} /></span><span className="two" style={{ flex: 1 }}>{text}</span>
      {onSimulate && <button className="btn" disabled={!!error || busy || !job || job.times.length < 2} onClick={onSimulate}>Simulate</button>}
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

/** The tabs. Parts can be seen in 3D ('shape') or from the side ('layout'). */
const TABS: readonly (readonly [View, string])[] = [['shape', 'Parts'], ['entry', 'Entry'], ['cut', 'Simulate'], ['code', 'G-code']];
const LOOKS = [['shape', '3D'], ['layout', 'Side view']] as const;
const ignore = () => {};

/** Where to look when one of these checks is not fine. The others have nothing to see or to change in a view. */
const SHOWN_IN: Record<string, View> = { slits: 'entry', route: 'entry', parts: 'layout', block: 'layout' };
const seenIn = new Map<string, Set<string>>(); // by project, until the page is loaded again

/** Views that need a look, until they were opened, and whether any warning was not looked at. */
function useAlerts(project: string, spec: JobSpec, job: Job | null, view: View, views: View[]) {
  const [, redraw] = useState(0);
  const seen = seenIn.get(project) ?? new Set<string>();
  const chosen = !!job && job.slits.every((slit) => spec.hole_entries?.some((entry) => entry.hole === slit.hole));
  const open = spec.gcode ? [] : (job?.checks ?? []).filter(({ id, level, text }) => level !== 'ok' && !seen.has(text) && !(id === 'slits' && chosen));
  const looked = open.filter(({ id }) => SHOWN_IN[id] === view).map(({ text }) => text).join('\n');
  useEffect(() => {
    if (!looked) return;
    seenIn.set(project, new Set([...(seenIn.get(project) ?? []), ...looked.split('\n')]));
    redraw((n) => n + 1);
  }, [project, looked]);
  const alerts: Partial<Record<View, string>> = {};
  for (const { id, text } of open) {
    const where = SHOWN_IN[id];
    if (where && where !== view && views.includes(where)) alerts[where] ??= text;
  }
  return { alerts, warned: open.some(({ level }) => level === 'warning') || !!spec.gcode };
}

export function Preview(props: { spec: JobSpec; job: Job | null; model?: Mesh[] | null; arranging?: boolean; project: string; error: string | null; busy: boolean; onCut: () => void; view: View; setView: (view: View) => void; views?: View[]; onEdit?: () => void; active?: number; onActive?: (part: number) => void; onMove?: (part: number, to: Partial<Placement>) => void } & Partial<Omit<EntryProps, 'spec' | 'job'>>) {
  const { job, view, setView, spec, error, busy } = props;
  const views = (props.views ?? ['shape', 'layout', 'entry', 'cut', 'code']).filter((name) => spec.cut !== 'ends' || (name !== 'entry' && name !== 'layout'));
  const { alerts, warned } = useAlerts(props.project, spec, job, view, views);
  const inParts = view === 'shape' || view === 'layout';
  const [look, setLook] = useState<View>('shape'); // how the parts were seen last
  useEffect(() => { if (inParts) setLook(view); }, [inParts, view]);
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

  const opening = useStore((s) => s.opening);
  const waiting = opening || (props.arranging ? 'Arranging the parts…' : busy && !error ? 'Working out the cut…' : '');

  const simulate = () => { setTime(0); setPlaying(true); setView('cut'); };
  const open = (tab: View) => {
    if (tab === 'cut' && view !== 'cut' && time === 0) simulate();
    else if (tab !== 'shape') setView(tab);
    else if (!inParts) setView(views.includes(look) ? look : 'shape');
  };

  return (
    <section className="panel" aria-label="Preview">
      <header className="ph">
        <Icon path={mdiCubeScan} className="hs" /><h2 className="hs">Preview</h2><span className="sp hs" />
        <div className="views">
          <Seg
            label="View" value={inParts ? 'shape' : view} onChange={open} options={TABS.filter(([name]) => views.includes(name))}
            alerts={{ ...alerts, shape: inParts ? undefined : alerts.layout }}
          />
        </div>
      </header>
      <div className="stage">
      {inParts && views.includes('layout') && <Seg className="seg look" label="Look at the parts" value={view} onChange={setView} options={LOOKS} alerts={alerts} />}
      {view === 'code' ? <Code spec={props.spec} ready={!busy && !error && !job?.checks.some((check) => check.level === 'error')} onEdit={props.onEdit} />
        : view === 'layout' ? <LayoutView spec={props.spec} job={job} active={props.active ?? 0} onActive={props.onActive ?? ignore} onMove={props.onMove ?? ignore} />
        : view === 'entry' ? <EntryView spec={props.spec} job={job} picked={props.picked ?? null} onPick={props.onPick ?? ignore} onChange={props.onChange ?? ignore} /> : (
        <MachineView
          className={view === 'cut' ? 'tall less' : 'tall'} focus solid={view === 'shape'} job={job} model={props.model} hot instant
          position={view === 'cut' ? at?.position ?? null : null} done={view === 'cut' ? time : 0}
        />
      )}
      {waiting && <Waiting text={waiting} empty={!job && !(props.model && (view === 'shape' || view === 'cut'))} />}
      </div>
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
      <CutBar job={job} error={error} busy={busy} warned={warned} onCut={props.onCut} onSimulate={view === 'cut' ? undefined : simulate} />
    </section>
  );
}

function Code({ spec, ready, onEdit }: { spec: JobSpec; ready: boolean; onEdit?: () => void }) {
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
        {!TOUCHSCREEN && <button className="btn" disabled={!code} onClick={download}>Download</button>}
        {onEdit && <button className="btn" disabled={!code || (!ready && !spec.gcode)} onClick={onEdit}><Icon path={mdiPencil} />Edit</button>}
      </div>
    </>
  );
}
