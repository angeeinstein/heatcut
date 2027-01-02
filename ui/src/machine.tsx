// Panels about the machine that several pages share.
import { useEffect, useMemo, useState } from 'react';
import {
  mdiChevronDown, mdiChevronLeft, mdiChevronRight, mdiChevronUp, mdiCubeScan, mdiFlash, mdiGamepad, mdiHome,
} from '@mdi/js';
import type { Axis, MachineState } from './api';
import { AXES, post, put, remove } from './api';
import { MachineView } from './MachineView';
import { Field, Icon, NumberField, Panel, Seg, toNumber } from './parts';
import { moveTo, run, startHold, stopHold, useStore, watchFoam } from './store';

export const AXIS_NAMES: Record<Axis, string> = { left_x: 'Left x', left_z: 'Left z', right_x: 'Right x', right_z: 'Right z' };
export const JOB_STATES: readonly MachineState[] = ['running', 'pausing', 'paused', 'resuming'];

/** The machine stands still and can take a command. */
export const useIdle = () => useStore((s) => s.live?.machine?.state === 'idle' && s.live.action === null);

const fixed = (value: number | null | undefined, unit: string, digits: number) =>
  value === null || value === undefined ? '–' : `${value.toFixed(digits)} ${unit}`;

export function useHeater() {
  const heater = useStore((s) => s.live?.machine?.heater);
  const power = useStore((s) => s.handPower);
  const idle = useIdle();
  const on = (heater?.commanded_power ?? 0) > 0;
  const canSwitchOff = useStore((s) => on && s.live?.action === null && ['idle', 'jogging'].includes(s.live.machine?.state ?? ''));
  return {
    on,
    power: heater ? `${heater.commanded_power.toFixed(0)} W` : '–',
    voltage: fixed(heater?.measured_voltage, 'V', 1),
    current: fixed(heater?.measured_current, 'A', 2),
    button: (
      <button
        className={`btn ${on ? '' : 'heat'}`} disabled={on ? !canSwitchOff : !idle || !(power > 0)}
        onClick={() => run(() => post('/heater', { power: on ? 0 : power }))}
      >
        {on ? 'Heat off' : `Heat at ${power > 0 ? power : '–'} W`}
      </button>
    ),
  };
}

export function MachinePanel({ low }: { low?: boolean }) {
  const machine = useStore((s) => s.live?.machine ?? null);
  const progress = useStore((s) => s.live?.job ?? null);
  const finished = useStore((s) => s.finished);
  const job = useStore((s) => s.job);
  const allowed = useStore((s) => s.info?.params['wire.max_extension']?.value);
  const unknown = machine?.state === 'not_homed';
  const foam = useStore((s) => s.foam);
  const simulated = useStore((s) => s.live?.target === 'simulator' && !!s.live.machine);
  const [lifted, setLifted] = useState(false);
  useEffect(watchFoam, []);
  useEffect(() => { if (progress) setLifted(false); }, [!!progress]);
  return (
    <Panel
      id="machine" icon={mdiCubeScan} title="Machine"
      buttons={<span className="mut n" style={{ fontSize: 13 }}>Wire stretch {machine ? machine.wire_extension.toFixed(1) : '–'} of {allowed ?? '–'} mm</span>}
    >
      <MachineView
        className={low ? 'low' : ''} position={machine?.position ?? null} hot={(machine?.heater.commanded_power ?? 0) > 0}
        job={progress || finished || foam ? job : null} done={progress?.time_done ?? (finished ? Infinity : 0)}
        foam={foam} lifted={lifted} focus={!!progress}
      />
      {simulated && <SimulatorBar cutting={!!progress} lifted={lifted} onLift={job && foam?.pieces.some((piece) => !piece.on_table) ? setLifted : null} />}
      <div className={`g4 pad bt n ${unknown ? 'unknown' : ''}`}>
        {AXES.map((axis) => (
          <div className="mut" key={axis}>
            {AXIS_NAMES[axis]}
            <b style={{ fontSize: 20, fontWeight: 400, color: 'var(--t)' }}>{machine ? machine.position[axis].toFixed(1) : '–'}</b>
          </div>
        ))}
      </div>
      {unknown && <p className="mut small" style={{ textAlign: 'center', padding: '0 12px 12px' }}>The positions are unknown until the machine is homed.</p>}
    </Panel>
  );
}

