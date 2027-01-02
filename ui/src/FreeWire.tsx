// Gets the wire out of the foam after a cut that did not finish.
import { useState } from 'react';
import { mdiChevronDown, mdiChevronLeft, mdiChevronRight, mdiChevronUp } from '@mdi/js';
import type { Axis, MachineState } from './api';
import { post } from './api';
import { holdHandlers } from './machine';
import { Icon, NumberField } from './parts';
import { run, startHold, useStore } from './store';

export function FreeWire({ state }: { state: MachineState }) {
  const last = useStore((s) => s.job?.spec.cutting ?? s.library?.cuts.at(-1)?.spec.cutting);
  const freeing = useStore((s) => s.live?.freeing ?? null);
  const hot = useStore((s) => (s.live?.machine?.heater.commanded_power ?? 0) > 0);
  const reheat = useStore((s) => s.info?.params['heater.reheat_time']?.value);
  const [typed, setTyped] = useState<{ speed?: number; power?: number }>({});
  // As in the cut: a faster wire would be pulled through the foam instead of melting it.
  const speed = typed.speed ?? last?.speed ?? 2;
  const power = typed.power ?? last?.power ?? 20;
  const ready = ['idle', 'not_homed', 'jogging'].includes(state) && speed > 0 && power > 0;

  const arrow = (name: string, icon: string, direction: 'x' | 'z', sign: 1 | -1) => (
    <button
      className="btn" aria-label={`Free the wire: ${name}`} disabled={!ready}
      {...holdHandlers(() => startHold({ distance: { [`left_${direction}` as Axis]: sign, [`right_${direction}` as Axis]: sign }, speed }, power))}
    >
      <Icon path={icon} />
    </button>
  );
  const close = async () => {
    if (!hot || await run(() => post('/heater', { power: 0 }))) useStore.setState({ freeWire: false });
  };

  return (
    <div className="pad stack" style={{ gap: 12 }}>
      <p><b>Free the wire.</b> Hold an arrow: the wire heats up for {reheat ?? 'a few'} s, then moves until you let go. Up is usually the shortest way out.</p>
      <div className="pads">
        <span />{arrow('up', mdiChevronUp, 'z', 1)}<span />
        {arrow('towards zero', mdiChevronLeft, 'x', -1)}
        {arrow('down', mdiChevronDown, 'z', -1)}
        {arrow('away from zero', mdiChevronRight, 'x', 1)}
      </div>
      <p role="status" className={freeing ? 'heat' : 'mut'}>
        {freeing === 'heating' ? 'Heating the wire. Keep holding.' : freeing === 'moving' ? 'Moving.'
          : state === 'alarm' || state === 'emergency_stop' ? 'Reset the machine first.'
          : hot ? 'The wire is still hot. It switches off by itself.' : 'The wire is off.'}
      </p>
      <div className="g2">
        <NumberField label="Speed" unit="mm/s" value={speed} positive onChange={(value) => setTyped({ ...typed, speed: value })} />
        <NumberField label="Power" unit="W" value={power} positive onChange={(value) => setTyped({ ...typed, power: value })} />
      </div>
      {state === 'not_homed' && <p className="mut small">The machine is not homed, so it does not know where its travel ends. Watch the towers, and home it when the wire is free.</p>}
      <button className="btn" onClick={close}>The wire is free</button>
    </div>
  );
}
