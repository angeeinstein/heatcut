import { useState } from 'react';
import {
  mdiAlertOutline, mdiCheckCircleOutline, mdiGestureTapButton, mdiMinus, mdiPlus, mdiSpeedometer,
} from '@mdi/js';
import type { MachineState, Progress } from './api';
import { post } from './api';
import { CutDialog, type Cut } from './CutDialog';
import { useNext } from './Blocks';
import { FreeWire } from './FreeWire';
import { JOB_STATES, MachinePanel, MovePanel, WirePanel, useHeater, useIdle } from './machine';
import { Icon, Panel, Seg, Thumbnail, clock, describeAll, sketch, timeOfDay } from './parts';
import { go, run, useStore } from './store';

const STATES: Record<MachineState, string> = {
  not_homed: 'Not homed', homing: 'Homing', idle: 'Ready', jogging: 'Moving', running: 'Cutting', pausing: 'Pausing',
  paused: 'Paused', resuming: 'Heating the wire', alarm: 'Alarm', emergency_stop: 'Emergency stop',
};

export function Dashboard() {
  const cutting = useStore((s) => JOB_STATES.includes(s.live?.machine?.state as MachineState));
  return (
    <div className="dash">
      <div className="stack">
        <Status />
        {cutting ? <Overrides /> : <QuickActions />}
      </div>
      <div className="stack"><MachinePanel /><WirePanel /></div>
      <div className="stack"><MovePanel /></div>
    </div>
  );
}

function Status() {
  const live = useStore((s) => s.live);
  const finished = useStore((s) => s.finished);
  const [tab, setTab] = useState<'status' | 'projects'>('projects');
  const [cut, setCut] = useState<Cut | null>(null);
  const machine = live?.machine;
  const progress = live?.job ?? null;
  const cutting = !!machine && JOB_STATES.includes(machine.state);
  const moving = !!machine && (['homing', 'jogging'].includes(machine.state) || live!.action !== null);
  const text = !machine ? 'Not connected' : live!.action !== null ? live!.action
    : machine.state === 'paused' && progress?.stopped ? 'Stopped' : STATES[machine.state];
  const freeing = useStore((s) => s.freeWire) && !!machine;
  const part = progress?.fraction ?? 0;
  const ring = 2 * Math.PI * 10;

  return (
    <section className="panel" aria-label="Status">
      <header className="ph">
        <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
          <circle cx="13" cy="13" r="10" fill="none" strokeWidth="4" style={{ stroke: 'var(--b)' }} />
          <circle cx="13" cy="13" r="10" fill="none" strokeWidth="4" strokeDasharray={`${part * ring} ${ring}`} transform="rotate(-90 13 13)" style={{ stroke: 'var(--ac)' }} />
        </svg>
        <h2 role="status" className="name">{text}{progress && `, ${Math.floor(part * 100)} %`}</h2>
        {moving && !cutting && <button className="btn" onClick={() => run(() => post('/cancel'))}>Stop</button>}
      </header>
      {cutting ? <Running progress={progress} state={machine.state} /> : freeing ? <FreeWire state={machine.state} />
        : (
          <>
            {finished && <Finished onAgain={setCut} />}
            <Seg className="tabs" label="View" value={tab} onChange={setTab} options={[['projects', 'Projects'], ['status', 'Status']]} />
            {tab === 'projects' ? <Recent onCut={setCut} /> : <Numbers progress={null} />}
          </>
        )}
      {cut && <CutDialog {...cut} onClose={() => setCut(null)} />}
    </section>
  );
}

