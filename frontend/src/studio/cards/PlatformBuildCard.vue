<script setup lang="ts">
interface GarminDevDiag {
  bucket: string;
  screen_type: string;
  ratio: number;
  estimated_bytes: number;
  limit_bytes: number;
  status: string;
}

defineProps<{
  content: {
    status?: string;
    report?: {
      wearos?: {
        status: string;
        aod_on_pixel_ratio?: number;
        drawable_bytes?: number;
        bundled_fonts?: string[];
        palette_presets?: string[];
        warnings?: string[];
        error?: string;
      };
      garmin?: {
        status: string;
        aod_on_pixel_ratio?: number;
        devices?: Record<string, GarminDevDiag>;
        warnings?: string[];
        error?: string;
      };
    };
  };
}>();
</script>

<template>
  <section class="agui-card build-card">
    <header class="build-head">
      <strong>跨端编译与合规诊断（Wear OS WFF v3 + Garmin CIQ v3）</strong>
      <span class="state-pill" :class="content.status">{{
        content.status === "running" ? "编译校验中…" : "校验完成"
      }}</span>
    </header>

    <div v-if="content.report" class="build-grid">
      <div v-if="content.report.wearos" class="plat-box">
        <div class="plat-title">
          <strong>Wear OS (WFF XML v3)</strong>
          <span class="tag" :class="content.report.wearos.status">{{
            content.report.wearos.status === "ok" ? "PASS" : "ERROR"
          }}</span>
        </div>
        <p v-if="content.report.wearos.error" class="err">{{ content.report.wearos.error }}</p>
        <ul v-else class="meta-list">
          <li>AOD 亮像素：{{ ((content.report.wearos.aod_on_pixel_ratio ?? 0) * 100).toFixed(1) }}% / 15%</li>
          <li>打包字体：{{ (content.report.wearos.bundled_fonts || []).join(", ") || "System" }}</li>
          <li>原生换色：{{ (content.report.wearos.palette_presets || []).join(" · ") || "Default" }}</li>
        </ul>
      </div>

      <div v-if="content.report.garmin" class="plat-box">
        <div class="plat-title">
          <strong>Garmin Connect IQ (Monkey C + BMFont)</strong>
          <span class="tag" :class="content.report.garmin.status">{{
            content.report.garmin.status === "ok" ? "PASS" : "ERROR"
          }}</span>
        </div>
        <p v-if="content.report.garmin.error" class="err">{{ content.report.garmin.error }}</p>
        <div v-else class="ram-list">
          <div
            v-for="(dev, devId) in content.report.garmin.devices || {}"
            :key="devId"
            class="ram-row"
          >
            <span class="dev-id">{{ devId }} ({{ dev.screen_type.toUpperCase() }})</span>
            <div class="bar-wrap">
              <div
                class="bar-fill"
                :class="dev.status"
                :style="{ width: Math.min(100, Math.round(dev.ratio * 100)) + '%' }"
              ></div>
            </div>
            <span class="pct">{{ Math.round(dev.ratio * 100) }}%</span>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.build-card {
  border: 1px solid #e5e7eb;
  border-radius: 14px;
  background: #ffffff;
  padding: 14px 16px;
  font-size: 12.5px;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
}
.build-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}
.build-head strong {
  font-size: 13.5px;
  font-weight: 600;
  color: #111827;
}
.state-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 9px;
  border-radius: 999px;
  background: #f3f4f6;
  color: #374151;
  flex-shrink: 0;
}
.state-pill.done {
  background: #ecfdf5;
  color: #065f46;
}
.build-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}
.plat-box {
  border: 1px solid #e5e7eb;
  border-radius: 11px;
  padding: 11px 12px;
  background: #f9fafb;
}
.plat-title {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  margin-bottom: 7px;
}
.plat-title strong {
  font-size: 12.5px;
  color: #111827;
}
.tag {
  font-size: 10.5px;
  font-weight: 700;
  padding: 1px 7px;
  border-radius: 999px;
  background: #ecfdf5;
  color: #065f46;
}
.tag.error {
  background: #fef2f2;
  color: #991b1b;
}
.meta-list {
  margin: 0;
  padding-left: 16px;
  color: #3f3f46;
  line-height: 1.6;
}
.ram-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ram-row {
  display: grid;
  grid-template-columns: 94px 1fr 34px;
  align-items: center;
  gap: 6px;
  font-size: 11px;
}
.dev-id {
  color: #3f3f46;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.bar-wrap {
  height: 6px;
  border-radius: 999px;
  background: #e5e7eb;
  overflow: hidden;
}
.bar-fill {
  height: 100%;
  background: #10b981;
  border-radius: 999px;
}
.bar-fill.warning {
  background: #d97706;
}
.bar-fill.error {
  background: #dc2626;
}
.pct {
  text-align: right;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  color: #52525b;
}
.err {
  color: #b91c1c;
  margin: 4px 0 0;
}
</style>
