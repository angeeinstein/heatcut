import { useEffect, useState } from 'react';
import type { Axis, Connection } from './api';
import { AXES, get, post, put } from './api';
import { Choice, NumberField } from './parts';
import { run, useStore } from './store';

const AXIS_NAMES: Record<Axis, string> = {
  left_x: 'Left, horizontal', left_z: 'Left, vertical', right_x: 'Right, horizontal', right_z: 'Right, vertical',
};

export function SetupPanel() {
  const live = useStore((s) => s.live);
  const info = useStore((s) => s.info);
  const [connection, setConnection] = useState<Connection | null>(null);
  const [viewPort, setViewPort] = useState<number | null>(null);

  useEffect(() => {
    get<Connection & { simulator_view_port: number }>('/connection').then(
      ({ simulator_view_port, ...rest }) => {
        setConnection(rest);
        setViewPort(simulator_view_port);
      },
      (error) => useStore.getState().showError(error),
    );
  }, []);

  const save = (changed: Connection) => {
    void run(() => put('/connection', changed));
  };
  const update = live?.update;
  const updating = update?.state === 'requested' || update?.state === 'running';

  return (
    <section>
      <h2>Connection</h2>
      {connection && (
        <>
          <Choice
            label="Machine" value={connection.target}
            options={[['simulator', 'Simulator'], ['machine', 'Real machine']]}
            onChange={(target) => {
              const changed = { ...connection, target };
              setConnection(changed);
              if (target === 'simulator' || changed.host) save(changed);
            }}
          />
          {connection.target === 'simulator' && viewPort && (
            <p><a href={`http://${location.hostname}:${viewPort}/`} target="_blank" rel="noreferrer">Open the simulator's own view</a></p>
          )}
          {connection.target === 'machine' && (
            <form onSubmit={(e) => { e.preventDefault(); save(connection); }}>
              <div className="fields">
                <div className="field">
                  <label htmlFor="host">Address</label>
                  <input id="host" required value={connection.host} placeholder="192.168.1.50" onChange={(e) => setConnection({ ...connection, host: e.target.value.trim() })} />
                </div>
                <NumberField label="Port" unit="" min={1} max={65535} step={1} value={connection.port} onChange={(port) => setConnection({ ...connection, port })} />
              </div>
              <button className="wide">Connect</button>
            </form>
          )}
        </>
      )}

      {update && (
        <>
          <h3>Software</h3>
          {update.message && <p className={update.state === 'failed' ? 'notice crit' : 'muted'}>{update.message}</p>}
          <button className="wide" disabled={updating} onClick={() => run(() => post('/update'))}>{updating ? 'Updating…' : 'Update HeatCut'}</button>
        </>
      )}

      <h3>Home switches</h3>
      <ul className="rows">
        {AXES.map((axis) => (
          <li key={axis}>
            <span>{AXIS_NAMES[axis]}</span>
            <span>{live?.machine ? (live.machine.home_switches[axis] ? 'Pressed' : 'Free') : '–'}</span>
          </li>
        ))}
      </ul>

      <h3>Recent messages</h3>
      <ul className="rows log">
        {[...(live?.events ?? [])].reverse().slice(0, 30).map((event) => (
          <li key={event.id} className={event.level}>
            <time className="num">{new Date(event.time * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</time>
            <span>{event.text}</span>
          </li>
        ))}
      </ul>

      <details>
        <summary>Machine values</summary>
        <ul className="rows">
          {Object.entries(info?.params ?? {}).map(([path, p]) => (
            <li key={path} title={p.note}>
              <span>{path.replace('.', ': ').replaceAll('_', ' ')}</span>
              <span className="num">{p.value} {p.unit === '1' ? '' : p.unit} <small>{p.confidence}</small></span>
            </li>
          ))}
        </ul>
      </details>
    </section>
  );
}
