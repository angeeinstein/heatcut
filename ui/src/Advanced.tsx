import { useMemo, useRef, useState } from 'react';
import {
  mdiArrowAll, mdiConsoleLine, mdiDelete, mdiElectricSwitch, mdiRadiator, mdiSend, mdiShieldCheckOutline,
} from '@mdi/js';
import { ActionDialog } from './ActionDialog';
import type { Axis } from './api';
import { AXES, post } from './api';
import { AXIS_NAMES, HomeButton, MachinePanel, PositionForm, useHeater, useIdle } from './machine';
import { Icon, NumberField, Panel } from './parts';
import { run, sendLine, useStore } from './store';

export const Advanced = () => (
  <div className="adv">
    <div className="stack"><Axes /><Switches /></div>
    <div className="stack"><MachinePanel low /><Console /></div>
    <div className="stack"><Heater /><Limits /></div>
  </div>
);

const STEPS = [0.1, 1, 10, 100];
const ROWS: [string, Axis[]][] = [
  ...AXES.map((axis): [string, Axis[]] => [AXIS_NAMES[axis], [axis]]),
  ['Both x', ['left_x', 'right_x']],
  ['Both z', ['left_z', 'right_z']],
];

function Axes() {
  const idle = useIdle();
  const speed = useStore((s) => s.handSpeed);
  const button = (name: string, axes: Axis[], distance: number) => (
    <button
      key={distance} disabled={!idle || !(speed > 0)} aria-label={`${name} ${distance > 0 ? 'plus' : 'minus'} ${Math.abs(distance)}`}
      onClick={() => run(() => post('/jog', { distance: Object.fromEntries(axes.map((a) => [a, distance])), speed }))}
    >
      {distance > 0 ? '+' : '−'}{Math.abs(distance)}
    </button>
  );
  return (
    <Panel id="axes" icon={mdiArrowAll} title="Axes" buttons={<HomeButton />}>
      <div className="pad stack" style={{ gap: 8 }}>
        {ROWS.map(([name, axes]) => (
          <div className="seg" key={name}>
            {[...STEPS].reverse().map((step) => button(name, axes, -step))}
            <span className="ax">{name}</span>
            {STEPS.map((step) => button(name, axes, step))}
          </div>
        ))}
      </div>
      <div className="pad stack bt" style={{ gap: 12 }}><PositionForm /></div>
    </Panel>
  );
}

