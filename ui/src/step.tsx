// Opening STEP files and drawings.
import { useEffect, useState } from 'react';
import { mdiFileUploadOutline, mdiPlus } from '@mdi/js';
import type { Block, BlockPart, FoamSize, Job, JobSpec, Mesh, StepFile } from './api';
import { CORNER_BOW, LESS_IF_THIN, get, newId, post, put } from './api';
import { askForBodies } from './Bodies';
import { pickFiles } from './files';
import { Dialog, Icon, sketch } from './parts';
import { arrange, readDrawing } from './BlockParts';
import { cuttingOf } from './paces';
import { go, showError, useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';

const up = (value: number, step: number) => Number((Math.ceil(value / step - 1e-9) * step).toFixed(3));

/** A block with a little more foam than needed, in sizes that are easy to cut. */
export const roomy = (smallest: Block, x: number, foam?: FoamSize | null): Block => ({
  // The smallest block already lies against pins, if the table has any.
  x: useStore.getState().info?.params['table.pin_spacing']?.value ? smallest.x : x,
  length: up(smallest.length, 10), width: up(smallest.width - 1e-3, 0.1),
  height: foam && foam.height >= smallest.height ? foam.height : up(smallest.height, 10),
});

/** Plenty of foam, to find out how much a flat shape needs. The width is a usual thickness for letters. */
export const FLAT_ROOM: Block = { x: 300, length: 1500, height: 400, width: 100 };

/** Shows the file in Prepare while the rest is worked out, if it becomes a project of its own. */
const showIncoming = (model: Mesh[]) => useStore.setState(({ incoming }) => (incoming && !incoming.project ? { incoming: { ...incoming, model } } : {}));

/** Uploads a STEP file. If it holds several bodies, the user says which ones to cut. */
async function uploadStep(file: File): Promise<Omit<Read, 'ignored'>[]> {
  const { file: name, bodies } = await post<{ file: string; bodies: Mesh[] }>('/files', file);
  showIncoming(bodies);
  useStore.setState(({ opening }) => ({ opening: opening.replace('Reading', 'Checking') }));
  const content = await get<StepFile>(`/files/${name}`);
  const chosen = content.bodies.length > 1 ? await askForBodies(file.name, content.bodies) : [0];
  if (chosen.length) showIncoming(chosen.map((i) => content.bodies[i]!.mesh));
  return chosen.map((body) => {
    const { directions: [best], size } = content.bodies[body]!;
    return {
      part: {
        name: file.name.slice(0, 200), panel: 0, placement: AT_CENTRE,
        shape: { kind: 'step', file: content.file, body, wire_axis: null, roll: 0, swap_ends: false, silhouette: false },
      },
      size: best?.size ?? size,
      pieces: best?.panels.length ?? 1,
      problem: best?.cuttable ? '' : `A straight wire cannot cut this part. ${best?.reason ?? ''}`.trim(),
    };
  });
}

/** The page that is shown until the new project is there. */
const OPENING = 'prepare/opening';

export const ENDINGS = '.step,.stp,.dxf,.svg';
const AT_CENTRE = { x: 0, z: 0 };

interface Read {
  part: BlockPart;
  size: [number, number, number];
  problem: string; // why it cannot be cut like this
  pieces: number; // it has to be cut in this many
  ignored: string; // what was left out of a drawing
}

/** The parts in a file. */
async function readFile(file: File): Promise<Read[]> {
  if (/\.(dxf|svg)$/i.test(file.name)) {
    const { shape, size, ignored } = await readDrawing(file);
    const part = { name: file.name.slice(0, 200), panel: 0, placement: AT_CENTRE, shape };
    return [{ part, size: [size[0], FLAT_ROOM.width, size[1]], problem: '', pieces: 1, ignored }];
  }
  if (!/\.(step|stp)$/i.test(file.name)) throw new Error('Only STEP files (.step or .stp) and drawings (.dxf or .svg) can be opened.');
  return (await uploadStep(file)).map((read) => ({ ...read, ignored: '' }));
}

/** Reads files one after the other. What cannot be used is shown to the user, and the others go on.
 *
 * With `alone`, Prepare tells what the part needs, and lists its pieces.
 */
async function readFiles(files: File[], alone = false): Promise<Read[]> {
  const read: Read[] = [];
  const problems: { name: string; text: string }[] = [];
  for (const [i, file] of files.entries()) {
    useStore.setState({ opening: files.length > 1 ? `Reading ${i + 1} of ${files.length}…` : 'Reading the file…' });
    const tell = (text: string) => problems.push({ name: file.name, text });
    try {
      const all = await readFile(file);
      for (const found of all) {
        const shown = alone && all.length === 1;
        const which = all.length > 1 && found.part.shape.kind === 'step' ? `Body ${found.part.shape.body + 1}: ` : '';
        if (found.ignored) tell(`Left out of the drawing: ${found.ignored}.`);
        if (found.problem && !shown) tell(which + found.problem);
        else read.push(found);
        if (found.pieces > 1 && !shown) {
          tell(`${which}This part has to be cut in ${found.pieces} pieces, and only the first is in the block. For the others, copy the part and choose another piece for the copy.`);
        }
      }
    } catch (error) {
      tell(error instanceof Error ? error.message : String(error));
    }
  }
  if (files.length > 1 || problems.length > 1) useStore.setState({ problems });
  else if (problems.length) showError(problems.at(-1)!.text);
  return read;
}

/** Runs one job with files at a time, and shows its error, if any. */
async function whileOpening(work: () => Promise<void>): Promise<void> {
  if (useStore.getState().opening) {
    showError('Other files are still being opened. Try again when they are done.');
    return;
  }
  useStore.setState({ opening: 'Reading…' });
  try {
    await work();
  } catch (error) {
    showError(error);
  } finally {
    useStore.setState({ opening: '' });
  }
}

/** Reads files for the block of the project that is open. `use` gets the parts, unless there are none. */
export const readParts = (files: File[], use: (parts: BlockPart[]) => Promise<void>) => whileOpening(async () => {
  const parts = (await readFiles(files)).map((read) => read.part);
  if (!parts.length) return;
  useStore.setState({ opening: 'Arranging the parts…' });
  await use(parts);
});

/** Makes a project with these parts in one block, and opens it. */
async function createWith(parts: BlockPart[], room: (base: Omit<JobSpec, 'block'>) => Promise<{ block: Block; job: Job | null }>): Promise<void> {
  const material = useStore.getState().library?.materials[0];
  const { name, ...first } = parts[0]!;
  const base = {
    name: name.replace(/\.[^.]*$/, '').slice(0, 80) || 'Part',
    ...first,
    cutting: { ...cuttingOf(material), less_power_if_thin: LESS_IF_THIN }, corner_bow: CORNER_BOW,
  } satisfies Omit<JobSpec, 'block'>;
  const project = { id: newId(), material: material?.id ?? null, unfinished: true };
  if (parts.length === 1) {
    const { block, job } = await room(base);
    await put('/projects', { ...project, spec: { ...base, block }, source: name, sketch: job ? sketch(job) : [] });
  } else {
    useStore.setState({ opening: 'Arranging the parts…' });
    // Flat shapes have no width of their own, so the block needs one if there is nothing else.
    const flat = parts.every((part) => part.shape.kind !== 'step' && part.shape.kind !== 'wing_panel');
    const { spec, source, waiting } = await arrange({ ...base, block: flat ? FLAT_ROOM : null }, parts, { leave_out: true });
    const job = await post<Job>('/job/preview', spec).catch(() => null);
    await put('/projects', { ...project, spec, source, waiting, sketch: job ? sketch(job) : [] });
  }
  const { incoming } = useStore.getState();
  if (incoming && !incoming.project) useStore.setState({ incoming: { ...incoming, project: project.id } });
  // The page that waited for this project must not stay in the history.
  if (useStore.getState().page === OPENING) location.replace(`#/prepare/${project.id}`);
  else go(`prepare/${project.id}`);
}

/** The block for a single part. Without `size` the shape must have a width of its own. */
const roomFor = (size?: Read['size']) => async (base: Omit<JobSpec, 'block'>) => {
  const flat = base.shape.kind !== 'step' && base.shape.kind !== 'wing_panel';
  // Without an answer the part cannot be cut like this. Prepare then shows why and what can be changed.
  const job = await post<Job>('/job/preview', { ...base, block: flat ? FLAT_ROOM : null }).catch(() => null);
  const [length, width, height] = size ?? [FLAT_ROOM.length, FLAT_ROOM.width, FLAT_ROOM.height];
  return { job, block: roomy(job?.smallest_block ?? { x: 0, length: length + 16, width, height: height + 16 }, 300) };
};

/** Makes a project of STEP files and drawings and opens it. Several files share one block. */
const openAsProject = (files: File[]) => whileOpening(async () => {
  const incoming = { name: files.length > 1 ? `${files.length} files` : files[0]!.name, model: null, project: null };
  useStore.setState({ incoming });
  go(OPENING);
  try {
    // A single part that cannot be cut is opened too, because Prepare has settings that may help.
    const read = await readFiles(files, files.length === 1);
    if (!read.length) return;
    if (read.length > 1) useStore.setState({ incoming }); // the parts are not where they will be in the block
    useStore.setState({ opening: 'Working out the cut…' });
    await createWith(read.map((r) => r.part), roomFor(read[0]!.size));
  } finally {
    if (!useStore.getState().incoming?.project) {
      // Nothing was opened, so back to where the user was.
      useStore.setState({ incoming: null });
      if (useStore.getState().page === OPENING) history.back();
    }
  }
});

/** For parts that are already in another project. */
export const moveToNewProject = (parts: BlockPart[], done: () => Promise<void>) => whileOpening(async () => {
  await createWith(parts.map((part) => ({ ...part, placement: AT_CENTRE })), roomFor());
  await done();
});

/** From the button at the top, which does not say where the files go. */
function openFiles(files: File[]): void {
  const { adding } = useStore.getState();
  if (adding && !adding.locked) useStore.setState({ asking: files });
  else void openAsProject(files);
}

function dropFiles(files: File[]): void {
  const { adding } = useStore.getState();
  if (!adding) void openAsProject(files);
  else if (adding.locked) showError('This project has edited G-code, so parts cannot be added. Discard the edits first, or use “Open file”.');
  else adding.add(files);
}

export function OpenButton({ className = 'btn pri' }: { className?: string }) {
  const opening = useStore((s) => s.opening);
  return (
    <button className={className} disabled={!!opening} title="Open one or more STEP files or drawings" onClick={() => pickFiles(ENDINGS, openFiles)}>
      <Icon path={mdiFileUploadOutline} />{opening ? 'Opening…' : 'Open file'}
    </button>
  );
}

/** For pages that have nothing else to show yet. Files can be dropped anywhere; this is where one would try it. */
export function OpenArea() {
  const opening = useStore((s) => s.opening);
  return (
    <button className="dropbox" disabled={!!opening} onClick={() => pickFiles(ENDINGS, openFiles)}>
      <Icon path={mdiFileUploadOutline} />
      <b>{opening || (TOUCHSCREEN || matchMedia('(pointer: coarse)').matches ? 'Tap to choose files' : 'Drop files here, or click to choose them')}</b>
      <span className="mut">STEP files (.step, .stp) and drawings (.dxf, .svg). Several files go into one block.</span>
    </button>
  );
}

/** Questions and problems about files. Belongs once on the page. */
export function FileDialogs() {
  const { asking, problems } = useStore();
  if (asking) {
    const close = () => useStore.setState({ asking: null });
    const several = asking.length > 1;
    return (
      <Dialog title={several ? `Open ${asking.length} files` : 'Open file'} onClose={close}>
        <p style={{ overflowWrap: 'anywhere' }}>
          {asking.slice(0, 5).map((file) => file.name).join(', ')}{asking.length > 5 && ` and ${asking.length - 5} more`}
        </p>
        <button className="btn pri" onClick={() => { close(); useStore.getState().adding?.add(asking); }}><Icon path={mdiPlus} />Add to this block</button>
        <button className="btn" onClick={() => { close(); void openAsProject(asking); }}><Icon path={mdiFileUploadOutline} />New project</button>
      </Dialog>
    );
  }
  if (problems.length) {
    const close = () => useStore.setState({ problems: [] });
    return (
      <Dialog title="Not everything could be opened" onClose={close}>
        <div className="files">
          {problems.map(({ name, text }, i) => (
            <div className="li" key={i}><span style={{ minWidth: 0, overflowWrap: 'anywhere' }}><b>{name}</b><br /><span className="mut">{text}</span></span></div>
          ))}
        </div>
        <div className="row"><span className="sp" /><button className="btn pri" onClick={close}>OK</button></div>
      </Dialog>
    );
  }
  return null;
}

/** Takes files that are dropped anywhere on the window. */
export function DropZone() {
  const [over, setOver] = useState(false);
  const adding = useStore((s) => s.adding);
  useEffect(() => {
    const hasFiles = (e: DragEvent) => !!e.dataTransfer?.types.includes('Files');
    // An open dialog waits for something else.
    const free = () => !document.querySelector('dialog[open]');
    const move = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault(); // otherwise the browser would open the file instead of HeatCut
      if (!free()) e.dataTransfer!.dropEffect = 'none';
      setOver(free());
    };
    const leave = (e: DragEvent) => { if (!e.relatedTarget) setOver(false); };
    const drop = (e: DragEvent) => {
      setOver(false);
      if (!hasFiles(e)) return;
      e.preventDefault();
      const files = [...e.dataTransfer!.files];
      if (files.length && free()) dropFiles(files);
    };
    window.addEventListener('dragover', move);
    window.addEventListener('dragleave', leave);
    window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragover', move);
      window.removeEventListener('dragleave', leave);
      window.removeEventListener('drop', drop);
    };
  }, []);
  if (!over) return null;
  return (
    <div className="drop"><span>
      <Icon path={mdiFileUploadOutline} />
      {!adding ? 'Drop files to open them as a new project' : adding.locked ? 'Parts cannot be added to edited G-code' : 'Drop files to add them to this block'}
    </span></div>
  );
}
