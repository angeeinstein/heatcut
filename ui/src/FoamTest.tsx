// The guided test cut: start it, cut it, enter what was measured, and save the settings for the foam.
import type { ReactNode } from 'react';
import { useEffect, useState } from 'react';
import {
  mdiAlertOutline, mdiCheckCircleOutline, mdiChevronRight, mdiClipboardCheckOutline, mdiContentSave, mdiCubeOutline, mdiInformationOutline, mdiPencil,
  mdiProgressClock, mdiRuler, mdiSpeedometer, mdiTestTube,
} from '@mdi/js';
import type { Block, CutRecord, FoamResult, FoamTest, Foam, Job, JobSpec, Material, Project, Ring } from './api';
import { get, newId, post, put } from './api';
import { placing } from './Blocks';
import { CutDialog } from './CutDialog';
import { PACES } from './paces';
import { Dialog, Field, Icon, NumberField, sketch } from './parts';
import { NeedsPin } from './Pin';
import { Checks, CutBar, Preview, type Status } from './Prepare';
import { type Mark, Stepper } from './steps';
import { go, run, useStore, watchFoam } from './store';

const specOf = (shape: FoamTest, block: Block): JobSpec => ({
  name: `${shape.name} test`.slice(0, 80), shape, panel: 0, block, placement: { x: 0, z: 0 },
  cutting: { speed: shape.strips[0]!.speed, power: shape.strips[0]!.power, kerf: 0 },
});

const plan = (name: string, like: string, block: Block) => post<FoamTest>('/foam-test', { name, like, block });

function BlockFields({ block, onChange }: { block: Block; onChange: (block: Block) => void }) {
  return (
    <div className="g2" style={{ gap: '14px 10px' }}>
      <NumberField positive label="Length" unit="mm" value={block.length} onChange={(length) => onChange({ ...block, length })} />
      <NumberField positive label="Width" unit="mm" value={block.width} onChange={(width) => onChange({ ...block, width })} />
      <NumberField positive label="Height" unit="mm" value={block.height} onChange={(height) => onChange({ ...block, height })} />
      <NumberField label="Starts at x" unit="mm" value={block.x} onChange={(x) => onChange({ ...block, x })} />
    </div>
  );
}

const valid = ({ x, length, width, height }: Block) => !Number.isNaN(x) && length > 0 && width > 0 && height > 0;

/** Asks for the foam and the piece of scrap, and makes a project of it. */
export function StartFoamTest({ material, onClose }: { material: Material | null; onClose: () => void }) {
  const [known, setKnown] = useState<Record<string, string>>({});
  const [name, setName] = useState(material?.name ?? '');
  const [like, setLike] = useState('');
  const [block, setBlock] = useState<Block>({ x: 300, length: 200, width: 600, height: 100 });
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    void run(async () => {
      const foams = await get<Record<string, string>>('/foam-test');
      setKnown(foams);
      const ids = Object.keys(foams);
      setLike(ids.find((id) => material?.name.toLowerCase().includes(id)) ?? (ids.includes('xps') ? 'xps' : ids[0]!));
    });
  }, [material]);
  const start = async () => {
    setBusy(true);
    const id = newId();
    const done = await run(async () => {
      const spec = specOf(await plan(name.trim(), like, block), block);
      await put('/projects', { id, spec, material: material?.id ?? null });
    });
    if (done) go(`prepare/${id}`);
    else setBusy(false);
  };
  return (
    <Dialog title={material ? `Test ${material.name}` : 'Test a foam'} onClose={onClose}>
      <p>HeatCut cuts a few flat strips into a piece of scrap, each at another speed and power. You measure how thick they are, and HeatCut works out the settings for this foam.</p>
      {!material && <Field label="Name of the foam" maxLength={60} value={name} onChange={setName} />}
      <label className="fd">
        <span>Most like</span>
        <select value={like} onChange={(e) => setLike(e.target.value)}>
          {Object.entries(known).map(([id, title]) => <option key={id} value={id}>{title}</option>)}
        </select>
      </label>
      <BlockFields block={block} onChange={setBlock} />
      <p className="mut small">The scrap must be at least 25 mm thick and 140 mm long, or 80 mm long if it is thicker. With a width of 400 mm or more, the test also shows how far the wire trails behind.</p>
      <div className="row">
        <span className="sp" />
        <button className="btn txt" onClick={onClose}>Back</button>
        <button className="btn pri" disabled={!name.trim() || !like || !valid(block) || busy} onClick={start}>Plan the test</button>
      </div>
    </Dialog>
  );
}

