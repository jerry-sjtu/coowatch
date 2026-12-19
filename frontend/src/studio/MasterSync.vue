<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  ApiError,
  applyMasterSync,
  previewMasterSync,
  type Platform,
} from "../api";
import type {
  MasterSyncApplyResult,
  MasterSyncPreview,
  Version,
} from "./types";
import Face from "./Face.vue";

const props = defineProps<{
  projectId: string;
  platform: Platform;
  sources?: Partial<Record<Platform, Version>>;
  owner: boolean;
  synced: boolean;
  currentHeadId: string | null;
}>();

const emit = defineEmits<{
  synced: [MasterSyncApplyResult];
}>();

const PLATFORM_NAMES: Record<Platform, string> = {
  wearos: "Wear OS",
  garmin: "Garmin",
  huawei: "Huawei",
  apple: "Apple",
};

const availableSources = computed<Platform[]>(() => {
  const entries = Object.keys(props.sources || {}) as Platform[];
  const filtered = entries.filter((p) => p !== props.platform && props.sources?.[p]);
  return filtered.sort((a, b) => {
    if (a === "wearos") return -1;
    if (b === "wearos") return 1;
    return a.localeCompare(b);
  });
});

const sourcePlatform = ref<Platform | "">("");
const choices = ref<Record<string, string>>({});
const note = ref("");
const preview = ref<MasterSyncPreview | null>(null);
const loading = ref(false);
const applying = ref(false);
const error = ref("");
const notice = ref("");

watch(
  availableSources,
  (list) => {
    if (!list.length) {
      sourcePlatform.value = "";
      preview.value = null;
      return;
    }
    if (!sourcePlatform.value || !list.includes(sourcePlatform.value)) {
      sourcePlatform.value = list[0];
    }
  },
  { immediate: true },
);

let previewReq = 0;
async function loadPreview(options?: { preserveError?: boolean }) {
  if (!sourcePlatform.value) {
    preview.value = null;
    return;
  }
  const reqId = ++previewReq;
  loading.value = true;
  if (!options?.preserveError) error.value = "";
  try {
    const res = await previewMasterSync(
      props.projectId,
      props.platform,
      sourcePlatform.value,
      choices.value,
    );
    if (reqId !== previewReq) return;
    preview.value = res;
  } catch (e) {
    if (reqId !== previewReq) return;
    preview.value = null;
    if (!options?.preserveError || !error.value) {
      error.value = (e as Error).message;
    }
  } finally {
    if (reqId === previewReq) loading.value = false;
  }
}

watch(
  () => [sourcePlatform.value, props.platform, props.currentHeadId],
  () => {
    choices.value = {};
    notice.value = "";
    void loadPreview();
  },
  { immediate: true },
);

function setChoice(key: string, val: string) {
  if (!val) {
    const next = { ...choices.value };
    delete next[key];
    choices.value = next;
  } else {
    choices.value = { ...choices.value, [key]: val };
  }
  void loadPreview();
}

function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) {
    return "[" + value.map(canonicalJson).join(",") + "]";
  }
  if (value && typeof value === "object") {
    const obj = value as Record<string, unknown>;
    return (
      "{" +
      Object.keys(obj)
        .sort()
        .map((k) => JSON.stringify(k) + ":" + canonicalJson(obj[k]))
        .join(",") +
      "}"
    );
  }
  return JSON.stringify(value);
}

const isAlreadyUpToDate = computed(() => {
  if (!preview.value) return false;
  return (
    preview.value.head.id !== null &&
    canonicalJson(preview.value.merged.cff) ===
      canonicalJson(preview.value.head.cff)
  );
});

const unresolvedConflicts = computed(() => preview.value?.conflicts ?? []);

async function syncNow() {
  if (!sourcePlatform.value || !preview.value || !props.owner || applying.value)
    return;
  applying.value = true;
  error.value = "";
  notice.value = "";
  try {
    const result = await applyMasterSync(props.projectId, props.platform, {
      source_platform: sourcePlatform.value,
      expected_head: preview.value.head.id,
      choices: choices.value,
      note: note.value.trim(),
    });
    note.value = "";
    choices.value = {};
    notice.value = `Synced from ${PLATFORM_NAMES[sourcePlatform.value]} v${preview.value.source.seq} -> v${result.revision.seq}`;
    emit("synced", result);
    await loadPreview();
  } catch (e) {
    error.value = (e as Error).message;
    if (e instanceof ApiError && (e.code === "HEAD_CHANGED" || e.status === 409)) {
      choices.value = {};
      await loadPreview({ preserveError: true });
    }
  } finally {
    applying.value = false;
  }
}
</script>

