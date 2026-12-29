// The parts that are cut from one block: the list, new ones, and arranging them.
import { useRef, useState } from 'react';
import {
  mdiAirplane, mdiContentCopy, mdiCubeOutline, mdiDelete, mdiFlipHorizontal, mdiFormatText, mdiPlus, mdiShapeOutline, mdiViewGridOutline,
  mdiVectorPolyline,
} from '@mdi/js';
import type { BlockPart, Drawing, JobSpec, Placement } from './api';
import { partsOf, post } from './api';
import { Dialog, Fold, Icon, NumberField, describe } from './parts';
import { DEFAULT_SHAPES, type SimpleKind } from './Projects';
import { uploadStep } from './step';
import { showError } from './store';

const AT_CENTRE: Placement = { x: 0, z: 0 };

/** Has the server find places. Without `parts` all may move; an empty list only fits the block. */
export function arrange(spec: JobSpec, how: { parts?: number[]; keep_height?: boolean; may_turn?: boolean; spacing?: number }): Promise<JobSpec> {
  const { gcode: _, ...request } = spec;
  return post<JobSpec>('/job/arrange', { request, ...how });
}

/** Asks for a DXF or SVG drawing's outlines, and tells what was left out. */
export async function readDrawing(file: File): Promise<Drawing> {
  const drawing = await post<Drawing>(`/drawing?name=${encodeURIComponent(file.name.slice(-200))}`, file);
  if (drawing.ignored) showError(`Left out of the drawing: ${drawing.ignored}.`);
  return drawing;
}

export function PartsPanel({ spec, source, active, busy, onActive, onWork, onRemove }: {
  spec: JobSpec;
  source: string; // file name of the first part
  active: number;
  busy: boolean;
  onActive: (part: number) => void;
  onWork: (work: () => Promise<JobSpec>, active?: number) => void; // runs it and takes over the result
  onRemove: (part: number) => void;
}) {
  const [adding, setAdding] = useState(false);
  const [keepHeight, setKeepHeight] = useState(false);
  const [mayTurn, setMayTurn] = useState(true);
  const [spacing, setSpacing] = useState(5);
  const parts = partsOf(spec, source);
  const add = (part: BlockPart) => onWork(
    () => arrange({ ...spec, cut: 'shape', others: [...(spec.others ?? []), part] }, { parts: [parts.length], may_turn: false, spacing: 5 }), parts.length,
  );
  const copy = () => parts[active]!;
  const mirrored = (): BlockPart => {
    const part = copy();
    const { placement } = part;
    // The mirror image with its nose the same way: the other half of a wing.
    return { ...part, placement: { ...placement, mirror: !placement.mirror, flip: !placement.flip, turn: -(placement.turn ?? 0) } };
  };
  return (
    <section className="panel" aria-label="Parts in this block">
      <header className="ph">
        <Icon path={mdiViewGridOutline} /><h2>Parts</h2><span className="sp" />
        <button className="btn" disabled={busy} onClick={() => setAdding(true)}><Icon path={mdiPlus} />Add</button>
      </header>
      <div style={{ marginTop: -1, maxHeight: 320, overflow: 'auto' }}>
        {parts.map((part, i) => (
          <div className="row" key={i} style={{ gap: 0 }}>
            <button className="li" style={{ flex: 1, minWidth: 0 }} aria-pressed={i === active} onClick={() => onActive(i)}>
              <span className="mut n">{i + 1}</span><span className="name">{describe(part.shape, part.name)}</span>
            </button>
            {parts.length > 1 && <button className="ib" title="Remove" aria-label={`Remove part ${i + 1}`} disabled={busy} onClick={() => onRemove(i)}><Icon path={mdiDelete} /></button>}
          </div>
        ))}
      </div>
      <div className="pad bt stack" style={{ gap: 12 }}>
        <div className="g2">
          <button className="btn" disabled={busy} onClick={() => add(copy())}><Icon path={mdiContentCopy} />Copy</button>
          <button className="btn" title="Add a mirrored copy, for example the other half of a wing" disabled={busy} onClick={() => add(mirrored())}><Icon path={mdiFlipHorizontal} />Mirror</button>
        </div>
        {parts.length > 1 && (
          <>
            <button className="btn" disabled={busy || Number.isNaN(spacing)} onClick={() => onWork(() => arrange(spec, { keep_height: keepHeight, may_turn: mayTurn, spacing }))}>
              <Icon path={mdiViewGridOutline} />{busy ? 'Arranging…' : 'Arrange to save foam'}
            </button>
          </>
        )}
      </div>
      {parts.length > 1 && (
        <Fold id="arrange" title="How to arrange">
          <div className="pad stack" style={{ gap: 12 }}>
            <label className="row" style={{ cursor: 'pointer' }}><input type="checkbox" checked={mayTurn} onChange={(e) => setMayTurn(e.target.checked)} />Parts may be turned</label>
            <label className="row" style={{ cursor: 'pointer' }}><input type="checkbox" checked={keepHeight} onChange={(e) => setKeepHeight(e.target.checked)} />Keep the height of the block</label>
            <NumberField label="Foam between parts" unit="mm" value={spacing} onChange={setSpacing} />
          </div>
        </Fold>
      )}
      {adding && <AddDialog onAdd={add} onClose={() => setAdding(false)} />}
    </section>
  );
}