const FACTORS = [[1, '1×'], [5, '5×'], [20, '20×']] as const;

/** What only a simulated machine can do. */
function SimulatorBar({ cutting, lifted, onLift }: { cutting: boolean; lifted: boolean; onLift: ((lifted: boolean) => void) | null }) {
  const factor = useStore((s) => s.live?.time_factor ?? 1);
  const foam = useStore((s) => s.foam);
  return (
    <div className="row wrap pad bt">
      <span className="mut">Simulated time</span>
      <div style={{ width: 168 }}>
        <Seg label="Speed of simulated time" value={factor} options={FACTORS as readonly (readonly [number, string])[]} onChange={(value) => run(() => put('/simulator/time-factor', { value }))} />
      </div>
      <span className="sp" />
      {foam && !cutting && <button className="btn" onClick={() => { onLift?.(false); void run(() => remove('/simulator/foam')); }}>Clear table</button>}
      {foam && onLift && !cutting && <button className="btn" aria-pressed={lifted} onClick={() => onLift(!lifted)}>{lifted ? 'Put part back' : 'Lift part out'}</button>}
    </div>
  );
}

export function WirePanel() {
  const heater = useHeater();
  const resistance = useStore((s) => s.info?.params['wire.resistance']?.value);
  return (
    <Panel id="wire" icon={mdiFlash} title="Wire heat" buttons={heater.button}>
      <div className="scr">
        <table className="tbl n">
          <thead><tr><th>State</th><th>Power</th><th>Voltage</th><th>Current</th><th>Wire</th></tr></thead>
          <tbody><tr>
            <td className={heater.on ? 'heat' : ''}>{heater.on ? 'Hot' : 'Off'}</td>
            <td>{heater.power}</td><td>{heater.voltage}</td><td>{heater.current}</td><td>{resistance ?? '–'} Ω</td>
          </tr></tbody>
        </table>
      </div>
      <Trace />
    </Panel>
  );
}

/** Power of the last minute. */
function Trace() {
  const heat = useStore((s) => s.heat);
  const top = Math.ceil(useStore((s) => s.info?.max_wire_power ?? 50));
  const line = useMemo(() => {
    const now = heat.at(-1)?.time ?? 0;
    return heat
      .map(({ time, power }) => `${(600 - (now - time) * 10).toFixed(1)} ${(101 - Math.min(1, power / top) * 96).toFixed(1)}`)
      .join('L');
  }, [heat, top]);
  const tick = { position: 'absolute', left: 10, fontSize: 11 } as const;
  return (
    <div className="bt" style={{ position: 'relative', padding: '8px 12px 22px 40px' }}>
      <svg className="v" viewBox="0 0 600 106" preserveAspectRatio="none" style={{ height: 106 }} role="img" aria-label="Wire power over the last minute">
        <path d="M0 5H600M0 53H600M0 101H600" className="grd" vectorEffect="non-scaling-stroke" />
        {line && <path d={`M${line}`} className="wh" strokeWidth="2" vectorEffect="non-scaling-stroke" />}
      </svg>
      <span className="mut n" style={{ ...tick, top: 5 }}>{top} W</span>
      <span className="mut n" style={{ ...tick, top: 53 }}>{top / 2}</span>
      <span className="mut n" style={{ ...tick, top: 101 }}>0</span>
      <span className="mut" style={{ position: 'absolute', right: 14, bottom: 4, fontSize: 11 }}>Last minute</span>
    </div>
  );
}

const EMPTY: Record<Axis, string | null> = { left_x: null, left_z: null, right_x: null, right_z: null };

