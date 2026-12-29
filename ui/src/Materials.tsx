import { useState } from 'react';
import { mdiDelete, mdiLayersOutline, mdiPlus } from '@mdi/js';
import type { Material } from './api';
import { newId, put, remove } from './api';
import { Confirm, Dialog, Field, Icon, NumberField } from './parts';
import { run, useStore } from './store';

export function Materials() {
  const materials = useStore((s) => s.library?.materials);
  const [editing, setEditing] = useState<Material | null>(null);
  const [deleting, setDeleting] = useState<Material | null>(null);
  return (
    <section className="panel" aria-label="Materials">
      <header className="ph">
        <Icon path={mdiLayersOutline} /><h2>Materials</h2><span className="sp" />
        <button className="btn" style={{ marginRight: 8 }} onClick={() => setEditing({ id: newId(), name: '', speed: 2.5, power: 33, note: '' })}><Icon path={mdiPlus} />Add material</button>
      </header>
      <p className="pad mut">Speed and power that a project takes over when you choose the material. Try new values on a piece of scrap first.</p>
      <div className="scr">
        <table className="tbl">
          <thead><tr><th>Foam</th><th>Speed</th><th>Power</th><th>Note</th><th /></tr></thead>
          <tbody>
            {materials?.map((m) => (
              <tr key={m.id}>
                <td>{m.name}</td><td className="n">{m.speed} mm/s</td><td className="n">{m.power} W</td><td className="mut">{m.note}</td>
                <td className="r">
                  <span className="row" style={{ justifyContent: 'flex-end' }}>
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
  const save = async () => { if (await run(() => put('/materials', draft))) onClose(); };
  return (
    <Dialog title={material.name || 'New material'} onClose={onClose}>
      <Field label="Name" maxLength={80} value={draft.name} onChange={(name) => change({ name })} />
      <div className="g2">
        <NumberField label="Speed" unit="mm/s" value={draft.speed} onChange={(speed) => change({ speed })} />
        <NumberField label="Wire power" unit="W" value={draft.power} onChange={(power) => change({ power })} />
      </div>
      <Field label="Note" maxLength={500} value={draft.note} onChange={(note) => change({ note })} />
      <div className="row">
        <span className="sp" />
        <button className="btn txt" onClick={onClose}>Back</button>
        <button className="btn pri" disabled={!draft.name.trim() || !(draft.speed > 0) || !(draft.power > 0)} onClick={save}>Save</button>
      </div>
    </Dialog>
  );
}