const KINDS: [SimpleKind, string, string][] = [
  ['wing_panel', 'Wing', mdiAirplane], ['text', 'Text', mdiFormatText], ['rectangle', 'Rectangle', mdiShapeOutline], ['circle', 'Circle', mdiShapeOutline],
];

function AddDialog({ onAdd, onClose }: { onAdd: (part: BlockPart) => void; onClose: () => void }) {
  const [reading, setReading] = useState(false);
  const step = useRef<HTMLInputElement>(null);
  const drawing = useRef<HTMLInputElement>(null);
  const read = async (work: () => Promise<BlockPart>) => {
    setReading(true);
    try {
      onAdd(await work());
      onClose();
    } catch (error) {
      showError(error);
      setReading(false);
    }
  };
  const file = (input: typeof step, label: string, accept: string, work: (file: File) => Promise<BlockPart>) => (
    <input
      ref={input} type="file" accept={accept} hidden aria-label={label}
      onChange={(e) => {
        const chosen = e.target.files?.[0];
        e.target.value = '';
        if (chosen) void read(() => work(chosen));
      }}
    />
  );
  return (
    <Dialog title="Add a part" onClose={onClose}>
      {reading ? <p role="status">Reading the file…</p> : (
        <div className="g2">
          <button className="btn" onClick={() => step.current?.click()}><Icon path={mdiCubeOutline} />STEP file</button>
          <button className="btn" onClick={() => drawing.current?.click()}><Icon path={mdiVectorPolyline} />Drawing</button>
          {KINDS.map(([kind, name, icon]) => (
            <button className="btn" key={kind} onClick={() => { onAdd({ name: '', shape: DEFAULT_SHAPES[kind], panel: 0, placement: AT_CENTRE }); onClose(); }}>
              <Icon path={icon} />{name}
            </button>
          ))}
        </div>
      )}
      <p className="mut small">A drawing is a DXF or SVG file with closed outlines. It is cut straight through the whole width of the block.</p>
      {file(step, 'STEP file for a part', '.step,.stp', async (chosen) => ({ name: chosen.name.slice(0, 200), shape: (await uploadStep(chosen)).shape, panel: 0, placement: AT_CENTRE }))}
      {file(drawing, 'Drawing for a part', '.dxf,.svg', async (chosen) => ({ name: chosen.name.slice(0, 200), shape: (await readDrawing(chosen)).shape, panel: 0, placement: AT_CENTRE }))}
    </Dialog>
  );
}

/** How a part lies, in a few words. With several parts, every one is moved. */
export const lies = ({ x, z, turn, flip, mirror }: Placement, single: boolean) =>
  [single && (x || z) && 'moved', turn && `turned ${turn}°`, flip && 'turned around', mirror && 'mirrored'].filter(Boolean).join(', ');

/** How the chosen part lies in the block. */
export function PlacementFields({ placement, set }: { placement: Placement; set: (changes: Partial<Placement>) => void }) {
  return (
    <>
      <div className="g2" style={{ gap: '14px 10px' }}>
        <NumberField label="Move in x" unit="mm" value={placement.x} onChange={(x) => set({ x })} />
        <NumberField label="Move in z" unit="mm" value={placement.z} onChange={(z) => set({ z })} />
      </div>
      <NumberField label="Turn around the wire" unit="°" value={placement.turn ?? 0} onChange={(turn) => set({ turn })} />
      <label className="row" style={{ cursor: 'pointer' }}><input type="checkbox" checked={!!placement.flip} onChange={(e) => set({ flip: e.target.checked })} />Turn around on the table</label>
      <label className="row" style={{ cursor: 'pointer' }}><input type="checkbox" checked={!!placement.mirror} onChange={(e) => set({ mirror: e.target.checked })} />Mirrored</label>
    </>
  );
}
