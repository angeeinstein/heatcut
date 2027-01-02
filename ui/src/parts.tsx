import type { KeyboardEvent, ReactNode } from 'react';
import { useEffect, useRef, useState } from 'react';
import { mdiAlertOctagonOutline, mdiChevronDown, mdiClose } from '@mdi/js';
import type { Airfoil, Job, JobSpec, Point, Shape } from './api';
import { partsOf, post } from './api';
import { run } from './store';

export const Icon = ({ path, className = '' }: { path: string; className?: string }) => (
  <svg className={`i ${className}`} viewBox="0 0 24 24" aria-hidden="true"><path d={path} /></svg>
);

/** Brakes and switches the heat off. A cut can go on afterwards. In the top bar, and at the same place in every dialog, because nothing outside of an open dialog can be clicked. */
export const StopButton = () => (
  <button type="button" className="btn stopb" onClick={() => run(() => post('/stop'))}>
    <Icon path={mdiAlertOctagonOutline} />STOP
  </button>
);

/** A panel that can be folded. The browser remembers it. */
export function Panel(props: { id: string; icon: string; title: string; buttons?: ReactNode; children: ReactNode }) {
  const key = `heatcut.folded.${props.id}`;
  const [open, setOpen] = useState(() => localStorage.getItem(key) === null);
  const toggle = () => {
    if (open) localStorage.setItem(key, '1');
    else localStorage.removeItem(key);
    setOpen(!open);
  };
  return (
    <section className="panel" aria-label={props.title}>
      <header className="ph">
        <Icon path={props.icon} /><h2>{props.title}</h2><span className="sp" />{props.buttons}
        <button className="ib" onClick={toggle} aria-expanded={open} aria-label={`Show or hide ${props.title}`}>
          <Icon path={mdiChevronDown} className={open ? '' : 'rot'} />
        </button>
      </header>
      {open && props.children}
    </section>
  );
}

/** Rarely used things inside a panel, with their values in one line. The browser remembers what is open. */
export function Fold(props: { id: string; title: ReactNode; summary?: ReactNode; show?: boolean; children: ReactNode }) {
  const key = `heatcut.open.${props.id}`;
  const [open, setOpen] = useState(() => localStorage.getItem(key) !== null);
  // Not a button, so that the values can still be looked at while they are locked.
  return (
    <details className="fold" open={open || !!props.show}>
      <summary
        className="li" onClick={(e) => {
          e.preventDefault();
          if (props.show) return;
          if (open) localStorage.removeItem(key);
          else localStorage.setItem(key, '1');
          setOpen(!open);
        }}
      >
        <span>{props.title}</span><span className="mut small n name">{props.summary}</span>
        <Icon path={mdiChevronDown} className={open || props.show ? '' : 'rot'} />
      </summary>
      {props.children}
    </details>
  );
}

export function Field(props: {
  label: string; unit?: string; live?: string; value: string; onChange: (value: string) => void;
  numeric?: boolean; disabled?: boolean; name?: string; onEnter?: () => void; maxLength?: number; placeholder?: string;
  wrong?: boolean; // marks the field
}) {
  return (
    <label className="fd">
      {props.label && <span>{props.label}</span>}
      {props.live !== undefined && <em>{props.live}</em>}
      <input
        className="n" value={props.value} disabled={props.disabled} maxLength={props.maxLength}
        placeholder={props.placeholder} aria-label={props.name} aria-invalid={props.wrong || undefined} inputMode={props.numeric ? 'decimal' : undefined} autoComplete="off"
        onChange={(e) => props.onChange(e.target.value)}
        onKeyDown={(e) => e.key === 'Enter' && props.onEnter?.()}
      />
      {props.unit && <i>{props.unit}</i>}
    </label>
  );
}

/** Accepts a decimal comma. Anything else that is not a number becomes NaN. */
export const toNumber = (text: string) => (text.trim() === '' ? NaN : Number(text.trim().replace(',', '.')));

/** Reports only valid numbers, and NaN while the text is not one, which also marks the field. */
export function NumberField(props: {
  label: string; unit?: string; value: number; onChange: (value: number) => void; disabled?: boolean; name?: string; onEnter?: () => void;
  optional?: boolean; // may stay empty
  positive?: boolean; // 0 makes no sense
}) {
  const [text, setText] = useState(Number.isNaN(props.value) ? '' : String(props.value));
  // Follow changes from outside, but do not touch what is being typed.
  if (!Number.isNaN(props.value) && toNumber(text) !== props.value) setText(String(props.value));
  const number = toNumber(text);
  const wrong = Number.isNaN(number) ? !props.optional || text.trim() !== '' : !!props.positive && number <= 0;
  return (
    <Field
      wrong={wrong} label={props.label} unit={props.unit} numeric disabled={props.disabled} name={props.name} onEnter={props.onEnter}
      value={text} onChange={(value) => { setText(value); props.onChange(toNumber(value)); }}
    />
  );
}

export function Seg<T extends string | number>(props: {
  label: string; value: T; options: readonly (readonly [T, string])[]; onChange: (value: T) => void;
  className?: string; disabled?: boolean;
  alerts?: Partial<Record<T, string>>; // why these should be looked at, which makes them pulse
}) {
  return (
    <div className={props.className ?? 'seg'} role="group" aria-label={props.label}>
      {props.options.map(([value, name]) => (
        <button key={value} aria-pressed={value === props.value} className={props.alerts?.[value] && 'alert'} title={props.alerts?.[value]} disabled={props.disabled} onClick={() => props.onChange(value)}>
          {name}
        </button>
      ))}
    </div>
  );
}

