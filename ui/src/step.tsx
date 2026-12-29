// Opening STEP files and drawings.
import { useRef } from 'react';
import { mdiFileUploadOutline } from '@mdi/js';
import type { Block, FoamSize, Job, JobSpec, Shape, StepFile, StepShape } from './api';
import { CORNER_BOW, LESS_IF_THIN, newId, post, put } from './api';
import { Icon, sketch } from './parts';
import { readDrawing } from './BlockParts';
import { go, showError, useStore } from './store';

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

/** Uploads a STEP file and chooses the first body that can be cut. */
export async function uploadStep(file: File): Promise<{ shape: StepShape; size: [number, number, number] }> {
  const content = await post<StepFile>('/files', file);
  const body = Math.max(0, content.bodies.findIndex((b) => b.directions.some((d) => d.cuttable)));
  return {
    shape: { kind: 'step', file: content.file, body, wire_axis: null, roll: 0, swap_ends: false, silhouette: false },
    size: content.bodies[body]!.directions[0]?.size ?? content.bodies[body]!.size,
  };
}

/** Reads a STEP file or a drawing, makes a project of it and opens it. */
export async function openFile(file: File): Promise<void> {
  if (useStore.getState().opening) return;
  const flat = /\.(dxf|svg)$/i.test(file.name);
  if (!flat && !/\.(step|stp)$/i.test(file.name)) {
    showError('Only STEP files (.step or .stp) and drawings (.dxf or .svg) can be opened.');
    return;
  }
  useStore.setState({ opening: true });
  try {
    const { shape, size: [length, width, height] }: { shape: Shape; size: [number, number, number] } = flat
      ? await readDrawing(file).then((d) => ({ shape: d.shape, size: [d.size[0], FLAT_ROOM.width, d.size[1]] }))
      : await uploadStep(file);
    const material = useStore.getState().library?.materials[0];
    const base = {
      name: file.name.replace(/\.[^.]*$/, '').slice(0, 80) || 'Part',
      shape,
      panel: 0, placement: { x: 0, z: 0 },
      cutting: { speed: material?.speed ?? 2.5, power: material?.power ?? 33, kerf: material?.kerf ?? 0, less_power_if_thin: LESS_IF_THIN }, corner_bow: CORNER_BOW,
    } satisfies Omit<JobSpec, 'block'>;
    // Without an answer the part cannot be cut like this. Prepare then shows why and what can be changed.
    const job = await post<Job>('/job/preview', { ...base, block: flat ? FLAT_ROOM : null }).catch(() => null);
    const block = roomy(job?.smallest_block ?? { x: 0, length: length + 16, width, height: height + 16 }, 300);
    const id = newId();
    await put('/projects', {
      id, spec: { ...base, block }, material: material?.id ?? null, source: file.name.slice(0, 200), sketch: job ? sketch(job) : [],
    });
    go(`prepare/${id}`);
  } catch (error) {
    showError(error);
  } finally {
    useStore.setState({ opening: false });
  }
}

export function OpenButton({ className = 'btn pri' }: { className?: string }) {
  const input = useRef<HTMLInputElement>(null);
  const opening = useStore((s) => s.opening);
  return (
    <>
      <button className={className} disabled={opening} onClick={() => input.current?.click()}>
        <Icon path={mdiFileUploadOutline} />{opening ? 'Reading the file…' : 'Open file'}
      </button>
      <input
        ref={input} type="file" accept=".step,.stp,.dxf,.svg" hidden aria-label="STEP file or drawing"
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = '';
          if (file) void openFile(file);
        }}
      />
    </>
  );
}
