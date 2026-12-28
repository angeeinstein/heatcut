import { useEffect, useState } from 'react';
import type { Axis } from './api';
import { post } from './api';
import { Choice } from './parts';
import { run, startHold, stopHold, useStore } from './store';

type Towers = 'both' | 'left' | 'right';
const HOLD = 0;

export function ManualPanel() {
  const machine = useStore((s) => s.live?.machine ?? null);
  const info = useStore((s) => s.info);
  const [towers, setTowers] = useState<Towers>('both');
  const [step, setStep] = useState<number>(10);
  const [speed, setSpeed] = useState(15);
  const [power, setPower] = useState(20);
  const state = machine?.state;
  const canMove = state === 'idle' || state === 'jogging';
  const hot = (machine?.heater.commanded_power ?? 0) > 0;
  const { measured_voltage: volts, measured_current: amps } =
    machine?.heater ?? { measured_voltage: null, measured_current: null };

  // Losing the window while a button is held must stop the motion.
  useEffect(() => {
    window.addEventListener('blur', stopHold);
    return () => {
      window.removeEventListener('blur', stopHold);
      stopHold();
    };
  }, []);

  const jog = (direction: 'x' | 'z', sign: 1 | -1) => {
    const sides = towers === 'both' ? (['left', 'right'] as const) : [towers];
    const distance = sign * (step === HOLD ? 1 : step);
    return { distance: Object.fromEntries(sides.map((s) => [`${s}_${direction}` as Axis, distance])), speed };
  };

  const arrow = (name: string, symbol: string, area: string, direction: 'x' | 'z', sign: 1 | -1) => {
    const holding = {
      onPointerDown: (e: React.PointerEvent<HTMLButtonElement>) => {
        if (e.button !== 0) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        startHold(jog(direction, sign));
      },
      onPointerUp: stopHold,
      onPointerCancel: stopHold,
      onLostPointerCapture: stopHold,
      onContextMenu: (e: React.MouseEvent) => e.preventDefault(),
      onKeyDown: (e: React.KeyboardEvent) => {
        if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) startHold(jog(direction, sign));
      },
      onKeyUp: stopHold,
      onBlur: stopHold,
    };
    const stepping = { onClick: () => run(() => post('/jog', jog(direction, sign))) };
    return (
      <button
        className="arrow" style={{ gridArea: area }} aria-label={name}
        disabled={step === HOLD ? !canMove : state !== 'idle'}
        {...(step === HOLD ? holding : stepping)}
      >
        {symbol}
      </button>
    );
  };

  return (
    <section>
      <h2>Move by hand</h2>
      <Choice
        label="Towers" value={towers} onChange={setTowers}
        options={[['both', 'Both towers'], ['left', 'Left'], ['right', 'Right']]}
      />
      <Choice
        label="Distance" value={step} onChange={setStep}
        options={[[0.1, '0.1'], [1, '1'], [10, '10'], [100, '100 mm'], [HOLD, 'While held']]}
      />
      <div className="pad">
        {arrow('Up', '▲', 'up', 'z', 1)}
        {arrow('Towards zero', '◀', 'left', 'x', -1)}
        {arrow('Away from zero', '▶', 'right', 'x', 1)}
        {arrow('Down', '▼', 'down', 'z', -1)}
      </div>
      <label className="slider">
        <span>Speed <b className="num">{speed} mm/s</b></span>
        <input type="range" min={1} max={info?.params['horizontal.max_speed']?.value ?? 30} value={speed} onChange={(e) => setSpeed(e.target.valueAsNumber)} />
      </label>
      <div className="buttons">
        <button disabled={state !== 'idle' && state !== 'not_homed'} onClick={() => run(() => post('/home'))}>Home all axes</button>
        {state === 'homing' && <button onClick={() => run(() => post('/cancel'))}>Stop homing</button>}
      </div>

      <h3>Wire</h3>
      <label className="slider">
        <span>Power <b className="num">{power} W</b></span>
        <input type="range" min={1} max={Math.floor(info?.max_wire_power ?? 50)} value={power} onChange={(e) => setPower(e.target.valueAsNumber)} />
      </label>
      <div className="buttons">
        <button disabled={state !== 'idle'} onClick={() => run(() => post('/heater', { power }))}>{hot ? 'Set power' : 'Heat the wire'}</button>
        <button disabled={!hot || !canMove} onClick={() => run(() => post('/heater', { power: 0 }))}>Wire off</button>
      </div>
      <p className="num">
        {hot ? `On, ${machine!.heater.commanded_power.toFixed(0)} W` : 'Off'}
        {volts !== null && ` · ${volts.toFixed(1)} V`}
        {amps !== null && ` · ${amps.toFixed(2)} A`}
      </p>
      <p className="muted small">
        The wire switches off after {info?.params['heater.max_stationary_hot']?.value ?? 5} s without moving.
      </p>
    </section>
  );
}
