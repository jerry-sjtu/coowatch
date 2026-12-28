import type {
  Build,
  CompilerDevicesResponse,
  DeriveResult,
  MasterSyncApplyResult,
  MasterSyncPreview,
} from "./studio/types";
export type Platform = "huawei" | "apple" | "wearos" | "garmin";
export type BuildTargetFormat =
  | "wearos_wff_apk"
  | "wearos_wff_aab"
  | "garmin_iq"
  | "garmin_prg";
export type BuildSigningMode = "debug" | "platform_store" | "platform_push";
export type FinanceTemplate = "huawei-v1" | "garmin-v1";
export interface ImportTemplateConfig {
  header: string;
  publishers: string[];
}
export interface ImportBatch {
  id: string;
  publisher: string;
  period: string;
  currency: string;
  created: string;
  simulation: boolean;
  template?: FinanceTemplate;
}
export interface ImportLine {
  id: string;
  posting: string | null;
  original?: string;
  category?: string;
  fee?: string;
  number: number;
  source: string;
  external_id: string;
  region: string;
  sold_at: string;
  gross_minor?: number | null;
  commission_minor?: number | null;
  net_minor: number;
  refund_window_ends?: string | null;
  status: string;
  can_dismiss: boolean;
  hold_batch: string | null;
  reason: string;
  snapshot: string | null;
  version: string;
  reference: string;
}
export interface ImportPreview extends ImportBatch {
  lines: ImportLine[];
  review: boolean;
  total: number;
  pending: number;
  posted: number;
  duplicates: number;
  file_hash: string;
  digest: string;
}
export interface ImportsResponse {
  publishers: string[];
  header: string;
  templates?: Record<string, ImportTemplateConfig>;
  batches: ImportBatch[];
}
export interface ImportCsvPayload {
  template?: FinanceTemplate;
  publisher: string;
  period: string;
  currency: string;
  simulation: boolean;
  csv: string;
}
export interface CreateBuildPayload {
  revision: string;
  target_format: BuildTargetFormat;
  signing_mode: BuildSigningMode;
  target_devices?: string[];
  version_name?: string;
  version_code?: number;
  register_release?: boolean;
}
export type { Build };
export type Project = { id: string; name: string; role: string };
export type Session = {
  csrf: string;
  providers: string[];
  demo?: boolean;
  user: null | {
    id: string;
    name: string;
    staff: boolean;
    identities: string[];
    projects: Project[];
  };
};
interface Entry {
  id: string;
  created: string;
  author: string;
}
export interface BatchDeviceOverride {
  device: string;
  watch_os?: string;
  phone_os?: string;
  result?: string;
  notes?: string;
  photo?: string;
}
export interface BatchDeviceTestPayload {
  photo: string;
  watch_os: string;
  phone_os?: string;
  result: string;
  notes: string;
  tested_at: string;
  devices: (string | BatchDeviceOverride)[];
}
export interface BatchDeviceTestResponse {
  batch_id: string;
  count: number;
  tests: Test[];
  digest: string;
}
export interface Test extends Entry {
  device: string;
  watch_os: string;
  phone_os: string;
  result: string;
  notes: string;
  photo: string;
  tested_at: string;
  batch_id?: string | null;
}
interface Trial extends Entry {
  qualification: string;
  report_sample: string;
  status: string;
  reference: string;
  evidence: string;
}
export interface Release extends Entry {
  revision: string | null;
  seq: number | null;
  next_tests: string | null;
  next_trials: string | null;
  platform: Platform;
  name: string;
  version: string;
  artifact: string;
  digest: string;
  publisher: string;
  region: string;
  base: string;
  dependencies: string;
  tests: Test[];
  trials: Trial[];
}
export interface Workspace {
  heads: Partial<Record<Platform, { id: string; seq: number }>>;
  next_releases: Record<Platform, string | null>;
  enabled: Platform[];
  releases: Release[];
}
type Asset = { id: string; url: string; state: string; reason: string };
let csrf = "";
export function getCsrf(): string {
  return csrf;
}
export async function api<T>(
  path: string,
  data?: object,
  key: string = crypto.randomUUID(),
  etag?: number,
  method = "POST",
  options?: { keepalive?: boolean },
): Promise<T> {
  const keepalive = options?.keepalive ? { keepalive: true } : {};
  const r = await fetch(
    "/api/v1/" + path,
    data
      ? {
          method,
          ...keepalive,
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrf,
            "Idempotency-Key": key,
            ...(etag
              ? {
                  "If-Match":
                    String.fromCharCode(34) + etag + String.fromCharCode(34),
                }
              : {}),
          },
          body: JSON.stringify(data),
        }
      : keepalive,
  );
  if (r.ok && r.status === 204) return undefined as T;
  const payload = await r.json().catch(() => null);
  if (!r.ok || !payload) {
    const detail = payload?.details as Record<string, unknown> | undefined;
    throw new ApiError(
      r.status,
      detail &&
        !("current_head" in detail) &&
        !detail.detail &&
        Object.keys(detail).length
        ? Object.values(detail).flat().join(" ")
        : payload?.message || "Request failed; please refresh and try again",
      payload?.code,
      detail,
    );
  }
  if (payload.csrf) csrf = payload.csrf;
  return payload;
}
export async function upload(
  file: File,
  project: string,
  kind: string,
  progress: (s: string) => void,
) {
  if (!file.size || file.size > 32 * 1024 * 1024)
    throw new Error("Select a non-empty file up to 32 MB");
  progress("Uploading…");
  let a = await api<Asset>("assets/uploads", {
    project,
    kind,
    size: file.size,
  });
  const headers: Record<string, string> = {
    "Content-Type": "application/octet-stream",
  };
  if (a.url.startsWith("/")) headers["X-CSRFToken"] = csrf;
  const put = await fetch(a.url, { method: "PUT", headers, body: file });
  if (!put.ok) throw new Error("Upload failed; please select the file again");
  progress("Verifying…");
  const path = "assets/" + a.id;
  a = await api<Asset>(path + "/complete", {});
  for (let i = 0; a.state === "checking" && i < 25; i++) {
    await new Promise((resolve) =>
      setTimeout(resolve, Math.min(2000 + i * 1000, 10000)),
    );
    a = await api<Asset>(path);
  }
  if (a.state !== "ready")
    throw new Error(
      a.state === "failed"
        ? "File verification failed; check format and content (" + a.reason + ")"
        : "Verification timed out; ensure the background worker is running",
    );
  return a.id;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public code?: string,
    public details?: Record<string, unknown>,
  ) {
    super(message);
  }
}

