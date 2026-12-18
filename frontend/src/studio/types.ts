import { api } from "../api";
export interface Layer {
  id: string;
  type: "image" | "time" | "date";
  anchor: number[];
  size?: number;
  locked?: boolean;
  asset?: string;
  fit?: "cover";
  crop?: number[];
  font?: "round" | "square";
  format?: "HH:mm" | "dd";
  color?: string;
}
export interface Design {
  schemaVersion: number;
  profileVersion: number;
  target: string;
  theme?: string;
  layers: Layer[];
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
  };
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
export interface Studio {
  id: string;
  head: string | null;
  draft: Draft;
  template: Design;
  other: Version | null;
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
  assets: {
    id: string;
    author: string;
    user: string;
    digest: string;
    license: null | {
      proof: string;
      region: string;
      commercial: boolean;
      remix: boolean;
      expires: string | null;
    };
  }[];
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
  ({ time: "Time", date: "Date", image: "Background" })[l.type];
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