function Running({ progress, state }: { progress: Progress | null; state: MachineState }) {
  const job = useStore((s) => s.job);
  const program = useStore((s) => s.live?.machine?.program);
  const reheat = useStore((s) => s.info?.params['heater.reheat_time']?.value);
  const [ending, setEnding] = useState<'free' | 'end' | null>(null);
  const paused = state === 'paused';
  const end = async () => {
    if (await run(() => post('/cancel')) && ending === 'free') useStore.setState({ freeWire: true });
  };
  return (
    <>
      <div className="row pad">
        {job && progress && <Thumbnail points={sketch(job)} large />}
        <span style={{ minWidth: 0 }}>
          {progress ? job?.spec.name : program?.name}<br />
          {job && progress
            ? <span className="mut">{job.panels.length > 1 && `Piece ${job.spec.panel + 1} of ${job.panels.length}. `}{job.spec.cut === 'ends' && 'Slanted ends. '}Block {job.block.length} × {job.block.width} × {job.block.height} mm</span>
            : program && <span className="mut n">Line {program.line} of {program.total_lines}</span>}
        </span>
      </div>
      {ending ? (
        <div className="pad stack" style={{ paddingTop: 0, gap: 10 }}>
          <p>
            {ending === 'free' ? 'This ends the cut, and it cannot be continued. Then you move the hot wire out of the foam.'
              : 'A cut that was ended cannot be continued. The wire stays where it is and goes cold.'}
          </p>
          <div className="g2">
            <button className="btn" onClick={() => setEnding(null)}>Back</button>
            <button className="btn er" onClick={end}>{ending === 'free' ? 'Free the wire' : 'End the cut'}</button>
          </div>
        </div>
      ) : (
        <div className="g2 pad" style={{ paddingTop: 0 }}>
          {paused
            ? <button className="btn pri" style={{ gridColumn: '1/3' }} onClick={() => run(() => post('/job/resume'))}>Continue</button>
            : <button className="btn pri" disabled={state !== 'running'} onClick={() => run(() => post('/job/pause'))}>Pause</button>}
          {paused && <button className="btn" onClick={() => setEnding('free')}>Free the wire</button>}
          <button className="btn" onClick={() => setEnding('end')}>End the cut</button>
        </div>
      )}
      {paused && !ending && (
        <p className="mut small" style={{ padding: '0 12px 12px' }}>
          The wire is off and the motors hold it in place. Continue heats it for {reheat ?? 'a few'} s and goes on from here. A small mark may stay where it stood.
        </p>
      )}
      <div className="bt"><Numbers progress={progress} /></div>
    </>
  );
}

function Numbers({ progress }: { progress: Progress | null }) {
  const heater = useHeater();
  const speed = useStore((s) => (s.job?.spec.shape.kind === 'foam_test' ? undefined : s.job?.spec.cutting.speed)) // a test cut has many;
  const factor = useStore((s) => s.live?.time_factor ?? 1);
  const doneAt = progress && timeOfDay(new Date(Date.now() + (progress.remaining * 1000) / factor));
  const numbers = [
    ['Speed', progress && speed ? `${((speed * progress.speed_percent) / 100).toFixed(1)} mm/s` : '–'],
    ['Power', heater.power], ['Voltage', heater.voltage], ['Current', heater.current],
    ['Elapsed', progress ? clock(progress.elapsed) : '–'],
    ['Left', progress ? clock(progress.remaining) : '–'],
    ['Total', progress ? clock(progress.elapsed + progress.remaining) : '–'],
    ['Done at', doneAt ?? '–'],
  ];
  return (
    <div className="g4 pad" style={{ padding: '14px 8px' }}>
      {numbers.map(([name, value]) => <div key={name}><b>{name}</b><span className="mut n">{value}</span></div>)}
    </div>
  );
}

function Finished({ onAgain }: { onAgain: (cut: Cut) => void }) {
  const cut = useStore((s) => s.library?.cuts.at(-1));
  const name = useStore((s) => s.job?.spec.name);
  const deviations = useStore((s) => s.foam?.deviations);
  const next = useNext(useStore((s) => s.library?.projects.find((p) => p.id === cut?.project)), useStore((s) => s.job));
  if (!cut || cut.spec.name !== name) return null;
  const good = cut.result === 'finished';
  const test = good && cut.project && cut.spec.shape.kind === 'foam_test';
  const off = good && !test && deviations ? Math.max(...Object.values(deviations).flatMap((face) => [face.too_large, face.too_small])) : null;
  return (
    <div className="pad stack" style={{ gap: 10 }}>
      <div className="row">
        <span className={good ? 'ok' : 'er'}><Icon path={good ? mdiCheckCircleOutline : mdiAlertOutline} /></span>
        <span>
          {good ? `${name} finished after ${clock(cut.cutting_time)} of cutting`
            : `${name} ${cut.result === 'cancelled' ? 'was ended' : 'was stopped'} at ${Math.floor(cut.fraction * 100)} %. If the wire is still in the foam, free it before you home the machine or cut again.`}
          {off !== null && <><br /><span className="mut small">In the simulation, the part is within {Math.max(0.1, off).toFixed(1)} mm of its shape.</span></>}
        </span>
      </div>
      <div className="g2">
        {!good && <button className="btn pri" style={{ gridColumn: '1/3' }} onClick={() => useStore.setState({ freeWire: true })}>Free the wire</button>}
        {test && <button className="btn pri" style={{ gridColumn: '1/3' }} onClick={() => go(`prepare/${cut.project}`)}>Enter the measurements</button>}
        {good && next && (
          <button className="btn pri" style={{ gridColumn: '1/3' }} onClick={() => {
            useStore.setState({ next: { project: cut.project!, panel: next.panel, cut: next.cut } });
            go(`prepare/${cut.project}`);
          }}><span className="name">Next: {next.name}</span></button>
        )}
        <button className={!good || test || next ? 'btn' : 'btn pri'} onClick={() => onAgain({ spec: cut.spec, project: cut.project })}>Cut again</button>
        <button className="btn" onClick={() => useStore.setState({ finished: false })}>Close</button>
      </div>
    </div>
  );
}

