// The keyboard on the machine's touchscreen. It types into the field that was tapped.
import type { ReactNode } from 'react';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  mdiAppleKeyboardCaps, mdiAppleKeyboardShift, mdiArrowLeft, mdiArrowRight, mdiBackspaceOutline, mdiKeyboardClose, mdiKeyboardReturn,
} from '@mdi/js';
import { Icon } from './parts';
import { KEYBOARD_LAYOUT } from './touchscreen';

/** A letter, or what a key types without and with Shift. */
type Key = string | [string, string];

const LETTERS: Record<'qwertz' | 'qwerty', Key[][]> = {
  qwertz: [
    [['1', '!'], ['2', '"'], ['3', '§'], ['4', '$'], ['5', '%'], ['6', '&'], ['7', '/'], ['8', '('], ['9', ')'], ['0', '='], ['ß', '?']],
    ['q', 'w', 'e', 'r', 't', 'z', 'u', 'i', 'o', 'p', 'ü'],
    ['a', 's', 'd', 'f', 'g', 'h', 'j', 'k', 'l', 'ö', 'ä'],
    ['y', 'x', 'c', 'v', 'b', 'n', 'm', [',', ';'], ['.', ':'], ['-', '_']],
  ],
  qwerty: [
    [['1', '!'], ['2', '@'], ['3', '#'], ['4', '$'], ['5', '%'], ['6', '^'], ['7', '&'], ['8', '*'], ['9', '('], ['0', ')'], ['-', '_']],
    ['q', 'w', 'e', 'r', 't', 'y', 'u', 'i', 'o', 'p'],
    ['a', 's', 'd', 'f', 'g', 'h', 'j', 'k', 'l', [';', ':']],
    ['z', 'x', 'c', 'v', 'b', 'n', 'm', [',', '<'], ['.', '>'], ['/', '?']],
  ],
};
const SYMBOLS: Key[][] = [
  ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0'],
  ['@', '#', '€', '%', '&', '*', '+', '=', '(', ')'],
  ['_', '/', '\\', ':', ';', "'", '"', '!', '?', '°'],
  ['<', '>', '[', ']', '{', '}', '|', '~', 'µ', '²'],
];
const NUMBERS = [['7', '8', '9'], ['4', '5', '6'], ['1', '2', '3'], ['-', '0', '.']];

interface Field {
  element: HTMLElement;
  numeric: boolean;
  capitals: boolean; // G-code
  lines: boolean; // Enter starts a new line
  send: boolean; // Enter does something, as in the console
}

const TYPES = ['text', 'search', 'number', 'password', 'email', 'url', 'tel'];
const numeric = new WeakMap<HTMLElement, boolean>();

function fieldOf(target: EventTarget | null): Field | null {
  if (!(target instanceof Element)) return null;
  const element = target.closest<HTMLElement>('input, textarea, .cm-content[contenteditable=true]');
  if (!element) return null;
  const input = element instanceof HTMLInputElement ? element : null;
  if (input && !TYPES.includes(input.type)) return null;
  if ((input || element instanceof HTMLTextAreaElement) && element.matches(':disabled, :read-only')) return null;
  if (!numeric.has(element)) numeric.set(element, input?.type === 'number' || element.inputMode === 'decimal');
  return {
    element, numeric: numeric.get(element)!, capitals: element.autocapitalize === 'characters' || !input && element.ariaLabel === 'G-code',
    lines: !input, send: element.enterKeyHint === 'send',
  };
}

export function Keyboard() {
  const [field, setField] = useState<Field | null>(null);

  useEffect(() => {
    // If the device has a keyboard of its own, it stays away.
    const onDown = (e: Event) => { const tapped = fieldOf(e.target); if (tapped) tapped.element.inputMode = 'none'; };
    const onFocus = (e: FocusEvent) => {
      const focused = fieldOf(e.target);
      setField(focused);
      // A number is usually replaced as a whole.
      if (focused?.numeric) setTimeout(() => (focused.element as HTMLInputElement).select());
    };
    // Without an event, too, for example when a dialog closes.
    const check = () => setField((f) => (f && document.activeElement !== f.element ? null : f));
    const timer = setInterval(check, 300);
    document.addEventListener('pointerdown', onDown, true);
    document.addEventListener('focusin', onFocus);
    return () => {
      clearInterval(timer);
      document.removeEventListener('pointerdown', onDown, true);
      document.removeEventListener('focusin', onFocus);
    };
  }, []);

  if (!field) return null;
  // While a dialog is open, nothing outside of it can be tapped.
  const home = field.element.closest('dialog') ?? document.querySelector('.hc')!;
  return createPortal(<Keys key={field.numeric ? 'numbers' : 'letters'} field={field} />, home);
}

/** Types like a real keyboard, so the field reports the change by itself. */
const insert = (text: string) => document.execCommand('insertText', false, text);
const erase = () => document.execCommand('delete');
const move = (direction: 'backward' | 'forward') => getSelection()?.modify('move', direction, 'character');

