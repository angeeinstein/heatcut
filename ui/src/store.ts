import { create } from 'zustand';
import { NoPin } from './admin';
import type { Axis, Foam, Job, Jog, Library, MachineInfo, Mesh, PowerStatus, StateMessage, StepFile, UpdateStatus } from './api';
import { get as fetchJson, post } from './api';

export type Theme = 'dark' | 'light';
export interface ConsoleLine { id: number; time: number; kind: 'sent' | 'answer' | 'error'; text: string; good?: boolean }

/** `model` is there as soon as the file was read, long before the cut is worked out. */
export interface Incoming { name: string; model: Mesh[] | null; project: string | null }

export interface Unsaved { save: (() => Promise<boolean>) | null } // null while something is wrong with them

interface Store {
  online: boolean; // connected to HeatCut itself, not to the machine
  live: StateMessage | null;
  update: UpdateStatus | null; // kept while HeatCut restarts during an update
  power: PowerStatus | null; // kept while the computer restarts or is off
  info: MachineInfo | null;
  library: Library | null;
  job: Job | null; // the last started cut
  opening: string; // what is happening to the files that were opened last, empty when they are done
  incoming: Incoming | null; // what is being opened as a new project, or was opened last
  adding: { locked: boolean; add: (files: File[]) => void } | null; // the project that is open in Prepare
  asking: File[] | null; // the user has to say where these shall go
  choosing: { name: string; bodies: StepFile['bodies']; answer: (chosen: number[]) => void } | null; // a file with several bodies
  problems: { name: string; text: string }[]; // files that could not be used, or not all of them
  waited: number; // counts work that ended after its project was left, and changed it
  foam: Foam | null; // on the simulated table, while it is watched
  next: { project: string; panel: number; cut: 'shape' | 'ends' } | null; // what Prepare shall show when it opens the project
  freeWire: boolean; // the Dashboard shows how to get the wire out of the foam
  finished: boolean; // a cut has ended and its result was not dismissed yet
  heat: { time: number; power: number }[]; // the last minute
  toast: { id: number; text: string } | null;
  page: string;
  unsaved: Unsaved | null; // typed values that are lost when the page is left
  leaving: string | null; // the page to go to, once the user has said what happens to them
  theme: Theme;
  handSpeed: number; // mm/s
  handPower: number; // W
  console: ConsoleLine[];
  cleared: number; // time before which messages are hidden in the console
  relative: boolean; // G91 was typed
  feed: number; // of G1 in the console, mm/s
}

