<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import type { Session } from "../api";
import {
  createRegistrationInvite,
  getDashboardInvites,
  revokeRegistrationInvite,
  type CreatedRegistrationInvite,
  type DashboardInvitesResponse,
  type MemberRole,
  type ProjectInviteItem,
  type RegistrationInvite,
} from "../dashboardApi";
import ConfirmDialog from "./ConfirmDialog.vue";
import CopyButton from "./CopyButton.vue";
import SidebarIcon from "./SidebarIcon.vue";
import StatusBadge from "./StatusBadge.vue";
import { formatDate, formatDateTime } from "./shared";

const props = defineProps<{
  session: Session;
}>();

const data = ref<DashboardInvitesResponse | null>(null);
const loading = ref(true);
const creating = ref(false);
const showForm = ref(false);
const error = ref("");
const revealedInvite = ref<CreatedRegistrationInvite | null>(null);

const form = reactive({
  code: "",
  max_uses: "1",
  days: "7",
  initial_role: "" as "" | MemberRole,
  default_name: "",
  note: "",
});

const pendingRevoke = ref<RegistrationInvite | null>(null);
const revokingId = ref<number | null>(null);
const confirmDialog = ref<InstanceType<typeof ConfirmDialog> | null>(null);

async function load() {
  loading.value = true;
  error.value = "";
  try {
    data.value = await getDashboardInvites();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}

async function submitCreate() {
  const maxUses = Number(form.max_uses);
  if (!Number.isInteger(maxUses) || maxUses < 1 || maxUses > 1000) {
    error.value = "Max uses must be a whole number between 1 and 1000.";
    return;
  }
  const days = form.days.trim() === "" ? null : Number(form.days);
  if (days !== null && (!Number.isInteger(days) || days < 0 || days > 3650)) {
    error.value = "Expiration days must be a whole number between 0 and 3650.";
    return;
  }
  creating.value = true;
  error.value = "";
  try {
    const created = await createRegistrationInvite({
      ...(form.code.trim() ? { code: form.code.trim() } : {}),
      max_uses: maxUses,
      days,
      ...(form.initial_role ? { initial_role: form.initial_role } : {}),
      ...(form.default_name.trim() ? { default_name: form.default_name.trim() } : {}),
      ...(form.note.trim() ? { note: form.note.trim() } : {}),
    });
    revealedInvite.value = created;
    if (data.value) {
      data.value.registration_invites = [created, ...data.value.registration_invites];
    }
    form.code = "";
    form.max_uses = "1";
    form.days = "7";
    form.initial_role = "";
    form.default_name = "";
    form.note = "";
    showForm.value = false;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    creating.value = false;
  }
}

function promptRevoke(item: RegistrationInvite) {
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
    const updated = await revokeRegistrationInvite(target.id);
    if (data.value) {
      data.value.registration_invites = data.value.registration_invites.map((i) =>
        i.id === updated.id ? updated : i,
      );
    }
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    revokingId.value = null;
  }
}