function Console() {
  const own = useStore((s) => s.console);
  const events = useStore((s) => s.live?.events);
  const cleared = useStore((s) => s.cleared);
  const relative = useStore((s) => s.relative);
  const letters = useStore((s) => s.info?.letters);
  const [line, setLine] = useState('');
  const [saving, setSaving] = useState(false);
  const back = useRef(0); // how far the arrow keys went into the past
  const input = useRef<HTMLInputElement>(null);
  const sent = own.filter((entry) => entry.kind === 'sent');

  const shown = useMemo(() => {
    const messages = (events ?? []).map((e) => ({ id: `e${e.id}`, time: e.time, kind: e.level === 'info' ? 'answer' : 'error', text: e.text }));
    return [...messages, ...own].filter((entry) => entry.time > cleared).sort((a, b) => a.time - b.time).slice(-300).reverse();
  }, [own, events, cleared]);

  const send = () => {
    const text = line.trim();
    if (!text) return;
    back.current = 0;
    setLine('');
    void sendLine(text);
  };
  const recall = (by: number) => {
    back.current = Math.min(sent.length, Math.max(0, back.current + by));
    setLine(back.current ? sent[sent.length - back.current]!.text : '');
  };
  const good = sent.filter((entry) => entry.good).slice(-50).map((entry) => entry.text);
  return (
    <Panel
      id="console" icon={mdiConsoleLine} title="G-code console"
      buttons={
        <>
          <button className="btn hs" disabled={!good.length} title="Turns the accepted commands into a button on the Dashboard" onClick={() => setSaving(true)}>Save as quick action</button>
          <button className="ib" aria-label="Clear the console" onClick={() => useStore.setState({ console: [], cleared: Date.now() / 1000 })}><Icon path={mdiDelete} /></button>
        </>
      }
    >
      <div className="con" role="log">
        {shown.map((entry) => (
          <div key={entry.id}>
            <time>{new Date(entry.time * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time>
            {entry.kind === 'sent'
              ? <button className="c" title="Use again" onClick={() => { setLine(entry.text); input.current?.focus(); }}>{entry.text}</button>
              : <span className={entry.kind === 'error' ? 'e' : ''}>{entry.text}</span>}
          </div>
        ))}
      </div>
      <div className="row pad bt">
        <label className="fd" style={{ flex: 1, margin: 0 }}>
          <input
            ref={input} value={line} aria-label="G-code" placeholder="G1 X300 A300 F600" spellCheck={false} autoComplete="off" autoCapitalize="characters"
            style={{ fontFamily: '"Roboto Mono", monospace' }} onChange={(e) => setLine(e.target.value.toUpperCase())}
            onKeyDown={(e) => {
              if (e.key === 'Enter') send();
              else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
                e.preventDefault();
                recall(e.key === 'ArrowUp' ? 1 : -1);
              }
            }}
          />
          {relative && <i>relative (G91)</i>}
        </label>
        <button className="btn" style={{ height: 40 }} onClick={send}><Icon path={mdiSend} />Send</button>
      </div>
      <div className="row wrap pad bt mut small" style={{ gap: '4px 18px' }}>
        <span>{letters?.left_x}, {letters?.left_z} left tower</span><span>{letters?.right_x}, {letters?.right_z} right tower</span>
        <span>F mm per minute</span><span>M3 S33 heat at 33 W</span><span>M5 heat off</span><span>G28 home</span>
      </div>
      {saving && <ActionDialog action={{ lines: good }} onClose={() => setSaving(false)} />}
    </Panel>
  );
}

function Heater() {
  const heater = useHeater();
  const power = useStore((s) => s.handPower);
  const seconds = useStore((s) => s.info?.params['heater.max_stationary_hot']?.value);
  return (
    <Panel id="heater" icon={mdiRadiator} title="Heater">
      <div className="pad stack" style={{ gap: 12 }}>
        <div className="g2" style={{ alignItems: 'end' }}>
          <NumberField label="Power" unit="W" value={power} onChange={(handPower) => useStore.setState({ handPower })} />
          {heater.button}
        </div>
        <div className="g4" style={{ gridTemplateColumns: 'repeat(3, 1fr)' }}>
          {[['Power', heater.power], ['Voltage', heater.voltage], ['Current', heater.current]].map(([name, value]) => (
            <div key={name}><b>{name}</b><span className="mut n">{value}</span></div>
          ))}
        </div>
        <p className="mut small">The wire switches off after {seconds ?? '–'} s without moving.</p>
      </div>
    </Panel>
  );
}

const Line = ({ name, value, className = 'mut n' }: { name: string; value: string; className?: string }) => (
  <div className="li" style={{ minHeight: 38, padding: '6px 12px' }}><span style={{ flex: 1 }}>{name}</span><span className={className}>{value}</span></div>
);

function Limits() {
  const info = useStore((s) => s.info);
  const value = (path: string) => info?.params[path]?.value ?? NaN;
  const apart = Math.sqrt((value('wire.span') + value('wire.max_extension')) ** 2 - value('wire.span') ** 2);
  return (
    <Panel id="limits" icon={mdiShieldCheckOutline} title="Limits">
      <p className="pad mut" style={{ fontSize: 13 }}>Typed G-code is checked against these, like every other move.</p>
      {info && (
        <>
          <Line name="Horizontal" value={`${value('horizontal.min_position')} to ${value('horizontal.max_position')} mm`} />
          <Line name="Vertical" value={`${value('vertical.min_position')} to ${value('vertical.max_position')} mm`} />
          <Line name="Towers apart" value={`${Math.floor(apart)} mm`} />
          <Line name="Heater" value={`${info.max_wire_power.toFixed(0)} W`} />
        </>
      )}
    </Panel>
  );
}

function Switches() {
  const machine = useStore((s) => s.live?.machine);
  return (
    <Panel id="switches" icon={mdiElectricSwitch} title="Home switches">
      {AXES.map((axis) => {
        const pressed = machine?.home_switches[axis];
        return <Line key={axis} name={AXIS_NAMES[axis]} value={machine ? (pressed ? 'Pressed' : 'Free') : '–'} className={pressed ? 'ok' : 'mut'} />;
      })}
    </Panel>
  );
}
