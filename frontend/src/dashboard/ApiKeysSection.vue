<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import {
  createApiKey,
  listApiKeys,
  revokeApiKey,
  type ApiKeyItem,
  type ApiKeyScope,
  type CreatedApiKey,
} from "../dashboardApi";
import ConfirmDialog from "./ConfirmDialog.vue";
import CopyButton from "./CopyButton.vue";
import SidebarIcon from "./SidebarIcon.vue";
import StatusBadge from "./StatusBadge.vue";
import { formatDate, formatRelativeTime } from "./shared";

const ALL_SCOPES: { id: ApiKeyScope; label: string; hint: string }[] = [
  { id: "read", label: "Read", hint: "Inspect projects & releases" },
  { id: "write", label: "Write", hint: "Upload & modify resources" },
  { id: "studio", label: "Studio", hint: "Edit design revisions" },
  { id: "build", label: "Build", hint: "Trigger cloud builds" },
  { id: "publish", label: "Publish", hint: "Submit release packages" },
];

const keys = ref<ApiKeyItem[]>([]);
const loading = ref(true);
const creating = ref(false);
const showForm = ref(false);
const error = ref("");
const revealedKey = ref<CreatedApiKey | null>(null);

const form = reactive({
  name: "",
  scopes: ["read"] as ApiKeyScope[],
  days: "" as string,
});

const pendingRevoke = ref<ApiKeyItem | null>(null);
const revokingId = ref<string | null>(null);
const confirmDialog = ref<InstanceType<typeof ConfirmDialog> | null>(null);

function toggleScope(scope: ApiKeyScope) {
  const idx = form.scopes.indexOf(scope);
  if (idx >= 0) {
    if (form.scopes.length === 1) return;
    form.scopes.splice(idx, 1);
  } else {
    form.scopes.push(scope);
  }
}

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const result = await listApiKeys();
    keys.value = result.items;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}

async function submitCreate() {
  const name = form.name.trim();
  if (!name) {
    error.value = "Enter a name for this API key.";
    return;
  }
  const parsedDays = form.days.trim() === "" ? null : Number(form.days);
  if (parsedDays !== null && (!Number.isInteger(parsedDays) || parsedDays < 0 || parsedDays > 3650)) {
    error.value = "Expiration days must be a whole number between 0 and 3650.";
    return;
  }
  creating.value = true;
  error.value = "";
  try {
    const created = await createApiKey({
      name,
      scopes: [...form.scopes],
      days: parsedDays,
    });
    revealedKey.value = created;
    keys.value = [created, ...keys.value];
    form.name = "";
    form.scopes = ["read"];
    form.days = "";
    showForm.value = false;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    creating.value = false;
  }
}

function promptRevoke(item: ApiKeyItem) {
  pendingRevoke.value = item;
  confirmDialog.value?.open();
}

async function confirmRevoke() {
  const target = pendingRevoke.value;
  pendingRevoke.value = null;
  if (!target) return;
  revokingId.value = target.id;
  error.value = "";
  try {
    const updated = await revokeApiKey(target.id);
    keys.value = keys.value.map((k) => (k.id === updated.id ? updated : k));
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    revokingId.value = null;
  }
}

function keyStatus(item: ApiKeyItem): string {
  if (item.revoked) return "revoked";
  if (item.active) return "active";
  return "expired";
}

onMounted(load);
</script>

