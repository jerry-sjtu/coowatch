<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { api, upload } from "../api";
import {
  art,
  proxy,
  waitJob,
  type Job,
  type Studio,
  type StudioAsset,
} from "./types";

const props = defineProps<{
  data: Studio;
  project: string;
  projectName: string;
  user: string;
  owner: boolean;
  usedAssetIds: string[];
  canInsert: boolean;
}>();

const emit = defineEmits<{
  insert: [assetId: string];
  refresh: [];
  more: [];
}>();

type FilterMode = "all" | "licensed" | "unlicensed" | "commercial" | "remix";

const progress = ref("");
const error = ref("");
const notice = ref("");
const prompt = ref("");
const consent = ref(false);
const rights = ref("");
const confirmDelete = ref("");
const dragging = ref(false);
const query = ref("");
const filter = ref<FilterMode>("all");

let alive = true;
onUnmounted(() => {
  alive = false;
});

const states: Record<string, string> = {
  queued: "Queued",
  running: "Generating",
  failed: "Generation failed",
  review: "Pending manual review",
  done: "Done",
};

const filterOptions: readonly { id: FilterMode; label: string }[] = [
  { id: "all", label: "All" },
  { id: "licensed", label: "Licensed" },
  { id: "unlicensed", label: "Needs License" },
  { id: "commercial", label: "Commercial" },
  { id: "remix", label: "Remixable" },
];

const usedSet = computed(() => new Set(props.usedAssetIds));

const stats = computed(() => {
  const total = props.data.assets.length;
  const licensed = props.data.assets.filter((a) => Boolean(a.license)).length;
  return { total, licensed, unlicensed: total - licensed };
});

function isExpired(a: StudioAsset): boolean {
  if (!a.license?.expires) return false;
  return new Date(a.license.expires).getTime() <= Date.now();
}

const filteredAssets = computed(() => {
  const q = query.value.trim().toLowerCase();
  return props.data.assets.filter((a) => {
    if (filter.value === "licensed" && !a.license) return false;
    if (filter.value === "unlicensed" && a.license) return false;
    if (filter.value === "commercial" && !a.license?.commercial) return false;
    if (filter.value === "remix" && !a.license?.remix) return false;
    if (!q) return true;
    return (
      a.author.toLowerCase().includes(q) ||
      a.id.toLowerCase().includes(q) ||
      (a.license?.proof || "").toLowerCase().includes(q)
    );
  });
});

