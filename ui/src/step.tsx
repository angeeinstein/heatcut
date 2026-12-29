// Opening STEP files.
import { useRef } from 'react';
import { mdiFileUploadOutline } from '@mdi/js';
import type { Block, FoamSize, Job, JobSpec, StepFile } from './api';
import { CORNER_BOW, newId, post, put } from './api';
import { Icon, sketch } from './parts';
import { go, showError, useStore } from './store';

const up = (value: number, step: number) => Number((Math.ceil(value / step - 1e-9) * step).toFixed(3));

/** A block with a little more foam than needed, in sizes that are easy to cut. */
export const roomy = (smallest: Block, x: number, foam?: FoamSize | null): Block => ({
  // The smallest block already lies against pins, if the table has any.
  x: useStore.getState().info?.params['table.pin_spacing']?.value ? smallest.x : x,
  length: up(smallest.length, 10), width: up(smallest.width - 1e-3, 0.1),
  height: foam && foam.height >= smallest.height ? foam.height : up(smallest.height, 10),
});

/** Uploads a STEP file, makes a project of it and opens it. */
export async function openStep(file: File): Promise<void> {
  if (useStore.getState().opening) return;
  if (!/\.(step|stp)$/i.test(file.name)) {
    showError('Only STEP files (.step or .stp) can be opened.');
    return;
  }
  useStore.setState({ opening: true });
  try {
    const content = await post<StepFile>('/files', file);
    const best = Math.max(0, content.bodies.findIndex((b) => b.directions.some((d) => d.cuttable)));
    const material = useStore.getState().library?.materials[0];
    const base = {
      name: file.name.replace(/\.[^.]*$/, '').slice(0, 80) || 'Part',
      shape: { kind: 'step', file: content.file, body: best, wire_axis: null, roll: 0, swap_ends: false, silhouette: false },
      panel: 0, placement: { x: 0, z: 0 },
      cutting: { speed: material?.speed ?? 2.5, power: material?.power ?? 33, kerf: material?.kerf ?? 0 }, corner_bow: CORNER_BOW,
    } satisfies Omit<JobSpec, 'block'>;
    // Without an answer the part cannot be cut like this. Prepare then shows why and what can be changed.
    const job = await post<Job>('/job/preview', { ...base, block: null }).catch(() => null);
    const [length, width, height] = content.bodies[best]!.directions[0]?.size ?? content.bodies[best]!.size;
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
        <Icon path={mdiFileUploadOutline} />{opening ? 'Reading the file…' : 'Open STEP file'}
      </button>
      <input
        ref={input} type="file" accept=".step,.stp" hidden aria-label="STEP file"
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = '';
          if (file) void openStep(file);
        }}
      />
    </>
  );
}
