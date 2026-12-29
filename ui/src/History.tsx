import { useState } from 'react';
import { mdiChartBar, mdiHistory } from '@mdi/js';
import type { CutRecord } from './api';
import { post, put } from './api';
import { CutDialog } from './CutDialog';
import { JOB_STATES } from './machine';
import { Confirm, Dialog, Field, Icon, clock, day, duration } from './parts';
import { run, useStore } from './store';

const RESULTS = { finished: 'Finished', cancelled: 'Cancelled', stopped: 'Stopped' };

export function History() {
  const library = useStore((s) => s.library);
  const target = useStore((s) => s.live?.target);
  const cutting = useStore((s) => JOB_STATES.some((state) => state === s.live?.machine?.state));
  const [again, setAgain] = useState<CutRecord | null>(null);
  const [noting, setNoting] = useState<CutRecord | null>(null);
  const [changing, setChanging] = useState(false);
  if (!library || !target) return null;

  // Cuts in the simulator do not wear the real wire.
  const cuts = library.cuts.filter((cut) => cut.target === target);
  const seconds = (some: CutRecord[]) => some.reduce((sum, cut) => sum + cut.cutting_time, 0);
  const since = library.wire_changed[target] ?? 0;
  const totals = [
    ['Cuts', cuts.length], ['Finished', cuts.filter((cut) => cut.result === 'finished').length],
    ['Cutting time', duration(seconds(cuts))],
    ['This wire has cut for', duration(seconds(cuts.filter((cut) => cut.started > since)))],
  ];
  return (
    <div className="stack">
      <section className="panel" aria-label="Totals">
        <header className="ph">
          <Icon path={mdiChartBar} /><h2>Totals</h2><span className="sp" />
          <span className="mut" style={{ paddingRight: 14, fontSize: 13 }}>{target === 'simulator' ? 'Simulator only' : 'Real machine only'}</span>
        </header>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))' }}>
          {totals.map(([name, value], i) => (
            <div className="row" style={{ padding: '12px 16px' }} key={name}>
              <span style={{ flex: 1 }}><span className="mut small">{name}</span><br /><span className="n" style={{ fontSize: 20 }}>{value}</span></span>
              {i === 3 && <button className="btn" onClick={() => setChanging(true)}>New wire</button>}
            </div>
          ))}
        </div>
      </section>
      <section className="panel" aria-label="Cuts">
        <header className="ph"><Icon path={mdiHistory} /><h2>Cuts</h2></header>
        <div className="scr">
          <table className="tbl cards">
            <thead><tr><th>Name</th><th>When</th><th>Foam</th><th>Settings</th><th>Cutting</th><th>Result</th><th>Note</th><th /></tr></thead>
            <tbody>
              {[...library.cuts].reverse().map((cut) => (
                <tr key={cut.id}>
                  <td>{cut.spec.name}{cut.target === 'simulator' && target === 'machine' && <span className="mut"> (simulator)</span>}</td>
                  <td className="mut n">{day(cut.started)}</td>
                  <td data-name="Foam">{cut.material || '–'}</td>
                  <td className="n" data-name="Settings">{cut.spec.shape.kind === 'foam_test' ? 'Test cut' : `${cut.spec.cutting.speed} mm/s, ${cut.spec.cutting.power} W`}</td>
                  <td className="n" data-name="Cutting">{clock(cut.cutting_time)}</td>
                  <td className={cut.result === 'finished' ? 'ok' : 'er'}>{RESULTS[cut.result]}{cut.result !== 'finished' && ` at ${Math.floor(cut.fraction * 100)} %`}</td>
                  <td><button className="btn txt" style={{ padding: 0, whiteSpace: 'normal', height: 'auto', textAlign: 'left' }} onClick={() => setNoting(cut)}>{cut.note || 'Add a note'}</button></td>
                  <td className="r"><button className="btn" disabled={cutting} onClick={() => setAgain(cut)}>Cut again</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!library.cuts.length && <p className="pad mut">Every cut is listed here once it has ended.</p>}
      </section>
      {again && <CutDialog spec={again.spec} project={again.project} onClose={() => setAgain(null)} />}
      {noting && <NoteDialog cut={noting} onClose={() => setNoting(null)} />}
      {changing && (
        <Confirm
          title="New wire" text="The cutting time of the wire starts again at zero." action="Start at zero"
          onYes={() => run(() => post(`/wire-changed/${target}`))} onClose={() => setChanging(false)}
        />
      )}
    </div>
  );
}

function NoteDialog({ cut, onClose }: { cut: CutRecord; onClose: () => void }) {
  const [note, setNote] = useState(cut.note);
  const save = async () => { if (await run(() => put(`/cuts/${cut.id}/note`, { note }))) onClose(); };
  return (
    <Dialog title={cut.spec.name} onClose={onClose}>
      <Field label="Note" maxLength={500} value={note} onChange={setNote} onEnter={save} />
      <div className="row"><span className="sp" /><button className="btn txt" onClick={onClose}>Back</button><button className="btn pri" onClick={save}>Save</button></div>
    </Dialog>
  );
}