function Recent({ onCut }: { onCut: (cut: Cut) => void }) {
  const projects = useStore((s) => s.library?.projects);
  const recent = [...(projects ?? [])].sort((a, b) => b.changed - a.changed).slice(0, 4);
  return (
    <>
      {recent.map((p) => (
        <div className="li" key={p.id}>
          <Thumbnail points={p.sketch} />
          <span style={{ flex: 1, minWidth: 0 }}>{p.spec.name}<br /><span className="mut small">{describeAll(p.spec, p.source)}</span></span>
          <button className="btn" aria-label={`Cut ${p.spec.name}`} onClick={() => onCut({ spec: p.spec, project: p.id })}>Cut</button>
        </div>
      ))}
      <button className="li" style={{ justifyContent: 'center', color: 'var(--act)' }} onClick={() => go('projects')}>
        {recent.length ? 'All projects' : 'Make the first project'}
      </button>
    </>
  );
}

function QuickActions() {
  const actions = useStore((s) => s.library?.actions ?? null);
  const idle = useIdle();
  return (
    <Panel id="quick" icon={mdiGestureTapButton} title="Quick actions">
      <div className="g2 pad" style={{ gap: 8 }}>
        {actions?.map((a) => (
          <button className="btn" key={a.id} disabled={!idle} title={a.lines.join('\n')} onClick={() => run(() => post(`/actions/${a.id}/run`))}>
            <span className="name">{a.name}</span>
          </button>
        ))}
      </div>
    </Panel>
  );
}

/** Speed and power of the running cut, in percent of what the project says. */
function Overrides() {
  const progress = useStore((s) => s.live?.job);
  if (!progress) return null;
  const adjust = (change: { speed?: number; power?: number }) =>
    run(() => post('/job/adjust', { speed: progress.speed_percent, power: progress.power_percent, ...change }));
  return (
    <Panel id="overrides" icon={mdiSpeedometer} title="Speed and power">
      <Slider name="Speed" value={progress.speed_percent} onChange={(speed) => adjust({ speed })} />
      <Slider name="Power" value={progress.power_percent} onChange={(power) => adjust({ power })} />
    </Panel>
  );
}

function Slider({ name, value, onChange }: { name: string; value: number; onChange: (value: number) => void }) {
  const [dragged, setDragged] = useState<number | null>(null);
  const change = (to: number) => onChange(Math.min(150, Math.max(50, to)));
  const release = () => {
    if (dragged !== null) change(dragged);
    setDragged(null);
  };
  return (
    <div className="pad bt">
      <div className="row"><span className="mut">{name}</span><span className="sp" /><b className="n">{dragged ?? value} %</b></div>
      <div className="row">
        <button className="ib" aria-label={`${name} down`} onClick={() => change(value - 5)}><Icon path={mdiMinus} /></button>
        <input
          type="range" min={50} max={150} value={dragged ?? value} aria-label={name} style={{ flex: 1, minWidth: 0 }}
          onChange={(e) => setDragged(e.target.valueAsNumber)} onPointerUp={release} onKeyUp={release} onBlur={release}
        />
        <button className="ib" aria-label={`${name} up`} onClick={() => change(value + 5)}><Icon path={mdiPlus} /></button>
      </div>
    </div>
  );
}
