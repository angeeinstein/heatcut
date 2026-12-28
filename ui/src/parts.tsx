import type { ReactNode } from 'react';
import { useId } from 'react';

export function NumberField(props: {
  label: string; unit: string; value: number; onChange: (value: number) => void;
  min?: number; max?: number; step?: number; hint?: string;
}) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{props.label}</label>
      <div className="with-unit">
        <input
          id={id} type="number" inputMode="decimal"
          value={Number.isNaN(props.value) ? '' : props.value}
          min={props.min} max={props.max} step={props.step ?? 'any'}
          onChange={(e) => props.onChange(e.target.valueAsNumber)}
        />
        <span>{props.unit}</span>
      </div>
      {props.hint && <small>{props.hint}</small>}
    </div>
  );
}

export function Choice<T extends string | number>(props: {
  label: string; value: T; options: readonly (readonly [T, ReactNode])[];
  onChange: (value: T) => void; disabled?: boolean;
}) {
  return (
    <div className="choice" role="group" aria-label={props.label}>
      {props.options.map(([value, text]) => (
        <button
          key={value} type="button" aria-pressed={value === props.value}
          disabled={props.disabled} onClick={() => props.onChange(value)}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

export const duration = (seconds: number) => {
  const minutes = Math.max(1, Math.round(seconds / 60));
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
};
