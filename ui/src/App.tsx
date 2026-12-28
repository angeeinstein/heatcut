import { useState } from 'react';
import type { MachineState } from './api';
import { post } from './api';
import { CutPanel } from './CutPanel';
import { MachineView } from './MachineView';
import { ManualPanel } from './ManualPanel';
import { SetupPanel } from './SetupPanel';
import { run, useStore } from './store';

const STATES: Record<MachineState, [string, 'ok' | 'warn' | 'crit' | 'busy']> = {
  not_homed: ['Not homed', 'warn'],
  homing: ['Homing', 'busy'],
  idle: ['Ready', 'ok'],
  jogging: ['Moving', 'busy'],
  running: ['Cutting', 'busy'],
  pausing: ['Pausing', 'warn'],
  paused: ['Paused', 'warn'],
  resuming: ['Heating the wire', 'busy'],
  alarm: ['Alarm', 'crit'],
  emergency_stop: ['Emergency stop', 'crit'],
};

const TABS = [['cut', 'Cut', CutPanel], ['manual', 'Manual', ManualPanel], ['setup', 'Machine', SetupPanel]] as const;

export function App() {
  const [tab, setTab] = useState<(typeof TABS)[number][0]>('cut');
  const { online, live, toast } = useStore();
  const machine = live?.machine;
  const Panel = TABS.find(([id]) => id === tab)![2];
  const [text, tone] = machine ? STATES[machine.state] : ['Not connected', 'crit' as const];

  return (
    <div className="app">
      <header>
        <strong className="brand">HeatCut</strong>
        <span className="chip" role="status"><i className={`dot ${tone}`} />{text}</span>
        {live && <span className="chip quiet">{live.target === 'simulator' ? 'Simulator' : 'Real machine'}</span>}
        {(machine?.heater.commanded_power ?? 0) > 0 && (
          <span className="chip hot">Wire hot, {machine!.heater.commanded_power.toFixed(0)} W</span>
        )}
        <button className="stop" onClick={() => run(() => post('/emergency-stop'))}>STOP</button>
      </header>
      <Banner online={online} />
      <main>
        <div className="stage">
          <MachineView />
          <Readout />
        </div>
        <aside>
          <nav>
            {TABS.map(([id, name]) => (
              <button key={id} aria-current={id === tab ? 'page' : undefined} onClick={() => setTab(id)}>{name}</button>
            ))}
          </nav>
          <div className="panel"><Panel /></div>
        </aside>
      </main>
      {toast && <div className="toast" role="alert" key={toast.id}>{toast.text}</div>}
    </div>
  );
}

function Banner({ online }: { online: boolean }) {
  const live = useStore((s) => s.live);
  const machine = live?.machine;
  if (!online) {
    return <div className="banner crit">No connection to HeatCut. Nothing on this screen is live, and STOP does not work.</div>;
  }
  if (!machine) {
    return <div className="banner crit">The machine is not connected. {live?.offline_reason}</div>;
  }
  if (machine.state === 'alarm' || machine.state === 'emergency_stop') {
    return (
      <div className="banner crit">
        <span>{machine.state === 'alarm' ? `Alarm: ${machine.message}` : 'Emergency stop. Motion and wire are off.'}</span>
        <button onClick={() => run(() => post('/reset'))}>Reset</button>
      </div>
    );
  }
  if (machine.state === 'not_homed') {
    return (
      <div className="banner warn">
        <span>The machine does not know where the towers are. Homing moves both towers; keep the table clear.</span>
        <button onClick={() => run(() => post('/home'))}>Home now</button>
      </div>
    );
  }
  return null;
}

function Readout() {
  const machine = useStore((s) => s.live?.machine);
  const allowed = useStore((s) => s.info?.params['wire.max_extension']?.value);
  const mm = (value: number | undefined) => (value === undefined ? '–' : value.toFixed(1));
  const p = machine?.position;
  return (
    <table className={`readout num ${machine?.state === 'not_homed' ? 'unknown' : ''}`}>
      {machine?.state === 'not_homed' && <caption>Position unknown until homed</caption>}
      <thead><tr><th /><th scope="col">x</th><th scope="col">z</th></tr></thead>
      <tbody>
        <tr><th scope="row">Left tower</th><td>{mm(p?.left_x)}</td><td>{mm(p?.left_z)}</td></tr>
        <tr><th scope="row">Right tower</th><td>{mm(p?.right_x)}</td><td>{mm(p?.right_z)}</td></tr>
        <tr><th scope="row">Wire stretch</th><td colSpan={2}>{mm(machine?.wire_extension)} of {allowed ?? '–'} mm</td></tr>
      </tbody>
    </table>
  );
}