function projectInviteStatus(item: ProjectInviteItem): string {
  if (item.accepted) return "accepted";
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
        <h1 class="dash-title">Invites</h1>
        <p class="dash-subtitle">
          Issue registration invite codes and review active project invitations.
        </p>
      </div>
      <div class="dash-header-actions">
        <button type="button" class="dash-btn" :disabled="loading" @click="load">
          <SidebarIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
        <button
          v-if="data?.can_manage_registration_invites"
          type="button"
          class="dash-btn dash-btn-primary"
          @click="showForm = !showForm"
        >
          <SidebarIcon :name="showForm ? 'close' : 'plus'" :size="15" />
          <span>{{ showForm ? "Cancel" : "Create Invite Code" }}</span>
        </button>
      </div>
    </div>

    <div v-if="error" class="dash-banner dash-banner-error" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="dash-btn dash-btn-sm" @click="error = ''">Dismiss</button>
    </div>

    <!-- One-time reveal banner -->
    <div v-if="revealedInvite" class="dash-banner dash-banner-warning" role="status">
      <div style="flex: 1 1 auto; min-width: 0">
        <strong>Save this invite code now — it won't be shown again.</strong>
        <div style="font-size: 13px; margin-top: 3px">
          Share this code with new creators so they can register via Google or GitHub.
        </div>
        <div class="dash-secret-box">
          <code class="dash-secret-value">{{ revealedInvite.code }}</code>
          <CopyButton
            :value="revealedInvite.code"
            label="Copy Code"
            aria-label="Copy generated invite code"
          />
        </div>
      </div>
      <button
        type="button"
        class="dash-btn dash-btn-sm"
        @click="revealedInvite = null"
      >
        Done
      </button>
    </div>

    <!-- Create invite code form -->
    <section v-if="showForm && data?.can_manage_registration_invites" class="dash-card">
      <div class="dash-card-header">
        <div>
          <h2 class="dash-card-title">Create Registration Invite Code</h2>
          <p class="dash-card-desc">
            Leave the custom code blank to generate a secure random invite code automatically.
          </p>
        </div>
      </div>

      <form @submit.prevent="submitCreate">
        <div class="dash-form-grid">
          <label class="dash-field">
            <span>Max uses</span>
            <input
              v-model="form.max_uses"
              type="number"
              min="1"
              max="1000"
              step="1"
              required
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
              placeholder="0 or blank for no expiry"
            />
          </label>

          <label class="dash-field">
            <span>Initial role</span>
            <select v-model="form.initial_role">
              <option value="">Default</option>
              <option value="creator">Creator</option>
              <option v-if="props.session.user?.staff" value="owner">Owner</option>
            </select>
            <span class="dash-field-hint">
              {{ props.session.user?.staff ? "Staff can assign Owner or Creator." : "Non-staff invites can assign Creator." }}
            </span>
          </label>

          <label class="dash-field">
            <span>Default display name (optional)</span>
            <input
              v-model="form.default_name"
              type="text"
              maxlength="64"
              placeholder="e.g. Guest Designer"
            />
          </label>

          <label class="dash-field">
            <span>Custom code (optional)</span>
            <input
              v-model="form.code"
              type="text"
              maxlength="64"
              spellcheck="false"
              autocomplete="off"
              placeholder="Leave blank to auto-generate"
            />
          </label>

          <label class="dash-field">
            <span>Note (optional)</span>
            <input
              v-model="form.note"
              type="text"
              maxlength="160"
              placeholder="Internal label or recipient note"
            />
          </label>
        </div>

        <div class="dash-form-actions">
          <button type="submit" class="dash-btn dash-btn-primary" :disabled="creating">
            {{ creating ? "Creating…" : "Generate Invite Code" }}
          </button>
          <button type="button" class="dash-btn" @click="showForm = false">
            Cancel
          </button>
        </div>
      </form>
    </section>

    <div v-if="loading && !data" class="dash-card" style="display: grid; gap: 10px">
      <div v-for="n in 4" :key="n" class="dash-skeleton" style="height: 36px"></div>
    </div>

    <template v-else-if="data">
      <!-- Registration Invite Codes -->
      <section class="dash-card">
        <div class="dash-card-header">
          <div>
            <h2 class="dash-card-title">Registration Invite Codes</h2>
            <p class="dash-card-desc">
              {{
                data.can_manage_registration_invites
                  ? "Codes allow new users to sign up on Coowatch using Google or GitHub."
                  : "Registration invite codes can only be issued by project owners or staff."
              }}
            </p>
          </div>
          <span v-if="data.can_manage_registration_invites" class="dash-table-muted">
            {{ data.registration_invites.length }} code{{ data.registration_invites.length === 1 ? "" : "s" }}
          </span>
        </div>

        <div v-if="!data.can_manage_registration_invites" class="dash-empty">
          <strong>Management restricted</strong>
          Contact a project owner or administrator if you need to issue registration invites.
        </div>

        <div v-else-if="!data.registration_invites.length" class="dash-empty">
          <strong>No invite codes yet</strong>
          Generate a registration invite code to onboard new collaborators.
        </div>

        <div
          v-else
          tabindex="0"
          role="region"
          aria-label="Registration invite codes"
          class="dash-table-wrap"
        >
          <table class="dash-table">
            <thead>
              <tr>
                <th>Prefix</th>
                <th>Uses</th>
                <th>Role</th>
                <th>Expires</th>
                <th>Note</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="inv in data.registration_invites" :key="inv.id">
                <th>
                  <span class="dash-mono">{{ inv.code_prefix }}</span>
                </th>
                <td data-label="Uses">
                  {{ inv.used_count }} / {{ inv.max_uses }}
                  <span class="dash-table-muted">({{ inv.remaining_uses }} left)</span>
                </td>
                <td data-label="Role">
                  <StatusBadge v-if="inv.initial_role" :label="inv.initial_role" />
                  <span v-else class="dash-table-muted">Default</span>
                </td>
                <td data-label="Expires" class="dash-table-muted" style="white-space: nowrap">
                  {{ inv.expires_at ? formatDate(inv.expires_at) : "Never" }}
                </td>
                <td data-label="Note">
                  <span v-if="inv.note || inv.default_name">
                    {{ inv.note || inv.default_name }}
                  </span>
                  <span v-else class="dash-table-muted">—</span>
                </td>
                <td data-label="Status">
                  <StatusBadge :label="inv.status" />
                </td>
                <td data-label="Actions">
                  <button
                    v-if="inv.status === 'active'"
                    type="button"
                    class="dash-btn dash-btn-sm dash-btn-danger"
                    :disabled="revokingId === inv.id"
                    @click="promptRevoke(inv)"
                  >
                    {{ revokingId === inv.id ? "Revoking…" : "Revoke" }}
                  </button>
                  <span v-else class="dash-table-muted">—</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- Project Invites -->
      <section class="dash-card">
        <div class="dash-card-header">
          <div>
            <h2 class="dash-card-title">Project Invitations</h2>
            <p class="dash-card-desc">
              Direct collaborator invites sent for projects you own or can access.
            </p>
          </div>
          <span class="dash-table-muted">
            {{ data.project_invites.length }} invite{{ data.project_invites.length === 1 ? "" : "s" }}
          </span>
        </div>

        <div v-if="!data.project_invites.length" class="dash-empty">
          <strong>No project invitations</strong>
          Project-specific invite links created inside Studio appear here.
        </div>

        <div
          v-else
          tabindex="0"
          role="region"
          aria-label="Project invitations"
          class="dash-table-wrap"
        >
          <table class="dash-table">
            <thead>
              <tr>
                <th>Project</th>
                <th>Recipient</th>
                <th>Created</th>
                <th>Expires</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="pi in data.project_invites" :key="pi.id">
                <th>{{ pi.project_name }}</th>
                <td data-label="Recipient">{{ pi.recipient_name || "—" }}</td>
                <td data-label="Created" class="dash-table-muted" style="white-space: nowrap">
                  {{ formatDateTime(pi.created) }}
                </td>
                <td data-label="Expires" class="dash-table-muted" style="white-space: nowrap">
                  {{ pi.expires ? formatDate(pi.expires) : "Never" }}
                </td>
                <td data-label="Status">
                  <StatusBadge :label="projectInviteStatus(pi)" />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>

    <ConfirmDialog
      ref="confirmDialog"
      title="Revoke invite code?"
      :message="
        pendingRevoke
          ? `Revoking invite code ${pendingRevoke.code_prefix} prevents anyone from using it to register. Existing accounts are not affected.`
          : 'This action cannot be undone.'
      "
      confirm-label="Revoke Code"
      cancel-label="Keep Code"
      danger
      @confirm="confirmRevoke"
      @cancel="pendingRevoke = null"
    />
  </div>
</template>
