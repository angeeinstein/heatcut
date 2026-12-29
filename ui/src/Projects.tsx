import { useState } from 'react';
import { mdiAirplane, mdiDelete, mdiFileMultipleOutline, mdiMagnify, mdiShapeOutline } from '@mdi/js';
import type { JobSpec, Library, Project, Shape } from './api';
import { newId, put, remove } from './api';
import { Confirm, Icon, Thumbnail, day, describe } from './parts';
import { go, run, useStore } from './store';

export const DEFAULT_SHAPES: { [K in Shape['kind']]: Extract<Shape, { kind: K }> } = {
  wing: { kind: 'wing', airfoil: '2412', left_chord: 250, right_chord: 180, sweep: 30 },
  rectangle: { kind: 'rectangle', length: 200, height: 40 },
  circle: { kind: 'circle', diameter: 60 },
};

export async function create(library: Library, shape: Shape, name: string): Promise<void> {
  const material = library.materials[0];
  const spec: JobSpec = {
    name, shape, block: { x: 300, length: 350, height: 80, width: 600 },
    speed: material?.speed ?? 2.5, power: material?.power ?? 33, // the reference cut
  };
  const id = newId();
  if (await run(() => put('/projects', { id, spec, material: material?.id ?? null }))) go(`prepare/${id}`);
}

export function NewButtons() {
  const library = useStore((s) => s.library);
  return (
    <>
      <button className="btn" disabled={!library} onClick={() => create(library!, DEFAULT_SHAPES.wing, 'New wing')}><Icon path={mdiAirplane} />New wing</button>
      <button className="btn" disabled={!library} onClick={() => create(library!, DEFAULT_SHAPES.rectangle, 'New shape')}><Icon path={mdiShapeOutline} />New shape</button>
    </>
  );
}

export function Projects() {
  const library = useStore((s) => s.library);
  const [search, setSearch] = useState('');
  const [deleting, setDeleting] = useState<Project | null>(null);
  const projects = [...(library?.projects ?? [])]
    .filter((p) => p.spec.name.toLowerCase().includes(search.trim().toLowerCase()))
    .sort((a, b) => b.changed - a.changed);
  return (
    <section className="panel" aria-label="Projects">
      <header className="ph"><Icon path={mdiFileMultipleOutline} /><h2>Projects</h2><span className="sp" /><NewButtons /></header>
      <div className="pad">
        <label className="fd" style={{ margin: 0, maxWidth: 360 }}>
          <input placeholder="Search" aria-label="Search projects" value={search} onChange={(e) => setSearch(e.target.value)} />
          <span style={{ position: 'static', paddingRight: 10 }}><Icon path={mdiMagnify} /></span>
        </label>
      </div>
      <div className="scr">
        <table className="tbl">
          <thead><tr><th /><th>Name</th><th>Shape</th><th>Foam</th><th>Changed</th><th>Last cut</th><th /></tr></thead>
          <tbody>
            {projects.map((p) => {
              const last = library!.cuts.filter((cut) => cut.project === p.id).at(-1);
              return (
                <tr key={p.id}>
                  <td style={{ width: 88 }}><Thumbnail shape={p.spec.shape} /></td>
                  <td>{p.spec.name}</td>
                  <td className="mut">{describe(p.spec.shape)}</td>
                  <td>{library!.materials.find((m) => m.id === p.material)?.name ?? '–'}</td>
                  <td className="mut n">{day(p.changed)}</td>
                  <td className="mut n">{last ? day(last.started) : 'Never'}</td>
                  <td className="r">
                    <span className="row" style={{ justifyContent: 'flex-end' }}>
                      <button className="btn" onClick={() => go(`prepare/${p.id}`)}>Open</button>
                      <button className="ib" aria-label={`Delete ${p.spec.name}`} onClick={() => setDeleting(p)}><Icon path={mdiDelete} /></button>
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {library && !projects.length && <p className="pad mut">{search ? 'No project has this name.' : 'No projects yet. Start with a wing or a simple shape.'}</p>}
      {deleting && (
        <Confirm
          title={`Delete ${deleting.spec.name}?`} text="The project cannot be brought back. Its cuts stay in the history." action="Delete"
          onYes={() => run(() => remove(`/projects/${deleting.id}`))} onClose={() => setDeleting(null)}
        />
      )}
    </section>
  );
}
