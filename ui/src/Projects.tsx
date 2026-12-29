import { useState } from 'react';
import { mdiAirplane, mdiDelete, mdiFileMultipleOutline, mdiMagnify, mdiShapeOutline } from '@mdi/js';
import type { Block, Cutting, JobSpec, Library, Material, Project, Shape } from './api';
import { newId, put, remove } from './api';
import { Confirm, Icon, Thumbnail, day, describe } from './parts';
import { OpenButton } from './step';
import { go, run, useStore } from './store';

export type SimpleKind = Exclude<Shape['kind'], 'step'>;

export const DEFAULT_SHAPES: { [K in SimpleKind]: Extract<Shape, { kind: K }> } = {
  wing_panel: {
    kind: 'wing_panel', left_airfoil: { kind: 'naca', code: '2412' }, right_airfoil: null,
    left_chord: 250, right_chord: 180, span: 600, sweep: 30, twist: 0,
  },
  rectangle: { kind: 'rectangle', length: 200, height: 40 },
  circle: { kind: 'circle', diameter: 60 },
};

/** Speed, power and melted gap of a material, or of the reference cut. */
export const cuttingOf = (material: Material | undefined): Cutting =>
  ({ speed: material?.speed ?? 2.5, power: material?.power ?? 33, kerf: material?.kerf ?? 0 });

export async function create(library: Library, shape: Shape, name: string, material = library.materials[0], block?: Block): Promise<void> {
  const spec: JobSpec = {
    name, shape, panel: 0, block: block ?? { x: 300, length: 350, height: 80, width: 600 }, placement: { x: 0, z: 0 },
    cutting: cuttingOf(material),
  };
  const id = newId();
  if (await run(() => put('/projects', { id, spec, material: material?.id ?? null }))) go(`prepare/${id}`);
}

export function NewButtons() {
  const library = useStore((s) => s.library);
  return (
    <>
      <button className="btn hs" disabled={!library} onClick={() => create(library!, DEFAULT_SHAPES.wing_panel, 'New wing')}><Icon path={mdiAirplane} />New wing</button>
      <button className="btn hs" disabled={!library} onClick={() => create(library!, DEFAULT_SHAPES.rectangle, 'New shape')}><Icon path={mdiShapeOutline} />New shape</button>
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
      <header className="ph"><Icon path={mdiFileMultipleOutline} /><h2>Projects</h2><span className="sp" /><NewButtons /><span style={{ marginRight: 4 }}><OpenButton /></span></header>
      <div className="pad">
        <label className="fd" style={{ margin: 0, maxWidth: 360 }}>
          <input placeholder="Search" aria-label="Search projects" value={search} onChange={(e) => setSearch(e.target.value)} />
          <span style={{ position: 'static', paddingRight: 10 }}><Icon path={mdiMagnify} /></span>
        </label>
      </div>
      <div className="scr">
        <table className="tbl">
          <thead><tr><th /><th>Name</th><th>Made from</th><th>Foam</th><th>Changed</th><th>Last cut</th><th /></tr></thead>
          <tbody>
            {projects.map((p) => {
              const last = library!.cuts.filter((cut) => cut.project === p.id).at(-1);
              return (
                <tr key={p.id}>
                  <td style={{ width: 88 }}><Thumbnail points={p.sketch} /></td>
                  <td>{p.spec.name}</td>
                  <td className="mut">{describe(p.spec.shape, p.source)}</td>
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
      {library && !projects.length && <p className="pad mut">{search ? 'No project has this name.' : 'No projects yet. Open a STEP file, or start with a wing or a simple shape.'}</p>}
      {deleting && (
        <Confirm
          title={`Delete ${deleting.spec.name}?`} text="The project cannot be brought back. Its cuts stay in the history." action="Delete"
          onYes={() => run(() => remove(`/projects/${deleting.id}`))} onClose={() => setDeleting(null)}
        />
      )}
    </section>
  );
}
