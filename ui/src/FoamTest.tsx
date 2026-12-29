// The guided test cut: start it, cut it, enter what was measured, and save the settings for the foam.
import { useEffect, useState } from 'react';
import { mdiCubeOutline, mdiRuler, mdiTestTube } from '@mdi/js';
import type { Block, FoamResult, FoamTest, Foam, Job, JobSpec, Material, Project, Ring } from './api';
import { get, newId, post, put } from './api';
import { CutDialog } from './CutDialog';
import { PACES } from './paces';
import { Dialog, Field, Icon, NumberField, sketch } from './parts';
import { NeedsPin } from './Pin';
import { Checks, CutBar, Preview, type View } from './Prepare';
import { go, run, useStore, watchFoam } from './store';

const specOf = (shape: FoamTest, block: Block): JobSpec => ({
  name: `${shape.name} test`.slice(0, 80), shape, panel: 0, block, placement: { x: 0, z: 0 },
  cutting: { speed: shape.strips[0]!.speed, power: shape.strips[0]!.power, kerf: 0 },
});

const plan = (name: string, like: string, block: Block) => post<FoamTest>('/foam-test', { name, like, block });

function BlockFields({ block, onChange }: { block: Block; onChange: (block: Block) => void }) {
  return (
    <div className="g2" style={{ gap: '14px 10px' }}>
      <NumberField label="Length" unit="mm" value={block.length} onChange={(length) => onChange({ ...block, length })} />
      <NumberField label="Width" unit="mm" value={block.width} onChange={(width) => onChange({ ...block, width })} />
      <NumberField label="Height" unit="mm" value={block.height} onChange={(height) => onChange({ ...block, height })} />
      <NumberField label="Starts at x" unit="mm" value={block.x} onChange={(x) => onChange({ ...block, x })} />
    </div>
  );
}

const valid = (block: Block) => Object.values(block).every((value) => !Number.isNaN(value));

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