export function createBuild(
  projectId: string,
  payload: CreateBuildPayload,
  key?: string,
) {
  return api<Build>("projects/" + projectId + "/builds", payload, key);
}

export async function listBuilds(projectId: string, platform?: Platform) {
  const query = platform ? "?platform=" + encodeURIComponent(platform) : "";
  const result = await api<Build[] | { builds: Build[] }>(
    "projects/" + projectId + "/builds" + query,
  );
  return Array.isArray(result) ? result : (result.builds ?? []);
}

export function getBuild(buildId: string) {
  return api<Build>("builds/" + buildId);
}

export const buildDownloadUrl = (buildId: string) =>
  "/api/v1/builds/" + buildId + "/download";

export function deriveGarmin(
  projectId: string,
  sourcePlatform?: Platform,
  key?: string,
) {
  return api<DeriveResult>(
    "projects/" + projectId + "/studio/garmin/derive",
    sourcePlatform ? { source_platform: sourcePlatform } : {},
    key,
  );
}

export function previewMasterSync(
  projectId: string,
  targetPlatform: Platform,
  sourcePlatform: Platform,
  choices: Record<string, string> = {},
) {
  return api<MasterSyncPreview>(
    "projects/" + projectId + "/studio/" + targetPlatform + "/sync/preview",
    { source_platform: sourcePlatform, choices },
  );
}

export function applyMasterSync(
  projectId: string,
  targetPlatform: Platform,
  payload: {
    source_platform: Platform;
    expected_head?: string | null;
    choices?: Record<string, string>;
    note?: string;
  },
  key?: string,
) {
  return api<MasterSyncApplyResult>(
    "projects/" + projectId + "/studio/" + targetPlatform + "/sync",
    payload,
    key,
  );
}

export function recordBatchDeviceTests(
  releaseId: string,
  payload: BatchDeviceTestPayload,
  key?: string,
) {
  return api<BatchDeviceTestResponse>(
    "releases/" + releaseId + "/tests/batch",
    payload,
    key,
  );
}

export function getCompilerDevices() {
  return api<CompilerDevicesResponse>("compiler/devices");
}

export const exportRevisionUrl = (revisionId: string) =>
  "/api/v1/revisions/" + revisionId + "/export";

export function listImports() {
  return api<ImportsResponse>("imports");
}

export function importCsv(payload: ImportCsvPayload, key?: string) {
  return api<ImportPreview>("imports", payload, key);
}
