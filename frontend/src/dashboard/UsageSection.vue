<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { getDashboardUsage, type DashboardUsage } from "../dashboardApi";
import SidebarIcon from "./SidebarIcon.vue";
import { formatBytes } from "./shared";

const data = ref<DashboardUsage | null>(null);
const loading = ref(true);
const error = ref("");

function ratioPercent(used: number, limit: number): number {
  if (!limit || limit <= 0) return 0;
  return Math.min(100, Math.round((used / limit) * 100));
}

function barTone(percent: number): string {
  if (percent >= 90) return "danger";
  if (percent >= 70) return "warn";
  return "";
}

const aiPushPct = computed(() =>
  data.value ? ratioPercent(data.value.jobs.ai_push_today, data.value.jobs.ai_push_daily_limit) : 0,
);

const imagePct = computed(() =>
  data.value ? ratioPercent(data.value.jobs.image_jobs_today, data.value.jobs.image_daily_limit) : 0,
);

const invitesPct = computed(() => {
  if (!data.value) return 0;
  const totalUses = data.value.invites.used + data.value.invites.available_uses;
  return ratioPercent(data.value.invites.used, totalUses);
});

const apiKeysPct = computed(() =>
  data.value ? ratioPercent(data.value.api_keys.active, data.value.api_keys.total) : 0,
);