<template>
  <div class="dash-content">
    <div class="dash-header">
      <div>
        <h1 class="dash-title">API Keys</h1>
        <p class="dash-subtitle">
          Create and revoke scoped API keys for automated watch face workflows.
        </p>
      </div>
      <div class="dash-header-actions">
        <button type="button" class="dash-btn" :disabled="loading" @click="load">
          <SidebarIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
        <button
          type="button"
          class="dash-btn dash-btn-primary"
          @click="showForm = !showForm"
        >
          <SidebarIcon :name="showForm ? 'close' : 'plus'" :size="15" />
          <span>{{ showForm ? "Cancel" : "Create API Key" }}</span>
        </button>
      </div>
    </div>

    <div v-if="error" class="dash-banner dash-banner-error" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="dash-btn dash-btn-sm" @click="error = ''">Dismiss</button>
    </div>

    <!-- One-time reveal banner -->
    <div v-if="revealedKey" class="dash-banner dash-banner-warning" role="status">
      <div style="flex: 1 1 auto; min-width: 0">
        <strong>Save your new API key now — it won't be shown again.</strong>
        <div style="font-size: 13px; margin-top: 3px">
          Key <strong>{{ revealedKey.name }}</strong> ({{ revealedKey.key_prefix }}) is ready to use.
        </div>
        <div class="dash-secret-box">
          <code class="dash-secret-value">{{ revealedKey.secret }}</code>
          <CopyButton
            :value="revealedKey.secret"
            label="Copy Key"
            aria-label="Copy generated API key secret"
          />
        </div>
      </div>
      <button
        type="button"
        class="dash-btn dash-btn-sm"
        @click="revealedKey = null"
      >
        Done
      </button>
    </div>

    <!-- Create form -->
    <section v-if="showForm" class="dash-card">
      <div class="dash-card-header">
        <div>
          <h2 class="dash-card-title">Create API Key</h2>
          <p class="dash-card-desc">Choose a descriptive label and the minimum scopes required.</p>
        </div>
      </div>

      <form @submit.prevent="submitCreate">
        <div class="dash-form-grid">
          <label class="dash-field">
            <span>Key name</span>
            <input
              v-model="form.name"
              type="text"
              maxlength="80"
              required
              placeholder="e.g. CI Build Runner"
              autofocus
            />
          </label>

          <label class="dash-field">
            <span>Expires in (days)</span>
            <input
              v-model="form.days"
              type="number"
              min="0"
              max="3650"
              step="1"
              placeholder="Optional (leave blank for no expiry)"
            />
            <span class="dash-field-hint">0 or blank means no automatic expiration.</span>
          </label>

          <div class="dash-field dash-field-full">
            <span>Scopes</span>
            <div class="dash-checkbox-grid">
              <label
                v-for="scope in ALL_SCOPES"
                :key="scope.id"
                class="dash-checkbox-item"
              >
                <input
                  type="checkbox"
                  :checked="form.scopes.includes(scope.id)"
                  @change="toggleScope(scope.id)"
                />
                <span>
                  <strong style="display: block; color: #14273c">{{ scope.label }}</strong>
                  <span style="font-size: 11.5px; color: #6b7c93">{{ scope.hint }}</span>
                </span>
              </label>
            </div>
          </div>
        </div>

        <div class="dash-form-actions">
          <button
            type="submit"
            class="dash-btn dash-btn-primary"
            :disabled="creating || !form.name.trim()"
          >
            {{ creating ? "Creating…" : "Generate Key" }}
          </button>
          <button
            type="button"
            class="dash-btn"
            @click="showForm = false"
          >
            Cancel
          </button>
        </div>
      </form>
    </section>

    <!-- Keys table -->
    <section class="dash-card">
      <div class="dash-card-header">
        <div>
          <h2 class="dash-card-title">Issued Keys</h2>
          <p class="dash-card-desc">
            Secrets are hashed server-side and never displayed after creation.
          </p>
        </div>
        <span class="dash-table-muted">{{ keys.length }} key{{ keys.length === 1 ? "" : "s" }}</span>
      </div>

      <div v-if="loading && !keys.length" style="display: grid; gap: 10px">
        <div v-for="n in 3" :key="n" class="dash-skeleton" style="height: 36px"></div>
      </div>

      <div v-else-if="!keys.length" class="dash-empty">
        <strong>No API keys yet</strong>
        Create a scoped API key to authenticate scripts or build automation.
      </div>

      <div
        v-else
        tabindex="0"
        role="region"
        aria-label="API keys"
        class="dash-table-wrap"
      >
        <table class="dash-table">
          <thead>
            <tr>
              <th>Name</th>
              <th>Prefix</th>
              <th>Scopes</th>
              <th>Created</th>
              <th>Last Used</th>
              <th>Expires</th>
              <th>Status</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="key in keys" :key="key.id">
              <th>{{ key.name }}</th>
              <td data-label="Prefix">
                <span class="dash-mono">{{ key.key_prefix }}</span>
              </td>
              <td data-label="Scopes">
                <div class="dash-chip-list">
                  <span v-for="scope in key.scopes" :key="scope" class="dash-chip">
                    {{ scope }}
                  </span>
                </div>
              </td>
              <td data-label="Created" class="dash-table-muted" style="white-space: nowrap">
                {{ formatDate(key.created) }}
              </td>
              <td data-label="Last Used" class="dash-table-muted" style="white-space: nowrap">
                {{ formatRelativeTime(key.last_used_at) }}
              </td>
              <td data-label="Expires" class="dash-table-muted" style="white-space: nowrap">
                {{ key.expires_at ? formatDate(key.expires_at) : "Never" }}
              </td>
              <td data-label="Status">
                <StatusBadge :label="keyStatus(key)" />
              </td>
              <td data-label="Actions">
                <button
                  v-if="!key.revoked"
                  type="button"
                  class="dash-btn dash-btn-sm dash-btn-danger"
                  :disabled="revokingId === key.id"
                  @click="promptRevoke(key)"
                >
                  {{ revokingId === key.id ? "Revoking…" : "Revoke" }}
                </button>
                <span v-else class="dash-table-muted">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <ConfirmDialog
      ref="confirmDialog"
      title="Revoke API key?"
      :message="
        pendingRevoke
          ? `Revoking “${pendingRevoke.name}” (${pendingRevoke.key_prefix}) immediately disables any integration using it. This cannot be undone.`
          : 'This action cannot be undone.'
      "
      confirm-label="Revoke Key"
      cancel-label="Keep Key"
      danger
      @confirm="confirmRevoke"
      @cancel="pendingRevoke = null"
    />
  </div>
</template>
