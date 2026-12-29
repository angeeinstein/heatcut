import { useState } from 'react';
import { mdiDelete, mdiLayersOutline, mdiPlus } from '@mdi/js';
import type { Material } from './api';
import { newId, post, put, remove } from './api';
import { Confirm, Dialog, Field, Icon, NumberField } from './parts';
import { NeedsPin } from './Pin';
import { create } from './Projects';
import { run, useStore } from './store';

export function Materials() {
  const materials = useStore((s) => s.library?.materials);
  const [editing, setEditing] = useState<Material | null>(null);
  const [deleting, setDeleting] = useState<Material | null>(null);
  const [testing, setTesting] = useState<Material | null>(null);
  return (
    <section className="panel" aria-label="Materials">
      <header className="ph">
        <Icon path={mdiLayersOutline} /><h2>Materials</h2><span className="sp" />
        <button className="btn" style={{ marginRight: 8 }} onClick={() => setEditing({ id: newId(), name: '', speed: 2.5, power: 33, kerf: 0.7, note: '' })}><Icon path={mdiPlus} />Add material</button>
      </header>
      <p className="pad mut">What a project takes over when you choose the material. Try new values on a piece of scrap first, then measure the melted gap with a test cut.</p>
      <div className="scr">
        <table className="tbl cards">
          <thead><tr><th>Foam</th><th>Speed</th><th>Power</th><th>Melted gap</th><th>Note</th><th /></tr></thead>
          <tbody>
            {materials?.map((m) => (
              <tr key={m.id}>
                <td>{m.name}</td><td className="n">{m.speed} mm/s</td><td className="n">{m.power} W</td><td className="n">{m.kerf > 0 ? `${m.kerf} mm` : 'Not known'}</td><td className="mut">{m.note}</td>
                <td className="r">
                  <span className="row" style={{ justifyContent: 'flex-end' }}>
                    <button className="btn" onClick={() => setTesting(m)}>Measure gap</button>
                    <button className="btn" onClick={() => setEditing(m)}>Edit</button>
                    <button className="ib" aria-label={`Delete ${m.name}`} onClick={() => setDeleting(m)}><Icon path={mdiDelete} /></button>
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {editing && <Editor material={editing} onClose={() => setEditing(null)} />}
      {testing && <GapTest material={testing} onClose={() => setTesting(null)} />}
      {deleting && (
        <Confirm
          title={`Delete ${deleting.name}?`} text="Projects that use it keep their speed and power." action="Delete"
          onYes={() => run(() => remove(`/materials/${deleting.id}`))} onClose={() => setDeleting(null)}
        />
      )}
    </section>
  );
}

function Editor({ material, onClose }: { material: Material; onClose: () => void }) {
  const [draft, setDraft] = useState(material);
  const change = (changes: Partial<Material>) => setDraft((d) => ({ ...d, ...changes }));
  const estimate = () => run(async () => {
    const { kerf } = await post<{ kerf: number }>('/kerf', { material: draft.name, speed: draft.speed, power: draft.power });
    change({ kerf });
  });
  const save = async () => { if (await run(() => put('/materials', draft))) onClose(); };
  return (
    <Dialog title={material.name || 'New material'} onClose={onClose}>
      <Field label="Name" maxLength={80} value={draft.name} onChange={(name) => change({ name })} />
      <div className="g2">
        <NumberField label="Speed" unit="mm/s" value={draft.speed} onChange={(speed) => change({ speed })} />
        <NumberField label="Wire power" unit="W" value={draft.power} onChange={(power) => change({ power })} />
      </div>
      <div className="g2" style={{ alignItems: 'end' }}>
        <NumberField label="Melted gap" unit="mm" value={draft.kerf} onChange={(kerf) => change({ kerf })} />
        <button className="btn" style={{ height: 40 }} disabled={!(draft.speed > 0) || !(draft.power > 0)} onClick={estimate}>Estimate</button>
      </div>
      <Field label="Note" maxLength={500} value={draft.note} onChange={(note) => change({ note })} />
      <div className="row">
        <span className="sp" />
        <button className="btn txt" onClick={onClose}>Back</button>
        <button className="btn pri" disabled={!draft.name.trim() || !(draft.speed > 0) || !(draft.power > 0) || !(draft.kerf >= 0)} onClick={save}><NeedsPin />Save</button>
      </div>
    </Dialog>
  );
}

const TEST_LENGTH = 100;

/** A cut piece is smaller than its shape by what the gap is wider than assumed. */
function GapTest({ material, onClose }: { material: Material; onClose: () => void }) {
  const library = useStore((s) => s.library);
  const [measured, setMeasured] = useState(NaN);
  const kerf = Math.round((material.kerf + TEST_LENGTH - measured) * 100) / 100;
  const cut = () => create(
    library!, { kind: 'rectangle', length: TEST_LENGTH, height: 30 }, `Gap test ${material.name}`, material,
    { x: 300, length: 150, height: 50, width: 200 },
  );
  const save = async () => { if (await run(() => put('/materials', { ...material, kerf }))) onClose(); };
  return (
    <Dialog title={`Melted gap of ${material.name}`} onClose={onClose}>
      <p>1. Cut a rectangle of {TEST_LENGTH} × 30 mm from a piece of scrap, {material.speed} mm/s at {material.power} W.</p>
      <div className="row"><button className="btn" onClick={cut}>Make the test project</button></div>
      <p>2. Measure its length in the middle, and enter it here. The test must have been cut with the gap that is set now, {material.kerf} mm.</p>
      <NumberField label="Measured length" unit="mm" value={measured} onChange={setMeasured} />
      {!Number.isNaN(measured) && (kerf > 0 && kerf < 20
        ? <p>The gap is {kerf} mm wide.</p>
        : <p className="er">This does not fit. The piece should be a little longer or shorter than {TEST_LENGTH} mm.</p>)}
      <div className="row">
        <span className="sp" />
        <button className="btn txt" onClick={onClose}>Back</button>
        <button className="btn pri" disabled={!(kerf > 0 && kerf < 20)} onClick={save}><NeedsPin />Save {kerf > 0 && kerf < 20 ? `${kerf} mm` : ''}</button>
      </div>
    </Dialog>
  );
}
