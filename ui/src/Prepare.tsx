import type { ReactNode } from 'react';
import { Suspense, lazy, useEffect, useMemo, useRef, useState } from 'react';
import {
  mdiAlertOutline, mdiAirplane, mdiChevronRight, mdiClipboardCheckOutline, mdiContentCut, mdiFormatText, mdiCheckCircleOutline, mdiCubeOutline, mdiCubeScan,
  mdiInformationOutline, mdiPencil, mdiRedo, mdiUndo, mdiShapeOutline, mdiShieldCheckOutline, mdiTuneVariant, mdiVectorPolyline, mdiViewGridOutline,
} from '@mdi/js';
import type { BlockPart, FoamTest, Job, JobSpec, Library, Material, Mesh, Placement, Position, Project, Shape } from './api';
import { AXES, get, partsOf, post, put } from './api';
import { CutDialog, reasonNotReady } from './CutDialog';
import { FoamTestEditor } from './FoamTest';
import { LayoutView } from './Layout';
import { MachineView } from './MachineView';
import { Confirm, Fold, Icon, NumberField, Seg, clock, describe, duration, sketch } from './parts';
import { PartsPanel, PlacementFields, arrange, lies, type Contents } from './BlockParts';
import { DEFAULT_SHAPES, type SimpleKind, NewButtons } from './Projects';
import { PACES, PaceChoice, Photo, cuttingOf, paceOf } from './paces';
import { BlocksPanel, FoamFields, type CutKind, stepsOf } from './Blocks';
import { ShapeFields, StepFields } from './ShapeFields';
import { type Mark, STEPS, type Step, Stepper, progress } from './steps';
import { OpenArea, moveToNewProject, readParts, roomy } from './step';
import { run, showError, useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';
import { incomplete, useUndo, useUndoKeys } from './undo';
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
      <header className="ph"><Icon path={mdiVectorPolyline} /><h2>Prepare</h2></header>
      <div className="pad stack">
        <OpenArea />
        <div className="row wrap"><span className="mut">Or start with</span><NewButtons labels /></div>
      </div>
    </section>
  );
}

