<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { getDashboardOverview, type DashboardOverview } from "../dashboardApi";
import SidebarIcon from "./SidebarIcon.vue";
import StatusBadge from "./StatusBadge.vue";
import {
  formatBytes,
  formatRelativeTime,
  humanizeLabel,
  type DashboardSection,
} from "./shared";

const emit = defineEmits<{
  navigate: [section: DashboardSection];
  studio: [];
}>();

const data = ref<DashboardOverview | null>(null);
const loading = ref(true);
const error = ref("");

const canCreateInvites = computed(() => {
  if (!data.value) return false;
  return data.value.user.staff || data.value.counts.owned_projects > 0;
});

async function load() {
  loading.value = true;
  error.value = "";
  try {
    data.value = await getDashboardOverview();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="dash-content">
    <div class="dash-header">
      <div>
        <h1 class="dash-title">Overview</h1>
        <p class="dash-subtitle">
          Your watch face projects, API access, invites, and recent workspace activity.
        </p>
      </div>
      <div class="dash-header-actions">
        <button type="button" class="dash-btn" :disabled="loading" @click="load">
          <SidebarIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
        <button type="button" class="dash-btn dash-btn-primary" @click="emit('studio')">
          <span>Open Studio</span>
          <SidebarIcon name="arrow-right" :size="15" />
        </button>
      </div>
    </div>

    <div v-if="error" class="dash-banner dash-banner-error" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="dash-btn dash-btn-sm" @click="load">Retry</button>
    </div>

    <template v-if="loading && !data">
      <div class="dash-kpi-grid">
        <div v-for="n in 6" :key="n" class="dash-kpi">
          <div class="dash-skeleton" style="width: 55%"></div>
          <div class="dash-skeleton" style="width: 40%; height: 28px; margin-top: 4px"></div>
          <div class="dash-skeleton" style="width: 70%; height: 12px"></div>
        </div>
      </div>
    </template>

    <template v-else-if="data">
      <section class="dash-kpi-grid" aria-label="Workspace summary metrics">
        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Projects</span>
            <span class="dash-kpi-icon"><SidebarIcon name="overview" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">{{ data.counts.projects }}</div>
          <div class="dash-kpi-foot">
            {{ data.counts.owned_projects }} owned · {{ data.counts.members_count }} total member{{ data.counts.members_count === 1 ? "" : "s" }}
          </div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Releases</span>
            <span class="dash-kpi-icon"><SidebarIcon name="shield" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">{{ data.counts.releases }}</div>
          <div class="dash-kpi-foot">Registered watch face packages</div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Active API Keys</span>
            <span class="dash-kpi-icon"><SidebarIcon name="api-keys" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">{{ data.counts.active_api_keys }}</div>
          <div class="dash-kpi-foot">Scoped credentials for automation</div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Storage Used</span>
            <span class="dash-kpi-icon"><SidebarIcon name="usage" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">{{ formatBytes(data.counts.storage_bytes) }}</div>
          <div class="dash-kpi-foot">
            {{ data.counts.asset_count }} stored asset{{ data.counts.asset_count === 1 ? "" : "s" }}
          </div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Available Invites</span>
            <span class="dash-kpi-icon"><SidebarIcon name="invites" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">{{ data.counts.invites_available }}</div>
          <div class="dash-kpi-foot">
            {{ data.counts.project_invites_active }} active project invite{{ data.counts.project_invites_active === 1 ? "" : "s" }}
          </div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Recent Activity</span>
            <span class="dash-kpi-icon"><SidebarIcon name="activity" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">{{ data.counts.recent_activity_count }}</div>
          <div class="dash-kpi-foot">Plan: {{ data.plan_name }}</div>
        </article>
      </section>

      <section class="dash-card">
        <div class="dash-card-header" style="margin-bottom: 12px">
          <div>
            <h2 class="dash-card-title">Quick Actions</h2>
            <p class="dash-card-desc">Jump straight into common creator workflows.</p>
          </div>
        </div>
        <div class="dash-quick-actions">
          <button type="button" class="dash-btn dash-btn-primary" @click="emit('studio')">
            <SidebarIcon name="spark" :size="15" />
            <span>Open Studio</span>
          </button>
          <button type="button" class="dash-btn" @click="emit('navigate', 'api-keys')">
            <SidebarIcon name="api-keys" :size="15" />
            <span>Create API Key</span>
          </button>
          <button
            v-if="canCreateInvites"
            type="button"
            class="dash-btn"
            @click="emit('navigate', 'invites')"
          >
            <SidebarIcon name="invites" :size="15" />
            <span>Create Invite</span>
          </button>
          <button type="button" class="dash-btn" @click="emit('navigate', 'usage')">
            <SidebarIcon name="usage" :size="15" />
            <span>View Usage</span>
          </button>
          <button type="button" class="dash-btn" @click="emit('navigate', 'billing')">
            <SidebarIcon name="billing" :size="15" />
            <span>Billing &amp; Plan</span>
          </button>
        </div>
      </section>

      <section class="dash-card">
        <div class="dash-card-header">
          <div>
            <h2 class="dash-card-title">Projects</h2>
            <p class="dash-card-desc">Watch face projects you own or collaborate on.</p>
          </div>
          <button type="button" class="dash-btn dash-btn-sm" @click="emit('navigate', 'members')">
            Manage Members
          </button>
        </div>

        <div v-if="!data.projects.length" class="dash-empty">
          <strong>No projects yet</strong>
          Open Studio to create your first watch face or accept a collaborator invite.
        </div>
        <div
          v-else
          tabindex="0"
          role="region"
          aria-label="Accessible projects"
          class="dash-table-wrap"
        >
          <table class="dash-table">
            <thead>
              <tr>
                <th>Project</th>
                <th>Role</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="proj in data.projects" :key="proj.id">
                <th>{{ proj.name }}</th>
                <td data-label="Role">
                  <StatusBadge :label="proj.role" />
                </td>
                <td data-label="Status">
                  <StatusBadge
                    :label="proj.frozen ? 'Frozen' : 'Active'"
                    :tone="proj.frozen ? 'warning' : 'success'"
                  />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="dash-card">
        <div class="dash-card-header">
          <div>
            <h2 class="dash-card-title">Recent Activity</h2>
            <p class="dash-card-desc">Latest AI, Studio, compile, and account events.</p>
          </div>
          <button type="button" class="dash-btn dash-btn-sm" @click="emit('navigate', 'activity')">
            View All Activity
          </button>
        </div>

        <div v-if="!data.recent_activity.length" class="dash-empty">
          <strong>No recent activity</strong>
          Events from Studio edits, AI runs, cloud builds, and account actions appear here.
        </div>
        <div v-else class="dash-activity-list">
          <div v-for="item in data.recent_activity" :key="`${item.kind}-${item.id}`" class="dash-activity-row">
            <StatusBadge :label="item.status" />
            <div class="dash-activity-body">
              <div class="dash-activity-summary">{{ item.title }}</div>
              <div class="dash-activity-meta">
                {{ humanizeLabel(item.kind) }} · {{ item.actor }}
                <template v-if="item.project"> · {{ item.project.name }}</template>
                <template v-if="item.detail"> · {{ item.detail }}</template>
              </div>
            </div>
            <span class="dash-activity-time">{{ formatRelativeTime(item.created) }}</span>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>
