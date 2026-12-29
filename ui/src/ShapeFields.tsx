import { useEffect, useRef, useState } from 'react';
import { mdiClose, mdiFileUploadOutline } from '@mdi/js';
import type { Airfoil, BlockPart, Font, Job, OutlineShape, Shape, StepFile, StepShape, TextShape, WingShape } from './api';
import { get, post } from './api';
import { Field, Icon, NumberField } from './parts';
import { readDrawing } from './BlockParts';
import { run, showError } from './store';

type Set<T> = (changes: Partial<T>) => void;

export function ShapeFields({ shape, onChange }: { shape: Exclude<Shape, StepShape>; onChange: (shape: Shape) => void }) {
  if (shape.kind === 'foam_test') return null;
  if (shape.kind === 'circle') {
    return <NumberField label="Diameter" unit="mm" value={shape.diameter} onChange={(diameter) => onChange({ ...shape, diameter })} />;
  }
  if (shape.kind === 'text') return <TextFields shape={shape} set={(changes) => onChange({ ...shape, ...changes })} />;
  if (shape.kind === 'outline') return <DrawingFields shape={shape} onChange={onChange} />;
  if (shape.kind === 'wing_panel') return <Wing shape={shape} set={(changes) => onChange({ ...shape, ...changes })} />;
  return (
    <div className="g2">
      <NumberField label="Length" unit="mm" value={shape.length} onChange={(length) => onChange({ ...shape, length })} />
      <NumberField label="Height" unit="mm" value={shape.height} onChange={(height) => onChange({ ...shape, height })} />
    </div>
  );
}

const FONTS: [Font, string][] = [
  ['roboto', 'Plain'], ['fredoka', 'Rounded'], ['anton', 'Heavy'], ['lora', 'Serif'], ['pacifico', 'Handwriting, joined'],
];

function TextFields({ shape, set }: { shape: TextShape; set: Set<TextShape> }) {
  return (
    <>
      <textarea className="box" style={{ minHeight: 64 }} aria-label="Text" maxLength={100} value={shape.text} onChange={(e) => set({ text: e.target.value })} />
      <label className="fd">
        <span>Letters</span>
        {/* Joined letters only hold together without a gap between them. */}
        <select value={shape.font} onChange={(e) => set({ font: e.target.value as Font, ...(e.target.value === 'pacifico' ? { spacing: 0 } : {}) })}>
          {FONTS.map(([font, name]) => <option key={font} value={font}>{name}</option>)}
        </select>
      </label>
      <div className="g2">
        <NumberField label="Letter height" unit="mm" value={shape.height} onChange={(height) => set({ height })} />
        <NumberField label="Extra gap" unit="mm" value={shape.spacing} onChange={(spacing) => set({ spacing })} />
      </div>
    </>
  );
}

/** The size of a drawing is changed as a whole, so that it keeps its shape. */
function DrawingFields({ shape, onChange }: { shape: OutlineShape; onChange: (shape: Shape) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const size = [0, 1].map((k) => {
    const values = shape.rings.flatMap((ring) => ring.map((p) => p[k]!));
    return values.reduce((a, b) => Math.max(a, b)) - values.reduce((a, b) => Math.min(a, b));
  });
  const shown = (k: number) => Math.round(size[k]! * shape.scale * 10) / 10;
  const scaled = (k: number) => (to: number) => { if (to !== shown(k)) onChange({ ...shape, scale: to / size[k]! }); };
  return (
    <>
      <p className="mut small name">{shape.source}</p>
      <div className="g2">
        <NumberField label="Length" unit="mm" value={shown(0)} onChange={scaled(0)} />
        <NumberField label="Height" unit="mm" value={shown(1)} onChange={scaled(1)} />
      </div>
      <button className="btn" onClick={() => input.current?.click()}><Icon path={mdiFileUploadOutline} />Another drawing</button>
      <input
        ref={input} type="file" accept=".dxf,.svg" hidden aria-label="Drawing"
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = '';
          if (file) void run(async () => onChange((await readDrawing(file)).shape));
        }}
      />
    </>
  );
}

function Wing({ shape, set }: { shape: WingShape; set: Set<WingShape> }) {
  const right = shape.right_airfoil ?? shape.left_airfoil;
  return (
    <>
      <AirfoilField label="Left airfoil" airfoil={shape.left_airfoil} onChange={(left_airfoil) => set({ left_airfoil, right_airfoil: shape.right_airfoil })} />
      <AirfoilField label="Right airfoil" airfoil={right} onChange={(right_airfoil) => set({ right_airfoil })} />
      <div className="g2" style={{ gap: '14px 10px' }}>
        <NumberField label="Left chord" unit="mm" value={shape.left_chord} onChange={(left_chord) => set({ left_chord })} />
        <NumberField label="Right chord" unit="mm" value={shape.right_chord} onChange={(right_chord) => set({ right_chord })} />
        <NumberField label="Span" unit="mm" value={shape.span} onChange={(span) => set({ span })} />
        <NumberField label="Sweep" unit="mm" value={shape.sweep} onChange={(sweep) => set({ sweep })} />
        <NumberField label="Twist" unit="°" value={shape.twist} onChange={(twist) => set({ twist })} />
        <NumberField label="Raise right end" unit="mm" value={shape.rise ?? 0} onChange={(rise) => set({ rise })} />
      </div>
    </>
  );
}

