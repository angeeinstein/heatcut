// The parts that are cut from one block: the list, new ones, and arranging them.
import { useState } from 'react';
import {
  mdiAirplane, mdiContentCopy, mdiDelete, mdiFileUploadOutline, mdiFlipHorizontal, mdiFormatText, mdiPlus, mdiShapeOutline, mdiViewGridOutline,
} from '@mdi/js';
import type { Block, BlockPart, Drawing, JobSpec, Placement } from './api';
import { MAX_PARTS, partsOf, post } from './api';
import { pickFiles } from './files';
import { Dialog, Fold, Icon, NumberField, describe } from './parts';
import { DEFAULT_SHAPES, type SimpleKind } from './Projects';
import { ENDINGS } from './step';
import { useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';

const AT_CENTRE: Placement = { x: 0, z: 0 };

/** What a project holds: `source` is the file name of the first part, and `waiting` found no room. */
export interface Contents { spec: JobSpec; source: string; waiting: BlockPart[] }

/** Has the server find places for `all` parts.
 *
 * Without `parts` all may move; an empty list only fits the block. With `leave_out`, parts without room end up in `waiting`.
 */
export async function arrange(
  spec: Omit<JobSpec, 'block'> & { block: Block | null }, all: BlockPart[],
  how: { parts?: number[]; keep_height?: boolean; may_turn?: boolean; spacing?: number; leave_out?: boolean },
): Promise<Contents> {
  const { gcode: _, ...rest } = spec;
  const parts = how.leave_out ? all.slice(0, MAX_PARTS) : all;
  const { name: _name, ...first } = parts[0]!;
  const { request, left_out } = await post<{ request: JobSpec; left_out: number[] }>('/job/arrange', {
    request: { ...rest, ...first, others: parts.slice(1) }, ...how, parts: how.parts?.filter((i) => i < parts.length),
  });
  const left = new Set(left_out);
  return {
    spec: request,
    source: parts.find((_part, i) => !left.has(i))!.name,
    waiting: all.filter((_part, i) => i >= parts.length || left.has(i)),
  };
}

/** Asks for a DXF or SVG drawing's outlines. */
export const readDrawing = (file: File) => post<Drawing>(`/drawing?name=${encodeURIComponent(file.name.slice(-200))}`, file);

export function PartsPanel({ spec, source, waiting, active, busy, onActive, onWork, onRemove, onFiles, onDrop, onMove }: {
  spec: JobSpec;
  source: string; // file name of the first part
  waiting: BlockPart[]; // found no room in the block
  active: number;
  busy: boolean;
  onActive: (part: number) => void;
  onWork: (work: () => Promise<Contents>, active?: number) => void; // runs it and takes over the result
  onRemove: (part: number) => void;
  onFiles: (files: File[]) => void;
  onDrop: (waiting: number) => void; // removes a part without room
  onMove: () => void; // puts the parts without room into a new project
}) {
  const [adding, setAdding] = useState(false);
  const [keepHeight, setKeepHeight] = useState(false);
  const [mayTurn, setMayTurn] = useState(true);
  const [spacing, setSpacing] = useState(5);
  const opening = useStore((s) => s.opening);
  const parts = partsOf(spec, source);
  const all = [...parts, ...waiting]; // there may be room for the others now
  const add = (part: BlockPart) => onWork(
    async () => ({ ...await arrange({ ...spec, cut: 'shape' }, [...parts, part], { parts: [parts.length], may_turn: false, spacing: 5 }), waiting }), parts.length,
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
        <Icon path={mdiViewGridOutline} /><h2>Parts</h2>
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
        {waiting.map((part, i) => (
          <div className="row" key={`waiting ${i}`} style={{ gap: 0 }}>
            <div className="li" style={{ flex: 1, minWidth: 0 }}>
              <span className="mut">–</span><span className="name mut">{describe(part.shape, part.name)}</span><span className="heat small" style={{ flex: 'none' }}>doesn’t fit</span>
            </div>
            <button className="ib" title="Remove" aria-label={`Remove ${describe(part.shape, part.name)}, which does not fit`} disabled={busy} onClick={() => onDrop(i)}><Icon path={mdiDelete} /></button>
          </div>
        ))}
      </div>
      {waiting.length > 0 && (
        <div className="pad bt stack" style={{ gap: 12 }}>
          <p className="mut small">{waiting.length > 1 ? `${waiting.length} parts don’t fit and are` : 'One part doesn’t fit and is'} not cut with this block.</p>
          <button className="btn" disabled={busy || !!opening} onClick={onMove}><Icon path={mdiFileUploadOutline} />Put {waiting.length > 1 ? 'them' : 'it'} in a new project</button>
        </div>
      )}
      <div className="pad bt stack" style={{ gap: 12 }}>
        <button className="btn add" disabled={busy || !!opening} onClick={() => setAdding(true)}><Icon path={mdiPlus} />{opening ? 'Opening…' : 'Add parts'}</button>
        <div className="g2">
          <button className="btn" disabled={busy} onClick={() => add(copy())}><Icon path={mdiContentCopy} />Copy</button>
          <button className="btn" title="Add a mirrored copy, for example the other half of a wing" disabled={busy} onClick={() => add(mirrored())}><Icon path={mdiFlipHorizontal} />Mirror</button>
        </div>
        {all.length > 1 && (
          <button className="btn" disabled={busy || Number.isNaN(spacing)} onClick={() => onWork(() => arrange(spec, all, { keep_height: keepHeight, may_turn: mayTurn, spacing, leave_out: waiting.length > 0 }))}>
            <Icon path={mdiViewGridOutline} />{busy && !opening ? 'Arranging…' : 'Arrange to save foam'}
          </button>
        )}
      </div>
      {all.length > 1 && (
        <Fold id="arrange" title="How to arrange">
          <div className="pad stack" style={{ gap: 12 }}>
            <label className="row" style={{ cursor: 'pointer' }}><input type="checkbox" checked={mayTurn} onChange={(e) => setMayTurn(e.target.checked)} />Parts may be turned</label>
            <label className="row" style={{ cursor: 'pointer' }}><input type="checkbox" checked={keepHeight} onChange={(e) => setKeepHeight(e.target.checked)} />Keep the height of the block</label>
            <NumberField label="Foam between parts" unit="mm" value={spacing} onChange={setSpacing} />
          </div>
        </Fold>
      )}
      {adding && <AddDialog onAdd={add} onFiles={onFiles} onClose={() => setAdding(false)} />}
    </section>
  );
}

const KINDS: [SimpleKind, string, string][] = [
  ['wing_panel', 'Wing', mdiAirplane], ['text', 'Text', mdiFormatText], ['rectangle', 'Rectangle', mdiShapeOutline], ['circle', 'Circle', mdiShapeOutline],
];

function AddDialog({ onAdd, onFiles, onClose }: { onAdd: (part: BlockPart) => void; onFiles: (files: File[]) => void; onClose: () => void }) {
  return (
    <Dialog title="Add parts" onClose={onClose}>
      <button className="btn pri" onClick={() => pickFiles(ENDINGS, (files) => { onClose(); onFiles(files); })}><Icon path={mdiFileUploadOutline} />Open files</button>
      <p className="mut small">You can choose several STEP files (.step, .stp) and drawings (.dxf, .svg) at once{TOUCHSCREEN ? '' : ', or drop them on the window'}. Drawings need closed outlines and are cut straight through the whole width of the block.</p>
      <div className="g2">
        {KINDS.map(([kind, name, icon]) => (
          <button className="btn" key={kind} onClick={() => { onAdd({ name: '', shape: DEFAULT_SHAPES[kind], panel: 0, placement: AT_CENTRE }); onClose(); }}>
            <Icon path={icon} />{name}
          </button>
        ))}
      </div>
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
