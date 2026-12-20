<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { Session } from "./api";
import "./dashboard/dashboard.css";
import ActivitySection from "./dashboard/ActivitySection.vue";
import ApiKeysSection from "./dashboard/ApiKeysSection.vue";
import BillingSection from "./dashboard/BillingSection.vue";
import InvitesSection from "./dashboard/InvitesSection.vue";
import MembersSection from "./dashboard/MembersSection.vue";
import OverviewSection from "./dashboard/OverviewSection.vue";
import SettingsSection from "./dashboard/SettingsSection.vue";
import SidebarIcon from "./dashboard/SidebarIcon.vue";
import UsageSection from "./dashboard/UsageSection.vue";
import {
  DASHBOARD_NAV_GROUPS,
  DASHBOARD_SECTIONS,
  type DashboardSection,
} from "./dashboard/shared";

export type { DashboardSection };

const props = withDefaults(
  defineProps<{
    session: Session;
    section?: DashboardSection;
  }>(),
  {
    section: "overview",
  },
);

const emit = defineEmits<{
  navigate: [section: DashboardSection];
  studio: [];
  refreshSession: [];
}>();

const activeSection = ref<DashboardSection>(
  DASHBOARD_SECTIONS.includes(props.section) ? props.section : "overview",
);

watch(
  () => props.section,
  (next) => {
    if (next && DASHBOARD_SECTIONS.includes(next)) {
      activeSection.value = next;
    }
  },
);

const userName = computed(() => props.session.user?.name || "Account");
const userRoleLabel = computed(() => {
  if (props.session.user?.staff) return "Staff Administrator";
  const ownsAny = props.session.user?.projects.some((p) => p.role === "owner");
  return ownsAny ? "Project Owner" : "Creator";
});

function selectSection(next: DashboardSection) {
  activeSection.value = next;
  emit("navigate", next);
}
</script>

<template>
  <div class="dash-shell">
    <aside class="dash-sidebar" aria-label="Dashboard navigation">
      <div class="dash-sidebar-head">
        <div class="dash-sidebar-user">
          <div class="dash-sidebar-name">{{ userName }}</div>
          <div class="dash-sidebar-meta">{{ userRoleLabel }}</div>
        </div>
      </div>

      <nav class="dash-sidebar-nav" aria-label="Dashboard sections">
        <template v-for="(group, groupIndex) in DASHBOARD_NAV_GROUPS" :key="groupIndex">
          <hr v-if="groupIndex > 0" class="dash-nav-divider" />
          <div class="dash-nav-group">
            <button
              v-for="item in group"
              :key="item.id"
              type="button"
              class="dash-nav-item"
              :aria-current="activeSection === item.id ? 'page' : undefined"
              @click="selectSection(item.id)"
            >
              <SidebarIcon :name="item.id" :size="18" />
              <span>{{ item.label }}</span>
            </button>
          </div>
        </template>
      </nav>
    </aside>

    <section class="dash-main-panel">
      <OverviewSection
        v-if="activeSection === 'overview'"
        @navigate="selectSection"
        @studio="emit('studio')"
      />
      <SettingsSection
        v-else-if="activeSection === 'settings'"
        :session="props.session"
        @refresh-session="emit('refreshSession')"
      />
      <ActivitySection v-else-if="activeSection === 'activity'" />
      <ApiKeysSection v-else-if="activeSection === 'api-keys'" />
      <MembersSection
        v-else-if="activeSection === 'members'"
        @navigate="selectSection"
        @studio="emit('studio')"
      />
      <InvitesSection
        v-else-if="activeSection === 'invites'"
        :session="props.session"
      />
      <UsageSection v-else-if="activeSection === 'usage'" />
      <BillingSection v-else-if="activeSection === 'billing'" />
    </section>
  </div>
</template>