async function load() {
  loading.value = true;
  error.value = "";
  try {
    data.value = await getDashboardUsage();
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
        <h1 class="dash-title">Usage</h1>
        <p class="dash-subtitle">
          Monitor storage, daily AI quotas, cloud builds, releases, and invites.
        </p>
      </div>
      <div class="dash-header-actions">
        <button type="button" class="dash-btn" :disabled="loading" @click="load">
          <SidebarIcon name="refresh" :size="15" />
          <span>Refresh</span>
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
        </div>
      </div>
    </template>

    <template v-else-if="data">
      <section class="dash-kpi-grid" aria-label="Usage metrics summary">
        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Storage Used</span>
            <span class="dash-kpi-icon"><SidebarIcon name="usage" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">{{ formatBytes(data.storage.bytes) }}</div>
          <div class="dash-kpi-foot">
            {{ data.storage.asset_count }} stored asset{{ data.storage.asset_count === 1 ? "" : "s" }}
          </div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">AI Studio Runs Today</span>
            <span class="dash-kpi-icon"><SidebarIcon name="spark" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">
            {{ data.jobs.ai_push_today }}
            <span style="font-size: 15px; font-weight: 560; color: #6b7c93">
              / {{ data.jobs.ai_push_daily_limit || "∞" }}
            </span>
          </div>
          <div class="dash-kpi-foot">{{ data.jobs.ai_push_total }} total runs</div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Image Jobs Today</span>
            <span class="dash-kpi-icon"><SidebarIcon name="activity" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">
            {{ data.jobs.image_jobs_today }}
            <span style="font-size: 15px; font-weight: 560; color: #6b7c93">
              / {{ data.jobs.image_daily_limit || "∞" }}
            </span>
          </div>
          <div class="dash-kpi-foot">{{ data.jobs.image_jobs_total }} total image jobs</div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Cloud Builds</span>
            <span class="dash-kpi-icon"><SidebarIcon name="settings" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">{{ data.jobs.builds_total }}</div>
          <div class="dash-kpi-foot">{{ data.jobs.builds_today }} run today</div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Releases</span>
            <span class="dash-kpi-icon"><SidebarIcon name="shield" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">{{ data.releases.count }}</div>
          <div class="dash-kpi-foot">Registered watch face packages</div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">API Keys</span>
            <span class="dash-kpi-icon"><SidebarIcon name="api-keys" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">
            {{ data.api_keys.active }}
            <span style="font-size: 15px; font-weight: 560; color: #6b7c93">
              / {{ data.api_keys.total }}
            </span>
          </div>
          <div class="dash-kpi-foot">Active of total issued</div>
        </article>
      </section>

      <section class="dash-card">
        <div class="dash-card-header">
          <div>
            <h2 class="dash-card-title">Quotas &amp; Utilization</h2>
            <p class="dash-card-desc">Daily AI limits reset every 24 hours.</p>
          </div>
        </div>

        <div class="dash-usage-grid">
          <div class="dash-meter-card">
            <div class="dash-meter-head">
              <span class="dash-meter-label">Daily AI Studio Quota</span>
              <span class="dash-meter-stat">
                {{ data.jobs.ai_push_today }} / {{ data.jobs.ai_push_daily_limit || "∞" }}
              </span>
            </div>
            <div
              class="dash-progress"
              role="progressbar"
              :aria-valuenow="data.jobs.ai_push_today"
              aria-valuemin="0"
              :aria-valuemax="data.jobs.ai_push_daily_limit || 1"
              aria-label="Daily AI Studio quota"
            >
              <div
                class="dash-progress-fill"
                :class="barTone(aiPushPct)"
                :style="{ width: `${aiPushPct}%` }"
              ></div>
            </div>
            <div class="dash-meter-foot">
              {{ aiPushPct }}% of today's allowance used · {{ data.jobs.ai_push_total }} lifetime
            </div>
          </div>

          <div class="dash-meter-card">
            <div class="dash-meter-head">
              <span class="dash-meter-label">Daily Image Generation Quota</span>
              <span class="dash-meter-stat">
                {{ data.jobs.image_jobs_today }} / {{ data.jobs.image_daily_limit || "∞" }}
              </span>
            </div>
            <div
              class="dash-progress"
              role="progressbar"
              :aria-valuenow="data.jobs.image_jobs_today"
              aria-valuemin="0"
              :aria-valuemax="data.jobs.image_daily_limit || 1"
              aria-label="Daily image generation quota"
            >
              <div
                class="dash-progress-fill"
                :class="barTone(imagePct)"
                :style="{ width: `${imagePct}%` }"
              ></div>
            </div>
            <div class="dash-meter-foot">
              {{ imagePct }}% of today's allowance used · {{ data.jobs.image_jobs_total }} lifetime
            </div>
          </div>

          <div class="dash-meter-card">
            <div class="dash-meter-head">
              <span class="dash-meter-label">Active API Keys</span>
              <span class="dash-meter-stat">
                {{ data.api_keys.active }} active / {{ data.api_keys.total }} issued
              </span>
            </div>
            <div
              class="dash-progress"
              role="progressbar"
              :aria-valuenow="data.api_keys.active"
              aria-valuemin="0"
              :aria-valuemax="Math.max(data.api_keys.total, 1)"
              aria-label="Active API keys ratio"
            >
              <div
                class="dash-progress-fill"
                :style="{ width: `${apiKeysPct}%` }"
              ></div>
            </div>
            <div class="dash-meter-foot">
              {{ Math.max(0, data.api_keys.total - data.api_keys.active) }} revoked or expired
            </div>
          </div>

          <div class="dash-meter-card">
            <div class="dash-meter-head">
              <span class="dash-meter-label">Invite Code Consumption</span>
              <span class="dash-meter-stat">
                {{ data.invites.used }} used / {{ data.invites.used + data.invites.available_uses }} slots
              </span>
            </div>
            <div
              class="dash-progress"
              role="progressbar"
              :aria-valuenow="data.invites.used"
              aria-valuemin="0"
              :aria-valuemax="Math.max(data.invites.used + data.invites.available_uses, 1)"
              aria-label="Invite code consumption"
            >
              <div
                class="dash-progress-fill"
                :class="barTone(invitesPct)"
                :style="{ width: `${invitesPct}%` }"
              ></div>
            </div>
            <div class="dash-meter-foot">
              {{ data.invites.available_uses }} remaining across {{ data.invites.total }} code{{ data.invites.total === 1 ? "" : "s" }}
            </div>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>
