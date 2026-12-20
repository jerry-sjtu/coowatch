<script setup lang="ts">
import { onMounted, ref } from "vue";
import {
  getDashboardMembers,
  removeMember,
  updateMemberRole,
  type MemberItem,
  type MemberProjectGroup,
  type MemberRole,
} from "../dashboardApi";
import ConfirmDialog from "./ConfirmDialog.vue";
import SidebarIcon from "./SidebarIcon.vue";
import StatusBadge from "./StatusBadge.vue";
import { humanizeLabel, type DashboardSection } from "./shared";

const emit = defineEmits<{
  navigate: [section: DashboardSection];
  studio: [];
}>();

const projects = ref<MemberProjectGroup[]>([]);
const loading = ref(true);
const error = ref("");
const notice = ref("");
const busyMemberId = ref<number | null>(null);

const pendingRemove = ref<{ project: MemberProjectGroup; member: MemberItem } | null>(null);
const confirmDialog = ref<InstanceType<typeof ConfirmDialog> | null>(null);

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const result = await getDashboardMembers();
    projects.value = result.projects;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}

async function changeRole(project: MemberProjectGroup, member: MemberItem, nextRole: MemberRole) {
  if (member.role === nextRole) return;
  busyMemberId.value = member.id;
  error.value = "";
  notice.value = "";
  try {
    const updated = await updateMemberRole(member.id, nextRole);
    project.owner_count = updated.owner_count;
    project.members = project.members.map((m) =>
      m.id === updated.id ? { ...m, role: updated.role } : m,
    );
    notice.value = `Updated ${member.name}'s role in ${project.name} to ${humanizeLabel(updated.role)}.`;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busyMemberId.value = null;
  }
}

function promptRemove(project: MemberProjectGroup, member: MemberItem) {
  pendingRemove.value = { project, member };
  confirmDialog.value?.open();
}

async function confirmRemove() {
  const target = pendingRemove.value;
  pendingRemove.value = null;
  if (!target) return;
  busyMemberId.value = target.member.id;
  error.value = "";
  notice.value = "";
  try {
    const res = await removeMember(target.member.id);
    target.project.owner_count = res.owner_count;
    target.project.members = target.project.members.filter((m) => m.id !== target.member.id);
    notice.value = `Removed ${target.member.name} from ${target.project.name}.`;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busyMemberId.value = null;
  }
}

function isLastOwner(project: MemberProjectGroup, member: MemberItem): boolean {
  return member.role === "owner" && project.owner_count <= 1;
}

onMounted(load);
</script>

<template>
  <div class="dash-content">
    <div class="dash-header">
      <div>
        <h1 class="dash-title">Members</h1>
        <p class="dash-subtitle">
          Manage collaborators and roles across your watch face projects.
        </p>
      </div>
      <div class="dash-header-actions">
        <button type="button" class="dash-btn" :disabled="loading" @click="load">
          <SidebarIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
        <button type="button" class="dash-btn" @click="emit('navigate', 'invites')">
          <SidebarIcon name="invites" :size="15" />
          <span>Invites</span>
        </button>
      </div>
    </div>

    <div class="dash-banner dash-banner-info">
      <span>
        Need to add someone? Share a project invite link from
        <button
          type="button"
          class="dash-btn dash-btn-sm"
          style="margin: 0 2px; vertical-align: baseline"
          @click="emit('studio')"
        >
          Studio
        </button>
        or issue a new registration code in the
        <button
          type="button"
          class="dash-btn dash-btn-sm"
          style="margin: 0 2px; vertical-align: baseline"
          @click="emit('navigate', 'invites')"
        >
          Invites
        </button>
        tab.
      </span>
    </div>

    <div v-if="error" class="dash-banner dash-banner-error" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="dash-btn dash-btn-sm" @click="error = ''">Dismiss</button>
    </div>

    <div v-if="notice" class="dash-banner dash-banner-success" role="status">
      <span>{{ notice }}</span>
      <button type="button" class="dash-btn dash-btn-sm" @click="notice = ''">Dismiss</button>
    </div>

    <div v-if="loading && !projects.length" class="dash-card" style="display: grid; gap: 10px">
      <div v-for="n in 4" :key="n" class="dash-skeleton" style="height: 36px"></div>
    </div>

    <div v-else-if="!projects.length" class="dash-card dash-empty">
      <strong>No accessible projects</strong>
      Create a watch face in Studio or accept a collaborator invite to manage members.
    </div>

    <section
      v-for="project in projects"
      :key="project.id"
      class="dash-card"
    >
      <div class="dash-card-header">
        <div>
          <h2 class="dash-card-title">{{ project.name }}</h2>
          <p class="dash-card-desc">
            {{ project.members.length }} member{{ project.members.length === 1 ? "" : "s" }} ·
            {{ project.owner_count }} owner{{ project.owner_count === 1 ? "" : "s" }}
            <template v-if="!project.can_manage"> · Read-only view</template>
          </p>
        </div>
        <StatusBadge :label="project.my_role" />
      </div>

      <div
        tabindex="0"
        role="region"
        :aria-label="`Members of ${project.name}`"
        class="dash-table-wrap"
      >
        <table class="dash-table">
          <thead>
            <tr>
              <th>Member</th>
              <th>Role</th>
              <th>Identities</th>
              <th v-if="project.can_manage">Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="member in project.members" :key="member.id">
              <th>
                <span>{{ member.name }}</span>
                <span v-if="member.is_self" class="dash-chip" style="margin-left: 8px">You</span>
              </th>
              <td data-label="Role">
                <select
                  v-if="project.can_manage"
                  class="dash-table-select"
                  :aria-label="`Role for ${member.name} in ${project.name}`"
                  :value="member.role"
                  :disabled="busyMemberId === member.id || isLastOwner(project, member)"
                  :title="isLastOwner(project, member) ? 'At least one owner must remain' : undefined"
                  @change="
                    changeRole(
                      project,
                      member,
                      ($event.target as HTMLSelectElement).value as MemberRole,
                    )
                  "
                >
                  <option value="owner">Owner</option>
                  <option value="creator">Creator</option>
                </select>
                <StatusBadge v-else :label="member.role" />
              </td>
              <td data-label="Identities">
                <div v-if="member.identities.length" class="dash-chip-list">
                  <span v-for="idn in member.identities" :key="idn" class="dash-chip">
                    {{ humanizeLabel(idn) }}
                  </span>
                </div>
                <span v-else class="dash-table-muted">—</span>
              </td>
              <td v-if="project.can_manage" data-label="Actions">
                <button
                  type="button"
                  class="dash-btn dash-btn-sm dash-btn-danger"
                  :disabled="busyMemberId === member.id || isLastOwner(project, member)"
                  :title="isLastOwner(project, member) ? 'Cannot remove the last owner' : undefined"
                  @click="promptRemove(project, member)"
                >
                  {{ busyMemberId === member.id ? "Updating…" : "Remove" }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <ConfirmDialog
      ref="confirmDialog"
      title="Remove project member?"
      :message="
        pendingRemove
          ? `Remove ${pendingRemove.member.name} from “${pendingRemove.project.name}”? They will lose access immediately.`
          : 'This member will lose access immediately.'
      "
      confirm-label="Remove Member"
      cancel-label="Keep Member"
      danger
      @confirm="confirmRemove"
      @cancel="pendingRemove = null"
    />
  </div>
</template>
