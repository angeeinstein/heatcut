import { askForPin, setRemaining } from './admin';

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

type JobState = 'idle' | 'requested' | 'running' | 'done' | 'failed';
export interface UpdateStatus {
  state: JobState;
  message: string;
  step: string;
  step_number: number;
  step_count: number; // 0: not known yet
  started_at: number | null;
  finished_at: number | null;
  elapsed: number;
  restart_needed: boolean; // of the whole computer, after an update of a system package
  installed: { commit: string; date: string; branch: string };
  check: { state: JobState; message: string; checked_at: number | null; count: number };
}
export interface PowerStatus { state: JobState; action: 'restart' | 'shutdown'; message: string }
/** The newest changes that are not installed yet, newest first. */
export interface UpdateCheck { commits: { commit: string; date: string; subject: string }[] }
export interface LogPart { run: number | null; offset: number; text: string }

export interface StateMessage {
  type: 'state';
  machine: Machine | null;
  offline_reason: string | null;
  target: 'simulator' | 'machine';
  time_factor: number; // above 1 only while the simulator runs faster than real time
  update: UpdateStatus | null;
  power: PowerStatus | null; // of the computer that runs HeatCut
  events: LogEvent[];
  revision: number; // changes when projects, materials or machine values must be loaded again
  action: string | null; // name of the running quick action
  freeing: 'heating' | 'moving' | null; // while a button to free the wire is held
  job: Progress | null;
  usb: UsbStick[]; // in the computer that runs HeatCut
}

/** With a `problem` it cannot be read. */
export interface UsbStick { id: string; name: string; problem: string }
export interface UsbFolder { folders: string[]; files: { name: string; size: number; changed: number | null }[]; complete: boolean }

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
  stopped: boolean; // paused by STOP
}

export type Point = [number, number];
export type Airfoil = { kind: 'naca'; code: string } | { kind: 'points'; name: string; points: Point[] };

export interface StepShape {
  kind: 'step';
  file: string;
  body: number;
  wire_axis: number[] | null; // null: the best direction
  roll: number;
  swap_ends: boolean;
  silhouette: boolean;
  tolerance?: number; // mm between the straight wire and the real surface
}
export interface WingShape {
  kind: 'wing_panel';
  left_airfoil: Airfoil;
  right_airfoil: Airfoil | null; // null: like the left one
  left_chord: number;
  right_chord: number;
  span: number;
  sweep: number;
  twist: number;
  rise?: number;
}
export type Font = 'roboto' | 'fredoka' | 'anton' | 'lora' | 'pacifico';
export interface TextShape {
  kind: 'text';
  text: string;
  font: Font;
  height: number; // of a capital letter
  spacing: number; // added between two letters, in mm
}
/** A 2D drawing. Rings inside others are holes. */
export interface OutlineShape { kind: 'outline'; rings: Point[][]; scale: number; source: string }
/** The guided test cut: strips, each cut at its own speed and power. */
export interface FoamTest {
  kind: 'foam_test';
  name: string; // of the foam
  like: string; // the known foam that it was planned from
  thickness: number; // of the strips, if nothing melted
  strips: { speed: number; power: number }[];
  slit: { speed: number; power: number } | null; // ends in the foam, and shows how far the wire trails
}
export type Shape =
  | StepShape
  | WingShape
  | TextShape
  | OutlineShape
  | FoamTest
  | { kind: 'rectangle'; length: number; height: number }
  | { kind: 'circle'; diameter: number };

export interface Block { x: number; length: number; height: number; width: number }
/** A sheet or block of foam as it is bought. */
export interface FoamSize { length: number; width: number; height: number }
export interface Cutting {
  speed: number;
  power: number;
  kerf: number;
  lag?: number; // how far the wire trails, in mm
  power_follows_speed?: number; // 0 to 1: less power where the wire is slower
  less_power_if_thin?: number; // 0 to 0.5: less power where the part is thin
}
/** From the middle of the block to the middle of the part, in mm. Mirrored first, then turned around, then around the wire. */
export interface Placement { x: number; z: number; turn?: number; flip?: boolean; mirror?: boolean }
export interface BlockPart { name: string; shape: Shape; panel: number; placement: Placement }
/** Where the cut to a hole starts, from the middle of the part's left end. `hole` counts in `Job.target`. */
export interface HoleEntry { hole: number; start: Point }
export interface JobSpec {
  name: string;
  shape: Shape;
  panel: number;
  cut?: 'shape' | 'ends'; // slanted ends are cut first, with the block turned
  foam?: FoamSize | null; // parts are split so that every block fits into this
  block: Block; // as it lies for cutting the shape
  placement: Placement;
  others?: BlockPart[]; // more parts in the same block
  cutting: Cutting;
  entry?: Point | null; // where the wire first meets the part, from the middle of its left end
  hole_entries?: HoleEntry[]; // the others are chosen automatically
  first_side?: 'auto' | 'top' | 'underside'; // which side of the part is cut first
  corner_bow?: number; // how far the wire runs past a sharp corner before it turns, in mm
  gcode?: string | null; // the program as the user changed it
}

/** All parts of a block. `source` is the file name of the first one. */
export const partsOf = (spec: JobSpec, source = ''): BlockPart[] =>
  [{ name: source, shape: spec.shape, panel: spec.panel, placement: spec.placement }, ...(spec.others ?? [])];

/** As many as the slicer takes. */
export const MAX_PARTS = 40;

/** Bow at sharp corners for new projects, in mm. Old ones stay as they are. */
export const CORNER_BOW = 5;
/** Share of the power left out in thin places for new projects. Reasoned, not tested on a machine. */
export const LESS_IF_THIN = 0.2;

