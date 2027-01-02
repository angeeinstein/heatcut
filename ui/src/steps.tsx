// The steps that lead through Prepare and through a test cut. All of them can be opened at any time.
import { mdiCheck, mdiCodeBraces } from '@mdi/js';
import { Icon } from './parts';

export type Step = 'foam' | 'parts' | 'entry' | 'cut';
export const STEPS: readonly (readonly [Step, string])[] = [['foam', 'Foam'], ['parts', 'Parts'], ['entry', 'Entry'], ['cut', 'Simulate']];

/** What is wrong in a step. With `pulse` it asks to be opened. */
export interface Mark { tone: 'warn' | 'bad'; text: string; pulse: boolean }

/** How far a project was gone through, until the page is loaded again. */
export const progress = new Map<string, { step: Step; visited: ReadonlySet<Step> }>();

export function Stepper<Name extends string>({ steps, step, visited, marks = {}, code, onStep, onCode }: {
  steps: readonly (readonly [Name, string])[]; step: Name; visited: ReadonlySet<Name>; marks?: Partial<Record<Name, Mark>>;
  code: boolean; // the G-code is shown instead of the step
  onStep?: (step: Name) => void; onCode?: () => void;
}) {
  return (
    <header className="ph wizh">
      <ol className="stepper" aria-label="Steps">
        {steps.map(([name, title], i) => {
          const now = name === step;
          const mark = marks[name];
          const done = visited.has(name) && !now;
          return (
            <li key={name}>
              <button
                className={['step', mark?.tone, done && 'done', mark?.pulse && 'alert'].filter(Boolean).join(' ')}
                aria-current={now && !code ? 'step' : undefined} disabled={!onStep} title={mark?.text} onClick={() => onStep?.(name)}
                aria-label={`Step ${i + 1}, ${title}${mark ? `: ${mark.text}` : done ? ', done' : ''}`}
              >
                <span className="no">{mark && (!now || code) ? '!' : done ? <Icon path={mdiCheck} /> : i + 1}</span><span>{title}</span>
              </button>
            </li>
          );
        })}
      </ol>
      <button className="btn gc" aria-pressed={code} aria-label="G-code" disabled={!onCode} onClick={onCode}><Icon path={mdiCodeBraces} /><span className="hs">G-code</span></button>
    </header>
  );
}
