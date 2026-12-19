import type { Build } from "./studio/types";
export type Platform = "huawei" | "apple" | "wearos";
export type BuildTargetFormat = "wearos_wff_apk" | "wearos_wff_aab";
export type BuildSigningMode = "debug" | "platform_store" | "platform_push";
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
interface Test extends Entry {
  device: string;
  watch_os: string;
  phone_os: string;
  result: string;
  notes: string;
  photo: string;
  tested_at: string;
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
    const detail = payload?.details;
    throw new ApiError(
      r.status,
      detail &&
        !detail.current_head &&
        !detail.detail &&
        Object.keys(detail).length
        ? Object.values(detail).flat().join(" ")
        : payload?.message || "Request failed; please refresh and try again",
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
