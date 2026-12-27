import { api, type Platform } from "../api";
export type LayerType =
  | "image"
  | "time"
  | "date"
  | "hand"
  | "metric"
  | "arc"
  | "complication"
  | "animation";
export type AodStyle = "keep" | "dim" | "outline" | "hide";
export type ComplicationSlotType =
  | "SHORT_TEXT"
  | "LONG_TEXT"
  | "RANGED_VALUE"
  | "SMALL_IMAGE"
  | "MONOCHROMATIC_IMAGE";
export type ComplicationSupportedType = ComplicationSlotType | "EMPTY";
export type ComplicationProvider =
  | "BATTERY"
  | "STEP_COUNT"
  | "HEART_RATE"
  | "DATE"
  | "NEXT_EVENT"
  | "WEATHER"
  | "EMPTY";
export type MetricBinding =
  | "battery_pct"
  | "steps"
  | "heart_rate"
  | "calories"
  | "weather_temp"
  | "body_battery";
export type ArcBinding = "battery_pct" | "steps" | "heart_rate" | "calories";
export type FallbackBinding = ArcBinding | "none";
export interface AodConfig {
  enabled: boolean;
  maxOnPixelRatio?: number;
  dimColor?: string;
  pixelShift?: boolean;
}
export interface Layer {
  id: string;
  type: LayerType;
  anchor: number[];
  size?: number;
  locked?: boolean;
  aodVisible?: boolean;
  aodStyle?: AodStyle;
  aodColor?: string;
  asset?: string;
  fit?: "cover" | "contain";
  crop?: number[];
  font?: "round" | "square";
  format?: "HH:mm" | "HH:mm:ss" | "hh:mm" | "dd" | "MM-dd" | "EEE dd" | "yyyy-MM-dd";
  color?: string;
  unit?: "hour" | "minute" | "second";
  length?: number;
  width?: number;
  pivotRadius?: number;
  binding?: MetricBinding;
  template?: string;
  fallback?: FallbackBinding;
  radius?: number;
  stroke?: number;
  startAngle?: number;
  sweepAngle?: number;
  trackColor?: string;
  goal?: number;
  expression?: string;
  slotId?: number;
  slotType?: ComplicationSlotType;
  supportedTypes?: ComplicationSupportedType[];
  defaultProvider?: ComplicationProvider;
  backgroundColor?: string;
  label?: string;
  frames?: string[];
  fps?: number;
  loop?: boolean;
}
export interface Design {
  schemaVersion: number;
  profileVersion: number;
  target: string;
  theme?: string;
  aod?: AodConfig;
  layers: Layer[];
}
export interface GarminDeviceDiagnostic {
  bucket: string;
  screen_type?: string;
  palette_colors?: number;
  dither?: boolean;
  low_memory_mode?: boolean;
  disabled_layers?: string[];
  estimated_bytes: number;
  limit_bytes: number;
  ratio: number;
  status: "ok" | "warning" | "error" | string;
}
export interface BuildDiagnostics {
  package_name?: string;
  target_devices?: string[];
  buckets?: string[];
  error?: string;
  errors?: string[];
  warnings?: string[];
  validator_errors?: string[];
  license_errors?: string[];
  aod_on_pixel_ratio?: number;
  devices?: Record<string, GarminDeviceDiagnostic>;
  release_error?: string;
  [key: string]: unknown;
}
export interface Build {
  id: string;
  revision: string;
  platform?: string;
  target_format: string;
  signing_mode: string;
  target_devices?: string[];
  state: string;
  package_name: string;
  version_name: string;
  version_code: number;
  register_release?: boolean;
  validation_token: string;
  diagnostics: BuildDiagnostics;
  compiler_version: string;
  artifact: string | null;
  release: string | null;
  created: string;
  finished_at: string | null;
}
export interface Draft {
  id: string;
  etag: number;
  cff: Design;
  base: string | null;
  source: string | null;
}
export interface Version {
  id: string;
  seq: number;
  author: string;
  note: string;
  minutes: number;
  main: boolean;
  parent: string | null;
  source: string | null;
  cff: Design;
  digest: string;
  contributors: string[];
}
export interface Job {
  id: string;
  kind: string;
  prompt: string;
  state: string;
  model: string;
  result: {
    assets?: string[];
    blocks?: string[];
    warnings?: string[];
    test?: string;
    diagnostics?: BuildDiagnostics;
  };
}
export interface DeriveResult {
  id: string;
  variant: string;
  draft: Draft;
  revision: Version;
  warnings: string[];
}
export interface Snapshot {
  id: string;
  digest: string;
  state: string;
  signed: string[];
  document: {
    name: string;
    version: string;
    publisher: string;
    price_minor: number;
    currency: string;
    region: string;
    fee_bps: number;
    agreement: string;
    device: string;
    watch_os: string;
    phone_os: string;
    differences: string;
    artifact: string;
    design: string;
    warning_reason: string;
    authors: { name: string; id: string; bps: number }[];
    assets: {
      layer: string;
      proof: string;
      region: string;
      commercial: boolean;
    }[];
    base: string;
    dependencies: string;
    notes: string;
  };
}
export interface StudioAsset {
  id: string;
  author: string;
  user: string;
  size?: number;
  created?: string;
  digest: string;
  license: null | {
    proof: string;
    region: string;
    commercial: boolean;
    remix: boolean;
    expires: string | null;
  };
}
export interface Studio {
  id: string;
  head: string | null;
  draft: Draft;
  template: Design;
  other: Version | null;
  sources?: Partial<Record<"huawei" | "apple" | "wearos" | "garmin", Version>>;
  current: Version | null;
  count: number;
  minutes: number;
  next_history: string | null;
  next_assets: string | null;
  restricted: string[];
  history: Version[];
  members: { id: string; name: string; role: string }[];
  links: { id: string; name: string; active: boolean; expires: string }[];
  proposals: {
    id: string;
    revision: string;
    state: string;
    conflicts: string[];
    base: { seq: number; cff: Design } | null;
  }[];
  assets: StudioAsset[];
  jobs: Job[];
  quota: number;
  external: boolean;
  model: string;
  snapshot: Snapshot | null;
}
export const proxy = (id: string) => "/api/v1/assets/" + id + "/proxy";
export const art = (id: string) => "/api/v1/assets/" + id + "/file";
export const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value));
export const themes: Record<string, string> = {
  tide: "Tide",
  dusk: "Dusk",
  jade: "Jade",
  ember: "Ember",
  ink: "Ink",
};
export const layerName = (l: Layer) =>
  ({
    time: "Time",
    date: "Date",
    image: "Background",
    hand: "Hand",
    metric: "Metric",
    arc: "Arc",
    complication: "Complication",
    animation: "Animation",
  })[l.type];

