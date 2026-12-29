import { useState } from 'react';
import type { QuickAction } from './api';
import { newId, put } from './api';
import { Dialog, Field } from './parts';
import { NeedsPin } from './Pin';
import { run } from './store';

/** Names a few lines of G-code and saves them as a button for the Dashboard. */
export function ActionDialog({ action, onClose }: { action: Partial<QuickAction>; onClose: () => void }) {
  const [name, setName] = useState(action.name ?? '');
  const [text, setText] = useState(action.lines?.join('\n') ?? '');
  const lines = text.split('\n').map((line) => line.trim()).filter(Boolean);
  const save = async () => {
    if (await run(() => put('/actions', { id: action.id ?? newId(), name: name.trim(), lines }))) onClose();
  };
  return (
    <Dialog title={action.id ? 'Edit quick action' : 'New quick action'} onClose={onClose}>
      <Field label="Name on the button" value={name} maxLength={30} onChange={setName} />
      <textarea className="box" aria-label="G-code" spellCheck={false} value={text} onChange={(e) => setText(e.target.value)} />
      <p className="mut small">
        One command per line, run from top to bottom. Every action starts with absolute positions; G91 switches to
        relative ones, and G4 P2 waits two seconds. An action stops if a line is refused, for example at a limit.
      </p>
      <div className="row">
        <span className="sp" />
        <button className="btn txt" onClick={onClose}>Back</button>
        <button className="btn pri" disabled={!name.trim() || !lines.length} onClick={save}><NeedsPin />Save</button>
      </div>
    </Dialog>
  );
}
