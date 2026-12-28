<script setup lang="ts">
import { ref } from "vue";

interface ArchetypeOpt {
  id: string;
  label: string;
  desc: string;
  defaultAccent?: string;
  defaultBg?: string;
}

interface Candidate {
  id: string;
  title: string;
  description: string;
  asset_id: string;
  preview_url: string;
  isSprite?: boolean;
  license: string;
}

interface PaletteOpt {
  id: string;
  label: string;
  accent: string;
  bg: string;
}

const props = defineProps<{
  content: {
    interruptId?: string;
    title?: string;
    subtitle?: string;
    archetypes?: ArchetypeOpt[];
    defaultArchetype?: string;
    referenceImage?: string | null;
    candidates?: Candidate[];
    defaultCandidate?: string;
    palettes?: PaletteOpt[];
    defaultPalette?: string;
  };
  disabled?: boolean;
}>();

const emit = defineEmits<{
  resolve: [interruptId: string, payload: Record<string, unknown>];
}>();

const selectedArchetype = ref(
  props.content.defaultArchetype || props.content.archetypes?.[0]?.id || "cyber_hud",
);
const selectedId = ref(
  props.content.defaultCandidate || props.content.candidates?.[0]?.id || "vector_only",
);
const selectedPalette = ref(
  props.content.defaultPalette || props.content.palettes?.[0]?.id || "primary",
);
const submitted = ref(false);

function confirmSelection() {
  if (!props.content.interruptId || submitted.value || props.disabled) return;
  const cand = props.content.candidates?.find((c) => c.id === selectedId.value);
  submitted.value = true;
  emit("resolve", props.content.interruptId, {
    archetype: selectedArchetype.value,
    style: selectedId.value,
    asset_id: cand?.asset_id || null,
    palette: selectedPalette.value,
  });
}
</script>

<template>
  <section class="agui-card picker-card">
    <header class="picker-head">
      <div class="head-copy">
        <strong>{{ content.title || "确认表盘设计方向与视觉元素" }}</strong>
        <p v-if="content.subtitle">{{ content.subtitle }}</p>
      </div>
      <div v-if="content.referenceImage" class="ref-thumb-box">
        <img :src="content.referenceImage" alt="参考图" />
        <span>参考图</span>
      </div>
    </header>

    <!-- Style / Layout Archetype Selector -->
    <div v-if="content.archetypes?.length" class="section-block">
      <span class="sec-label">表盘布局范式</span>
      <div class="arch-row">
        <button
          v-for="a in content.archetypes"
          :key="a.id"
          type="button"
          class="arch-chip"
          :class="{ active: selectedArchetype === a.id }"
          :disabled="submitted || disabled"
          @click="selectedArchetype = a.id"
        >
          <strong>{{ a.label }}</strong>
          <small>{{ a.desc }}</small>
        </button>
      </div>
    </div>

    <!-- Visual Artwork / Pure-Vector Candidates -->
    <div v-if="content.candidates?.length" class="section-block">
      <span class="sec-label">视觉贴图 / 装饰元素（可选纯矢量）</span>
      <div class="cand-grid">
        <button
          v-for="c in content.candidates"
          :key="c.id"
          type="button"
          class="cand-tile"
          :class="{ active: selectedId === c.id }"
          :disabled="submitted || disabled"
          @click="selectedId = c.id"
        >
          <div class="sprite-thumb" :class="{ vector: !c.preview_url }">
            <img v-if="c.preview_url" :src="c.preview_url" :alt="c.title" />
            <div v-else class="vector-badge">SVG</div>
          </div>
          <div class="cand-meta">
            <strong>{{ c.title }}</strong>
            <small>{{ c.description }}</small>
            <span class="lic-tag">{{ c.license }}</span>
          </div>
        </button>
      </div>
    </div>

    <!-- Palette Swatches (Extracted from Reference Image + Presets) -->
    <div v-if="content.palettes?.length" class="palette-row">
      <span class="pal-label">主题配色：</span>
      <button
        v-for="p in content.palettes"
        :key="p.id"
        type="button"
        class="pal-chip"
        :class="{ active: selectedPalette === p.id }"
        :disabled="submitted || disabled"
        @click="selectedPalette = p.id"
      >
        <span class="swatch" :style="{ background: p.accent, borderColor: p.bg }"></span>
        <span>{{ p.label }}</span>
      </button>
    </div>

    <footer class="picker-foot">
      <button
        type="button"
        class="confirm-btn"
        :disabled="submitted || disabled"
        @click="confirmSelection"
      >
        {{ submitted ? "✓ 已确认，正在由 scene-architect 编排表盘…" : "采用此方案并生成 CFF v3 表盘 →" }}
      </button>
    </footer>
  </section>
