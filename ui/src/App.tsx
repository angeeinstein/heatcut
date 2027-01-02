import { Component, useEffect, useState, type ReactNode } from 'react';
import {
  mdiClose, mdiCogs, mdiFileMultipleOutline, mdiFlash, mdiFullscreen, mdiFullscreenExit, mdiHistory, mdiLayersOutline,
  mdiMonitorDashboard, mdiTuneVertical, mdiVectorPolyline,
} from '@mdi/js';
import { Advanced } from './Advanced';
import { post } from './api';
import { BodiesDialog } from './Bodies';
import { Dashboard } from './Dashboard';
import { FilePicker } from './files';
import { History } from './History';
import { Materials } from './Materials';
import { LockButton, PinRequest } from './Pin';
import { Icon, StopButton } from './parts';
import { Keyboard } from './Keyboard';
import { Prepare } from './Prepare';
import { Projects } from './Projects';
import { LeaveDialog, Settings } from './Settings';
import { DropZone, FileDialogs, OpenButton } from './step';
import { go, run, useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';

const PAGES: Record<string, [string, string, (argument: string) => ReactNode]> = {
  dashboard: ['Dashboard', mdiMonitorDashboard, () => <Dashboard />],
  projects: ['Projects', mdiFileMultipleOutline, () => <Projects />],
  prepare: ['Prepare', mdiVectorPolyline, (id) => <Prepare id={id} />],
  advanced: ['Advanced', mdiTuneVertical, () => <Advanced />],
  materials: ['Materials', mdiLayersOutline, () => <Materials />],
  history: ['History', mdiHistory, () => <History />],
  settings: ['Settings', mdiCogs, (section) => <Settings section={section} />],
};

export function App() {
  const live = useStore((s) => s.live);
  const toast = useStore((s) => s.toast);
  const [name, argument = ''] = useStore((s) => s.page).split('/');
  const current = PAGES[name!] ? name! : 'dashboard';
  const power = live?.machine?.heater.commanded_power ?? 0;

  return (
    <div className="hc" data-state={live?.machine?.state}>
      <header className="top">
        <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
          <path d="M4 3v20M22 3v20" stroke="currentColor" strokeWidth="3.4" />
          <path d="M4 16L22 9" className="wh" strokeWidth="2.6" />
        </svg>
        <span style={{ fontSize: 18 }}>HeatCut</span>
        {live && <span className="hs mut">{live.target === 'simulator' ? 'Simulator' : 'Real machine'}</span>}
        <span className="sp" />
        <span className="hs"><OpenButton className="btn txt" /></span>
        <FullScreen />
        {power > 0 && <span className="row heat n" role="status"><Icon path={mdiFlash} />{power.toFixed(0)} W</span>}
        <LockButton />
        <StopButton />
      </header>
      <nav className="nav" aria-label="Main">
        {Object.entries(PAGES).map(([id, [title, icon]]) => (
          <button key={id} aria-current={id === current ? 'page' : undefined} onClick={() => go(id)}>
            <Icon path={icon} /><span>{title}</span>
          </button>
        ))}
      </nav>
      <main className="main">
        <Banner />
        <Safe key={current}>{PAGES[current]![2](argument)}</Safe>
      </main>
      <LeaveDialog />
      <PinRequest />
      <FilePicker />
      <FileDialogs />
      <BodiesDialog />
      <DropZone />
      {TOUCHSCREEN && <Keyboard />}
      {toast && (
        <div className="toast" role="alert" key={toast.id}>
          <span>{toast.text}</span>
          <button className="ib" style={{ width: 32, height: 32 }} aria-label="Close" onClick={() => useStore.setState({ toast: null })}>
            <Icon path={mdiClose} />
          </button>
        </div>
      )}
    </div>
  );
}

/** An error in one page must not take the others and STOP away. */
class Safe extends Component<{ children: ReactNode }, { broken: boolean }> {
  override state = { broken: false };

  static getDerivedStateFromError() {
    return { broken: true };
  }

  override render() {
    if (!this.state.broken) return this.props.children;
    return (
      <div className="banner crit" role="alert">
        <span>This page cannot be shown because of an error in HeatCut. STOP and the other pages still work.</span>
        <button className="btn" onClick={() => location.reload()}>Try again</button>
      </div>
    );
  }
}

/** For touchscreens and tablets, where the browser's own bars only take up room. */
function FullScreen() {
  const [full, setFull] = useState(!!document.fullscreenElement);
  useEffect(() => {
    const changed = () => setFull(!!document.fullscreenElement);
    document.addEventListener('fullscreenchange', changed);
    return () => document.removeEventListener('fullscreenchange', changed);
  }, []);
  if (TOUCHSCREEN || !document.fullscreenEnabled) return null;
  const name = full ? 'Leave full screen' : 'Full screen';
  return (
    <button className="ib" title={name} aria-label={name} onClick={() => run(() => (full ? document.exitFullscreen() : document.documentElement.requestFullscreen()))}>
      <Icon path={full ? mdiFullscreenExit : mdiFullscreen} />
    </button>
  );
}

const freeWire = () => {
  useStore.setState({ freeWire: true });
  go('dashboard');
};

function Banner() {
  const page = useStore((s) => s.page);
  const freeing = useStore((s) => s.freeWire);
  const online = useStore((s) => s.online);
  const live = useStore((s) => s.live);
  const updating = useStore((s) => s.update?.state === 'running');
  const power = useStore((s) => s.power);
  const machine = live?.machine;
  if (power && ['requested', 'running', 'done'].includes(power.state)) {
    return (
      <div className="banner crit" role="status">
        <span>
          {power.action === 'restart' ? 'The computer is restarting. This page connects again by itself, usually within a minute or two.'
            : online ? 'The computer is shutting down.' : 'The computer was shut down. Switch it on again to use HeatCut.'}
          {!online && ' Nothing on this screen is live, and STOP does not work.'}
        </span>
      </div>
    );
  }
  if (!online) {
    return <div className="banner crit"><span>{updating ? 'HeatCut is restarting for the update.' : 'No connection to HeatCut.'} Nothing on this screen is live, and STOP does not work.</span></div>;
  }
  if (!machine) {
    return <div className="banner crit"><span>The machine is not connected. {live?.offline_reason}</span></div>;
  }
  if (machine.state === 'alarm' || machine.state === 'emergency_stop') {
    return (
      <div className="banner crit" role="alert">
        <span>{machine.state === 'alarm' ? `Alarm: ${machine.message}` : 'Emergency stop. Motion and wire are off. The position is no longer certain, so a cut cannot go on.'}</span>
        <button className="btn pri" onClick={() => run(() => post('/reset'))}>Reset</button>
      </div>
    );
  }
  if (machine.state === 'not_homed' && freeing && page === 'dashboard') return null; // homing has to wait
  if (machine.state === 'not_homed') {
    return (
      <div className="banner">
        <span>The machine does not know where the towers are. Homing lowers the wire to the table, so clear it first. If the wire is still in foam, free it before homing.</span>
        <button className="btn" onClick={freeWire}>Free the wire</button>
        <button className="btn pri" onClick={() => run(() => post('/home'))}>Home now</button>
      </div>
    );
  }
  if (machine.state === 'paused' && live?.job?.stopped && page !== 'dashboard') {
    return (
      <div className="banner" role="status">
        <span>The cut is stopped. The wire is off and keeps its place.</span>
        <button className="btn pri" onClick={() => go('dashboard')}>Choose how to go on</button>
      </div>
    );
  }
  return null;
}