function Keys({ field }: { field: Field }) {
  const [shift, setShift] = useState<'off' | 'once' | 'lock'>(field.capitals ? 'lock' : 'off');
  const [symbols, setSymbols] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const shiftedAt = useRef(0);

  useEffect(() => { setShift(field.capitals ? 'lock' : 'off'); setSymbols(false); }, [field.element, field.capitals]);

  // Pages and dialogs make room for the keyboard.
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.style.setProperty('--kb', `${box.current!.offsetHeight}px`);
    root.classList.add('typing');
    return () => { root.classList.remove('typing'); root.style.removeProperty('--kb'); };
  }, []);
  useEffect(() => { field.element.scrollIntoView({ block: 'nearest' }); }, [field.element]);

  const type = (text: string) => { insert(text); if (shift === 'once') setShift('off'); };
  const enter = () => {
    if (field.lines || field.send) {
      const event = new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true, cancelable: true });
      if (field.element.dispatchEvent(event) && field.lines) insert('\n');
    } else {
      // Not Enter: in some fields it moves the machine, and "OK" does not sound like that.
      field.element.blur();
    }
  };
  const pressShift = () => {
    const twice = performance.now() - shiftedAt.current < 400;
    shiftedAt.current = performance.now();
    setShift(shift === 'off' ? 'once' : twice && shift === 'once' ? 'lock' : 'off');
  };
  const say = (key: Key) => (typeof key === 'string' ? (shift === 'off' ? key : key.toUpperCase()) : key[field.capitals && shift === 'lock' || shift === 'off' ? 0 : 1]);

  const back = <Press name="Delete" className="fn" repeat onPress={erase}><Icon path={mdiBackspaceOutline} /></Press>;
  const ok = (
    <Press name={field.lines ? 'New line' : field.send ? 'Send' : 'OK'} className="fn main" onPress={enter}>
      {field.lines ? <Icon path={mdiKeyboardReturn} /> : field.send ? 'Send' : 'OK'}
    </Press>
  );
  const hide = <Press name="Hide the keyboard" className="fn" onPress={() => field.element.blur()}><Icon path={mdiKeyboardClose} /></Press>;
  const arrows = (
    <>
      <Press name="Left" className="fn" repeat onPress={() => move('backward')}><Icon path={mdiArrowLeft} /></Press>
      <Press name="Right" className="fn" repeat onPress={() => move('forward')}><Icon path={mdiArrowRight} /></Press>
    </>
  );
  const letter = (key: string) => <Press key={key} name={key} onPress={() => type(key)}>{key}</Press>;

  return (
    <div ref={box} className={field.numeric ? 'keyboard numbers' : 'keyboard'} role="group" aria-label="Keyboard" onPointerDown={(e) => e.preventDefault()}>
      {field.numeric ? NUMBERS.map((row, i) => (
        <div key={i}>{row.map(letter)}{[back, <Press key="c" name="Clear" className="fn" onPress={() => { (field.element as HTMLInputElement).select(); erase(); }}>Clear</Press>, hide, ok][i]}</div>
      )) : (
        <>
          {(symbols ? SYMBOLS : LETTERS[KEYBOARD_LAYOUT]).map((row, i) => (
            <div key={i}>
              {i === 3 && !symbols && (
                <Press name="Shift" className={shift === 'off' ? 'fn' : 'fn on'} pressed={shift !== 'off'} onPress={pressShift}>
                  <Icon path={shift === 'lock' ? mdiAppleKeyboardCaps : mdiAppleKeyboardShift} />
                </Press>
              )}
              {row.map((key) => letter(say(key)))}
              {i === 3 && back}
            </div>
          ))}
          <div>
            <Press name={symbols ? 'Letters' : 'Symbols'} className="fn" onPress={() => setSymbols(!symbols)}>{symbols ? 'ABC' : '#+='}</Press>
            {arrows}
            <Press name="Space" className="space" onPress={() => type(' ')}>{' '}</Press>
            {hide}{ok}
          </div>
        </>
      )}
    </div>
  );
}

function Press(props: { name: string; className?: string; repeat?: boolean; pressed?: boolean; onPress: () => void; children: ReactNode }) {
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const latest = useRef(props.onPress);
  latest.current = props.onPress;
  const stop = () => clearTimeout(timer.current);
  useEffect(() => stop, []);
  const again = (wait: number) => { timer.current = setTimeout(() => { latest.current(); again(60); }, wait); };
  return (
    <button
      type="button" tabIndex={-1} aria-label={props.name} aria-pressed={props.pressed} className={props.className}
      // On the way down, so that fast typing loses nothing.
      onPointerDown={(e) => { if (e.button) return; stop(); props.onPress(); if (props.repeat) again(450); }}
      onPointerUp={stop} onPointerLeave={stop} onPointerCancel={stop}
    >{props.children}</button>
  );
}