/** Type a position for any of the four axes and go there. */
export function PositionForm() {
  const position = useStore((s) => s.live?.machine?.position);
  const speed = useStore((s) => s.handSpeed);
  const idle = useIdle();
  const [typed, setTyped] = useState(EMPTY);
  const target = Object.fromEntries(
    AXES.flatMap((axis) => (typed[axis] === null || typed[axis].trim() === '' ? [] : [[axis, toNumber(typed[axis])] as const])),
  ) as Partial<Record<Axis, number>>;
  const values = Object.values(target);
  const ready = idle && speed > 0 && values.length > 0 && !values.some(Number.isNaN);
  const start = async () => {
    if (ready && await moveTo(target)) setTyped(EMPTY);
  };
  return (
    <>
      <div className="g2" style={{ gap: '14px 10px' }}>
        {AXES.map((axis) => (
          <Field
            key={axis} label={AXIS_NAMES[axis]} unit="mm" numeric placeholder={position?.[axis].toFixed(1)}
            value={typed[axis] ?? ''} onEnter={start} onChange={(value) => setTyped({ ...typed, [axis]: value })}
          />
        ))}
      </div>
      <div className="g2" style={{ alignItems: 'end' }}>
        <NumberField label="Speed" unit="mm/s" value={speed} onChange={(handSpeed) => useStore.setState({ handSpeed })} />
        <button className="btn" style={{ height: 40 }} disabled={!ready} onClick={start}>Go to position</button>
      </div>
    </>
  );
}

export function HomeButton() {
  const canHome = useStore((s) => ['idle', 'not_homed'].includes(s.live?.machine?.state ?? '') && s.live!.action === null);
  return <button className="btn" title="Home all axes" disabled={!canHome} onClick={() => run(() => post('/home'))}><Icon path={mdiHome} />Home</button>;
}

const HOLD = 0;

/** For a button that moves the machine as long as it is held. */
export const holdHandlers = (start: () => void) => ({
  onPointerDown: (e: React.PointerEvent<HTMLButtonElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    start();
  },
  onPointerUp: stopHold,
  onPointerCancel: stopHold,
  onLostPointerCapture: stopHold,
  onContextMenu: (e: React.MouseEvent) => e.preventDefault(),
  onKeyDown: (e: React.KeyboardEvent) => {
    if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) start();
  },
  onKeyUp: stopHold,
  onBlur: stopHold,
});

export function MovePanel() {
  const [towers, setTowers] = useState<'both' | 'left' | 'right'>('both');
  const [step, setStep] = useState(10);
  const speed = useStore((s) => s.handSpeed);
  const state = useStore((s) => s.live?.machine?.state);
  const idle = useIdle();

  const jog = (direction: 'x' | 'z', sign: 1 | -1) => {
    const sides = towers === 'both' ? (['left', 'right'] as const) : [towers];
    return { distance: Object.fromEntries(sides.map((s) => [`${s}_${direction}` as Axis, sign * (step === HOLD ? 1 : step)])), speed };
  };

  const arrow = (name: string, icon: string, direction: 'x' | 'z', sign: 1 | -1) => {
    const holding = holdHandlers(() => startHold(jog(direction, sign)));
    return (
      <button
        className="btn" aria-label={name} disabled={!(speed > 0) || (step === HOLD ? !idle && state !== 'jogging' : !idle)}
        {...(step === HOLD ? holding : { onClick: () => run(() => post('/jog', jog(direction, sign))) })}
      >
        <Icon path={icon} />
      </button>
    );
  };

  return (
    <Panel id="move" icon={mdiGamepad} title="Move by hand" buttons={<HomeButton />}>
      <div className="pad stack" style={{ gap: 10 }}>
        <Seg label="Towers" value={towers} onChange={setTowers} options={[['both', 'Both'], ['left', 'Left'], ['right', 'Right']]} />
        <div className="pads">
          <span />{arrow('Up', mdiChevronUp, 'z', 1)}<span />
          {arrow('Towards zero', mdiChevronLeft, 'x', -1)}
          {arrow('Down', mdiChevronDown, 'z', -1)}
          {arrow('Away from zero', mdiChevronRight, 'x', 1)}
        </div>
        <Seg label="Distance" value={step} onChange={setStep} options={[[1, '1'], [10, '10'], [50, '50'], [100, '100 mm'], [HOLD, 'Hold']]} />
      </div>
      <div className="pad stack bt" style={{ gap: 12 }}><PositionForm /></div>
    </Panel>
  );
}
