import { useState } from 'react';
import { mdiAirplane, mdiDelete, mdiFileMultipleOutline, mdiFormatText, mdiMagnify, mdiShapeOutline } from '@mdi/js';
import type { Block, Cutting, Job, JobSpec, Library, Material, Project, Shape } from './api';
import { CORNER_BOW, LESS_IF_THIN, newId, post, put, remove } from './api';
import { Confirm, Icon, Thumbnail, day, describeAll } from './parts';
import { FLAT_ROOM, OpenButton, roomy } from './step';
import { go, run, useStore } from './store';

export type SimpleKind = Exclude<Shape['kind'], 'step' | 'outline'>;

export const DEFAULT_SHAPES: { [K in SimpleKind]: Extract<Shape, { kind: K }> } = {
  wing_panel: {
    kind: 'wing_panel', left_airfoil: { kind: 'naca', code: '2412' }, right_airfoil: null,
    left_chord: 250, right_chord: 180, span: 600, sweep: 30, twist: 0,
  },
  rectangle: { kind: 'rectangle', length: 200, height: 40 },
  circle: { kind: 'circle', diameter: 60 },
  text: { kind: 'text', text: 'HeatCut', font: 'roboto', height: 80, spacing: 3 },
};

/** Speed, power and melted gap of a material, or of the reference cut. */
export const cuttingOf = (material: Material | undefined): Cutting =>
  ({ speed: material?.speed ?? 2.5, power: material?.power ?? 33, kerf: material?.kerf ?? 0 });

export async function create(library: Library, shape: Shape, name: string, material = library.materials[0], block?: Block): Promise<void> {
  const spec: JobSpec = {
    name, shape, panel: 0, block: block ?? { x: 300, length: 350, height: 80, width: 600 }, placement: { x: 0, z: 0 },
    cutting: { ...cuttingOf(material), less_power_if_thin: LESS_IF_THIN }, corner_bow: CORNER_BOW,
  };
  const id = newId();
  if (await run(() => put('/projects', { id, spec, material: material?.id ?? null }))) go(`prepare/${id}`);
}

/** Letters get a thinner block than a wing, just large enough for them. */
async function createText(library: Library): Promise<void> {
  const shape = DEFAULT_SHAPES.text;
  const spec = { name: 'Text', shape, panel: 0, block: FLAT_ROOM, placement: { x: 0, z: 0 }, cutting: cuttingOf(library.materials[0]), corner_bow: CORNER_BOW } satisfies JobSpec;
  await run(async () => create(library, shape, 'New text', undefined, roomy((await post<Job>('/job/preview', spec)).smallest_block, 300)));
}

export function NewButtons() {
  const library = useStore((s) => s.library);
  return (
    <>
      <button className="btn" aria-label="New wing" title="New wing" disabled={!library} onClick={() => create(library!, DEFAULT_SHAPES.wing_panel, 'New wing')}><Icon path={mdiAirplane} /><span className="hs">New wing</span></button>
      <button className="btn" aria-label="New text" title="New text" disabled={!library} onClick={() => createText(library!)}><Icon path={mdiFormatText} /><span className="hs">New text</span></button>
      <button className="btn" aria-label="New shape" title="New shape" disabled={!library} onClick={() => create(library!, DEFAULT_SHAPES.rectangle, 'New shape')}><Icon path={mdiShapeOutline} /><span className="hs">New shape</span></button>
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
      <header className="ph"><Icon path={mdiFileMultipleOutline} className="hs" /><h2>Projects</h2><span className="sp" /><NewButtons /><span style={{ marginRight: 4 }}><OpenButton /></span></header>
      <div className="pad">
        <label className="fd" style={{ margin: 0, maxWidth: 360 }}>
          <input placeholder="Search" aria-label="Search projects" value={search} onChange={(e) => setSearch(e.target.value)} />
          <span style={{ position: 'static', paddingRight: 10 }}><Icon path={mdiMagnify} /></span>
        </label>
      </div>
      <div className="scr">
        <table className="tbl">
          <thead><tr><th /><th>Name</th><th className="wide">Made from</th><th className="wide">Foam</th><th>Changed</th><th className="wide">Last cut</th><th /></tr></thead>
          <tbody>
            {projects.map((p) => {
              const last = library!.cuts.filter((cut) => cut.project === p.id).at(-1);
              return (
                <tr key={p.id} className="open" onClick={() => go(`prepare/${p.id}`)}>
                  <td style={{ width: 88 }}><Thumbnail points={p.sketch} /></td>
                  <td><a href={`#/prepare/${p.id}`}>{p.spec.name}</a></td>
                  <td className="mut wide">{describeAll(p.spec, p.source)}{p.spec.gcode ? ', edited G-code' : ''}</td>
                  <td className="wide">{library!.materials.find((m) => m.id === p.material)?.name ?? '–'}</td>
                  <td className="mut n">{day(p.changed)}</td>
                  <td className="mut n wide">{last ? day(last.started) : 'Never'}</td>
                  <td className="r">
                      <button className="ib" aria-label={`Delete ${p.spec.name}`} onClick={(e) => { e.stopPropagation(); setDeleting(p); }}><Icon path={mdiDelete} /></button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {library && !projects.length && <p className="pad mut">{search ? 'No project has this name.' : 'No projects yet. Open a STEP file or a drawing, or start with a wing, a text or a simple shape.'}</p>}
      {deleting && (
        <Confirm
          title={`Delete ${deleting.spec.name}?`} text="The project cannot be brought back. Its cuts stay in the history." action="Delete"
          onYes={() => run(() => remove(`/projects/${deleting.id}`))} onClose={() => setDeleting(null)}
        />
      )}
    </section>
  );
}