const page = () => location.hash.replace(/^#\/?/, '') || 'dashboard';

export const useStore = create<Store>(() => ({
  online: false,
  live: null,
  update: null,
  power: null,
  info: null,
  library: null,
  job: null,
  opening: '',
  incoming: null,
  adding: null,
  asking: null,
  choosing: null,
  problems: [],
  waited: 0,
  foam: null,
  next: null,
  freeWire: false,
  finished: false,
  heat: [],
  toast: null,
  page: page(),
  unsaved: null,
  leaving: null,
  theme: localStorage.getItem('heatcut.theme') === 'light' ? 'light' : 'dark',
  handSpeed: 10,
  handPower: 20,
  console: [],
  cleared: 0,
  relative: false,
  feed: 10,
}));

const set = useStore.setState;
const read = useStore.getState;

window.addEventListener('hashchange', () => {
  const [to, { page: from, unsaved }] = [page(), read()];
  if (unsaved && to !== from) {
    history.replaceState(null, '', `#/${from}`);
    set({ leaving: to });
  } else set({ page: to });
});
window.addEventListener('beforeunload', (e) => { if (read().unsaved) e.preventDefault(); });

/** Goes on to the page that had to wait. */
export function leave(): void {
  const { leaving } = read();
  set({ unsaved: null, leaving: null });
  if (leaving !== null) go(leaving);
}

export const go = (to: string) => { location.hash = `/${to}`; };

export function setTheme(theme: Theme): void {
  localStorage.setItem('heatcut.theme', theme);
  document.documentElement.classList.toggle('light', theme === 'light');
  set({ theme });
}

let nextId = 0;

export function showError(error: unknown): void {
  if (error instanceof NoPin) return; // closed by the user
  const id = ++nextId;
  set({ toast: { id, text: error instanceof Error ? error.message : String(error) } });
  setTimeout(() => set((s) => (s.toast?.id === id ? { toast: null } : s)), 8000);
}

/** Runs a command and shows its error, if any. */
export async function run(command: () => Promise<unknown>): Promise<boolean> {
  try {
    await command();
    return true;
  } catch (error) {
    showError(error);
    return false;
  }
}

function log(kind: ConsoleLine['kind'], text: string): number {
  const id = ++nextId;
  set((s) => ({ console: [...s.console, { id, time: Date.now() / 1000, kind, text }].slice(-300) }));
  return id;
}

/** Sends one line of G-code. It gets the same checks as every other move. */
export async function sendLine(line: string): Promise<void> {
  const sent = log('sent', line);
  try {
    const { relative, feed } = read();
    const reply = await post<{ answer: string; relative: boolean; speed: number }>('/console', { line, relative, speed: feed });
    set((s) => ({
      relative: reply.relative,
      feed: reply.speed,
      console: s.console.map((entry) => (entry.id === sent ? { ...entry, good: true } : entry)),
    }));
    log('answer', reply.answer);
  } catch (error) {
    log('error', error instanceof Error ? error.message : String(error));
  }
}

/** Moves to absolute positions, or refuses with a message if a limit is in the way. */
export function moveTo(target: Partial<Record<Axis, number>>): Promise<boolean> {
  const { info, handSpeed } = read();
  const words = Object.entries(target).map(([axis, value]) => `${info!.letters[axis as Axis]}${value.toFixed(3)}`);
  return run(() => post('/console', { line: `G1 ${words.join(' ')} F${(handSpeed * 60).toFixed(1)}` }));
}

let revision: number | null = null;

function loadAgain(): void {
  fetchJson<MachineInfo>('/machine').then((info) => {
    // A new object rebuilds the 3D view, so keep the old one if nothing changed.
    if (JSON.stringify(info) !== JSON.stringify(read().info)) set({ info });
  }, () => undefined);
  fetchJson<Library>('/library').then((library) => set({ library }), () => undefined);
}

function receive(live: StateMessage): void {
  const { live: before, update } = read();
  if (update && live.update && update.installed.commit !== live.update.installed.commit) {
    set({ unsaved: null });
    location.reload(); // the interface was updated too
    return;
  }
  if (live.revision !== revision) {
    revision = live.revision;
    loadAgain();
  }
  if (live.job && live.job.started !== before?.job?.started) {
    set({ finished: false, freeWire: false });
    fetchJson<Job | null>('/job').then((job) => set({ job }), () => undefined);
  }
  const lastSeen = before?.events.at(-1)?.id;
  const news = before ? live.events.filter((e) => e.level !== 'info' && e.id > (lastSeen ?? -1)) : [];
  // The banner already shows these two states.
  const banner = ['alarm', 'emergency_stop'].includes(live.machine?.state ?? '');
  if (news.length && !banner) showError(news.at(-1)!.text);
  const now = Date.now() / 1000;
  set((s) => ({
    live,
    update: live.update,
    power: live.power,
    online: true,
    finished: s.finished || (!live.job && !!before?.job),
    heat: [...s.heat.filter((h) => h.time > now - 60), { time: now, power: live.machine?.heater.commanded_power ?? 0 }],
  }));
}

let watchers = 0;

/** Keeps `foam` up to date until the returned function is called. */
export function watchFoam(): () => void {
  if (++watchers === 1) void follow();
  return () => { watchers--; };
}

async function follow(): Promise<void> {
  let known = -1;
  while (watchers > 0) {
    if (read().live?.target === 'simulator' && read().live?.machine) {
      try {
        const { changes, foam } = await fetchJson<{ changes: number; foam: Foam | null }>(`/simulator?known=${known}`);
        if (foam) set({ foam: foam.block ? foam : null });
        known = changes;
      } catch { /* the banner tells if the machine is away */ }
    } else {
      known = -1;
      if (read().foam) set({ foam: null });
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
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
    revision = null; // HeatCut may have been updated in the meantime
  };
  ws.onmessage = (message) => {
    alive();
    const data = JSON.parse(message.data as string) as StateMessage | { type: 'error'; text: string };
    if (data.type === 'state') {
      receive(data);
    } else {
      stopHold();
      showError(data.text);
    }
  };
  ws.onclose = () => {
    clearTimeout(silence);
    stopHold();
    set({ online: false, live: null });
    setTimeout(connect, 1000);
  };
}

const send = (message: unknown) => {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
};

/** Moves while a button is held. The server stops by itself if the repeats stop coming.
 *  With a power in W, the wire is heated before it moves, to free it from the foam. */
export function startHold(jog: Jog, power?: number): void {
  clearInterval(holdTimer);
  const repeat = () => send(power === undefined ? { type: 'hold_jog', jog } : { type: 'hold_free', jog: { ...jog, power } });
  repeat();
  holdTimer = setInterval(repeat, 150);
}

export function stopHold(): void {
  if (holdTimer === undefined) return;
  clearInterval(holdTimer);
  holdTimer = undefined;
  send({ type: 'release_jog' });
}