function formatBytes(bytes?: number): string {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDate(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

async function perform(fn: () => Promise<void>) {
  if (progress.value) return;
  progress.value = "Processing…";
  error.value = "";
  notice.value = "";
  try {
    await fn();
    if (alive) emit("refresh");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    progress.value = "";
  }
}

async function uploadFiles(files: FileList | File[] | null | undefined) {
  const list = files ? Array.from(files) : [];
  if (!list.length) return;
  await perform(async () => {
    let lastId = "";
    let uploadedCount = 0;
    for (let i = 0; i < list.length; i++) {
      const file = list[i];
      const prefix =
        list.length > 1 ? `(${i + 1}/${list.length}) ${file.name} · ` : "";
      lastId = await upload(file, props.project, "artwork", (s) => {
        progress.value = prefix + s;
      });
      uploadedCount++;
    }
    if (alive && lastId) {
      rights.value = lastId;
      notice.value =
        uploadedCount > 1
          ? `Uploaded ${uploadedCount} assets. Register licenses so they can be exported or shared.`
          : "Asset uploaded. Register its license to enable export and sharing.";
    }
  });
}

function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement;
  const files = input.files;
  void uploadFiles(files);
  input.value = "";
}

function onDrop(e: DragEvent) {
  dragging.value = false;
  if (progress.value) return;
  void uploadFiles(e.dataTransfer?.files);
}

async function sendAiJob(path: string, body: object) {
  await perform(async () => {
    const bytes = new TextEncoder().encode(
      JSON.stringify([props.user, props.project, path, body]),
    );
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const slot =
      "coowatch:pending:" +
      Array.from(hash, (b) => b.toString(16).padStart(2, "0")).join("");
    const key = sessionStorage.getItem(slot) ?? crypto.randomUUID();
    sessionStorage.setItem(slot, key);
    const j = await api<Job>(path, body, key);
    progress.value = "Generating; you can continue working";
    emit("refresh");
    const done = await waitJob(j);
    if (["done", "failed", "review"].includes(done.state)) {
      sessionStorage.removeItem(slot);
    }
    if (done.state !== "done") {
      error.value = states[done.state] || "Generation failed";
    } else if (path.endsWith("/upscale")) {
      notice.value = "HD artwork added to project assets.";
    }
  });
}

async function registerLicense(e: Event) {
  const form = new FormData(e.currentTarget as HTMLFormElement);
  const targetId = rights.value;
  if (!targetId) return;
  await perform(async () => {
    const expires = String(form.get("expires") || "");
    await api(
      "projects/" + props.project + "/assets/" + targetId + "/license",
      {
        region: form.get("region"),
        proof: form.get("proof"),
        commercial: form.has("commercial"),
        remix: form.has("remix"),
        expires: expires ? new Date(expires).toISOString() : null,
      },
    );
    rights.value = "";
    notice.value = "License registered.";
  });
}

async function removeAsset(assetId: string) {
  await perform(async () => {
    await api("projects/" + props.project + "/assets/" + assetId + "/delete", {});
    confirmDelete.value = "";
    if (rights.value === assetId) rights.value = "";
    notice.value = "Asset removed from project.";
  });
}

onMounted(() => {
  const job = props.data.jobs.find((j) =>
    ["running", "queued"].includes(j.state),
  );
  if (job) {
    void perform(async () => {
      await waitJob(job);
    });
  }
});
</script>

<template>
  <section class="assets-workspace" aria-labelledby="assets-heading">
    <header class="box assets-header">
      <div class="assets-header-top">
        <div>
          <h2 id="assets-heading">Project Assets</h2>
          <p class="assets-sub">
            Shared image materials for <strong>{{ projectName }}</strong> across Huawei
            Watch, Apple Watch, Wear OS, and Garmin.
          </p>
        </div>
        <div class="assets-metrics" aria-label="Asset summary">
          <span class="metric-pill">{{ stats.total }} Loaded</span>
          <span class="metric-pill is-ok">{{ stats.licensed }} Licensed</span>
          <span v-if="stats.unlicensed" class="metric-pill is-warn">
            {{ stats.unlicensed }} Needs License
          </span>
        </div>
      </div>

      <div class="assets-intake">
        <div
          class="dropzone"
          :class="{ 'is-dragging': dragging, 'is-busy': !!progress }"
          @dragover.prevent="dragging = true"
          @dragleave.prevent="dragging = false"
          @drop.prevent="onDrop"
        >
          <input
            id="project-asset-upload"
            class="visually-hidden"
            type="file"
            multiple
            accept="image/png,image/jpeg,image/webp"
            :disabled="!!progress"
            @change="onFileChange"
          />
          <label for="project-asset-upload" class="dropzone-label">
            <svg
              viewBox="0 0 24 24"
              width="24"
              height="24"
              fill="none"
              stroke="currentColor"
              stroke-width="1.7"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path d="M12 16V4m0 0-4 4m4-4 4 4" />
              <path d="M4 16.5v1.75A1.75 1.75 0 0 0 5.75 20h12.5A1.75 1.75 0 0 0 20 18.25V16.5" />
            </svg>
            <span class="dropzone-title">
              Drop images here or <u>browse files</u>
            </span>
            <span class="dropzone-hint">
              PNG, JPEG, or WebP · transparent PNG supported · up to 32 MB each
            </span>
          </label>
        </div>

        <details class="ai-panel">
          <summary>Generate Background Artwork · {{ data.quota }} left</summary>
          <form
            class="ai-form"
            aria-label="Generate background artwork"
            @submit.prevent="sendAiJob('ai/jobs', { project, prompt, consent })"
          >
            <small class="ai-model-hint">{{
              data.external
                ? data.model
                : "Local procedural samples · External model not configured"
            }}</small>
            <div class="field-group">
              <label for="asset-ai-prompt">Prompt</label>
              <textarea
                id="asset-ai-prompt"
                name="prompt"
                v-model="prompt"
                rows="2"
                required
                maxlength="800"
                placeholder="Deep blue ocean, moon below, open sky at top"
              />
            </div>
            <label v-if="data.external" class="check">
              <input name="consent" type="checkbox" v-model="consent" required />
              Allow sending prompt and selected candidate to the generation service
            </label>
            <button
              type="submit"
              class="primary"
              :disabled="!!progress || !prompt.trim() || (data.external && !consent)"
            >
              Generate 2 Candidates
            </button>
          </form>
          <div v-for="j in data.jobs" :key="j.id" class="ai-job">
            <small>
              {{ j.kind === "preview" ? "Preview" : "Upscale" }} ·
              {{ states[j.state] || j.state }} · {{ j.prompt }}
            </small>
            <div v-if="j.kind === 'preview' && j.state === 'done'" class="ai-candidates">
              <button
                v-for="cid in j.result.assets"
                :key="cid"
                type="button"
                :disabled="!!progress"
                @click="sendAiJob('ai/jobs/' + j.id + '/upscale', { asset: cid })"
              >
                <img :src="art(cid)" alt="Generated candidate" />
                <span>Upscale HD</span>
              </button>
            </div>
            <button
              v-if="j.state === 'failed'"
              type="button"
              :disabled="!!progress"
              @click="sendAiJob('ai/jobs/' + j.id + '/retry', {})"
            >
              Retry
            </button>
          </div>
        </details>
      </div>

      <p v-if="progress" class="notice" role="status" aria-live="polite">
        {{ progress }}
      </p>
      <p v-if="notice" class="notice" role="status" aria-live="polite">
        {{ notice }}
      </p>
      <p v-if="error" role="alert">{{ error }}</p>
    </header>

    <div class="box assets-gallery-shell">
      <search class="assets-toolbar" aria-label="Filter project assets">
        <div class="search-field">
          <label for="asset-search" class="visually-hidden">Search assets</label>
          <input
            id="asset-search"
            type="search"
            name="q"
            v-model="query"
            autocorrect="off"
            autocapitalize="none"
            spellcheck="false"
            placeholder="Filter by author, ID, or license proof…"
          />
        </div>
        <div class="filter-pills" role="group" aria-label="Filter by license status">
          <button
            v-for="opt in filterOptions"
            :key="opt.id"
            type="button"
            :aria-pressed="filter === opt.id"
            @click="filter = opt.id"
          >
            {{ opt.label }}
          </button>
        </div>
      </search>

      <div v-if="!filteredAssets.length" class="assets-empty">
        <p v-if="!data.assets.length">
          No assets in this project yet. Upload PNG, JPEG, or WebP images above to use as
          backgrounds, icons, or animation frames across all watch platforms.
        </p>
        <p v-else>No assets match the current filter.</p>
      </div>

      <div v-else class="assets-grid">
        <article
          v-for="a in filteredAssets"
          :key="a.id"
          class="asset-card"
        >
          <img
            class="asset-thumb"
            :src="proxy(a.id)"
            loading="lazy"
            :alt="'Asset ' + a.id.slice(0, 8) + ' uploaded by ' + a.author"
          />

          <header class="asset-card-head">
            <div class="asset-card-title-row">
              <strong>{{ a.author }}</strong>
              <code class="asset-id">{{ a.id.slice(0, 8) }}</code>
            </div>
            <div class="asset-meta">
              <span v-if="a.size">{{ formatBytes(a.size) }}</span>
              <span v-if="a.size && a.created">·</span>
              <span v-if="a.created">{{ formatDate(a.created) }}</span>
            </div>
            <div class="asset-badges">
              <span v-if="usedSet.has(a.id)" class="badge badge-used">In Draft</span>
              <template v-if="a.license">
                <span v-if="isExpired(a)" class="badge badge-warn">Expired</span>
                <span class="badge" :class="a.license.commercial ? 'badge-ok' : ''">
                  {{ a.license.commercial ? "Commercial" : "Non-commercial" }}
                </span>
                <span class="badge" :class="a.license.remix ? 'badge-ok' : 'badge-warn'">
                  {{ a.license.remix ? "Remixable" : "No remix" }}
                </span>
              </template>
              <span v-else class="badge badge-warn">Unlicensed</span>
            </div>
          </header>

          <form
            v-if="rights === a.id && !a.license"
            class="license-form"
            :aria-label="'Register license for asset ' + a.id.slice(0, 8)"
            @submit.prevent="registerLicense"
          >
            <div class="field-group">
              <label :for="'proof-' + a.id">Source &amp; License Proof *</label>
              <input
                :id="'proof-' + a.id"
                name="proof"
                required
                maxlength="300"
                placeholder="Original work or license proof ID"
              />
            </div>
            <div class="field-group">
              <label :for="'region-' + a.id">Region (* for all) *</label>
              <input
                :id="'region-' + a.id"
                name="region"
                value="*"
                required
                maxlength="64"
              />
            </div>
            <div class="field-group">
              <label :for="'expires-' + a.id">Expiration (optional)</label>
              <input :id="'expires-' + a.id" name="expires" type="date" />
            </div>
            <label class="check">
              <input name="commercial" type="checkbox" />
              Allow commercial use
            </label>
            <label class="check">
              <input name="remix" type="checkbox" />
              Allow remixing
            </label>
            <div class="license-actions">
              <button type="submit" class="primary" :disabled="!!progress">
                Confirm License
              </button>
              <button
                type="button"
                :disabled="!!progress"
                @click="rights = ''"
              >
                Cancel
              </button>
            </div>
          </form>

          <footer class="asset-card-actions">
            <button
              type="button"
              class="primary"
              :disabled="
                !canInsert || (a.license?.remix === false && a.user !== user)
              "
              @click="emit('insert', a.id)"
            >
              + Insert to Design
            </button>

            <button
              v-if="!a.license && a.user === user"
              type="button"
              :aria-expanded="rights === a.id"
              @click="rights = rights === a.id ? '' : a.id"
            >
              {{ rights === a.id ? "Close License" : "Register License" }}
            </button>

            <a
              v-if="owner"
              class="action-link"
              :href="art(a.id)"
              :download="a.id.slice(0, 8) + '.png'"
            >
              Download
            </a>

            <template v-if="owner || a.user === user">
              <template v-if="confirmDelete === a.id">
                <button
                  type="button"
                  class="danger"
                  :disabled="!!progress"
                  @click="removeAsset(a.id)"
                >
                  Confirm Delete
                </button>
                <button
                  type="button"
                  :disabled="!!progress"
                  @click="confirmDelete = ''"
                >
                  Cancel
                </button>
              </template>
              <button
                v-else
                type="button"
                class="plain-danger"
                :disabled="!!progress"
                @click="confirmDelete = a.id"
              >
                Delete
              </button>
            </template>
          </footer>
        </article>
      </div>

      <div v-if="data.next_assets" class="assets-more">
        <button type="button" :disabled="!!progress" @click="emit('more')">
          Load more assets
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.assets-workspace {
  display: grid;
  gap: 16px;
  min-width: 0;
}

.assets-header {
  container: assets-header / inline-size;
  gap: 14px;
}

.assets-header-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.assets-header h2 {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
  color: #14273c;
}

.assets-sub {
  margin: 4px 0 0;
  font-size: 13px;
  color: #5c6c81;
}

.assets-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.metric-pill {
  display: inline-flex;
  align-items: center;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  color: #32465e;
  background: #edf2f8;
  border: 1px solid #dfe6f0;
}

.metric-pill.is-ok {
  color: #166534;
  background: #ecfdf3;
  border-color: #bbf7d0;
}

.metric-pill.is-warn {
  color: #9a3412;
  background: #fff7ed;
  border-color: #fed7aa;
}

.assets-intake {
  display: grid;
  grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}

@container assets-header (inline-size < 720px) {
  .assets-intake {
    grid-template-columns: minmax(0, 1fr);
  }
}

.dropzone {
  border: 1.5px dashed #97adc8;
  border-radius: 12px;
  background: #f8fbff;
  transition:
    border-color 0.14s ease,
    background-color 0.14s ease;
}

.dropzone.is-dragging {
  border-color: #145ede;
  background: #eaf2ff;
}

.dropzone.is-busy {
  opacity: 0.65;
}

.dropzone:has(input:focus-visible) {
  outline: 2px solid #145ede;
  outline-offset: 2px;
}

.dropzone-label {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 24px 16px;
  text-align: center;
  cursor: pointer;
  color: #1c55ba;
}

.dropzone-title {
  font-size: 14px;
  font-weight: 600;
  color: #14273c;
}

.dropzone-title u {
  color: #145ede;
  text-underline-offset: 3px;
}

.dropzone-hint {
  font-size: 12px;
  color: #5c6c81;
}

.visually-hidden {
  position: absolute;
  clip-path: inset(50%);
  overflow: hidden;
  width: 1px;
  height: 1px;
  margin: -1px;
  padding: 0;
  border: 0;
  white-space: nowrap;
}

.ai-panel {
  border: 1px solid #dfe6f0;
  border-radius: 12px;
  padding: 12px 14px;
  background: #fbfdff;
}

.ai-panel summary {
  font-size: 13.5px;
  font-weight: 600;
  color: #14273c;
  cursor: pointer;
}

.ai-form {
  margin-top: 10px;
  display: grid;
  gap: 10px;
}

.ai-model-hint {
  display: block;
  font-size: 12px;
  color: #5c6c81;
}

.field-group {
  display: grid;
  gap: 4px;
}

.ai-job {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid #e5eaf1;
  display: grid;
  gap: 8px;
}

.ai-candidates {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.ai-candidates button {
  display: grid;
  gap: 4px;
  padding: 6px;
  justify-items: center;
}

.ai-candidates img {
  display: block;
  width: 100%;
  aspect-ratio: 1 / 1;
  object-fit: cover;
  border-radius: 6px;
}

.assets-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.search-field {
  flex: 1 1 240px;
  min-width: 0;
}

.search-field input {
  width: 100%;
}

.filter-pills {
  display: flex;
  flex-wrap: wrap;
  flex-wrap: balance;
  gap: 6px;
}

.filter-pills button {
  padding: 6px 11px;
  font-size: 12.5px;
}

.assets-empty {
  padding: 28px 16px;
  text-align: center;
  border-radius: 12px;
  background: #f8fafd;
  border: 1px dashed #d9e1ec;
  color: #5c6c81;
}

.assets-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
  gap: 16px;
  align-items: start;
}

.asset-card {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px;
  padding: 12px;
  border-radius: 14px;
  border: 1px solid #e5eaf1;
  background: #fff;
  min-width: 0;
}

.asset-thumb {
  display: block;
  width: 100%;
  aspect-ratio: 1 / 1;
  object-fit: contain;
  border-radius: 10px;
  background-color: #f1f5f9;
  background-image:
    linear-gradient(45deg, #e2e8f0 25%, transparent 25%),
    linear-gradient(-45deg, #e2e8f0 25%, transparent 25%),
    linear-gradient(45deg, transparent 75%, #e2e8f0 75%),
    linear-gradient(-45deg, transparent 75%, #e2e8f0 75%);
  background-size: 14px 14px;
  background-position:
    0 0,
    0 7px,
    7px -7px,
    -7px 0;
  border: 1px solid #e5eaf1;
}

.asset-card-head {
  display: grid;
  gap: 5px;
}

.asset-card-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.asset-card-title-row strong {
  font-size: 13.5px;
  color: #14273c;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.asset-id {
  font-size: 11.5px;
  color: #5c6c81;
  background: #f1f5f9;
  padding: 1px 6px;
  border-radius: 5px;
  flex-shrink: 0;
}

.asset-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  font-size: 12px;
  color: #5c6c81;
}

.asset-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  color: #475569;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
}

.badge-ok {
  color: #166534;
  background: #ecfdf3;
  border-color: #bbf7d0;
}

.badge-warn {
  color: #9a3412;
  background: #fff7ed;
  border-color: #fed7aa;
}

.badge-used {
  color: #145ede;
  background: #eaf2ff;
  border-color: #bfdbfe;
}

.license-form {
  display: grid;
  gap: 8px;
  padding: 10px;
  border-radius: 10px;
  background: #f8fafd;
  border: 1px solid #dfe6f0;
}

.license-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.asset-card-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  padding-top: 6px;
  border-top: 1px solid #eef2f7;
}

.asset-card-actions button,
.action-link {
  font-size: 12.5px;
  padding: 6px 10px;
  border-radius: 8px;
}

.action-link {
  display: inline-flex;
  align-items: center;
  text-decoration: none;
  color: #32465e;
  background: #fff;
  border: 1px solid #d9e1ec;
}

.action-link:hover {
  background: #eaf2ff;
  border-color: #bed2ec;
  color: #145ede;
}

.plain-danger {
  color: #b42318;
  background: #fff;
  border: 1px solid #f2cfca;
}

.plain-danger:hover:not(:disabled) {
  background: #fff5f5;
}

.danger {
  color: #fff;
  background: #b42318;
  border: 1px solid #b42318;
}

.assets-more {
  display: flex;
  justify-content: center;
  padding-top: 4px;
}
</style>
