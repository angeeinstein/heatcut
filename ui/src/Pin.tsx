import type { ReactNode } from 'react';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { mdiBackspaceOutline, mdiLockOpenVariantOutline, mdiLockOutline } from '@mdi/js';
import { askForPin, NoPin, useAdmin } from './admin';
import { get, post, put } from './api';
import { Dialog, Icon } from './parts';
import { run } from './store';

const LENGTH = 4;
const message = (error: unknown) => (error instanceof Error ? error.message : String(error));

/** A small lock on a button whose change needs the PIN, while this browser is locked. */
export function NeedsPin() {
  const unlocked = useAdmin((s) => s.unlocked);
  return unlocked ? null : <Icon path={mdiLockOutline} />;
}

const toggleLock = (unlocked: boolean) => run(() => (unlocked ? post('/admin/lock') : askForPin()));

/** In the top bar. Phones have no room for it beside STOP; there it is in the settings only. */
export function LockButton() {
  const unlocked = useAdmin((s) => s.unlocked);
  const name = unlocked ? 'Settings are unlocked. Lock them' : 'Settings are locked. Unlock them';
  return (
    <button className={unlocked ? 'ib hs heat' : 'ib hs mut'} aria-label={name} title={name} onClick={() => toggleLock(unlocked)}>
      <Icon path={unlocked ? mdiLockOpenVariantOutline : mdiLockOutline} />
    </button>
  );
}

/** Calls `onPin` after the last digit. Works with the keyboard, too. */
/** Otherwise the dialog focuses its Close button, and Enter after the last digit would close it. */
const focusFirst = (pad: HTMLElement | null) => pad?.setAttribute('autofocus', '');

function PinPad({ status, wrong, busy, onPin, onType }: {
  status: ReactNode; wrong: boolean; busy: boolean; onPin: (pin: string) => void; onType: () => void;
}) {
  const [pin, setPin] = useState('');
  // Kept outside of the state as well, because fast typing can be ahead of the drawing.
  const typed = useRef('');
  const type = (text: string) => { typed.current = text; setPin(text); };
  const press = (key: string) => {
    if (busy) return;
    onType();
    if (key === 'Backspace') return type(typed.current.slice(0, -1));
    const text = typed.current + key;
    if (text.length < LENGTH) return type(text);
    type('');
    onPin(text);
  };
  const latest = useRef(press);
  latest.current = press;
  useLayoutEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (/^([0-9]|Backspace)$/.test(e.key) && !e.repeat && !e.ctrlKey && !e.metaKey && !e.altKey) latest.current(e.key);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  return (
    <div className="pin" ref={focusFirst} tabIndex={-1}>
      <div className="dots" role="img" aria-label={`${pin.length} of ${LENGTH} digits entered`}>
        {Array.from({ length: LENGTH }, (_, i) => <i key={i} className={busy || i < pin.length ? 'on' : ''} />)}
      </div>
      <p className={wrong ? 'er' : 'mut'} role="status">{status}</p>
      <div className="keys">
        {[...'123456789'].map((key) => <button key={key} className="btn" onClick={() => press(key)}>{key}</button>)}
        <span />
        <button className="btn" onClick={() => press('0')}>0</button>
        <button className="btn" aria-label="Delete" onClick={() => press('Backspace')}><Icon path={mdiBackspaceOutline} /></button>
      </div>
    </div>
  );
}

/** Asks for the PIN when a change needs it. The change then goes on by itself. */
export function PinRequest() {
  const asking = useAdmin((s) => s.asking);
  return asking && <EnterPin answer={asking} />;
}

function EnterPin({ answer }: { answer: (entered: boolean) => void }) {
  const [standard, setStandard] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    get<{ standard_pin: string | null }>('/admin').then((admin) => setStandard(admin.standard_pin), () => undefined);
  }, []);
  const send = async (pin: string) => {
    setBusy(true);
    try {
      await post('/admin/unlock', { pin });
      answer(true);
    } catch (e) {
      setError(message(e));
      setBusy(false);
    }
  };
  return (
    <Dialog title="Admin PIN" onClose={() => answer(false)}>
      <p>Changing the settings needs the admin PIN. They stay unlocked in this browser until 10 minutes after the last change.</p>
      <PinPad
        busy={busy} wrong={!!error} onPin={send} onType={() => setError('')}
        status={error || (standard ? `The PIN is still the standard one, ${standard}.` : 'Enter the 4 digits.')}
      />
    </Dialog>
  );
}

/** The section in the settings. */
export function AdminPin() {
  const unlocked = useAdmin((s) => s.unlocked);
  const [changing, setChanging] = useState(false);
  const [changed, setChanged] = useState(false);
  return (
    <>
      <div className="sr">
        <span style={{ flex: 1, minWidth: 180 }}>
          {unlocked ? 'Unlocked in this browser' : 'Locked in this browser'}
          <br /><span className="mut small">{unlocked ? 'Locks by itself 10 minutes after the last change.' : 'HeatCut also asks for the PIN when you make a change.'}</span>
        </span>
        <button className="btn" onClick={() => toggleLock(unlocked)}>{unlocked ? 'Lock now' : 'Unlock'}</button>
      </div>
      <div className="sr">
        <span style={{ flex: 1, minWidth: 180 }}>
          PIN<br /><span className={changed ? 'ok small' : 'mut small'} role="status">{changed ? 'The PIN was changed.' : 'Forgot it? "./heatcut info" on the computer that runs HeatCut shows it.'}</span>
        </span>
        <button className="btn" onClick={() => run(async () => { if (!unlocked) await askForPin(); setChanged(false); setChanging(true); })}>
          <NeedsPin />Change PIN
        </button>
      </div>
      {changing && <ChangePin onDone={() => setChanged(true)} onClose={() => setChanging(false)} />}
    </>
  );
}

function ChangePin({ onDone, onClose }: { onDone: () => void; onClose: () => void }) {
  const [first, setFirst] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const enter = async (pin: string) => {
    if (!first) return setFirst(pin);
    if (pin !== first) {
      setFirst('');
      return setError('The two PINs were different. Start again.');
    }
    setBusy(true);
    try {
      await put('/admin/pin', { pin });
      onDone();
      onClose();
    } catch (e) {
      setFirst('');
      setError(e instanceof NoPin ? 'The PIN was not changed.' : message(e));
      setBusy(false);
    }
  };
  return (
    <Dialog title="Change the admin PIN" onClose={onClose}>
      <PinPad
        busy={busy} wrong={!!error} onPin={enter} onType={() => setError('')}
        status={error || (first ? 'Enter the new PIN again.' : 'Enter the new PIN, 4 digits.')}
      />
    </Dialog>
  );
}
