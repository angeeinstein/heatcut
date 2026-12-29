import { create } from 'zustand';

/**
 * The admin PIN. The server decides what needs it (`src/heatcut/app/admin.py`), and every request
 * asks for it by itself when it is missing, so pages only call `put` and so on as usual.
 */
interface AdminStore {
  unlocked: boolean;
  asking: ((entered: boolean) => void) | null; // the PIN is being asked for
}

export const useAdmin = create<AdminStore>(() => ({ unlocked: false, asking: null }));

/** The user closed the question for the PIN, so the change was not made. */
export class NoPin extends Error {}

let timer: ReturnType<typeof setTimeout> | undefined;

/** Every answer of the server says for how many seconds this browser stays unlocked. */
export function setRemaining(seconds: number): void {
  clearTimeout(timer);
  useAdmin.setState({ unlocked: seconds > 0 });
  if (seconds > 0) timer = setTimeout(() => useAdmin.setState({ unlocked: false }), seconds * 1000);
}

let pending: Promise<void> | null = null;

/** Rejects with `NoPin` if the user closes the question. */
export function askForPin(): Promise<void> {
  pending ??= new Promise<void>((resolve, reject) => {
    useAdmin.setState({
      asking: (entered) => {
        pending = null;
        useAdmin.setState({ asking: null });
        if (entered) resolve();
        else reject(new NoPin());
      },
    });
  });
  return pending;
}