interface Strip { thickness: number | null; clean: boolean }
interface Entered { strips: Strip[]; side: number | null; middle: number | null }

const nothing = (test: FoamTest): Entered => ({ strips: test.strips.map(() => ({ thickness: null, clean: true })), side: null, middle: null });

/** What was typed survives a look at another page, but not a new plan with other strips. */
function useEntered(id: string, test: FoamTest) {
  const key = `heatcut.strips.${id}`;
  const plan = JSON.stringify(test);
  const [kept, setKept] = useState<{ plan: string; entered: Entered }>(() => {
    const before = sessionStorage.getItem(key);
    const read = before ? (JSON.parse(before) as { plan?: string; entered: Entered }) : null;
    return read?.plan ? { plan: read.plan, entered: read.entered } : { plan, entered: nothing(test) };
  });
  useEffect(() => sessionStorage.setItem(key, JSON.stringify(kept)), [key, kept]);
  const entered = kept.plan === plan ? kept.entered : nothing(test);
  const setEntered = (change: (before: Entered) => Entered) =>
    setKept((k) => ({ plan, entered: change(k.plan === plan ? k.entered : nothing(test)) }));
  return [entered, setEntered] as const;
}

/** What calipers and a ruler would show on the simulated foam. A strip that is still attached has no thickness. */
function fromSimulator(foam: Foam, targets: Ring[]): Entered {
  const { pieces, slits } = foam.measured!;
  const slit = slits[0];
  return {
    strips: targets.map(({ left }) => {
      const [xs, zs] = [left.map((p) => p[0]), left.map((p) => p[1])];
      const piece = pieces.find(({ at: [x, z] }) => x > Math.min(...xs) && x < Math.max(...xs) && z > Math.min(...zs) && z < Math.max(...zs));
      return { thickness: piece?.height ?? null, clean: !!piece };
    }),
    side: slit?.[0] ?? null,
    middle: slit?.[1] ?? null,
  };
}

type Step = 'scrap' | 'cut' | 'measure' | 'save';
const STEPS: readonly (readonly [Step, string])[] = [['scrap', 'Scrap'], ['cut', 'Cut'], ['measure', 'Measure'], ['save', 'Save']];
const ENOUGH = 2; // measured strips, for the server to work out the settings

/** How far a test was gone through, until the page is loaded again. */
const reached = new Map<string, Step>();

const SIDES = ['x', 'length', 'width', 'height'] as const;

/** Whether exactly this test was cut to its end. */
const isCutOf = (cut: CutRecord | undefined, project: string, test: FoamTest, block: Block) =>
  cut?.project === project && cut.result === 'finished' && JSON.stringify(cut.spec.shape) === JSON.stringify(test)
  && SIDES.every((side) => cut.spec.block[side] === block[side]);

const size = (block: Block) => `${block.length} × ${block.width} × ${block.height} mm`;

const PACE_NAMES = ['careful', 'normal', 'fast'] as const;
type Settings = Record<(typeof PACE_NAMES)[number], FoamResult['normal']>;
const rowsOf = (settings: Settings) => PACES.map(([pace, name]): [string, FoamResult['normal']] => [name, settings[pace]]);

/** What is saved for a foam now. */
const settingsOf = (material: Material | undefined): Settings | null =>
  material?.careful && material.fast ? { careful: material.careful, normal: material, fast: material.fast } : null;

