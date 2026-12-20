<script setup lang="ts">
import { onMounted, ref } from "vue";
import {
  getDashboardActivity,
  type ActivityFilter,
  type ActivityItem,
} from "../dashboardApi";
import SidebarIcon from "./SidebarIcon.vue";
import StatusBadge from "./StatusBadge.vue";
import { formatDateTime, humanizeLabel } from "./shared";

const filters: { id: ActivityFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "ai", label: "AI" },
  { id: "studio", label: "Studio" },
  { id: "compile", label: "Compile" },
  { id: "audit", label: "Audit" },
];

const selectedKind = ref<ActivityFilter>("all");
const items = ref<ActivityItem[]>([]);
const total = ref(0);
const loading = ref(true);
const error = ref("");

async function load(kind: ActivityFilter = selectedKind.value) {
  selectedKind.value = kind;
  loading.value = true;
  error.value = "";
  try {
    const result = await getDashboardActivity(kind, 60);
    items.value = result.items;
    total.value = result.total;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}

onMounted(() => load("all"));
</script>

<template>
  <div class="dash-content">
    <div class="dash-header">
      <div>
        <h1 class="dash-title">Agent Activity</h1>
        <p class="dash-subtitle">
          Track AI generation, studio revisions, cloud builds, and account events.
        </p>
      </div>
      <div class="dash-header-actions">
        <button type="button" class="dash-btn" :disabled="loading" @click="load()">
          <SidebarIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
      </div>
    </div>

    <div v-if="error" class="dash-banner dash-banner-error" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="dash-btn dash-btn-sm" @click="load()">Retry</button>
    </div>

    <section class="dash-card">
      <div class="dash-card-header">
        <div class="dash-filter-bar" role="group" aria-label="Filter activity by category">
          <button
            v-for="f in filters"
            :key="f.id"
            type="button"
            class="dash-pill"
            :aria-pressed="selectedKind === f.id"
            @click="load(f.id)"
          >
            {{ f.label }}
          </button>
        </div>
        <span class="dash-table-muted">
          Showing {{ items.length }} of {{ total }} event{{ total === 1 ? "" : "s" }}
        </span>
      </div>

      <div v-if="loading && !items.length" style="display: grid; gap: 10px">
        <div v-for="n in 5" :key="n" class="dash-skeleton" style="height: 36px"></div>
      </div>

      <div v-else-if="!items.length" class="dash-empty">
        <strong>No matching activity</strong>
        Try switching to another filter or run an action in Studio.
      </div>

      <div
        v-else
        tabindex="0"
        role="region"
        aria-label="Agent and workspace activity log"
        class="dash-table-wrap"
      >
        <table class="dash-table">
          <thead>
            <tr>
              <th>Summary</th>
              <th>Status</th>
              <th>Type</th>
              <th>Actor</th>
              <th>Project</th>
              <th>Timestamp</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in items" :key="`${item.kind}-${item.id}`">
              <th>
                <div>{{ item.title }}</div>
                <div v-if="item.detail" class="dash-table-muted" style="font-weight: 400; margin-top: 2px">
                  {{ item.detail }}
                </div>
              </th>
              <td data-label="Status">
                <StatusBadge :label="item.status" />
              </td>
              <td data-label="Type">
                <span class="dash-chip">{{ humanizeLabel(item.kind) }}</span>
              </td>
              <td data-label="Actor">{{ item.actor || "—" }}</td>
              <td data-label="Project">{{ item.project?.name || "—" }}</td>
              <td data-label="Timestamp" class="dash-table-muted" style="white-space: nowrap">
                {{ formatDateTime(item.created) }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>
