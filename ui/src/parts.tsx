import type { KeyboardEvent, ReactNode } from 'react';
import { useEffect, useRef, useState } from 'react';
import { mdiChevronDown, mdiClose } from '@mdi/js';
import type { Shape } from './api';

export const Icon = ({ path, className = '' }: { path: string; className?: string }) => (
  <svg className={`i ${className}`} viewBox="0 0 24 24" aria-hidden="true"><path d={path} /></svg>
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

export function Field(props: {
  label: string; unit?: string; live?: string; value: string; onChange: (value: string) => void;
  numeric?: boolean; disabled?: boolean; onEnter?: () => void; maxLength?: number; placeholder?: string;
}) {
  return (
    <label className="fd">
      <span>{props.label}</span>
      {props.live !== undefined && <em>{props.live}</em>}
      <input
        className="n" value={props.value} disabled={props.disabled} maxLength={props.maxLength}
        placeholder={props.placeholder} inputMode={props.numeric ? 'decimal' : undefined} autoComplete="off"
        onChange={(e) => props.onChange(e.target.value)}
        onKeyDown={(e) => e.key === 'Enter' && props.onEnter?.()}
      />
      {props.unit && <i>{props.unit}</i>}
    </label>
  );
}

/** Accepts a decimal comma. Anything else that is not a number becomes NaN. */
export const toNumber = (text: string) => (text.trim() === '' ? NaN : Number(text.trim().replace(',', '.')));

/** Reports only valid numbers, and NaN while the text is not one. */
export function NumberField(props: {
  label: string; unit?: string; value: number; onChange: (value: number) => void; disabled?: boolean; onEnter?: () => void;
}) {
  const [text, setText] = useState(String(props.value));
  // Follow changes from outside, but do not touch what is being typed.
  if (!Number.isNaN(props.value) && toNumber(text) !== props.value) setText(String(props.value));
  return (
    <Field
      label={props.label} unit={props.unit} numeric disabled={props.disabled} onEnter={props.onEnter}
      value={text} onChange={(value) => { setText(value); props.onChange(toNumber(value)); }}
    />
  );
}

export function Seg<T extends string | number>(props: {
  label: string; value: T; options: readonly (readonly [T, string])[]; onChange: (value: T) => void;
  className?: string; disabled?: boolean;
}) {
  return (
    <div className={props.className ?? 'seg'} role="group" aria-label={props.label}>
      {props.options.map(([value, name]) => (
        <button key={value} aria-pressed={value === props.value} disabled={props.disabled} onClick={() => props.onChange(value)}>
          {name}
        </button>
      ))}
    </div>
  );
}

export function Dialog(props: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => ref.current?.showModal(), []);
  return (
    <dialog ref={ref} className="panel dialog" aria-label={props.title} onClose={props.onClose}>
      <header className="ph" style={{ paddingLeft: 16 }}>
        <h2 className="name">{props.title}</h2>
        <button className="ib" onClick={props.onClose} aria-label="Close"><Icon path={mdiClose} /></button>
      </header>
      <div className="stack" style={{ padding: 16 }}>{props.children}</div>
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

export const describe = (shape: Shape) =>
  shape.kind === 'wing' ? `Wing, NACA ${shape.airfoil}, ${shape.left_chord} to ${shape.right_chord} mm`
  : shape.kind === 'rectangle' ? `Rectangle, ${shape.length} × ${shape.height} mm`
  : `Circle, ${shape.diameter} mm`;

/** Small picture of the left face. Only a sketch: the real path always comes from the server. */
export function Thumbnail({ shape, large }: { shape: Shape; large?: boolean }) {
  const style = large ? { width: 84, height: 54 } : undefined;
  return (
    <svg className="th" style={style} viewBox="-16 -40 132 80" aria-hidden="true">
      {shape.kind === 'wing' ? <path className="fm" d={airfoil(shape.airfoil)} />
        : shape.kind === 'circle' ? <circle className="fm" cx="50" r="32" />
        : <Box {...shape} />}
    </svg>
  );
}

function Box({ length, height }: { length: number; height: number }) {
  const scale = Math.min(100 / (length || 1), 64 / (height || 1));
  const [w, h] = [Math.max(2, length * scale), Math.max(2, height * scale)];
  return <rect className="fm" x={50 - w / 2} y={-h / 2} width={w} height={h} />;
}

function airfoil(code: string): string {
  const [m, p, t] = [Number(code[0]) / 100, Number(code[1]) / 10, Number(code.slice(2)) / 100];
  const point = (c: number, side: number) => {
    const half = 5 * t * (0.2969 * Math.sqrt(c) - 0.126 * c - 0.3516 * c ** 2 + 0.2843 * c ** 3 - 0.1036 * c ** 4);
    const camber = !p ? 0 : c < p ? (m / p ** 2) * (2 * p * c - c * c) : (m / (1 - p) ** 2) * (1 - 2 * p + 2 * p * c - c * c);
    return `${(100 - 100 * c).toFixed(1)} ${(-100 * (camber + side * half)).toFixed(1)}`;
  };
  const steps = Array.from({ length: 21 }, (_, i) => (i / 20) ** 2);
  return `M${[...steps].reverse().map((c) => point(c, 1)).join('L')}L${steps.map((c) => point(c, -1)).join('L')}Z`;
}
