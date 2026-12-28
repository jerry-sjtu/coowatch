<script setup lang="ts">
import { computed, ref } from "vue";
import type { CffV3Design } from "../cffV3";
import FaceV3 from "../FaceV3.vue";

const props = defineProps<{
  content: {
    title?: string;
    subtitle?: string;
    cff?: CffV3Design;
    palette?: string;
    aodRatio?: number;
    aodPass?: boolean;
  };
}>();

const localAod = ref(false);
const localStress = ref(false);
const localPalette = ref(props.content.palette || props.content.cff?.palettes?.default || "");

const presetKeys = computed(() => Object.keys(props.content.cff?.palettes?.presets || {}));

const simOverride = computed(() => ({
  aod: localAod.value,
  palette: localPalette.value,
  clock: localStress.value ? "23:59:59" : "16:56:37",
  date: localStress.value ? "2026-12-28" : "2026-01-07",
  battery_pct: localStress.value ? 100 : 50,
  notification_count: localStress.value ? 3 : 0,
  alarm_count: localStress.value ? 1 : 0,
  bluetooth_connected: 1,
}));
</script>

<template>
  <section v-if="content.cff" class="agui-card preview-card">
    <div class="preview-left">
      <div class="mini-watch">
        <FaceV3 :design="content.cff" :simulation="simOverride" :interactive="false" compact />
      </div>
    </div>
    <div class="preview-right">
      <div class="title-row">
        <strong>{{ content.title || "Watch Face Snapshot" }}</strong>
        <span class="aod-pill" :class="{ ok: content.aodPass !== false }">
          AOD {{ ((content.aodRatio ?? 0) * 100).toFixed(1) }}%
        </span>
      </div>
      <p class="sub">{{ content.subtitle }}</p>
      <div class="quick-toggles">
        <button type="button" :class="{ active: !localAod }" @click="localAod = false">Active</button>
        <button type="button" :class="{ active: localAod }" @click="localAod = true">AOD</button>
        <button type="button" :class="{ active: localStress }" @click="localStress = !localStress">
          极限文本 23:59
        </button>
      </div>
      <div v-if="presetKeys.length > 1" class="quick-toggles">
        <button
          v-for="pk in presetKeys"
          :key="pk"
          type="button"
          :class="{ active: localPalette === pk }"
          @click="localPalette = pk"
        >
          {{ pk.replace(/_/g, " ") }}
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.preview-card {
  display: flex;
  gap: 16px;
  align-items: center;
  padding: 14px 16px;
  border-radius: 14px;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
}
.mini-watch {
  width: 118px;
  flex-shrink: 0;
}
.preview-right {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.title-row strong {
  font-size: 13.5px;
  font-weight: 600;
  color: #111827;
}
.aod-pill {
  font-size: 11px;
  font-weight: 650;
  padding: 2px 8px;
  border-radius: 999px;
  background: #fef3c7;
  color: #92400e;
}
.aod-pill.ok {
  background: #ecfdf5;
  color: #065f46;
}
.sub {
  margin: 0;
  font-size: 12.5px;
  color: #6b7280;
  line-height: 1.45;
}
.quick-toggles {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.quick-toggles button {
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid #e5e7eb;
  background: #f9fafb;
  color: #374151;
  font-size: 11.5px;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}
.quick-toggles button:hover {
  border-color: #d1d5db;
  background: #f3f4f6;
}
.quick-toggles button.active {
  border-color: #111827;
  background: #111827;
  color: #ffffff;
  font-weight: 550;
}
</style>