/** What was typed survives a look at another page. */
function useEntered(id: string, test: FoamTest) {
  const key = `heatcut.strips.${id}`;
  const [entered, setEntered] = useState<Entered>(() => {
    const kept = sessionStorage.getItem(key);
    const before = kept ? (JSON.parse(kept) as Entered) : null;
    return before?.strips.length === test.strips.length ? before : nothing(test);
  });
  useEffect(() => sessionStorage.setItem(key, JSON.stringify(entered)), [key, entered]);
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

export function FoamTestEditor({ project, test }: { project: Project; test: FoamTest }) {
  const [spec, setSpec] = useState(project.spec);
  const [block, setBlock] = useState(project.spec.block);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<View>('shape');
  const [asking, setAsking] = useState(false);
  const revision = useStore((s) => s.info); // limits may have changed
  const shape = spec.shape.kind === 'foam_test' ? spec.shape : test;
  const busy = block !== spec.block;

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

  return (
    <div className="prep guided">
      <div className="stack">
        <section className="panel" aria-label="Test cut">
          <header className="ph"><Icon path={mdiTestTube} /><h2 className="name">Test cut {shape.name}</h2></header>
          <ol className="pad steps">
            <li>Place a piece of scrap on the table, and enter its size below.</li>
            <li>Cut it. {shape.strips.length} strips come loose, but stay in the block.</li>
            <li>Take them out from top to bottom, first at the front{job && job.target.some((ring) => ring.left[0]![0] > spec.block.x + 1) ? ', then at the back' : ''}. Measure how thick each one is.</li>
            <li>Enter the numbers and save the settings.</li>
          </ol>
        </section>
        <section className="panel" aria-label="Foam block">
          <header className="ph"><Icon path={mdiCubeOutline} /><h2>Piece of scrap</h2></header>
          <div className="pad"><BlockFields block={block} onChange={setBlock} /></div>
        </section>
      </div>
      <Preview spec={spec} job={job} current={!busy && !error} view={view} setView={setView} views={['shape', 'cut', 'code']}>
        <CutBar job={job} error={error} busy={busy} onCut={() => setAsking(true)} />
      </Preview>
      <div className="stack">
        <Measurements key={shape.strips.length} project={project} test={shape} width={spec.block.width} job={job} />
        <Checks spec={spec} job={job} error={error} busy={busy} />
      </div>
      {asking && <CutDialog spec={spec} project={project.id} onClose={() => setAsking(false)} />}
    </div>
  );
}

function Measurements({ project, test, width, job }: { project: Project; test: FoamTest; width: number; job: Job | null }) {
  const [entered, setEntered] = useEntered(project.id, test);
  const [found, setFound] = useState<FoamResult | null>(null);
  const foam = useStore((s) => s.foam);
  const simulated = useStore((s) => s.live?.target === 'simulator');
  const last = useStore((s) => s.library?.cuts.at(-1));
  useEffect(watchFoam, []);
  // Only the foam that this test was cut from can be measured.
  const there = simulated && job && foam?.measured?.pieces.length && last?.project === project.id && last.result === 'finished'
    && last.spec.shape.kind === 'foam_test' && JSON.stringify(last.spec.shape) === JSON.stringify(test);
  const strip = (index: number, changes: Partial<Strip>) =>
    setEntered((e) => ({ ...e, strips: e.strips.map((s, i) => (i === index ? { ...s, ...changes } : s)) }));
  const number = (value: number) => (Number.isNaN(value) ? null : value);
  const measured = entered.strips.filter((s) => s.thickness !== null).length;
  const evaluate = () => run(async () => setFound(await post<FoamResult>('/foam-test/result', {
    test, width, strips: entered.strips,
    slit: test.slit && entered.side !== null && entered.middle !== null ? { side: entered.side, middle: entered.middle } : null,
  })));
  return (
    <section className="panel" aria-label="Measurements">
      <header className="ph"><Icon path={mdiRuler} /><h2>Measurements</h2></header>
      <div className="pad stack">
        {!!there && <button className="btn" onClick={() => setEntered(fromSimulator(foam!, job.target))}>Measure the simulated foam</button>}
        <div className="strips">
          <span /><span className="mut small">Cut at</span><span className="mut small">Thickness</span><span className="mut small">Clean</span>
          {test.strips.map(({ speed, power }, i) => (
            <StripRow key={i} index={i} speed={speed} power={power} strip={entered.strips[i]!} onChange={(changes) => strip(i, changes)} number={number} />
          ))}
        </div>
        <p className="mut small">Measure in the middle of a strip with calipers. Leave out what you cannot measure, and take away the tick if a strip is torn, stringy or not cut through.</p>
        {test.slit && (
          <>
            <div className="g2">
              <NumberField label="Slit at the side" unit="mm" value={entered.side ?? NaN} onChange={(side) => setEntered((e) => ({ ...e, side: number(side) }))} />
              <NumberField label="In the middle" unit="mm" value={entered.middle ?? NaN} onChange={(middle) => setEntered((e) => ({ ...e, middle: number(middle) }))} />
            </div>
            <p className="mut small">The last cut only makes a slit. Push a thin ruler into it at the side of the block and in the middle, and enter how deep it goes. The difference shows how far the wire trails.</p>
          </>
        )}
        <button className="btn pri" disabled={measured < 2} onClick={evaluate}>Work out the settings</button>
      </div>
      {found && <Result project={project} test={test} found={found} onClose={() => setFound(null)} />}
    </section>
  );
}

function StripRow({ index, speed, power, strip, onChange, number }: {
  index: number; speed: number; power: number; strip: Strip; onChange: (changes: Partial<Strip>) => void; number: (value: number) => number | null;
}) {
  return (
    <>
      <b className="n">{index + 1}</b>
      <span className="n small">{speed} mm/s<br /><span className="mut">{power} W</span></span>
      <NumberField label="" unit="mm" value={strip.thickness ?? NaN} onChange={(value) => onChange({ thickness: number(value) })} name={`Thickness of strip ${index + 1}`} />
      <input type="checkbox" aria-label={`Strip ${index + 1} is clean`} checked={strip.clean} onChange={(e) => onChange({ clean: e.target.checked })} />
    </>
  );
}

function Result({ project, test, found, onClose }: { project: Project; test: FoamTest; found: FoamResult; onClose: () => void }) {
  const old = useStore((s) => s.library!.materials.find((m) => m.id === project.material));
  const [saved, setSaved] = useState(false);
  // Without the slit, what was known about the lag stays.
  const setting = (pace: 'careful' | 'normal' | 'fast') => {
    const before = pace === 'normal' ? old : old?.[pace];
    return found.lag_known ? found[pace] : { ...found[pace], lag: before?.lag ?? 0 };
  };
  const save = async () => {
    const material: Material = {
      note: '', photo: '', ...old, ...setting('normal'), id: old?.id ?? newId(), name: old?.name ?? test.name, careful: setting('careful'), fast: setting('fast'),
    };
    const done = await run(async () => {
      await put('/materials', material);
      if (!old) await put('/projects', { ...project, material: material.id });
    });
    if (done) setSaved(true);
  };
  return (
    <Dialog title={`Settings for ${old?.name ?? test.name}`} onClose={onClose}>
      <SettingsTable rows={PACES.map(([pace, name]) => [name, setting(pace)])} />
      {found.warning && <p className="heat">{found.warning}</p>}
      <p className="mut small">
        {found.lag_known ? 'The melted gap and the lag of the wire are made up for when a part is cut.'
          : 'The melted gap is made up for when a part is cut. How far the wire trails was not measured in this test.'}
      </p>
      <div className="row">
        <span className="sp" />
        {saved ? (
          <>
            <span className="ok" role="status">Saved</span>
            <button className="btn" onClick={() => go('materials')}>Show the materials</button>
          </>
        ) : (
          <>
            <button className="btn txt" onClick={onClose}>Back</button>
            <button className="btn pri" onClick={save}><NeedsPin />{old ? `Save for ${old.name}` : 'Save as a new material'}</button>
          </>
        )}
      </div>
    </Dialog>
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

