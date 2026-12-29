export const AXES = ['left_x', 'left_z', 'right_x', 'right_z'] as const;
export type Axis = (typeof AXES)[number];
export type Position = Record<Axis, number>;

export type MachineState =
  | 'not_homed' | 'homing' | 'idle' | 'jogging' | 'running'
  | 'pausing' | 'paused' | 'resuming' | 'alarm' | 'emergency_stop';

export interface Machine {
  state: MachineState;
  position: Position;
  wire_extension: number;
  homed: Axis[];
  home_switches: Record<Axis, boolean>;
  heater: { commanded_power: number; measured_voltage: number | null; measured_current: number | null };
  program: { name: string; line: number; total_lines: number } | null;
  message: string | null;
}

export interface LogEvent { id: number; time: number; level: 'info' | 'warning' | 'error'; text: string }

export interface UpdateStatus { state: 'idle' | 'requested' | 'running' | 'done' | 'failed'; message: string }

export interface StateMessage {
  type: 'state';
  machine: Machine | null;
  offline_reason: string | null;
  target: 'simulator' | 'machine';
  update: UpdateStatus | null;
  events: LogEvent[];
  revision: number; // changes when projects, materials or machine values must be loaded again
  action: string | null; // name of the running quick action
  job: Progress | null;
}

/** The cut that is running now. Times in seconds. */
export interface Progress {
  project: string | null;
  started: number;
  elapsed: number;
  remaining: number;
  fraction: number;
  time_done: number;
  speed_percent: number;
  power_percent: number;
}

export type Shape =
  | { kind: 'wing'; airfoil: string; left_chord: number; right_chord: number; sweep: number }
  | { kind: 'rectangle'; length: number; height: number }
  | { kind: 'circle'; diameter: number };

export interface Block { x: number; length: number; height: number; width: number }
export interface JobSpec { name: string; shape: Shape; block: Block; speed: number; power: number }

export interface Job {
  spec: JobSpec;
  left_face: [number, number][];
  right_face: [number, number][];
  holders: Position[];
  times: number[]; // when the wire reaches each point, in seconds of cutting
  cutting_time: number;
}

export interface Param { value: number; unit: string; confidence: string; note: string }
export interface MachineInfo { name: string; max_wire_power: number; letters: Record<Axis, string>; params: Record<string, Param> }

export interface Connection {
  target: 'simulator' | 'machine';
  host: string;
  port: number;
}

export interface Material { id: string; name: string; speed: number; power: number; note: string }
export interface Project { id: string; spec: JobSpec; material: string | null; changed: number }
export interface QuickAction { id: string; name: string; lines: string[] }
export interface CutRecord {
  id: string;
  project: string | null;
  material: string;
  spec: JobSpec;
  target: Connection['target'];
  started: number;
  cutting_time: number;
  result: 'finished' | 'cancelled' | 'stopped';
  fraction: number;
  note: string;
}
export interface Library {
  projects: Project[];
  materials: Material[];
  actions: QuickAction[];
  cuts: CutRecord[]; // oldest first
  wire_changed: Partial<Record<Connection['target'], number>>;
}

export type Jog = { distance: Partial<Position>; speed: number };

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error('HeatCut itself does not answer.');
  }
  if (!response.ok) {
    const detail: unknown = (await response.json().catch(() => null))?.detail;
    throw new Error(typeof detail === 'string' ? detail : 'Please check the values you entered.');
  }
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}

export const get = <T,>(path: string) => request<T>('GET', path);
export const put = (path: string, body: unknown) => request<void>('PUT', path, body);
export const post = <T = void,>(path: string, body?: unknown) => request<T>('POST', path, body);
export const remove = (path: string) => request<void>('DELETE', path);

/** crypto.randomUUID exists only on https pages, and HeatCut is usually opened over http. */
export const newId = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('');