</template>

<style scoped>
.picker-card {
  border: 1px solid #e5e7eb;
  border-radius: 14px;
  background: #ffffff;
  padding: 16px;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
}
.picker-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 12px;
}
.head-copy strong {
  font-size: 14px;
  font-weight: 600;
  color: #111827;
}
.head-copy p {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: #6b7280;
  line-height: 1.5;
}
.ref-thumb-box {
  flex-shrink: 0;
  width: 58px;
  text-align: center;
}
.ref-thumb-box img {
  width: 54px;
  height: 54px;
  object-fit: cover;
  border-radius: 10px;
  border: 1px solid #e5e7eb;
  display: block;
  margin: 0 auto 3px;
}
.ref-thumb-box span {
  font-size: 10.5px;
  color: #71717a;
  font-weight: 550;
}
.section-block {
  margin-top: 12px;
}
.sec-label {
  display: block;
  font-size: 11.5px;
  font-weight: 600;
  color: #52525b;
  margin-bottom: 7px;
}
.arch-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(132px, 1fr));
  gap: 8px;
}
.arch-chip {
  text-align: left;
  padding: 8px 10px;
  border-radius: 10px;
  border: 1.5px solid #e5e7eb;
  background: #f9fafb;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 2px;
  transition: border-color 0.14s ease, background-color 0.14s ease;
}
.arch-chip:hover:not(:disabled) {
  border-color: #d1d5db;
  background: #f3f4f6;
}
.arch-chip strong {
  font-size: 12.5px;
  color: #111827;
}
.arch-chip small {
  font-size: 11px;
  color: #6b7280;
  line-height: 1.3;
}
.arch-chip.active {
  border-color: #111827;
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}
.cand-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(136px, 1fr));
  gap: 9px;
}
.cand-tile {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 8px;
  border-radius: 11px;
  border: 1.5px solid #e5e7eb;
  background: #f9fafb;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease;
}
.cand-tile:hover:not(:disabled) {
  border-color: #d1d5db;
  background: #f3f4f6;
}
.cand-tile.active {
  border-color: #111827;
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}
.sprite-thumb {
  height: 68px;
  border-radius: 8px;
  background: #111827;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  padding: 4px;
}
.sprite-thumb.vector {
  background: linear-gradient(135deg, #18181b 0%, #27272a 100%);
}
.vector-badge {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
  font-weight: 650;
  letter-spacing: 0.1em;
  color: #e4e4e7;
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px dashed #71717a;
}
.sprite-thumb img {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
}
.cand-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.cand-meta strong {
  font-size: 12px;
  color: #111827;
}
.cand-meta small {
  font-size: 10.5px;
  color: #6b7280;
  line-height: 1.35;
}
.lic-tag {
  margin-top: 2px;
  font-size: 10px;
  color: #047857;
  font-weight: 600;
}
.palette-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  margin-top: 13px;
}
.pal-label {
  font-size: 12px;
  color: #52525b;
  font-weight: 600;
}
.pal-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  font-size: 12px;
  color: #374151;
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease, color 0.14s ease;
}
.pal-chip:hover:not(:disabled) {
  border-color: #d1d5db;
  background: #f9fafb;
}
.pal-chip.active {
  border-color: #111827;
  background: #111827;
  color: #ffffff;
  font-weight: 550;
}
.swatch {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  border: 2px solid;
}
.picker-foot {
  margin-top: 14px;
  display: flex;
  justify-content: flex-end;
}
.confirm-btn {
  padding: 8px 16px;
  border: none;
  border-radius: 999px;
  background: #111827;
  color: #ffffff;
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
  transition: background-color 0.14s ease, opacity 0.14s ease;
}
.confirm-btn:hover:not(:disabled) {
  background: #27272a;
}
.confirm-btn:disabled {
  opacity: 0.6;
  cursor: default;
}
</style>