export function Dialog(props: { title: string; onClose: () => void; children: ReactNode; className?: string }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => ref.current?.showModal(), []);
  return (
    <dialog ref={ref} className={`panel dialog ${props.className ?? ''}`} aria-label={props.title} onClose={props.onClose}>
      <header className="ph" style={{ paddingLeft: 16 }}>
        <h2 className="name">{props.title}</h2>
        <button className="ib" onClick={props.onClose} aria-label="Close"><Icon path={mdiClose} /></button>
      </header>
      <div className="stack" style={{ padding: 16 }}>{props.children}</div>
      <StopButton />
    </dialog>
  );
}

export function Confirm(props: { title: string; text: string; action: string; onYes: () => void; onClose: () => void }) {
  return (
    <Dialog title={props.title} onClose={props.onClose}>
      <p>{props.text}</p>
      <div className="row">
        <span className="sp" />
        <button className="btn txt" onClick={props.onClose}>Back</button>
        <button className="btn pri" onClick={() => { props.onYes(); props.onClose(); }}>{props.action}</button>
      </div>
    </Dialog>
  );
}

export const onEnter = (action: () => void) => (e: KeyboardEvent) => { if (e.key === 'Enter') action(); };

export const clock = (seconds: number) => {
  const s = Math.max(0, Math.round(seconds));
  const two = (n: number) => String(n).padStart(2, '0');
  return s < 3600 ? `${Math.floor(s / 60)}:${two(s % 60)}` : `${Math.floor(s / 3600)}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}`;
};

export const duration = (seconds: number) => {
  const minutes = Math.round(seconds / 60);
  return minutes < 1 ? `${Math.round(seconds)} s` : minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
};

export const timeOfDay = (date: Date) => date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });

export const day = (time: number) => {
  const date = new Date(time * 1000);
  const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(date).setHours(0, 0, 0, 0)) / 86_400_000);
  const at = timeOfDay(date);
  return days === 0 ? `Today, ${at}` : days === 1 ? `Yesterday, ${at}` : date.toLocaleDateString();
};

const airfoilName = (airfoil: Airfoil) => (airfoil.kind === 'naca' ? `NACA ${airfoil.code}` : airfoil.name || 'own airfoil');

export const describe = (shape: Shape, source = '') =>
  shape.kind === 'step' ? `${shape.body ? `Body ${shape.body + 1} of ` : ''}${source || 'STEP file'}`
  : shape.kind === 'wing_panel' ? `Wing, ${airfoilName(shape.left_airfoil)}, ${shape.left_chord} to ${shape.right_chord} mm`
  : shape.kind === 'text' ? `“${shape.text.replace(/\s+/g, ' ')}”, ${shape.height} mm high`
  : shape.kind === 'outline' ? source || shape.source || 'Drawing'
  : shape.kind === 'foam_test' ? `Test cut, ${shape.strips.length} strips`
  : shape.kind === 'rectangle' ? `Rectangle, ${shape.length} × ${shape.height} mm`
  : `Circle, ${shape.diameter} mm`;

export const describeAll = (spec: JobSpec, source = '') => {
  const names = partsOf(spec, source).map((part) => describe(part.shape, part.name));
  return names.length > 1 ? `${names.length} parts: ${[...new Set(names)].join('; ')}` : names[0]!;
};

const SKETCH_POINTS = 400;

/** Few enough points of the left end to draw it as a small picture, with all outlines as one line. */
export function sketch(job: Job): Point[] {
  const box = (ring: Point[]) => {
    const [xs, zs] = [ring.map((p) => p[0]), ring.map((p) => p[1])];
    return (Math.max(...xs) - Math.min(...xs)) * (Math.max(...zs) - Math.min(...zs));
  };
  const rings = job.target.map((ring) => ring.left).sort((a, b) => box(b) - box(a)).slice(0, 40);
  const each = Math.min(80, Math.floor(SKETCH_POINTS / rings.length) - 3);
  const start = rings[0]?.[0];
  // The line goes to each outline and back the same way, which leaves no trace when it is filled.
  return rings.flatMap((ring, i) => {
    const step = Math.ceil(ring.length / each);
    const points = ring.filter((_, k) => k % step === 0);
    return i || rings.length > 1 ? [...points, points[0]!, start!] : points;
  });
}

export function Thumbnail({ points, large }: { points: Point[]; large?: boolean }) {
  const style = large ? { width: 84, height: 54 } : undefined;
  const [xs, zs] = [points.map((p) => p[0]), points.map((p) => -p[1])];
  const [x, z] = [Math.min(...xs), Math.min(...zs)];
  const [w, h] = [Math.max(...xs) - x, Math.max(...zs) - z];
  const edge = 0.1 * Math.max(w, h * 1.6);
  return (
    <svg className="th" style={style} viewBox={points.length ? `${x - edge} ${z - edge} ${w + 2 * edge} ${h + 2 * edge}` : undefined} aria-hidden="true">
      {points.length > 0 && <path className="fm" fillRule="evenodd" d={`M${xs.map((px, i) => `${px} ${zs[i]}`).join('L')}Z`} />}
    </svg>
  );
}
