// Undo and redo in Prepare. What was done is kept for each project until the page is loaded again.
import { useEffect, useRef, useState } from 'react';
import type { BlockPart, JobSpec } from './api';
import { partsOf } from './api';

/** All that the user changes in a project. */
export interface State { spec: JobSpec; source: string; waiting: BlockPart[]; material: string | null }

interface Past { back: State[]; now: State; forward: State[] }

const MOST = 100;
/** Typing into one field is one step, unless one stops for this long in between, in ms. */
const PAUSE = 3000;
const kept = new Map<string, Past>();

const same = (a: State, b: State) => a.spec === b.spec && a.source === b.source && a.waiting === b.waiting && a.material === b.material;

/** Whether `server` holds everything in `local`. The server adds the values that were left out. */
function holds(server: unknown, local: unknown): boolean {
  if (local === undefined) return true;
  if (typeof local !== 'object' || local === null) return Object.is(server, local);
  if (typeof server !== 'object' || server === null) return false;
  if (Array.isArray(local) && (!Array.isArray(server) || server.length !== local.length)) return false;
  return Object.entries(local).every(([key, value]) => holds((server as Record<string, unknown>)[key], value));
}

/** The first step of Prepare with an empty field, or one that is not a number. */
export function incomplete(spec: JobSpec): 'foam' | 'parts' | null {
  const empty = (value: unknown): boolean =>
    typeof value === 'number' ? Number.isNaN(value) : typeof value === 'object' && value !== null && Object.values(value).some(empty);
  return empty([spec.block, spec.foam, spec.cutting, spec.corner_bow]) ? 'foam' : empty(partsOf(spec)) ? 'parts' : null;
}

const typedInto = () => {
  const field = document.activeElement;
  return field instanceof HTMLTextAreaElement || (field instanceof HTMLInputElement && !['checkbox', 'range'].includes(field.type)) ? field : null;
};

/** Remembers every change of `state`. `restore` puts an older one back. */
export function useUndo(project: string, state: State, restore: (state: State) => void) {
  const [, redraw] = useState(0);
  const past = useRef<Past>(null!);
  if (!past.current) {
    const before = kept.get(project);
    // Another device may have changed the project in the meantime.
    past.current = before && holds(state, before.now) ? { ...before, now: state } : { back: [], now: state, forward: [] };
  }
  const last = useRef<{ field: Element | null; time: number }>({ field: null, time: 0 });

  useEffect(() => {
    const p = past.current;
    if (same(state, p.now)) return;
    const field = typedInto();
    const time = Date.now();
    const goesOn = field !== null && field === last.current.field && time - last.current.time < PAUSE;
    last.current = { field, time };
    // A state with an empty field is only on the way to the next one.
    const back = goesOn || incomplete(p.now.spec) ? p.back : [...p.back, p.now].slice(-MOST);
    past.current = { back, now: state, forward: [] };
    kept.set(project, past.current);
    redraw((n) => n + 1);
  });

  const move = (from: 'back' | 'forward', to: 'back' | 'forward') => {
    const p = past.current;
    const found = p[from].at(-1);
    if (!found) return;
    // A new object, so that it is saved even if it is the same as what was opened.
    const now = { ...found, spec: { ...found.spec } };
    const other = incomplete(p.now.spec) ? p[to] : [...p[to], p.now];
    past.current = { ...p, [from]: p[from].slice(0, -1), [to]: other, now };
    kept.set(project, past.current);
    last.current = { field: null, time: 0 };
    restore(now);
  };
  return {
    undo: past.current.back.length ? () => move('back', 'forward') : null,
    redo: past.current.forward.length ? () => move('forward', 'back') : null,
  };
}

/** Ctrl+Z, Ctrl+Y and Ctrl+Shift+Z. Text fields keep their own. */
export function useUndoKeys(undo: (() => void) | null, redo: (() => void) | null): void {
  const latest = useRef({ undo, redo });
  latest.current = { undo, redo };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey || typedInto() || document.querySelector('dialog[open]')) return;
      const key = e.key.toLowerCase();
      const act = key === 'y' || (key === 'z' && e.shiftKey) ? latest.current.redo : key === 'z' ? latest.current.undo : undefined;
      if (act === undefined) return;
      e.preventDefault();
      act?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
}
