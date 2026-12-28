import { create } from 'zustand';
import type { Jog, Job, MachineInfo, StateMessage } from './api';
import { get as fetchJson } from './api';

interface Store {
  online: boolean; // connected to HeatCut itself, not to the machine
  live: StateMessage | null;
  info: MachineInfo | null;
  job: Job | null; // what the 3D view shows
  toast: { id: number; text: string } | null;
  showError: (error: unknown) => void;
  setJob: (job: Job | null) => void;
}

let toastId = 0;

export const useStore = create<Store>((set) => ({
  online: false,
  live: null,
  info: null,
  job: null,
  toast: null,
  showError: (error) => {
    const id = ++toastId;
    set({ toast: { id, text: error instanceof Error ? error.message : String(error) } });
    setTimeout(() => set((s) => (s.toast?.id === id ? { toast: null } : s)), 6000);
  },
  setJob: (job) => set({ job }),
}));

/** Runs a command and shows its error, if any. */
export async function run(command: () => Promise<unknown>): Promise<boolean> {
  try {
    await command();
    return true;
  } catch (error) {
    useStore.getState().showError(error);
    return false;
  }
}

let socket: WebSocket | null = null;
let holdTimer: ReturnType<typeof setInterval> | undefined;

export function connect(): void {
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${scheme}://${location.host}/api/ws`);
  socket = ws;
  // Without a message for this long, the values on screen are no longer live.
  let silence: ReturnType<typeof setTimeout> | undefined;
  const alive = () => {
    clearTimeout(silence);
    silence = setTimeout(() => ws.close(), 3000);
  };
  ws.onopen = () => {
    alive();
    fetchJson<MachineInfo>('/machine').then((info) => useStore.setState({ info }), () => undefined);
  };
  ws.onmessage = (message) => {
    alive();
    const data = JSON.parse(message.data as string) as StateMessage | { type: 'error'; text: string };
    if (data.type === 'state') {
      useStore.setState({ live: data, online: true });
    } else {
      stopHold();
      useStore.getState().showError(data.text);
    }
  };
  ws.onclose = () => {
    clearTimeout(silence);
    stopHold();
    useStore.setState({ online: false, live: null });
    setTimeout(connect, 1000);
  };
}

const send = (message: unknown) => {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
};

/** Moves while a button is held. The server stops by itself if the repeats stop coming. */
export function startHold(jog: Jog): void {
  clearInterval(holdTimer);
  const repeat = () => send({ type: 'hold_jog', jog });
  repeat();
  holdTimer = setInterval(repeat, 150);
}

export function stopHold(): void {
  if (holdTimer === undefined) return;
  clearInterval(holdTimer);
  holdTimer = undefined;
  send({ type: 'release_jog' });
}
