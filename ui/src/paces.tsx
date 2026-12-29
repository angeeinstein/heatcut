// The three settings of a material: careful, normal and fast.
import type { Cutting, Material, Setting } from './api';
import { Seg } from './parts';

export type Pace = 'careful' | 'normal' | 'fast';
export const PACES: readonly (readonly [Pace, string])[] = [['careful', 'Careful'], ['normal', 'Normal'], ['fast', 'Fast']];
const MEANING: Record<Pace, string> = {
  careful: 'Slow, for precise parts.',
  normal: 'Right for most parts.',
  fast: 'Quick, if accuracy does not matter much.',
};

/** Speed, power, melted gap and wire lag of a material, or of the reference cut. */
export function cuttingOf(material: Material | undefined, pace: Pace = 'normal'): Setting {
  const from = (material && pace !== 'normal' && material[pace]) || material;
  return { speed: from?.speed ?? 2.5, power: from?.power ?? 33, kerf: from?.kerf ?? 0, lag: from?.lag ?? 0 };
}

/** Null if the values were changed by hand, or the material was changed since. */
export function paceOf(material: Material, cutting: Cutting): Pace | null {
  const same = (['normal', 'careful', 'fast'] as const).find((pace) => {
    const setting = cuttingOf(material, pace);
    return setting.speed === cutting.speed && setting.power === cutting.power && setting.kerf === cutting.kerf && setting.lag === (cutting.lag ?? 0);
  });
  return same ?? null;
}

export function PaceChoice({ material, cutting, onChange }: { material: Material; cutting: Cutting; onChange: (setting: Setting) => void }) {
  const pace = paceOf(material, cutting);
  return (
    <div className="stack" style={{ gap: 6 }}>
      <Seg<Pace | ''> label="How to cut" value={pace ?? ''} options={PACES} onChange={(chosen) => { if (chosen) onChange(cuttingOf(material, chosen)); }} />
      <span className="mut small">{pace ? MEANING[pace] : `These are your own values. Choose one to use those of ${material.name}.`}</span>
    </div>
  );
}

/** A small picture of the foam, if there is one. */
export const Photo = ({ material, large }: { material: Pick<Material, 'photo'> | undefined; large?: boolean }) =>
  material?.photo ? <img className={large ? 'photo large' : 'photo'} src={material.photo} alt="" /> : null;
