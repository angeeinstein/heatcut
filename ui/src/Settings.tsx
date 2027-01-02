import { useEffect, useRef, useState } from 'react';
import {
  mdiArrowAll, mdiArrowLeft, mdiCogs, mdiCrosshairsGps, mdiDelete, mdiDotsGrid, mdiFlash, mdiGestureTapButton, mdiLanConnect, mdiLockOutline, mdiPlus, mdiPower,
  mdiThemeLightDark, mdiUpdate,
} from '@mdi/js';
import { ActionDialog } from './ActionDialog';
import type { Connection, Param, QuickAction, UsbDevice } from './api';
import { get, put, remove } from './api';
import { Confirm, Dialog, Icon, Seg, toNumber } from './parts';
import { AdminPin, NeedsPin } from './Pin';
import { Power } from './Power';
import { Software } from './Software';
import { go, leave, run, setTheme, showError, useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';

const HOMING = /\.hom(e|ing)_/;

const SECTIONS: Record<string, [string, string, string, () => React.ReactNode]> = {
  connection: ['Connection', mdiLanConnect, 'The machine that HeatCut controls.', () => <ConnectionSettings />],
  motion: [
    'Size and motion', mdiArrowAll, 'What the towers can do. Horizontal is along the table, vertical is up from it.',
    () => <Values filter={(path) => /^(horizontal|vertical)\./.test(path) && !HOMING.test(path)} />,
  ],
  homing: ['Homing', mdiCrosshairsGps, 'How the towers find their zero position.', () => <Values filter={(path) => HOMING.test(path)} />],
  wire: ['Wire and heater', mdiFlash, 'The wire and the supply that heats it.', () => <Values filter={(path) => /^(wire|heater)\./.test(path)} />],
  table: ['Table', mdiDotsGrid, 'Holes for pins that foam is pushed against. With a distance of 0, HeatCut only gives the place in mm.', () => <Values filter={(path) => path.startsWith('table.')} />],
  actions: ['Quick actions', mdiGestureTapButton, 'The buttons on the Dashboard.', () => <Actions />],
  software: ['Software update', mdiUpdate, 'New versions of HeatCut.', () => <Software />],
  pin: ['Admin PIN', mdiLockOutline, 'Everybody can look at the settings. Changing them needs this PIN, and so do materials, quick actions, updates, and restarting or shutting down.', () => <AdminPin />],
  power: ['Restart and shut down', mdiPower, 'The computer that runs HeatCut.', () => <Power />],
  display: ['Display', mdiThemeLightDark, 'Only for this browser.', () => <Display />],
};

export function Settings({ section }: { section: string }) {
  const id = SECTIONS[section] ? section : 'connection';
  const [name, , about, content] = SECTIONS[id]!;
  return (
    <div className={`sets ${SECTIONS[section] ? 'open' : ''}`}>
      <section className="panel" aria-label="Settings sections">
        <header className="ph"><Icon path={mdiCogs} /><h2>Settings</h2></header>
        <div style={{ marginTop: -1 }}>
          {Object.entries(SECTIONS).map(([key, [title, icon]]) => (
            <button className="li" style={{ minHeight: 42 }} key={key} aria-pressed={key === id} onClick={() => go(`settings/${key}`)}>
              <Icon path={icon} />{title}
            </button>
          ))}
        </div>
      </section>
      <section className="panel" aria-label={name} style={{ maxWidth: 860 }}>
        <header className="ph">
          <button className="ib back" aria-label="All settings" onClick={() => go('settings')}><Icon path={mdiArrowLeft} /></button>
          <h2>{name}</h2>
        </header>
        <p className="mut" style={{ padding: '12px 16px' }}>{about}</p>
        <div key={id}>{content()}</div>
      </section>
    </div>
  );
}

function ConnectionSettings() {
  const [saved, setSaved] = useState<Connection | null>(null);
  const [draft, setDraft] = useState<Connection | null>(null);
  const [viewPort, setViewPort] = useState(0);
  useEffect(() => {
    get<Connection & { simulator_view_port: number }>('/connection').then(({ simulator_view_port, ...connection }) => {
      setSaved(connection);
      setDraft(connection);
      setViewPort(simulator_view_port);
    }, showError);
  }, []);
  if (!draft || !saved) return null;
  const save = async (changed: Connection) => { if (await run(() => put('/connection', changed))) setSaved(changed); else setDraft((d) => d && { ...d, target: saved.target }); };
  const choose = (target: Connection['target']) => {
    const changed = { ...draft, target };
    setDraft(changed);
    if (target === 'simulator' && saved.target !== 'simulator') void save(changed);
  };
  const same = JSON.stringify(saved) === JSON.stringify(draft);
  return (
    <>
      <div className="sr">
        <span style={{ flex: 1 }}>Machine</span>
        <div style={{ width: 260 }}><Seg label="Machine" value={draft.target} onChange={choose} options={[['simulator', 'Simulator'], ['machine', 'Real machine']]} /></div>
      </div>
      {draft.target === 'simulator' ? !TOUCHSCREEN && (
        <div className="sr">
          <span style={{ flex: 1 }}>Simulator view<br /><span className="mut small">The simulated machine by itself, with its own time control</span></span>
          <a className="btn" href={`http://${location.hostname}:${viewPort}/`} target="_blank" rel="noreferrer">Open in a new tab</a>
        </div>
      ) : (
        <form onSubmit={(e) => { e.preventDefault(); void save(draft); }}>
          <div className="sr">
            <span style={{ flex: 1, minWidth: 180 }}>Connected by<br /><span className="mut small">Not tried with a real controller yet</span></span>
            <div style={{ width: 260 }}><Seg label="Connected by" value={draft.via} onChange={(via) => setDraft({ ...draft, via })} options={[['usb', 'USB'], ['network', 'Network']]} /></div>
          </div>
          {draft.via === 'usb' ? <UsbPort value={draft.device} onChange={(device) => setDraft({ ...draft, device })} /> : (
            <>
              <div className="sr">
                <span style={{ flex: 1, minWidth: 180 }}>Address of the controller</span>
                <label className="fd"><input required aria-label="Address" placeholder="192.168.1.50" value={draft.host} onChange={(e) => setDraft({ ...draft, host: e.target.value.trim() })} /></label>
              </div>
              <div className="sr">
                <span style={{ flex: 1, minWidth: 180 }}>Port</span>
                <label className="fd"><input className="n" required type="number" min={1} max={65535} aria-label="Port" value={Number.isNaN(draft.port) ? '' : draft.port} onChange={(e) => setDraft({ ...draft, port: e.target.valueAsNumber })} /></label>
              </div>
            </>
          )}
          <div className="sr"><span className="sp" /><button className="btn pri" disabled={same}><NeedsPin />Connect</button></div>
        </form>
      )}
    </>
  );
}

function UsbPort({ value, onChange }: { value: string; onChange: (device: string) => void }) {
  const [devices, setDevices] = useState<UsbDevice[] | null>(null);
  useEffect(() => {
    // Again and again, so that a board shows up when it is plugged in.
    const look = () => { get<UsbDevice[]>('/connection/usb').then(setDevices, () => {}); };
    look();
    const timer = setInterval(look, 2000);
    return () => clearInterval(timer);
  }, []);
  if (!devices) return null;
  const about = devices.length === 0 ? 'Nothing is plugged into the computer that runs HeatCut'
    : devices.length === 1 ? `Found: ${devices[0]!.name}` : `${devices.length} devices found`;
  return (
    <div className="sr">
      <span style={{ flex: 1, minWidth: 180 }}>USB device<br /><span className="mut small">{about}</span></span>
      <label className="fd">
        <select aria-label="USB device" value={value} onChange={(e) => onChange(e.target.value)}>
          <option value="">Automatic</option>
          {devices.map((d) => <option key={d.id} value={d.id}>{d.name} ({d.path.replace('/dev/', '')})</option>)}
          {value && !devices.some((d) => d.id === value) && <option value={value}>Not plugged in: {value.split('/').pop()}</option>}
        </select>
      </label>
    </div>
  );
}

const NAMES: Record<string, string> = {
  min_position: 'Lowest position', max_position: 'Highest position', max_speed: 'Top speed', acceleration: 'Acceleration',
  steps_per_mm: 'Motor steps', home_position: 'Position of the home switch', homing_speed: 'Homing speed',
  homing_latch_speed: 'Slow homing speed', homing_backoff: 'Distance to back off',
  'wire.span': 'Wire span', 'wire.cutting_length': 'Widest block', 'wire.diameter': 'Wire diameter',
  'wire.resistance': 'Wire resistance', 'wire.max_extension': 'Allowed wire stretch',
  'table.pin_spacing': 'Distance between the holes', 'table.first_pin_x': 'First hole, along the travel',
  'table.first_pin_y': 'First hole, from the left end of the wire', 'table.pin_diameter': 'Pin diameter',
  'heater.max_voltage': 'Highest voltage', 'heater.max_current': 'Highest current', 'heater.max_power': 'Highest power',
  'heater.link_timeout': 'Heat off without a connection after', 'heater.max_stationary_hot': 'Heat off while standing still after',
  'heater.pause_power_fraction': 'Part of the power kept during a pause', 'heater.reheat_time': 'Time to heat the wire',
};

function title(path: string): string {
  const [group, key] = path.split('.') as [string, string];
  const name = NAMES[path] ?? NAMES[key] ?? key.replaceAll('_', ' ');
  return group === 'horizontal' || group === 'vertical' ? `${name}, ${group}` : name;
}

const CONFIDENCE: Record<string, string> = {
  measured: 'Measured', approximate: 'Approximate', assumed: 'Assumed, please check', placeholder: 'A guess until the machine is measured',
};
const UNITS: Record<string, string> = { '1': '', ohm: 'Ω', 'mm/s^2': 'mm/s²', 'steps/mm': 'per mm' };

function Values({ filter }: { filter: (path: string) => boolean }) {
  const params = useStore((s) => s.info?.params);
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [resetting, setResetting] = useState(false);
  const shown = Object.entries(params ?? {}).filter(([path]) => filter(path));
  const changed = Object.entries(typed).filter(([path, text]) => params && toNumber(text) !== params[path]!.value);
  const wrong = changed.some(([, text]) => Number.isNaN(toNumber(text)));
  const about = (p: Param) => (p.note === 'Set in HeatCut' ? 'Changed by you' : [CONFIDENCE[p.confidence] ?? p.confidence, p.note].filter(Boolean).join('. '));
  const save = async () => {
    const values = Object.fromEntries(changed.map(([path, text]) => [path, toNumber(text)]));
    const done = await run(() => put('/machine', values));
    if (done) setTyped({});
    return done;
  };
  const latest = useRef(save);
  latest.current = save;
  const dirty = changed.length > 0;
  useEffect(() => {
    if (!dirty) return;
    useStore.setState({ unsaved: { save: wrong ? null : () => latest.current() } });
    return () => useStore.setState({ unsaved: null });
  }, [dirty, wrong]);
  return (
    <>
      {shown.map(([path, p]) => (
        <div className="sr" key={path}>
          <span style={{ flex: 1, minWidth: 180 }}>{title(path)}<br /><span className="mut small">{about(p)}</span></span>
          <label className="fd">
            <input className="n" inputMode="decimal" aria-label={title(path)} aria-invalid={Number.isNaN(toNumber(typed[path] ?? String(p.value))) || undefined} value={typed[path] ?? String(p.value)} onChange={(e) => setTyped({ ...typed, [path]: e.target.value })} />
            <i>{UNITS[p.unit] ?? p.unit}</i>
          </label>
        </div>
      ))}
      <div className="sr">
        <span className="mut small" style={{ flex: 1, minWidth: 180 }}>Saving connects again, so the machine must be homed afterwards. The simulator takes the values over. A real controller keeps its own motor settings.</span>
        <button className="btn txt" onClick={() => setResetting(true)}><NeedsPin />Back to defaults</button>
        <button className="btn pri" disabled={!changed.length || wrong} onClick={save}><NeedsPin />Save</button>
      </div>
      {resetting && (
        <Confirm
          title="Back to defaults?" text="All machine values go back to what HeatCut came with, also those in the other sections." action="Back to defaults"
          onYes={() => { setTyped({}); void run(() => remove('/machine')); }} onClose={() => setResetting(false)}
        />
      )}
    </>
  );
}

/** Asks what happens to changed values when their page is left. Belongs once on the page. */
export function LeaveDialog() {
  const leaving = useStore((s) => s.leaving);
  const save = useStore((s) => s.unsaved?.save);
  if (leaving === null) return null;
  const stay = () => useStore.setState({ leaving: null });
  return (
    <Dialog title="Save your changes?" onClose={stay}>
      <p>{save ? 'You changed machine values and did not save them. Saving connects again, so the machine must be homed afterwards.'
        : 'You changed machine values, but one of them is empty or not a number. Go back to correct it, or discard the changes.'}</p>
      <div className="row">
        <span className="sp" />
        <button className="btn txt" onClick={stay}>Back</button>
        <button className="btn" onClick={leave}>Discard</button>
        <button className="btn pri" disabled={!save} onClick={async () => { if (await save?.()) leave(); }}><NeedsPin />Save</button>
      </div>
    </Dialog>
  );
}

function Actions() {
  const actions = useStore((s) => s.library?.actions);
  const [editing, setEditing] = useState<Partial<QuickAction> | null>(null);
  const [deleting, setDeleting] = useState<QuickAction | null>(null);
  return (
    <>
      {actions?.map((a) => (
        <div className="sr" key={a.id}>
          <span style={{ flex: 1, minWidth: 0 }}>{a.name}<br /><span className="mut small" style={{ fontFamily: '"Roboto Mono", monospace' }}>{a.lines.join(' · ')}</span></span>
          <button className="btn" onClick={() => setEditing(a)}>Edit</button>
          <button className="ib" aria-label={`Delete ${a.name}`} onClick={() => setDeleting(a)}><Icon path={mdiDelete} /></button>
        </div>
      ))}
      <div className="sr"><button className="btn" onClick={() => setEditing({})}><Icon path={mdiPlus} />Add action</button></div>
      {editing && <ActionDialog action={editing} onClose={() => setEditing(null)} />}
      {deleting && (
        <Confirm
          title={`Delete ${deleting.name}?`} text="The button disappears from the Dashboard." action="Delete"
          onYes={() => run(() => remove(`/actions/${deleting.id}`))} onClose={() => setDeleting(null)}
        />
      )}
    </>
  );
}

function Display() {
  const theme = useStore((s) => s.theme);
  return (
    <div className="sr">
      <span style={{ flex: 1 }}>Colours</span>
      <div style={{ width: 260 }}><Seg label="Colours" value={theme} onChange={setTheme} options={[['dark', 'Dark'], ['light', 'Light']]} /></div>
    </div>
  );
}
