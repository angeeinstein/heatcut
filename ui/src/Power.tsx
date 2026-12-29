import { useState } from 'react';
import { mdiPower, mdiRestart } from '@mdi/js';
import type { PowerStatus } from './api';
import { post } from './api';
import { Confirm, Icon } from './parts';
import { NeedsPin } from './Pin';
import { run, useStore } from './store';

type Action = PowerStatus['action'];

const QUESTIONS: Record<Action, [string, string]> = {
  restart: ['Restart the computer?', 'HeatCut stops and comes back by itself, usually within a minute or two. The machine must be homed again.'],
  shutdown: ['Shut down the computer?', 'HeatCut cannot be used until someone switches the computer on again. If HeatCut runs in a container or virtual machine, only that is switched off, and it is started again on its server.'],
};

export function PowerButton({ action }: { action: Action }) {
  const [asking, setAsking] = useState(false);
  const online = useStore((s) => s.online);
  const stopping = useStore((s) => ['requested', 'running', 'done'].includes(s.power?.state ?? ''));
  const [title, text] = QUESTIONS[action];
  const name = action === 'restart' ? 'Restart' : 'Shut down';
  return (
    <>
      <button className="btn" disabled={!online || stopping} onClick={() => setAsking(true)}>
        <Icon path={action === 'restart' ? mdiRestart : mdiPower} /><NeedsPin />{name}
      </button>
      {asking && <Confirm title={title} text={text} action={name} onYes={() => run(() => post(`/power/${action}`))} onClose={() => setAsking(false)} />}
    </>
  );
}

/** The section in the settings. */
export function Power() {
  const power = useStore((s) => s.power);
  if (!power) return <div className="sr mut">This works only where HeatCut was installed with its installer.</div>;
  return (
    <>
      <div className="sr">
        <span style={{ flex: 1, minWidth: 180 }}>Restart<br /><span className="mut small">Comes back by itself.</span></span>
        <PowerButton action="restart" />
      </div>
      <div className="sr">
        <span style={{ flex: 1, minWidth: 180 }}>Shut down<br /><span className="mut small">Do this before you switch off the power.</span></span>
        <PowerButton action="shutdown" />
      </div>
      <div className="sr mut small">Neither works while the machine moves or an update runs.</div>
      {power.state === 'failed' && <div className="sr er" role="alert">{power.message}</div>}
    </>
  );
}