export interface PanelInfo {
  width: number;
  starts_at: number;
  deviation: number;
  block: Block | null; // the smallest one
  left_slant: number; // degrees, 0 is a square end
  right_slant: number;
  seen_from_above: Point[]; // x and the distance from the left end of the whole part
}
/** Distance along the wire from the left foam face, for a point x, z. */
export interface End { offset: number; by_x: number; by_z: number }
export interface Pin { x: number; y: number; row: number; hole: number }
export interface Ring { left: Point[]; right: Point[]; hole: boolean }

/** Foam on the simulated table, as the wire has cut it so far. */
export interface Foam {
  block: Block | null;
  pieces: { on_table: boolean; solids: { y0: number; y1: number; a: Point[][]; b: Point[][] }[] }[];
  deviations: Record<string, { too_large: number; too_small: number; mean: number }> | null;
  measured: { pieces: { at: Point; height: number }[]; slits: Point[] } | null; // as with calipers; slits: at the side, in the middle
}

interface Panel { width: number; starts_at: number; deviation: number }

/** A sliced cut. If one of the checks is an error, it cannot be started. */
export interface Job {
  spec: JobSpec;
  checks: { id: string; level: 'ok' | 'warning' | 'error'; text: string }[];
  panels: PanelInfo[];
  block: Block; // as it lies on the table for this cut
  smallest_block: Block;
  pins: Pin[]; // to push the block against
  ends: [End | null, End | null]; // slanted ends, in the position for cutting the shape
  part_left_y: number; // from the left foam face to the part
  part_width: number;
  target: Ring[]; // outlines of the finished part at its ends, or of several parts on the foam faces
  parts: { left_y: number; width: number; rings: Ring[]; panels: Panel[] }[]; // each at its own ends
  entry: [Point, Point]; // where the wire meets the part, at its left and right end
  slits: { hole: number; left: [Point, Point]; right: [Point, Point] }[]; // cuts through the part to its holes
  path_left: Point[]; // where the wire passes the foam faces
  path_right: Point[];
  holders: Position[];
  times: number[]; // when the wire reaches each point, in seconds of cutting
  cutting_time: number;
  expected_deviation: number | null;
}

/** What the bodies of a STEP file look like, in the coordinates of the file. */
export interface Mesh { positions: number[]; indices: number[] }

export interface Direction { wire_axis: number[]; cuttable: boolean; panels: unknown[]; size: [number, number, number]; reason: string }
export interface StepFile {
  file: string;
  bodies: { name: string; size: [number, number, number]; mesh: Mesh; directions: Direction[] }[];
}

export interface Drawing { shape: OutlineShape; size: Point; ignored: string }

export interface Param { value: number; unit: string; confidence: string; note: string }
export interface MachineInfo { name: string; max_wire_power: number; letters: Record<Axis, string>; params: Record<string, Param> }

export interface Connection {
  target: 'simulator' | 'machine';
  via: 'usb' | 'network';
  device: string; // id of a UsbDevice, or '' for the only one there is
  host: string;
  port: number;
}

export interface UsbDevice { id: string; path: string; name: string }

export interface Setting { speed: number; power: number; kerf: number; lag: number }
/** Its own values are the normal setting. */
export interface Material extends Setting {
  id: string;
  name: string;
  careful: Setting | null; // null: the server fills in an estimate
  fast: Setting | null;
  photo: string; // data URL, or empty
  note: string;
}
/** What a test cut says about a foam. */
export interface FoamResult { careful: Setting; normal: Setting; fast: Setting; lag_known: boolean; warning: string }
export interface Project {
  id: string;
  spec: JobSpec;
  material: string | null;
  source: string; // file name of the first part
  waiting: BlockPart[]; // found no room in the block, so they are listed but not cut
  unfinished: boolean; // the last step of Prepare was never opened
  sketch: Point[];
  changed: number;
}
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

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  let response: Response;
  const raw = body === undefined || body instanceof Blob;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: raw ? undefined : { 'Content-Type': 'application/json' },
      body: raw ? body : JSON.stringify(body),
      signal,
    });
  } catch {
    signal?.throwIfAborted();
    throw new Error('HeatCut itself does not answer.');
  }
  setRemaining(Number(response.headers.get('X-Admin-Seconds') ?? 0));
  if (!response.ok) {
    const { detail, code } = ((await response.json().catch(() => null)) ?? {}) as { detail?: unknown; code?: string };
    if (code === 'admin_required') {
      await askForPin();
      return request(method, path, body, signal);
    }
    throw new Error(typeof detail === 'string' ? detail : 'Please check the values you entered.');
  }
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}

export const get = <T,>(path: string) => request<T>('GET', path);
export const put = (path: string, body: unknown) => request<void>('PUT', path, body);
/** Abort the signal when the answer is no longer needed, so that HeatCut does not work it out for nothing. */
export const post = <T = void,>(path: string, body?: unknown, signal?: AbortSignal) => request<T>('POST', path, body, signal);
export const remove = (path: string) => request<void>('DELETE', path);

/** Fetches a file from a USB stick in HeatCut's computer, as if it had been chosen on this device. */
export async function usbFile(stick: string, path: string, name: string): Promise<File> {
  try {
    const response = await fetch(`/api/usb/${stick}/file?path=${encodeURIComponent(path)}`);
    if (response.ok) return new File([await response.blob()], name);
  } catch { /* the same for the user */ }
  throw new Error('The file could not be read from the USB stick. Plug it in again.');
}

/** crypto.randomUUID exists only on https pages, and HeatCut is usually opened over http. */
export const newId = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('');