function AirfoilField({ label, airfoil, onChange }: { label: string; airfoil: Airfoil; onChange: (airfoil: Airfoil) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const read = (file: File) => run(async () => onChange(await post<Airfoil>('/airfoil', { text: await file.text() })));
  return (
    <div className="row" style={{ gap: 2 }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        {airfoil.kind === 'naca'
          ? <Field label={`${label}, NACA`} numeric maxLength={4} value={airfoil.code} onChange={(code) => onChange({ kind: 'naca', code: code.replace(/\D/g, '') })} />
          : <Field label={label} disabled value={airfoil.name || 'From a file'} onChange={() => undefined} />}
      </div>
      {airfoil.kind === 'points' && <button className="ib" aria-label={`Use a NACA number for the ${label.toLowerCase()}`} onClick={() => onChange({ kind: 'naca', code: '2412' })}><Icon path={mdiClose} /></button>}
      <button className="ib" title="Open a .dat file" aria-label={`Open a file for the ${label.toLowerCase()}`} onClick={() => input.current?.click()}><Icon path={mdiFileUploadOutline} /></button>
      <input
        ref={input} type="file" accept=".dat,.txt" hidden aria-label={`${label} file`}
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = '';
          if (file) void read(file);
        }}
      />
    </div>
  );
}

const mm = (value: number) => Number(value.toFixed(1));

/** Which body of the file is cut, and how it lies on the table. */
export function StepFields({ shape, panel, panels, source, change }: {
  shape: StepShape; panel: number; panels: Job['panels']; source: string; change: Set<BlockPart>;
}) {
  const [content, setContent] = useState<StepFile | null>(null);
  useEffect(() => { get<StepFile>(`/files/${shape.file}`).then(setContent, showError); }, [shape.file]);
  const set: Set<StepShape> = (changes) => change({ shape: { ...shape, ...changes }, panel: 0 });
  const directions = content?.bodies[shape.body]?.directions ?? [];
  const chosen = shape.wire_axis ? directions.findIndex((d) => String(d.wire_axis) === String(shape.wire_axis)) : 0;
  return (
    <>
      <p className="mut small name">{source}</p>
      {content && content.bodies.length > 1 && (
        <Select
          label="Body" value={shape.body} onChange={(body) => set({ body, wire_axis: null })}
          options={content.bodies.map((b, i) => [i, `${b.name}, ${b.size.map((s) => mm(s)).join(' × ')} mm`])}
        />
      )}
      {directions.length > 0 && (
        <Select
          label="Wire runs along" value={chosen} onChange={(i) => set({ wire_axis: directions[i]!.wire_axis })}
          options={directions.map((d, i) => [
            i, `${mm(d.size[1])} mm side, ${mm(d.size[0])} × ${mm(d.size[2])}${d.cuttable ? '' : ' (outline only)'}`,
          ])}
        />
      )}
      {panels.length > 1 && (
        <Select
          label="Panel" value={panel} onChange={(panel) => change({ panel })}
          options={panels.map((p, i) => [i, `${i + 1} of ${panels.length}, ${mm(p.width)} mm wide`])}
        />
      )}
      {/* Older projects turn the part here, newer ones in its position. */}
      {shape.roll !== 0 && <NumberField label="Turned in the file" unit="°" value={shape.roll} onChange={(roll) => set({ roll })} />}
      <NumberField label="Largest deviation of the straight wire" unit="mm" value={shape.tolerance ?? 0.2} onChange={(tolerance) => set({ tolerance })} />
      {shape.swap_ends && (
        <label className="row" style={{ cursor: 'pointer' }}>
          <input type="checkbox" checked onChange={() => set({ swap_ends: false })} />Exchange left and right
        </label>
      )}
      <label className="row" style={{ cursor: 'pointer' }}>
        <input type="checkbox" checked={shape.silhouette} onChange={(e) => set({ silhouette: e.target.checked })} />Cut only the outline
      </label>
    </>
  );
}

function Select(props: { label: string; value: number; options: [number, string][]; onChange: (value: number) => void }) {
  return (
    <label className="fd">
      <span>{props.label}</span>
      <select value={props.value} onChange={(e) => props.onChange(Number(e.target.value))}>
        {props.options.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
      </select>
    </label>
  );
}