/** Until a new project is there. Looks like the project, so that only what is missing appears later. */
function Opening() {
  const name = useStore((s) => s.incoming?.name);
  const model = useStore((s) => s.incoming?.model ?? null);
  const opening = useStore((s) => s.opening);
  return (
    <div className="prep wiz">
      <section className="panel" aria-label="Project"><header className="ph" style={{ paddingRight: 12 }}><Icon path={mdiVectorPolyline} /><h2>{name}</h2></header></section>
      <section className="panel" aria-label="Preview">
        <Stepper steps={STEPS} step="foam" visited={new Set()} code={false} />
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
  const [unfinished, setUnfinished] = useState(project.unfinished); // the last step was never opened
  const [wanted, setStep] = useState<Step>(() => (project.unfinished ? progress.get(project.id)?.step ?? 'foam' : 'cut'));
  const [visited, setVisited] = useState<ReadonlySet<Step>>(() =>
    progress.get(project.id)?.visited ?? new Set<Step>(project.unfinished ? ['foam'] : STEPS.map(([name]) => name)));
  const [look, setLook] = useState<Look>('shape'); // how the parts are seen
  const [code, setCode] = useState(false); // the G-code is shown instead of the step
  const [asking, setAsking] = useState(false);
  const [question, setQuestion] = useState<'edit' | 'discard' | null>(null);
  const [editing, setEditing] = useState<string | null>(null); // the text the editor starts with
  const materials = useStore((s) => s.library!.materials);
  const revision = useStore((s) => s.info); // limits may have changed
  const material = materials.find((m) => m.id === materialId);
  const latest = useRef({ spec, source, waiting, materialId, unfinished });
  latest.current = { spec, source, waiting, materialId, unfinished };

  // The way of the wire cannot be chosen for slanted ends.
  const steps = STEPS.filter(([name]) => spec.cut !== 'ends' || name !== 'entry');
  const step = steps.some(([name]) => name === wanted) ? wanted : 'parts';
  const openStep = (name: Step) => {
    setStep(name);
    setCode(false);
    setVisited((old) => new Set([...old, name]));
    if (name === 'cut') setUnfinished(false);
    document.querySelector('.main')?.scrollTo(0, 0);
  };
  useEffect(() => { progress.set(project.id, { step, visited }); }, [project.id, step, visited]);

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
  const missing = incomplete(spec); // the step with an empty field
  useEffect(() => {
    if (missing) {
      setError('A number is missing. Its field is marked in red.');
      return;
    }
    let current = true;
    const old = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const preview = await post<Job>(`/job/preview?project=${project.id}`, spec, old.signal);
        if (!current) return;
        setJob(preview);
        setChecked(spec);
        setError(null);
        // A warning that was there when the last step was reached does not ask for a look again.
        if (spec === project.spec && !project.unfinished) markSeen(project.id, preview);
        if (spec !== project.spec || materialId !== project.material || waiting !== project.waiting || !project.sketch.length) {
          await run(() => put('/projects', { id: project.id, spec, material: materialId, source, waiting, unfinished: latest.current.unfinished, sketch: sketch(preview) }));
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

  // Not together with the changes above, because working out the cut again would stop the simulation.
  const saved = checked === spec;
  useEffect(() => {
    if (unfinished || !project.unfinished || !saved || !job) return;
    void run(() => put('/projects', { id: project.id, spec, material: materialId, source, waiting, unfinished, sketch: sketch(job) }));
    // Only once, when the last step is reached.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [unfinished, saved]);

  const [undone, setUndone] = useState(0); // fields that keep their own text start again
  const { undo, redo } = useUndo(project.id, { spec, source, waiting, material: materialId }, (old) => {
    setSpec(old.spec);
    setSource(old.source);
    setWaiting(old.waiting);
    setMaterialId(old.material);
    setActive((a) => Math.min(a, old.spec.others?.length ?? 0));
    setPicked(null);
    setUndone((n) => n + 1);
  });
  useUndoKeys(working ? null : undo, working ? null : redo);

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
        await put('/projects', { id: project.id, spec: all, material: latest.current.materialId, source: done.source, waiting: done.waiting, unfinished: latest.current.unfinished, sketch: [] });
        const library = await get<Library>('/library');
        useStore.setState((s) => ({ library, waited: s.waited + 1 }));
        return;
      }
      setSpec(all);
      setSource(done.source);
      setWaiting(done.waiting);
      setActive((a) => Math.min(next ?? a, others?.length ?? 0));
      if (next !== undefined) openStep('parts'); // new parts can be seen there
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
    put('/projects', { id: project.id, spec, material: materialId, source, waiting: [], unfinished, sketch: job ? sketch(job) : [] }));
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
  const locks = edited || working;
  const view: View = code ? 'code' : step === 'foam' ? 'shape' : step === 'parts' ? (spec.cut === 'ends' ? 'shape' : look) : step;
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
    <div className="prep wiz">
      <div className="stack">
        <section className="panel" aria-label="Project">
          <header className="ph" style={{ gap: 8 }}>
            <Icon path={mdiVectorPolyline} />
            <input className="plain" aria-label="Project name" title={spec.name} maxLength={80} disabled={locks} value={spec.name} onChange={(e) => change({ name: e.target.value })} />
            <button className="ib" title="Undo (Ctrl+Z)" aria-label="Undo" disabled={!undo || working} onClick={() => undo?.()}><Icon path={mdiUndo} /></button>
            <button className="ib" style={{ marginLeft: -8 }} title="Redo (Ctrl+Y)" aria-label="Redo" disabled={!redo || working} onClick={() => redo?.()}><Icon path={mdiRedo} /></button>
          </header>
        </section>
        <fieldset className="stack" disabled={locks && step !== 'cut'}>
        {step === 'foam' && <ToCut parts={parts} job={job} />}
        {step === 'parts' && <>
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
        </>}
        {step === 'foam' && (
        <section className="panel" aria-label="Foam block">
          <header className="ph"><Icon path={mdiCubeOutline} /><h2>Foam block</h2></header>
          {(splits || tight) && (
            <div className="pad g2" style={{ gap: '14px 10px' }}>
              {splits && <FoamFields key={undone} foam={spec.foam ?? null} onChange={pickFoam} />}
              {splits && !spec.foam && <p className="mut small" style={{ gridColumn: '1/3' }}>HeatCut uses the smallest block that fits. Choose a size if you already have a piece of foam.</p>}
              {tight && fit}
            </div>
          )}
          <Fold id="block" show={!splits} title="Size" summary={`${[block.length, block.width, block.height].map((size) => (Number.isNaN(size) ? '?' : size)).join(' × ')} mm`}>
            <div className="pad g2" style={{ gap: '14px 10px' }}>
              <NumberField positive label="Length" unit="mm" value={block.length} onChange={(length) => changeBlock({ length })} />
              <NumberField positive label="Width" unit="mm" value={block.width} onChange={(width) => changeBlock({ width })} />
              <NumberField positive label="Height" unit="mm" value={block.height} onChange={(height) => changeBlock({ height })} />
              <NumberField label="Starts at x" unit="mm" value={block.x} onChange={(x) => changeBlock({ x })} />
              {!tight && fit}
            </div>
          </Fold>
        </section>
        )}
        {step === 'entry' && <EntryPanel spec={spec} job={job} picked={picked} onPick={(way) => { setPicked(way); setCode(false); }} onChange={change} />}
        {step === 'cut' && <Summary spec={spec} job={job} material={material} parts={parts} steps={steps} onStep={openStep} />}
        </fieldset>
      </div>
      <Preview spec={spec} job={job} model={model} arranging={working} project={project.id} error={error} busy={checked !== spec} onCut={() => setAsking(true)} view={view} setView={(name) => { if (name === 'shape' || name === 'layout') setLook(name); }}
        guide={{ steps, step, visited, open: openStep, code, onCode: () => setCode(!code), left: waiting.length, missing }} picked={picked} onPick={setPicked} onChange={change} onEdit={() => (edited ? edit() : setQuestion('edit'))} active={active} onActive={setActive} onMove={(index, to) => changePlacement(to, index)} />
      <div className="stack">
        {(step === 'foam' || step === 'cut') && single && stepsOf(job?.panels ?? []).length > 1 && <fieldset disabled={edited}><BlocksPanel project={project} spec={spec} job={job} onPick={pickCut} /></fieldset>}
        {step === 'foam' && <section className="panel" aria-label="Cutting">
          <header className="ph"><Icon path={mdiTuneVariant} /><h2>Cutting</h2></header>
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
              <NumberField positive label="Speed" unit="mm/s" value={cutting.speed} onChange={(speed) => changeCutting({ speed })} />
              <NumberField positive label="Wire power" unit="W" value={cutting.power} onChange={(power) => changeCutting({ power })} />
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
        </section>}
        <Checks spec={spec} job={job} error={error} busy={checked !== spec} early={!reachedEntry(visited)} />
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
          text="The G-code is made from the shape again. You can undo this until the page is loaded again."
        />
      )}
      {editing !== null && (
        <Suspense><CodeEditor spec={spec} text={editing} onSave={(gcode) => change({ gcode })} onClose={() => setEditing(null)} /></Suspense>
      )}
    </div>
    </>
  );
}

/** The step where the way of the wire is chosen was opened or skipped. Before that, nobody has to care about it. */
const reachedEntry = (visited: ReadonlySet<Step>) => visited.has('entry') || visited.has('cut');

/** The parts, as a reminder of what the foam is for. */
function ToCut({ parts, job }: { parts: BlockPart[]; job: Job | null }) {
  const shown = parts.length > 4 ? parts.slice(0, 3) : parts;
  const pieces = parts.length === 1 ? job?.panels.length ?? 1 : 1;
  // The smallest block has some room around the parts. If they fit in the block as it is, that is enough too.
  const fits = !job?.checks.some(({ id, level }) => id === 'block' && level === 'error');
  const sizes = job && (['length', 'width', 'height'] as const).map((side) => Math.ceil((fits ? Math.min(job.smallest_block[side], job.block[side]) : job.smallest_block[side]) - 1e-6));
  const enough = sizes && job.spec.cut !== 'ends' && `A block of ${sizes.join(' × ')} mm is enough`;
  return (
    <section className="panel" aria-label="Parts to cut">
      <header className="ph"><Icon path={mdiViewGridOutline} /><h2>{parts.length > 1 ? `${parts.length} parts to cut` : 'Part to cut'}</h2></header>
      <div className="pad stack" style={{ gap: 8 }}>
        {shown.map((part, i) => <span key={i} className="name">{describe(part.shape, part.name)}</span>)}
        {parts.length > shown.length && <span className="mut">and {parts.length - shown.length} more</span>}
        <span className="mut small">
          {pieces > 1 && `It is cut in ${pieces} pieces. `}{enough && `${enough}${pieces > 1 ? ' for the chosen one' : ''}. `}You add and arrange parts in the next step.
        </span>
      </div>
    </section>
  );
}

/** What was chosen in the other steps, each with a way back. */
function Summary({ spec, job, material, parts, steps, onStep }: {
  spec: JobSpec; job: Job | null; material: Material | undefined; parts: BlockPart[]; steps: readonly (readonly [Step, string])[]; onStep: (step: Step) => void;
}) {
  const { length, width, height } = job?.block ?? spec.block;
  const pace = material && paceOf(material, spec.cutting);
  const mm = (size: number) => Number(size.toFixed(1));
  const lines: [string, string, Step][] = [
    ['Foam', [material?.name, `${mm(length)} × ${mm(width)} × ${mm(height)} mm`].filter(Boolean).join(', '), 'foam'],
    ['How to cut', `${PACES.find(([name]) => name === pace)?.[1] ?? 'Own values'}, ${spec.cutting.speed} mm/s`, 'foam'],
    [parts.length > 1 ? 'Parts' : 'Part', parts.length > 1 ? String(parts.length) : describe(parts[0]!.shape, parts[0]!.name), 'parts'],
    ['Wire entry', spec.entry || spec.hole_entries?.length ? 'Chosen' : 'Automatic', 'entry'],
  ];
  return (
    <section className="panel" aria-label="Summary">
      <header className="ph"><Icon path={mdiClipboardCheckOutline} /><h2>Summary</h2></header>
      <div style={{ marginTop: -1 }}>
        {lines.filter(([, , step]) => steps.some(([name]) => name === step)).map(([name, value, step]) => (
          <button className="li" key={name} title="Change" aria-label={`${name}: ${value}. Change`} onClick={() => onStep(step)}>
            <span style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}><span className="mut small">{name}</span><br />{value}</span>
            <span className="mut"><Icon path={mdiPencil} /></span>
          </button>
        ))}
      </div>
    </section>
  );
}