const same = (a: Settings, b: Settings | null) =>
  !!b && PACE_NAMES.every((pace) => (['speed', 'power', 'kerf', 'lag'] as const).every((value) => a[pace][value] === b[pace][value]));

export function FoamTestEditor({ project, test }: { project: Project; test: FoamTest }) {
  const [spec, setSpec] = useState(project.spec);
  const [block, setBlock] = useState(project.spec.block);
  const [job, setJob] = useState<Job | null>(null);
  const [refused, setError] = useState<string | null>(null);
  const error = valid(block) ? refused : 'A number is missing. Its field is marked in red.';
  const [asking, setAsking] = useState(false);
  const [code, setCode] = useState(false); // the G-code is shown instead of the step
  const [focused, setFocused] = useState<number | null>(null); // the strip whose thickness is being typed
  const [result, setResult] = useState<{ of: string; found: FoamResult | null; error: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const revision = useStore((s) => s.info); // limits may have changed
  const shape = spec.shape.kind === 'foam_test' ? spec.shape : test;
  const busy = block !== spec.block;
  const [entered, setEntered] = useEntered(project.id, shape);

  const wasCut = useStore((s) => !!s.library?.cuts.some((cut) => isCutOf(cut, project.id, shape, spec.block)));
  const running = useStore((s) => s.live?.job?.project === project.id);
  // After the cut, measuring is next, wherever one was before.
  const [step, setStep] = useState<Step>(() => (wasCut ? 'measure' : reached.get(project.id) ?? 'scrap'));
  useEffect(() => { reached.set(project.id, step); }, [project.id, step]);
  const openStep = (name: Step) => {
    setStep(name);
    setCode(false);
    document.querySelector('.main')?.scrollTo(0, 0);
  };

  // Another block may have room for other strips, so it gets a new plan.
  useEffect(() => {
    if (block === spec.block || !valid(block)) return;
    let current = true;
    const timer = setTimeout(() => {
      plan(shape.name, shape.like, block).then(
        (planned) => { if (current) setSpec(specOf(planned, block)); },
        (reason: Error) => { if (current) setError(reason.message); },
      );
    }, 400);
    return () => { current = false; clearTimeout(timer); };
  }, [block, spec.block, shape.name, shape.like]);

  useEffect(() => {
    let current = true;
    post<Job>('/job/preview', spec).then(async (preview) => {
      if (!current) return;
      setJob(preview);
      setError(null);
      if (spec !== project.spec || !project.sketch.length) {
        await run(() => put('/projects', { id: project.id, spec, material: project.material, source: '', sketch: sketch(preview) }));
      }
    }, (reason: Error) => { if (current) setError(reason.message); });
    return () => { current = false; };
    // `project` changes after every save. What is on the screen counts, so do not start again then.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [spec, revision]);

  // Work out the settings when the last step is opened.
  const measured = entered.strips.filter((strip) => strip.thickness !== null).length;
  const question = JSON.stringify({
    test: shape, width: spec.block.width, strips: entered.strips,
    slit: shape.slit && entered.side !== null && entered.middle !== null ? { side: entered.side, middle: entered.middle } : null,
  });
  const ask = step === 'save' && measured >= ENOUGH;
  useEffect(() => {
    if (!ask) return;
    let current = true;
    post<FoamResult>('/foam-test/result', JSON.parse(question)).then(
      (found) => { if (current) setResult({ of: question, found, error: '' }); },
      (reason: Error) => { if (current) setResult({ of: question, found: null, error: reason.message }); },
    );
    return () => { current = false; };
  }, [ask, question, revision]);
  const answer = ask && result?.of === question ? result : null;
  const found = answer?.found ?? null;

  const old = useStore((s) => s.library!.materials.find((m) => m.id === project.material));
  const name = old?.name ?? shape.name;
  // Without the slit, what was known about the lag stays.
  const setting = (found: FoamResult, pace: keyof Settings) =>
    found.lag_known ? found[pace] : { ...found[pace], lag: (pace === 'normal' ? old : old?.[pace])?.lag ?? 0 };
  const settings = found && { careful: setting(found, 'careful'), normal: setting(found, 'normal'), fast: setting(found, 'fast') };
  const saved = !!settings && same(settings, settingsOf(old));
  const save = async () => {
    setSaving(true);
    const { careful, normal, fast } = settings!;
    const material: Material = { note: '', photo: '', ...old, ...normal, id: old?.id ?? newId(), name, careful, fast };
    await run(async () => {
      await put('/materials', material);
      if (!old) await put('/projects', { ...project, material: material.id });
    });
    setSaving(false);
  };

  const problem = error ?? job?.checks.find((check) => check.level === 'error')?.text;
  const marks: Partial<Record<Step, Mark>> = {};
  if (problem) marks.scrap = { tone: 'bad', text: problem, pulse: false };
  if (answer?.error) marks.measure = { tone: 'bad', text: answer.error, pulse: false };
  const done = new Set<Step>();
  if (step !== 'scrap' || wasCut) done.add('scrap');
  if (wasCut) done.add('cut');
  if (measured >= ENOUGH) done.add('measure');
  if (saved) done.add('save');

  const status = ((): Status | null => {
    if (step === 'scrap') return [mdiCheckCircleOutline, 'ok', `${shape.strips.length} strips fit in this piece`];
    if (step === 'cut') {
      if (running) return [mdiProgressClock, 'mut', 'The test is being cut'];
      return wasCut ? [mdiCheckCircleOutline, 'ok', 'The test was cut'] : null;
    }
    if (step === 'measure') {
      const text = `${measured} of ${shape.strips.length} strips entered`;
      return measured >= ENOUGH ? [mdiCheckCircleOutline, 'ok', text] : [mdiInformationOutline, 'mut', measured ? `${text}, at least ${ENOUGH} are needed` : `Enter at least ${ENOUGH} strips`];
    }
    if (measured < ENOUGH) return [mdiInformationOutline, 'mut', `Measure at least ${ENOUGH} strips first`];
    if (answer?.error) return [mdiAlertOutline, 'er', answer.error];
    if (!found) return [mdiInformationOutline, 'mut', 'Working out the settings…'];
    if (saved) return [mdiCheckCircleOutline, 'ok', `Saved for ${name}`];
    return found.warning ? [mdiAlertOutline, 'heat', 'Look at the note before you save'] : [mdiCheckCircleOutline, 'ok', 'The settings are ready'];
  })();
  const at = STEPS.findIndex(([other]) => other === step);
  const [back, next] = [STEPS[at - 1], STEPS[at + 1]];
  const goBack = back && <button className="btn txt" onClick={() => openStep(back[0])}>Back</button>;
  const goOn = next && (
    <button className="btn nextb" aria-label={`Next: ${next[1]}`} disabled={step === 'measure' && measured < ENOUGH} onClick={() => openStep(next[0])}>
      <span>Next<span className="hs">: {next[1]}</span></span><Icon path={mdiChevronRight} />
    </button>
  );
  const buttons = (cut: ReactNode) => {
    if (step === 'cut') {
      if (running) return <>{goBack}<button className="btn nextb" onClick={() => go('dashboard')}><span>Dashboard</span><Icon path={mdiChevronRight} /></button></>;
      if (wasCut) return <><button className="btn txt" disabled={!!problem || busy} onClick={() => setAsking(true)}>Cut again</button>{goOn}</>;
      return <>{goBack}{cut}</>;
    }
    if (step !== 'save') return <>{goBack}{goOn}</>;
    return (
      <>
        {goBack}
        {saved ? <button className="btn nextb" onClick={() => go('materials')}><span>Materials</span><Icon path={mdiChevronRight} /></button>
          : <button className="btn pri cutb" disabled={!found || saving} onClick={save}><NeedsPin /><Icon path={mdiContentSave} />Save</button>}
      </>
    );
  };
  const header = <Stepper steps={STEPS} step={step} visited={done} marks={marks} code={code} onStep={openStep} onCode={() => setCode(!code)} />;

  return (
    <div className="prep wiz">
      <div className="stack">
        <section className="panel" aria-label="Test cut">
          <header className="ph"><Icon path={mdiTestTube} /><h2 className="name">Test cut {shape.name}</h2></header>
        </section>
        {step === 'scrap' && (
          <section className="panel" aria-label="Piece of scrap">
            <header className="ph"><Icon path={mdiCubeOutline} /><h2>Piece of scrap</h2></header>
            <div className="pad stack">
              <BlockFields block={block} onChange={setBlock} />
              {wasCut && !busy && <p className="mut small">This piece was already cut. Another size makes a new test with other strips.</p>}
            </div>
          </section>
        )}
        {step === 'cut' && <Plan test={shape} />}
        {step === 'measure' && <Measurements project={project.id} test={shape} block={spec.block} job={job} entered={entered} setEntered={setEntered} onFocus={setFocused} />}
        {step === 'save' && <Overview name={name} block={spec.block} test={shape} measured={measured} onStep={openStep} />}
      </div>
      {code || step === 'scrap' || step === 'cut' ? (
        <Preview
          spec={spec} job={job} project={project.id} error={error} busy={busy} onCut={() => setAsking(true)}
          view={code ? 'code' : step === 'cut' ? 'cut' : 'shape'} frame={{ header, status, buttons }}
        />
      ) : (
        <section className="panel" aria-label={step === 'measure' ? 'Strips' : 'Settings'}>
          {header}
          {step === 'measure' ? <StripsView job={job} test={shape} entered={entered} focused={focused} /> : (
            <div className="settle" style={{ minHeight: 260 }}>
              {settings ? (
                <>
                  <h3>{saved ? `Settings for ${name}` : `New settings for ${name}`}</h3>
                  <SettingsTable rows={rowsOf(settings)} />
                  {found?.warning && <p className="heat">{found.warning}</p>}
                  <p className="mut small">
                    {found?.lag_known ? 'The melted gap and the lag of the wire are made up for when a part is cut.'
                      : 'The melted gap is made up for when a part is cut. How far the wire trails was not measured in this test.'}
                  </p>
                  {!saved && settingsOf(old) && <><h3 style={{ marginTop: 6 }}>Saved until now</h3><div className="mut"><SettingsTable rows={rowsOf(settingsOf(old)!)} /></div></>}
                </>
              ) : <p className="mut">{answer?.error ? 'The settings cannot be worked out from these measurements.' : (measured < ENOUGH ? `HeatCut works out the settings from at least ${ENOUGH} measured strips.` : 'Working out the settings…')}</p>}
            </div>
          )}
          <CutBar status={status!}>{buttons(null)}</CutBar>
        </section>
      )}
      <div className="stack">
        {step === 'scrap' && <Hints title="What to do" icon={mdiTestTube} lines={[
          'Take a piece of scrap of this foam and enter its size.',
          job && !problem ? placing(job) : 'Place it on the table, centred between the towers.',
        ]} />}
        {step === 'measure' && <Hints title="How to measure" icon={mdiRuler} lines={[
          'Take the strips out one by one. They are loose, but still lie in the block.',
          'Measure each one in the middle with calipers.',
          'Leave out what you cannot measure. Take away the tick if a strip is torn, stringy or not cut through.',
          ...(shape.slit ? ['The last cut is only a slit. Push a thin ruler into it at the side of the block and in the middle, and enter how deep it goes. The difference shows how far the wire trails.'] : []),
        ]} />}
        {step === 'save' && <Hints title="What they are for" icon={mdiSpeedometer} lines={[
          'Careful is for precise parts, and takes the longest.', 'Normal is used unless you choose something else.', 'Fast is for parts that need not be accurate.',
        ]} />}
        {(step === 'scrap' || step === 'cut') && <Checks spec={spec} job={job} error={error} busy={busy} />}
      </div>
      {asking && <CutDialog spec={spec} project={project.id} onClose={() => setAsking(false)} />}
    </div>
  );
}

function Hints({ title, icon, lines }: { title: string; icon: string; lines: string[] }) {
  return (
    <section className="panel" aria-label={title}>
      <header className="ph"><Icon path={icon} /><h2>{title}</h2></header>
      <ul className="pad steps">{lines.map((line) => <li key={line}>{line}</li>)}</ul>
    </section>
  );
}

/** What the test does, strip by strip. */
function Plan({ test }: { test: FoamTest }) {
  return (
    <section className="panel" aria-label="Strips">
      <header className="ph"><Icon path={mdiSpeedometer} /><h2>{test.strips.length} strips</h2></header>
      <table className="tbl tight">
        <thead><tr><th /><th>Speed</th><th>Power</th></tr></thead>
        <tbody>
          {[...test.strips.map((strip, i) => [String(i + 1), strip] as const), ...(test.slit ? [['Slit', test.slit] as const] : [])].map(([name, { speed, power }]) => (
            <tr key={name}><td className="n">{name}</td><td className="n">{speed} mm/s</td><td className="n">{power} W</td></tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

/** What the settings come from, each with a way back. */
function Overview({ name, block, test, measured, onStep }: { name: string; block: Block; test: FoamTest; measured: number; onStep: (step: Step) => void }) {
  const lines: [string, string, Step][] = [['Scrap', `${name}, ${size(block)}`, 'scrap'], ['Measured', `${measured} of ${test.strips.length} strips`, 'measure']];
  return (
    <section className="panel" aria-label="Summary">
      <header className="ph"><Icon path={mdiClipboardCheckOutline} /><h2>Summary</h2></header>
      <div style={{ marginTop: -1 }}>
        {lines.map(([title, value, step]) => (
          <button className="li" key={title} title="Change" aria-label={`${title}: ${value}. Change`} onClick={() => onStep(step)}>
            <span style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}><span className="mut small">{title}</span><br />{value}</span>
            <span className="mut"><Icon path={mdiPencil} /></span>
          </button>
        ))}
      </div>
    </section>
  );
}

const fieldOf = (index: number) => `Thickness of strip ${index + 1}`;

/** Where each strip lies in the block, with what was measured. A click goes to its field. */
function StripsView({ job, test, entered, focused }: { job: Job | null; test: FoamTest; entered: Entered; focused: number | null }) {
  if (!job) return <div className="view3d tall end strips-view" />;
  const { block } = job;
  const edge = Math.max(block.length, block.height) * 0.05 + 10;
  // Large enough for a phone, but not so large that the numbers of two strips touch.
  const text = Math.min(Math.max(test.thickness * 0.8, (block.length + 2 * edge) / 34), (test.thickness + 5) * 0.8);
  const slit = test.slit && job.target.length ? job.path_left.slice(-2) : []; // it is cut last: in to its end, and out again
  return (
    <>
      <svg className="view3d tall end strips-view" viewBox={[block.x - edge, -block.height - edge, block.length + 2 * edge, block.height + 2 * edge].join(' ')} role="img" aria-label="Left side of the block with the strips">
        <rect x={block.x} y={-block.height} width={block.length} height={block.height} fill="var(--bk)" fillOpacity={0.12} stroke="var(--bk)" vectorEffect="non-scaling-stroke" />
        {job.target.map((ring, i) => {
          const [xs, zs] = [ring.left.map((p) => p[0]), ring.left.map((p) => p[1])];
          const [x, z] = [Math.min(...xs), Math.max(...zs)];
          const [width, height] = [Math.max(...xs) - x, z - Math.min(...zs)];
          const thickness = entered.strips[i]?.thickness;
          return (
            <g
              key={i} className={['strip', thickness != null && 'in', focused === i && 'now'].filter(Boolean).join(' ')}
              onClick={() => document.querySelector<HTMLInputElement>(`[aria-label="${fieldOf(i)}"]`)?.focus()}
            >
              <rect x={x} y={-z} width={width} height={height} vectorEffect="non-scaling-stroke" />
              <text x={x + width / 2} y={-z + height / 2} fontSize={text} strokeWidth={text / 6}>{i + 1}{thickness != null && `: ${thickness} mm`}</text>
            </g>
          );
        })}
        {slit.length === 2 && (
          <g className="strip">
            <path className="wh" d={`M${slit[0]![0]} ${-slit[0]![1]}H${Math.min(block.x + block.length, Math.max(block.x, slit[1]![0]))}`} strokeWidth={2} vectorEffect="non-scaling-stroke" />
            <text
              x={slit[0]![0] + (slit[1]![0] > slit[0]![0] ? -text : text)} y={-slit[0]![1]} fontSize={text} strokeWidth={text / 6}
              style={{ textAnchor: slit[1]![0] > slit[0]![0] ? 'end' : 'start' }}
            >Slit</text>
          </g>
        )}
      </svg>
      <p className="pad bt mut small">Seen from the left. The strips were cut in the order of their numbers.</p>
    </>
  );
}

function Measurements({ project, test, block, job, entered, setEntered, onFocus }: {
  project: string; test: FoamTest; block: Block; job: Job | null; entered: Entered; setEntered: (change: (before: Entered) => Entered) => void; onFocus: (strip: number | null) => void;
}) {
  const foam = useStore((s) => s.foam);
  const simulated = useStore((s) => s.live?.target === 'simulator');
  const last = useStore((s) => s.library?.cuts.at(-1));
  useEffect(watchFoam, []);
  // Only the foam that this test was cut from can be measured.
  const there = simulated && job && foam?.measured?.pieces.length && isCutOf(last, project, test, block);
  const strip = (index: number, changes: Partial<Strip>) =>
    setEntered((e) => ({ ...e, strips: e.strips.map((s, i) => (i === index ? { ...s, ...changes } : s)) }));
  const number = (value: number) => (Number.isNaN(value) ? null : value);
  return (
    <section className="panel" aria-label="Measurements">
      <header className="ph"><Icon path={mdiRuler} /><h2>Measurements</h2></header>
      <div className="pad stack">
        {!!there && <button className="btn" onClick={() => setEntered(() => fromSimulator(foam!, job.target))}>Measure the simulated foam</button>}
        <div className="strips">
          <span /><span className="mut small">Cut at</span><span className="mut small">Thickness</span><span className="mut small">Clean</span>
          {test.strips.map(({ speed, power }, i) => (
            <div key={i} onFocus={() => onFocus(i)} onBlur={() => onFocus(null)}>
              <b className="n">{i + 1}</b>
              <span className="n small">{speed} mm/s<br /><span className="mut">{power} W</span></span>
              <NumberField label="" unit="mm" optional value={entered.strips[i]!.thickness ?? NaN} onChange={(value) => strip(i, { thickness: number(value) })} name={fieldOf(i)} />
              <input type="checkbox" aria-label={`Strip ${i + 1} is clean`} checked={entered.strips[i]!.clean} onChange={(e) => strip(i, { clean: e.target.checked })} />
            </div>
          ))}
        </div>
        {test.slit && (
          <div className="g2">
            <NumberField label="Slit at the side" unit="mm" optional value={entered.side ?? NaN} onChange={(side) => setEntered((e) => ({ ...e, side: number(side) }))} />
            <NumberField label="In the middle" unit="mm" optional value={entered.middle ?? NaN} onChange={(middle) => setEntered((e) => ({ ...e, middle: number(middle) }))} />
          </div>
        )}
      </div>
    </section>
  );
}

export const SettingsTable = ({ rows }: { rows: [string, { speed: number; power: number; kerf: number; lag: number }][] }) => (
  <table className="tbl tight">
    <thead><tr><th /><th>Speed</th><th>Power</th><th>Gap</th><th>Lag</th></tr></thead>
    <tbody>
      {rows.map(([name, s]) => (
        <tr key={name}><td>{name}</td><td className="n">{s.speed} mm/s</td><td className="n">{s.power} W</td><td className="n">{s.kerf} mm</td><td className="n">{s.lag} mm</td></tr>
      ))}
    </tbody>
  </table>
);

