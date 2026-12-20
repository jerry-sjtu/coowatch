<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { getDashboardBilling, type DashboardBilling } from "../dashboardApi";
import SidebarIcon from "./SidebarIcon.vue";
import StatusBadge from "./StatusBadge.vue";
import { formatCurrencyMinor, formatDate, humanizeLabel } from "./shared";

const data = ref<DashboardBilling | null>(null);
const loading = ref(true);
const error = ref("");

const capabilities = computed(() => {
  if (!data.value) return [];
  const items = [
    "Multi-platform Studio (Huawei, Apple, Wear OS, Garmin)",
    "Real-device test logging & SHA-256 verification",
    "Scoped API keys & activity history",
    "Collaborator roles & invite management",
  ];
  if (data.value.plan.product_id || data.value.subscriptions.length > 0) {
    items.push("Active subscription entitlements enabled");
  }
  return items;
});

const defaultCurrency = computed(
  () => data.value?.payouts.currencies[0]?.currency ?? "USD",
);

async function load() {
  loading.value = true;
  error.value = "";
  try {
    data.value = await getDashboardBilling();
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
        <h1 class="dash-title">Billing &amp; Plan</h1>
        <p class="dash-subtitle">
          Review your active plan, entitlements, and creator payout statements.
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
      <div class="dash-card" style="display: grid; gap: 12px">
        <div class="dash-skeleton" style="width: 35%; height: 26px"></div>
        <div class="dash-skeleton" style="width: 65%"></div>
        <div class="dash-skeleton" style="width: 50%"></div>
      </div>
    </template>

    <template v-else-if="data">
      <!-- Current Plan Card -->
      <section class="dash-plan-hero" aria-label="Current plan">
        <div style="min-width: 0; flex: 1 1 300px">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <span style="font-size: 12px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: #145ede">
              Current Plan
            </span>
            <StatusBadge :label="data.plan.status" />
          </div>
          <h2 class="dash-plan-name">{{ data.plan.name }}</h2>
          <p style="margin: 0; font-size: 13.5px; color: #5c6c81">
            <template v-if="data.plan.interval">
              Billed {{ humanizeLabel(data.plan.interval) }}
            </template>
            <template v-else>Creator workspace plan</template>
            <template v-if="data.plan.expires_at">
              · {{ data.plan.auto_renewing ? "Renews" : "Expires" }} {{ formatDate(data.plan.expires_at) }}
            </template>
            <template v-if="data.plan.product_id">
              · <span class="dash-mono">{{ data.plan.product_id }}</span>
            </template>
          </p>

          <div class="dash-cap-grid">
            <div v-for="cap in capabilities" :key="cap" class="dash-cap-item">
              <SidebarIcon name="check" :size="15" />
              <span>{{ cap }}</span>
            </div>
          </div>
        </div>
      </section>

      <!-- Creator Payouts Summary -->
      <section class="dash-kpi-grid" aria-label="Creator payout summary">
        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Pending Settlements</span>
            <span class="dash-kpi-icon"><SidebarIcon name="billing" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">
            {{ formatCurrencyMinor(data.payouts.pending_settlements_minor, defaultCurrency) }}
          </div>
          <div class="dash-kpi-foot">Awaiting payout settlement</div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Paid Settlements</span>
            <span class="dash-kpi-icon"><SidebarIcon name="check" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">
            {{ formatCurrencyMinor(data.payouts.paid_settlements_minor, defaultCurrency) }}
          </div>
          <div class="dash-kpi-foot">Completed creator payouts</div>
        </article>

        <article class="dash-kpi">
          <div class="dash-kpi-top">
            <span class="dash-kpi-label">Active Entitlements</span>
            <span class="dash-kpi-icon"><SidebarIcon name="shield" :size="16" /></span>
          </div>
          <div class="dash-kpi-value">{{ data.entitlements.active_count }}</div>
          <div class="dash-kpi-foot">{{ data.orders.count }} recorded order{{ data.orders.count === 1 ? "" : "s" }}</div>
        </article>
      </section>

      <!-- Payout Statements by Currency -->
      <section class="dash-card">
        <div class="dash-card-header">
          <div>
            <h2 class="dash-card-title">Creator Payout Statements</h2>
            <p class="dash-card-desc">Aggregated ledger totals grouped by settlement currency.</p>
          </div>
        </div>

        <div v-if="!data.payouts.currencies.length" class="dash-empty">
          <strong>No payout statements yet</strong>
          Verified revenue ledger entries will summarize here once recorded.
        </div>

        <div
          v-else
          tabindex="0"
          role="region"
          aria-label="Creator payout statements"
          class="dash-table-wrap"
        >
          <table class="dash-table">
            <thead>
              <tr>
                <th>Currency</th>
                <th>Real Revenue</th>
                <th>Test / Play</th>
                <th>Combined Total</th>
                <th>Entries</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in data.payouts.currencies" :key="row.currency">
                <th>{{ row.currency }}</th>
                <td data-label="Real Revenue">{{ formatCurrencyMinor(row.real_total_minor, row.currency) }}</td>
                <td data-label="Test / Play">{{ formatCurrencyMinor(row.play_total_minor, row.currency) }}</td>
                <td data-label="Combined Total" style="font-weight: 650">
                  {{ formatCurrencyMinor(row.combined_total_minor, row.currency) }}
                </td>
                <td data-label="Entries" class="dash-table-muted">{{ row.entry_count }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- Subscriptions -->
      <section class="dash-card">
        <div class="dash-card-header">
          <div>
            <h2 class="dash-card-title">Subscriptions</h2>
            <p class="dash-card-desc">Active and historical subscription records linked to your account.</p>
          </div>
        </div>

        <div v-if="!data.subscriptions.length" class="dash-empty">
          <strong>No subscriptions</strong>
          Subscription records will appear here once linked.
        </div>

        <div
          v-else
          tabindex="0"
          role="region"
          aria-label="Subscriptions"
          class="dash-table-wrap"
        >
          <table class="dash-table">
            <thead>
              <tr>
                <th>Product</th>
                <th>Interval</th>
                <th>Status</th>
                <th>Started</th>
                <th>Expires</th>
                <th>Auto-Renew</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="sub in data.subscriptions" :key="sub.id">
                <th><span class="dash-mono">{{ sub.product_id }}</span></th>
                <td data-label="Interval">{{ humanizeLabel(sub.plan_interval) }}</td>
                <td data-label="Status"><StatusBadge :label="sub.state" /></td>
                <td data-label="Started" class="dash-table-muted">{{ formatDate(sub.started_at) }}</td>
                <td data-label="Expires" class="dash-table-muted">{{ formatDate(sub.expires_at) }}</td>
                <td data-label="Auto-Renew">{{ sub.auto_renewing ? "Yes" : "No" }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- Entitlements & Orders -->
      <section v-if="data.entitlements.items.length" class="dash-card">
        <div class="dash-card-header">
          <div>
            <h2 class="dash-card-title">Entitlements</h2>
            <p class="dash-card-desc">Feature and product entitlements currently assigned.</p>
          </div>
        </div>

        <div
          tabindex="0"
          role="region"
          aria-label="Entitlements"
          class="dash-table-wrap"
        >
          <table class="dash-table">
            <thead>
              <tr>
                <th>Product</th>
                <th>Source</th>
                <th>Status</th>
                <th>Granted</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="ent in data.entitlements.items" :key="ent.id">
                <th><span class="dash-mono">{{ ent.product_id }}</span></th>
                <td data-label="Source">{{ humanizeLabel(ent.source) }}</td>
                <td data-label="Status">
                  <StatusBadge
                    :label="ent.active ? 'Active' : 'Inactive'"
                    :tone="ent.active ? 'success' : 'neutral'"
                  />
                </td>
                <td data-label="Granted" class="dash-table-muted">{{ formatDate(ent.created) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section v-if="data.orders.recent.length" class="dash-card">
        <div class="dash-card-header">
          <div>
            <h2 class="dash-card-title">Recent Orders</h2>
            <p class="dash-card-desc">Latest verified orders associated with your account.</p>
          </div>
        </div>

        <div
          tabindex="0"
          role="region"
          aria-label="Recent orders"
          class="dash-table-wrap"
        >
          <table class="dash-table">
            <thead>
              <tr>
                <th>Order ID</th>
                <th>Product</th>
                <th>Type</th>
                <th>Gross</th>
                <th>Net</th>
                <th>Status</th>
                <th>Date</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="ord in data.orders.recent" :key="ord.id">
                <th><span class="dash-mono">{{ ord.order_id }}</span></th>
                <td data-label="Product">{{ ord.product_id }}</td>
                <td data-label="Type">{{ humanizeLabel(ord.purchase_type) }}</td>
                <td data-label="Gross">{{ formatCurrencyMinor(ord.gross_minor, ord.currency) }}</td>
                <td data-label="Net">{{ formatCurrencyMinor(ord.net_minor, ord.currency) }}</td>
                <td data-label="Status"><StatusBadge :label="ord.state" /></td>
                <td data-label="Date" class="dash-table-muted">{{ formatDate(ord.purchased_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>
  </div>
</template>
