<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import type { Session } from "../api";
import {
  getDashboardSettings,
  updateDashboardDisplayName,
  type DashboardSettings,
} from "../dashboardApi";
import CopyButton from "./CopyButton.vue";
import SidebarIcon from "./SidebarIcon.vue";
import StatusBadge from "./StatusBadge.vue";

const props = defineProps<{
  session: Session;
}>();

const emit = defineEmits<{
  refreshSession: [];
}>();

const settings = ref<DashboardSettings | null>(null);
const displayName = ref(props.session.user?.name ?? "");
const loading = ref(true);
const saving = ref(false);
const error = ref("");
const success = ref("");

const providerLabels: Record<string, string> = {
  google: "Google",
  apple: "Apple ID",
  github: "GitHub",
};

const identities = computed(() =>
  settings.value?.identities ?? props.session.user?.identities ?? [],
);

const providers = computed(() =>
  settings.value?.providers ?? props.session.providers ?? [],
);

const publicId = computed(() =>
  settings.value?.public_id ?? props.session.user?.id ?? "",
);

const isStaff = computed(() =>
  settings.value?.staff ?? props.session.user?.staff ?? false,
);

// Show Google, GitHub, and Apple ID only if already linked on this account
const visibleProviders = computed(() => {
  const list: { key: string; label: string; linked: boolean; available: boolean }[] = [];
  for (const key of ["google", "apple", "github"]) {
    const linked = identities.value.includes(key);
    if (key === "apple" && !linked) continue;
    list.push({
      key,
      label: providerLabels[key] ?? key,
      linked,
      available: providers.value.includes(key),
    });
  }
  return list;
});

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const result = await getDashboardSettings();
    settings.value = result;
    displayName.value = result.display_name;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}

async function saveDisplayName() {
  const trimmed = displayName.value.trim();
  if (!trimmed) {
    error.value = "Display name cannot be empty.";
    return;
  }
  saving.value = true;
  error.value = "";
  success.value = "";
  try {
    const updated = await updateDashboardDisplayName(trimmed);
    settings.value = updated;
    displayName.value = updated.display_name;
    success.value = "Display name updated.";
    emit("refreshSession");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    saving.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="dash-content">
    <div class="dash-header">
      <div>
        <h1 class="dash-title">Settings</h1>
        <p class="dash-subtitle">
          Manage your profile, Coowatch ID, and linked sign-in identities.
        </p>
      </div>
      <div class="dash-header-actions">
        <a v-if="isStaff" href="/admin/" class="dash-btn">
          <SidebarIcon name="shield" :size="15" />
          <span>Admin Console</span>
          <SidebarIcon name="external" :size="13" />
        </a>
      </div>
    </div>

    <div v-if="error" class="dash-banner dash-banner-error" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="dash-btn dash-btn-sm" @click="error = ''">Dismiss</button>
    </div>

    <div v-if="success" class="dash-banner dash-banner-success" role="status">
      <span>{{ success }}</span>
      <button type="button" class="dash-btn dash-btn-sm" @click="success = ''">Dismiss</button>
    </div>

    <section class="dash-card">
      <div class="dash-card-header">
        <div>
          <h2 class="dash-card-title">Profile</h2>
          <p class="dash-card-desc">
            Your display name appears in Studio, reviews, activity logs, and project member lists.
          </p>
        </div>
      </div>

      <form class="dash-form-grid" @submit.prevent="saveDisplayName">
        <label class="dash-field">
          <span>Display name</span>
          <div class="dash-inline-row">
            <input
              v-model="displayName"
              type="text"
              maxlength="64"
              required
              placeholder="Your display name"
              :disabled="loading || saving"
            />
            <button
              type="submit"
              class="dash-btn dash-btn-primary"
              :disabled="loading || saving || !displayName.trim()"
            >
              {{ saving ? "Saving…" : "Save" }}
            </button>
          </div>
          <span class="dash-field-hint">Up to 64 characters.</span>
        </label>

        <label class="dash-field">
          <span>Coowatch ID</span>
          <div class="dash-inline-row">
            <input
              :value="publicId"
              type="text"
              readonly
              class="dash-mono"
              @focus="($event.target as HTMLInputElement).select()"
            />
            <CopyButton
              :value="publicId"
              aria-label="Copy Coowatch ID"
            />
          </div>
          <span class="dash-field-hint">Share with a project owner to receive collaborator invites.</span>
        </label>
      </form>
    </section>

    <section class="dash-card">
      <div class="dash-card-header">
        <div>
          <h2 class="dash-card-title">Sign-in Identities</h2>
          <p class="dash-card-desc">
            Verify an existing identity before linking or unlinking another provider. Unlinking requires signing in again.
          </p>
        </div>
      </div>

      <div
        tabindex="0"
        role="region"
        aria-label="Linked sign-in identities"
        class="dash-table-wrap"
      >
        <table class="dash-table">
          <thead>
            <tr>
              <th>Provider</th>
              <th>Status</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in visibleProviders" :key="item.key">
              <th>{{ item.label }}</th>
              <td data-label="Status">
                <StatusBadge
                  :label="item.linked ? 'Linked' : 'Not linked'"
                  :tone="item.linked ? 'success' : 'neutral'"
                />
              </td>
              <td data-label="Actions">
                <div class="dash-identity-actions">
                  <template v-if="item.linked">
                    <form :action="`/auth/${item.key}/start`" method="post">
                      <input
                        type="hidden"
                        name="csrfmiddlewaretoken"
                        :value="props.session.csrf"
                      />
                      <input type="hidden" name="purpose" value="reauth" />
                      <button
                        type="submit"
                        class="dash-btn dash-btn-sm"
                        :disabled="!item.available"
                      >
                        Verify
                      </button>
                    </form>
                    <form :action="`/auth/${item.key}/unbind`" method="post">
                      <input
                        type="hidden"
                        name="csrfmiddlewaretoken"
                        :value="props.session.csrf"
                      />
                      <input type="hidden" name="purpose" value="unbind" />
                      <button
                        type="submit"
                        class="dash-btn dash-btn-sm dash-btn-danger"
                        :disabled="identities.length <= 1"
                        :title="
                          identities.length <= 1
                            ? 'Keep at least one linked identity'
                            : `Unlink ${item.label}`
                        "
                      >
                        Unlink
                      </button>
                    </form>
                  </template>
                  <form v-else :action="`/auth/${item.key}/start`" method="post">
                    <input
                      type="hidden"
                      name="csrfmiddlewaretoken"
                      :value="props.session.csrf"
                    />
                    <input type="hidden" name="purpose" value="bind" />
                    <button
                      type="submit"
                      class="dash-btn dash-btn-sm dash-btn-primary"
                      :disabled="!item.available"
                    >
                      Link
                    </button>
                  </form>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>