/** Whether only the place differs, not how the part is turned. */
const samePose = (a: Placement, b: Placement) => (a.turn ?? 0) === (b.turn ?? 0) && !a.flip === !b.flip && !a.mirror === !b.mirror;

function stretch(p: Position, span: number): number {
  return Math.hypot(span, p.right_x - p.left_x, p.right_z - p.left_z) - span;
}

export function Checks(props: { spec: JobSpec; job: Job | null; error: string | null; busy: boolean; early?: boolean }) {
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
        ...(job?.checks ?? []).filter((check) => !props.early || !waits(check)).map(({ level, text }): [string, string, string] => [...icons[level], text]),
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
        <Fold id="checks" title={<span className="row"><span className="ok"><Icon path={mdiCheckCircleOutline} /></span>{good.length < lines.length ? 'The rest is fine' : props.early ? 'Fine so far' : 'Everything is fine'}</span>}>
          <div>{good.map(line)}</div>
        </Fold>
      )}
      </div>
    </section>
  );
}

type Status = [icon: string, tone: string, text: string];

/** Stays below the preview, so that going on never needs scrolling. */
function CutBar({ status: [icon, tone, text], children }: { status: Status; children: ReactNode }) {
  return (
    <div className="row pad bt cutbar">
      <span className={tone}><Icon path={icon} /></span><span className="two" role="status" style={{ flex: 1 }}>{text}</span>
      {children}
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

/** The tabs, if there are no steps. Parts can be seen in 3D ('shape') or from the side ('layout'). */
const TABS: readonly (readonly [View, string])[] = [['shape', 'Parts'], ['cut', 'Simulate'], ['code', 'G-code']];
type Look = 'shape' | 'layout';
const LOOKS = [['shape', '3D'], ['layout', 'Side view']] as const;
const ignore = () => {};

/** Where to look when one of these checks is not fine. The others have nothing to see or to change in a view. */
const SHOWN_IN: Record<string, View> = { slits: 'entry', route: 'entry', parts: 'layout', block: 'layout' };
const seenIn = new Map<string, Set<string>>(); // by project, until the page is loaded again

/** A warning about the way of the wire, which says nothing before one gets to that step. */
const waits = ({ id, level }: Job['checks'][number]) => level === 'warning' && SHOWN_IN[id] === 'entry';

const markSeen = (project: string, job: Job) =>
  seenIn.set(project, new Set([...(seenIn.get(project) ?? []), ...job.checks.filter(waits).map(({ text }) => text)]));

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

/** The steps around the preview. */
interface Guide {
  steps: readonly (readonly [Step, string])[];
  step: Step;
  visited: ReadonlySet<Step>;
  open: (step: Step) => void;
  code: boolean;
  onCode: () => void;
  left: number; // parts without room in the block
  missing: 'foam' | 'parts' | null; // the step with an empty field
}

/** What is wrong in which step. */
function marksOf({ step, visited, left, missing }: Guide, job: Job | null, alerts: Partial<Record<View, string>>): Partial<Record<Step, Mark>> {
  const wrong = (...ids: string[]) => job?.checks.find(({ id, level }) => level === 'error' && ids.includes(id))?.text;
  const early = !reachedEntry(visited);
  // Nothing pulses before one got there. The colour alone already tells that something is wrong.
  const passed = (name: Step) => {
    const names = STEPS.map(([other]) => other);
    return name !== step && names.slice(names.indexOf(name) + 1).some((other) => visited.has(other));
  };
  const marks: Partial<Record<Step, Mark>> = {};
  const mark = (name: Step, error: string | undefined, warning: string | undefined | false, alert?: string) => {
    const text = error ?? (warning || undefined);
    if (text) marks[name] = { tone: error ? 'bad' : 'warn', text, pulse: !!alert && passed(name) };
  };
  const room = left > 0 && noRoom(left);
  const empty = (name: Step) => (missing === name ? 'A number is missing' : undefined);
  mark('foam', empty('foam') ?? wrong('block'), tooSmall(job) ?? room);
  mark('parts', empty('parts') ?? wrong('parts', 'block'), alerts.layout ?? room, alerts.layout);
  mark('entry', wrong('route'), !early && alerts.entry, alerts.entry);
  return marks;
}

/** The block does not fit in the foam it shall be cut from. */
const tooSmall = (job: Job | null) => job?.checks.find(({ id, level }) => id === 'foam' && level !== 'ok')?.text;

const noRoom = (count: number) => `${count > 1 ? `${count} parts do` : '1 part does'} not fit in this foam`;

export function Preview(props: { spec: JobSpec; job: Job | null; model?: Mesh[] | null; arranging?: boolean; project: string; error: string | null; busy: boolean; onCut: () => void; view: View; setView: (view: View) => void; guide?: Guide; onEdit?: () => void; active?: number; onActive?: (part: number) => void; onMove?: (part: number, to: Partial<Placement>) => void } & Partial<Omit<EntryProps, 'spec' | 'job'>>) {
  const { job, view, setView, spec, error, busy, guide } = props;
  const views: View[] = !guide ? ['shape', 'cut', 'code'] : spec.cut === 'ends' ? ['shape', 'cut', 'code'] : ['shape', 'layout', 'entry', 'cut', 'code'];
  const { alerts, warned } = useAlerts(props.project, spec, job, view, views);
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

  const play = () => { setTime(0); setPlaying(true); };
  const simulate = () => { play(); setView('cut'); };
  const openStep = (step: Step) => {
    if (step === 'cut' && guide!.step !== 'cut') play();
    guide!.open(step);
  };
  const place = guide ? guide.steps.findIndex(([name]) => name === guide.step) : -1;
  const [back, next] = [guide?.steps[place - 1], guide?.steps[place + 1]];

  const machine = reasonNotReady(useStore((s) => s.live?.machine?.state));
  const problem = error ?? job?.checks.find((check) => check.level === 'error')?.text;
  const fine = (text: string): Status => [mdiCheckCircleOutline, 'ok', text];
  const status = ((): Status => {
    if (problem) return [mdiAlertOutline, 'er', problem];
    if (busy || !job) return [mdiInformationOutline, 'mut', 'Working out the cut…'];
    const count = partsOf(spec).length;
    const left = guide?.left ?? 0;
    if (guide?.step === 'foam') {
      const { length, width, height } = job.block;
      const wrong = tooSmall(job) ?? (left ? noRoom(left) : '');
      if (wrong) return [mdiAlertOutline, 'heat', wrong];
      if (spec.foam) return fine(count > 1 ? `All ${count} parts fit in this foam` : job.panels.length > 1 ? `Cut from ${job.panels.length} blocks of this foam` : 'The part fits in this foam');
      return [mdiInformationOutline, 'mut', `You need a block of ${[length, width, height].map((size) => Number(size.toFixed(1))).join(' × ')} mm`];
    }
    if (guide?.step === 'parts') {
      if (left) return [mdiAlertOutline, 'heat', `${noRoom(left)} and ${left > 1 ? 'are' : 'is'} not cut`];
      return fine(count > 1 ? `${count} parts in the block` : 'The part is in the block');
    }
    if (guide?.step === 'entry') return fine(spec.entry || spec.hole_entries?.length ? 'You chose where the wire comes in' : 'Chosen automatically, no need to change it');
    if (machine) return [mdiAlertOutline, 'heat', machine];
    return [...(warned || left ? [mdiAlertOutline, 'heat'] as const : [mdiCheckCircleOutline, 'ok'] as const), `Ready, ${duration(job.cutting_time)}`];
  })();
  const cut = <button className={guide ? 'btn pri cutb' : 'btn pri'} disabled={!!problem || busy || !!machine} onClick={props.onCut}>{guide && <Icon path={mdiContentCut} />}Cut this block</button>;

  return (
    <section className="panel" aria-label="Preview">
      {guide ? <Stepper {...guide} marks={marksOf(guide, job, alerts)} onStep={openStep} /> : (
        <header className="ph">
          <Icon path={mdiCubeScan} className="hs" /><h2 className="hs">Preview</h2><span className="sp hs" />
          <div className="views">
            <Seg label="View" value={view} onChange={(tab) => (tab === 'cut' && view !== 'cut' && time === 0 ? simulate() : setView(tab))} options={TABS} />
          </div>
        </header>
      )}
      <div className="stage">
      {guide?.step === 'parts' && !guide.code && views.includes('layout') && <Seg className="seg look" label="Look at the parts" value={view} onChange={setView} options={LOOKS} alerts={alerts} />}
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
      <CutBar status={status}>
        {guide ? (
          <>
            {back && <button className="btn txt" onClick={() => openStep(back[0])}>Back</button>}
            {next ? (
              <button className="btn nextb" aria-label={`Next: ${next[1]}`} onClick={() => openStep(next[0])}>
                <span>Next<span className="hs">: {next[1]}</span></span><Icon path={mdiChevronRight} />
              </button>
            ) : cut}
          </>
        ) : (
          <>
            {view !== 'cut' && <button className="btn" disabled={!!error || busy || !job || job.times.length < 2} onClick={simulate}>Simulate</button>}
            {cut}
          </>
        )}
      </CutBar>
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