export interface MasterSyncVersionSummary {
  id: string | null;
  seq: number | null;
  platform?: Platform;
  cff: Design;
}

export interface MasterSyncPreview {
  source: MasterSyncVersionSummary & {
    id: string;
    seq: number;
    platform: Platform;
  };
  base: MasterSyncVersionSummary;
  head: MasterSyncVersionSummary;
  proposed: { cff: Design };
  merged: { cff: Design };
  conflicts: string[];
  changed_layers: string[];
  preserved_overrides: string[];
  warnings: string[];
}

export interface MasterSyncApplyResult {
  id: string;
  variant: string;
  draft: Draft | null;
  revision: Version;
  warnings: string[];
  changed_layers: string[];
  preserved_overrides: string[];
}

export interface GarminDeviceInfo {
  name: string;
  bucket: string;
  width: number;
  height: number;
  memory_limit_bytes: number;
  screen_type?: "amoled" | "mip" | string;
  palette_colors?: number;
  dither?: boolean;
}

export interface CompilerDevicesResponse {
  garmin_devices: Record<string, GarminDeviceInfo>;
  garmin_buckets: Record<string, [number, number]>;
  toolchains?: Record<string, unknown>;
}
export async function waitJob(job: Job) {
  for (let i = 0; i < 40 && ["queued", "running"].includes(job.state); i++) {
    await new Promise((r) => setTimeout(r, Math.min(2000 + 1000 * i, 10000)));
    job = await api<Job>("jobs/" + job.id);
  }
  return job;
}

export interface Thread {
  comments: {
    id: string;
    revision: string;
    layer: string;
    body: string;
    author: string;
    user: string;
    blocking: boolean;
    resolved: boolean;
    position: number[];
  }[];
  next_comments: string | null;
}

export type EditorTab =
  | "Design"
  | "Assets"
  | "Multi-OS Preview"
  | "Master Sync"
  | "Versions & Collaboration"
  | "Preflight & Sign-off";

export type StudioTab = EditorTab | "Packages & Tests";

export const STUDIO_TABS: readonly { id: StudioTab; label: string }[] = [
  { id: "Design", label: "Design" },
  { id: "Assets", label: "Assets" },
  { id: "Multi-OS Preview", label: "Multi-OS Preview" },
  { id: "Master Sync", label: "Master Sync" },
  { id: "Versions & Collaboration", label: "Versions & Collaboration" },
  { id: "Preflight & Sign-off", label: "Preflight & Sign-off" },
  { id: "Packages & Tests", label: "Packages & Tests" },
];

export interface EditorStatus {
  headSeq: number | null;
  label: string;
  busy: boolean;
}
