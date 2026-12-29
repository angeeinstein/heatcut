import { useRef, useState } from 'react';
import { mdiCamera, mdiDelete, mdiLayersOutline, mdiPlus, mdiTestTube } from '@mdi/js';
import type { Material, Setting } from './api';
import { newId, post, put, remove } from './api';
import { StartFoamTest } from './FoamTest';
import { PACES, Photo, type Pace, cuttingOf } from './paces';
import { Confirm, Dialog, Field, Icon, NumberField, Seg } from './parts';
import { NeedsPin } from './Pin';
import { run, showError, useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';

export function Materials() {
  const materials = useStore((s) => s.library?.materials);
  const [editing, setEditing] = useState<Material | null>(null);
  const [deleting, setDeleting] = useState<Material | null>(null);
  const [testing, setTesting] = useState<Material | 'new' | null>(null);
  return (
    <section className="panel" aria-label="Materials">
      <header className="ph">
        <Icon path={mdiLayersOutline} /><h2>Materials</h2><span className="sp" />
        <button className="btn" onClick={() => setTesting('new')}><Icon path={mdiTestTube} />Test a foam</button>
        <button className="btn" style={{ marginRight: 8 }} aria-label="Add material" onClick={() => setEditing({ id: newId(), name: '', speed: 2.5, power: 33, kerf: 0.7, lag: 0, careful: null, fast: null, photo: '', note: '' })}><Icon path={mdiPlus} /><span className="hs">Add material</span></button>
      </header>
      <p className="pad mut">What a project takes over when you choose the material. Test a new foam on a piece of scrap: HeatCut then works out the settings for careful, normal and fast cuts.</p>
      <div className="scr">
        <table className="tbl cards">
          <thead><tr><th>Foam</th>{PACES.map(([pace, name]) => <th key={pace}>{name}</th>)}<th>Note</th><th /></tr></thead>
          <tbody>
            {materials?.map((m) => (
              <tr key={m.id}>
                <td><span className="row"><Photo material={m} />{m.name}</span></td>
                {PACES.map(([pace, name]) => <td className="n" key={pace} data-name={name}><Values setting={cuttingOf(m, pace)} /></td>)}
                <td className="mut">{m.note}</td>
                <td className="r">
                  <span className="row" style={{ justifyContent: 'flex-end' }}>
                    <button className="btn" onClick={() => setTesting(m)}>Test cut</button>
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
      {testing && <StartFoamTest material={testing === 'new' ? null : testing} onClose={() => setTesting(null)} />}
      {deleting && (
        <Confirm
          title={`Delete ${deleting.name}?`} text="Projects that use it keep their speed and power." action="Delete"
          onYes={() => run(() => remove(`/materials/${deleting.id}`))} onClose={() => setDeleting(null)}
        />
      )}
    </section>
  );
}

const Values = ({ setting }: { setting: Setting }) => (
  <>{setting.speed} mm/s, {setting.power} W<br /><span className="mut small">{setting.kerf > 0 ? `Gap ${setting.kerf} mm` : 'Gap not known'}{setting.lag > 0 && `, lag ${setting.lag} mm`}</span></>
);

const PHOTO_PX = 256;

/** The middle of a picture as a small square, so that the library stays small. */
async function smallPhoto(file: File): Promise<string> {
  const picture = await createImageBitmap(file).catch(() => { throw new Error('This file is not a picture that the browser can read.'); });
  const side = Math.min(picture.width, picture.height);
  const canvas = Object.assign(document.createElement('canvas'), { width: PHOTO_PX, height: PHOTO_PX });
  canvas.getContext('2d')!.drawImage(picture, (picture.width - side) / 2, (picture.height - side) / 2, side, side, 0, 0, PHOTO_PX, PHOTO_PX);
  picture.close();
  return canvas.toDataURL('image/jpeg', 0.8);
}

function Editor({ material, onClose }: { material: Material; onClose: () => void }) {
  const [draft, setDraft] = useState(material);
  const [pace, setPace] = useState<Pace>('normal');
  const file = useRef<HTMLInputElement>(null);
  const change = (changes: Partial<Material>) => setDraft((d) => ({ ...d, ...changes }));
  const setting = pace === 'normal' ? draft : draft[pace];
  const set = (changes: Partial<Setting>) =>
    setDraft((d) => (pace === 'normal' ? { ...d, ...changes } : { ...d, [pace]: { ...cuttingOf(d, pace), ...changes } }));
  const estimate = () => run(async () => {
    const { kerf, lag } = await post<{ kerf: number; lag: number }>('/kerf', { material: draft.name, speed: setting!.speed, power: setting!.power });
    set({ kerf, lag });
  });
  const save = async () => { if (await run(() => put('/materials', draft))) onClose(); };
  const takePhoto = async (picture: File) => {
    try { change({ photo: await smallPhoto(picture) }); } catch (error) { showError(error); }
  };
  const good = (s: Setting | null) => !s || (s.speed > 0 && s.power > 0 && s.kerf >= 0 && s.lag >= 0);
  return (
    <Dialog title={material.name || 'New material'} onClose={onClose}>
      <Field label="Name" maxLength={80} value={draft.name} onChange={(name) => change({ name })} />
      <div className="row">
        <Photo material={draft} large />
        {!TOUCHSCREEN && <button className="btn" onClick={() => file.current?.click()}><Icon path={mdiCamera} />{draft.photo ? 'Change photo' : 'Add a photo'}</button>}
        {draft.photo && <button className="btn txt" onClick={() => change({ photo: '' })}>Remove</button>}
        <input
          ref={file} type="file" accept="image/*" hidden aria-label="Photo of the foam"
          onChange={(e) => {
            const chosen = e.target.files?.[0];
            e.target.value = '';
            if (chosen) void takePhoto(chosen);
          }}
        />
      </div>
      <Seg label="Setting" value={pace} options={PACES} onChange={setPace} />
      {setting ? (
        <>
          <div className="g2" key={pace} style={{ gap: '14px 10px' }}>
            <NumberField label="Speed" unit="mm/s" value={setting.speed} onChange={(speed) => set({ speed })} />
            <NumberField label="Wire power" unit="W" value={setting.power} onChange={(power) => set({ power })} />
            <NumberField label="Melted gap" unit="mm" value={setting.kerf} onChange={(kerf) => set({ kerf })} />
            <NumberField label="Wire lag" unit="mm" value={setting.lag} onChange={(lag) => set({ lag })} />
          </div>
          <div className="row wrap">
            <button className="btn" disabled={!(setting.speed > 0) || !(setting.power > 0)} onClick={estimate}>Estimate gap and lag</button>
            {pace !== 'normal' && <button className="btn txt" onClick={() => change({ [pace]: null })}>Work out from normal</button>}
          </div>
        </>
      ) : (
        <div className="row">
          <span className="mut" style={{ flex: 1 }}>HeatCut works this out from the normal setting when you save.</span>
          <button className="btn" disabled={!good(draft)} onClick={() => set({})}>Enter it</button>
        </div>
      )}
      <Field label="Note" maxLength={500} value={draft.note} onChange={(note) => change({ note })} />
      <div className="row">
        <span className="sp" />
        <button className="btn txt" onClick={onClose}>Back</button>
        <button className="btn pri" disabled={!draft.name.trim() || !good(draft) || !good(draft.careful) || !good(draft.fast)} onClick={save}><NeedsPin />Save</button>
      </div>
    </Dialog>
  );
}
