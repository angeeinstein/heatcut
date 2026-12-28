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
  cutting_time: number;
}

export interface Param { value: number; unit: string; confidence: string; note: string }
export interface MachineInfo { name: string; max_wire_power: number; params: Record<string, Param> }

export interface Connection {
  target: 'simulator' | 'machine';
  host: string;
  port: number;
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