<template>
  <section class="box master-sync">
    <div class="row">
      <div>
        <h3>Cross-Platform Master Sync · Target: {{ PLATFORM_NAMES[platform] }}</h3>
        <small>
          Three-way merge brings in changed layers from a master variant while preserving
          target-platform overrides.
        </small>
      </div>
      <div class="row" v-if="availableSources.length">
        <label>
          Source Master
          <select v-model="sourcePlatform" :disabled="loading || applying">
            <option v-for="p in availableSources" :key="p" :value="p">
              {{ PLATFORM_NAMES[p] }} (v{{ sources?.[p]?.seq }})
            </option>
          </select>
        </label>
        <button :disabled="loading || applying" @click="loadPreview()">
          {{ loading ? "Comparing…" : "Refresh Diff" }}
        </button>
      </div>
    </div>

    <p v-if="!availableSources.length" class="notice">
      No committed mainline versions exist on other platforms yet. Save a mainline version
      on Wear OS, Garmin, Huawei, or Apple first to sync from it.
    </p>

    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status" class="notice">{{ notice }}</p>

    <template v-if="preview">
      <div class="compare quad">
        <div>
          <Face :design="preview.base.cff" />
          <small>
            Base ·
            {{ preview.base.seq ? "from source v" + preview.base.seq : "Platform template" }}
          </small>
        </div>
        <div>
          <Face :design="preview.head.cff" />
          <small>
            Current {{ PLATFORM_NAMES[platform] }} ·
            {{ preview.head.seq ? "v" + preview.head.seq : "Uncommitted template" }}
          </small>
        </div>
        <div>
          <Face :design="preview.proposed.cff" />
          <small>
            Proposed from {{ PLATFORM_NAMES[preview.source.platform] }} v{{
              preview.source.seq
            }}
          </small>
        </div>
        <div>
          <Face :design="preview.merged.cff" />
          <small>Merged Result</small>
        </div>
      </div>

      <div class="pair">
        <div class="panel sync-meta">
          <strong>Changed Layers ({{ preview.changed_layers.length }})</strong>
          <div v-if="preview.changed_layers.length" class="chips">
            <span
              v-for="lid in preview.changed_layers"
              :key="'chg-' + lid"
              class="badge badge-changed"
            >
              {{ lid }}
            </span>
          </div>
          <small v-else>No layer updates pending.</small>
        </div>

        <div class="panel sync-meta">
          <strong>Preserved Overrides ({{ preview.preserved_overrides.length }})</strong>
          <div v-if="preview.preserved_overrides.length" class="chips">
            <span
              v-for="lid in preview.preserved_overrides"
              :key="'ovr-' + lid"
              class="badge badge-preserved"
            >
              {{ lid }}
            </span>
          </div>
          <small v-else>No target-specific overrides differed from base.</small>
        </div>
      </div>

      <div v-if="preview.warnings.length" class="notice">
        <strong>Mapping &amp; Fallback Warnings</strong>
        <p v-for="(w, idx) in preview.warnings" :key="'sw-' + idx">• {{ w }}</p>
      </div>

      <div v-if="unresolvedConflicts.length || Object.keys(choices).length" class="panel">
        <h3>Resolve Merge Conflicts</h3>
        <small>
          Both the target mainline and the source master modified these keys since the last
          sync. Choose which version to keep:
        </small>
        <div class="pair">
          <label
            v-for="key in Array.from(
              new Set([...unresolvedConflicts, ...Object.keys(choices)]),
            )"
            :key="'cf-' + key"
          >
            Conflict · {{ key }}
            <select
              :value="choices[key] || ''"
              :disabled="applying"
              @change="setChoice(key, ($event.target as HTMLSelectElement).value)"
            >
              <option value="">Select resolution…</option>
              <option value="main">Keep current {{ PLATFORM_NAMES[platform] }}</option>
              <option value="proposal">
                Use {{ PLATFORM_NAMES[preview.source.platform] }} master
              </option>
            </select>
          </label>
        </div>
      </div>

      <div class="row sync-actions">
        <label style="flex: 1">
          Sync Note (optional)
          <input
            v-model="note"
            maxlength="300"
            :disabled="!owner || applying"
            :placeholder="`Synced from ${PLATFORM_NAMES[preview.source.platform]} v${preview.source.seq}`"
          />
        </label>
        <button
          v-if="owner"
          class="primary"
          :disabled="
            !synced ||
            loading ||
            applying ||
            unresolvedConflicts.length > 0 ||
            isAlreadyUpToDate
          "
          @click="syncNow"
        >
          {{
            applying
              ? "Syncing…"
              : isAlreadyUpToDate
                ? "Already Up to Date"
                : "Sync from Master"
          }}
        </button>
        <small v-else>Only the project owner can apply Master Sync to mainline.</small>
      </div>
    </template>
  </section>
</template>
