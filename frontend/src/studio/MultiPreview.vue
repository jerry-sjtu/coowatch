<script setup lang="ts">
import { computed, ref } from "vue";
import type { Design } from "./types";
import { projectDesignToPlatform } from "./expr";
import Face from "./Face.vue";

const props = withDefaults(
  defineProps<{
    design: Design;
    clock?: string;
    day?: string;
    aod?: boolean;
    dim?: boolean;
    mask?: boolean;
  }>(),
  { clock: "08:08", day: "28", aod: false, dim: false, mask: true },
);

const emit = defineEmits<{
  "update:clock": [string];
  "update:day": [string];
  "update:aod": [boolean];
  "update:dim": [boolean];
}>();

interface GarminBucketProfile {
  id: string;
  label: string;
  screen: "amoled" | "mip";
  resolution: number;
  colors?: 64 | 16;
  lowMem: boolean;
}

const GARMIN_PROFILES: GarminBucketProfile[] = [
  {
    id: "amoled-454",
    label: "AMOLED · 454×454 (Fenix 8 / Venu 3 / FR965)",
    screen: "amoled",
    resolution: 454,
    lowMem: false,
  },
  {
    id: "mip-fenix7-260",
    label: "MIP 64-Color · 260×260 (Fenix 7 / FR955)",
    screen: "mip",
    resolution: 260,
    colors: 64,
    lowMem: false,
  },
  {
    id: "mip-fenix7x-280",
    label: "MIP 64-Color · 280×280 (Fenix 7X)",
    screen: "mip",
    resolution: 280,
    colors: 64,
    lowMem: false,
  },
  {
    id: "mip-fr255-260",
    label: "MIP 16-Color Low-Mem · 260×260 (FR255)",
    screen: "mip",
    resolution: 260,
    colors: 16,
    lowMem: true,
  },
  {
    id: "mip-fenix7s-240",
    label: "MIP 64-Color · 240×240 (Fenix 7S)",
    screen: "mip",
    resolution: 240,
    colors: 64,
    lowMem: false,
  },
  {
    id: "mip-fr55-208",
    label: "MIP 16-Color Low-Mem · 208×208 (FR55)",
    screen: "mip",
    resolution: 208,
    colors: 16,
    lowMem: true,
  },
];

const selectedBucket = ref("mip-fenix7-260");
const paletteOverride = ref<"auto" | "64" | "16">("auto");
const mipDither = ref(true);

const activeGarminProfile = computed(
  () =>
    GARMIN_PROFILES.find((p) => p.id === selectedBucket.value) ??
    GARMIN_PROFILES[0],
);

const effectiveMipColors = computed<64 | 16 | undefined>(() => {
  if (activeGarminProfile.value.screen === "amoled") return undefined;
  if (paletteOverride.value === "64") return 64;
  if (paletteOverride.value === "16") return 16;
  return activeGarminProfile.value.colors ?? 64;
});

const wearosProjection = computed(() =>
  projectDesignToPlatform(props.design, "wearos"),
);

const garminBaseProjection = computed(() =>
  projectDesignToPlatform(props.design, "garmin"),
);

const garminProjection = computed(() => {
  const { design, warnings } = garminBaseProjection.value;
  const prof = activeGarminProfile.value;
  const extraWarnings = [...warnings];
  if (prof.screen === "mip") {
    const colors = effectiveMipColors.value ?? 64;
    extraWarnings.push(
      `MIP simulation (${prof.resolution}×${prof.resolution}, ${colors}-color palette${mipDither.value ? ", Floyd-Steinberg dithered" : ""}).`,
    );
    if (prof.lowMem || colors === 16) {
      const simplifiedLayers = design.layers.filter(
        (l) => !(l.type === "image" && (l.size ?? 1) >= 0.6),
      );
      if (simplifiedLayers.length !== design.layers.length) {
        extraWarnings.push(
          "Low-memory MIP mode hid large image layer(s) (size >= 0.6) to stay under RAM budget.",
        );
      }
      return {
        design: { ...design, layers: simplifiedLayers },
        warnings: extraWarnings,
      };
    }
  }
  return { design, warnings: extraWarnings };
});

const huaweiProjection = computed(() =>
  projectDesignToPlatform(props.design, "huawei"),
);

const appleProjection = computed(() =>
  projectDesignToPlatform(props.design, "apple"),
);
</script>

<template>
  <section class="box multi-preview">
    <div class="row">
      <div>
        <h3>Side-by-Side 4-OS Real-Time Preview</h3>
        <small>
          Live projection of your current draft across Wear OS, Garmin (AMOLED &amp; MIP
          buckets), Huawei, and Apple Watch.
        </small>
      </div>
      <div class="row multi-controls">
        <select
          aria-label="Multi-OS preview time"
          :value="clock"
          @change="emit('update:clock', ($event.target as HTMLSelectElement).value)"
        >
          <option>08:08</option>
          <option>11:11</option>
          <option>23:59</option>
          <option>08:08:35</option>
        </select>
        <select
          aria-label="Multi-OS preview day"
          :value="day"
          @change="emit('update:day', ($event.target as HTMLSelectElement).value)"
        >
          <option>28</option>
          <option>31</option>
        </select>
        <button
          :aria-pressed="aod"
          @click="emit('update:aod', !aod)"
        >
          {{ aod ? "AOD / Sleep: On" : "AOD / Sleep: Off" }}
        </button>
        <button
          :aria-pressed="dim"
          @click="emit('update:dim', !dim)"
        >
          {{ dim ? "Dim: On" : "Dim: Off" }}
        </button>
      </div>
    </div>

    <div class="multi-grid">
      <article class="panel multi-card">
        <div class="row multi-card-head">
          <strong>Wear OS</strong>
          <small>450 × 450 · WFF v2</small>
        </div>
        <div class="multi-watch">
          <div class="device round" :class="{ unmask: !mask }">
            <Face
              :design="wearosProjection.design"
              :clock="clock"
              :day="day"
              :aod="aod"
              :dim="dim"
              :mask="mask"
            />
          </div>
        </div>
        <div class="multi-card-foot">
          <div v-if="wearosProjection.warnings.length" class="multi-warnings">
            <small v-for="(w, i) in wearosProjection.warnings" :key="'wo-' + i">
              • {{ w }}
            </small>
          </div>
          <small v-else class="multi-ok">All active layers supported on Wear OS.</small>
        </div>
      </article>

      <article class="panel multi-card">
        <div class="row multi-card-head">
          <strong>Garmin</strong>
          <small>
            {{
              activeGarminProfile.screen === "amoled"
                ? "454 × 454 · AMOLED"
                : `${activeGarminProfile.resolution} × ${activeGarminProfile.resolution} · MIP ${effectiveMipColors}-color`
            }}
          </small>
        </div>
        <div class="multi-watch">
          <div class="device round" :class="{ unmask: !mask }">
            <Face
              :design="garminProjection.design"
              :clock="clock"
              :day="day"
              :aod="aod"
              :dim="dim"
              :mask="mask"
              :mip-colors="effectiveMipColors"
              :mip-dither="mipDither"
              :freeze-animation="activeGarminProfile.lowMem"
              :canvas-size="
                activeGarminProfile.screen === 'mip'
                  ? activeGarminProfile.resolution
                  : undefined
              "
            />
          </div>
        </div>
        <div class="multi-card-foot">
          <div class="mip-controls">
            <label>
              Device / Bucket
              <select v-model="selectedBucket" aria-label="Garmin device bucket">
                <option v-for="p in GARMIN_PROFILES" :key="p.id" :value="p.id">
                  {{ p.label }}
                </option>
              </select>
            </label>
            <div v-if="activeGarminProfile.screen === 'mip'" class="pair">
              <label>
                MIP Palette
                <select v-model="paletteOverride" aria-label="Garmin MIP palette">
                  <option value="auto">Device Default ({{ activeGarminProfile.colors }} colors)</option>
                  <option value="64">64-Color MIP</option>
                  <option value="16">16-Color Low-Mem</option>
                </select>
              </label>
              <label class="check">
                <input type="checkbox" v-model="mipDither" />
                Dithering
              </label>
            </div>
          </div>
          <div v-if="garminProjection.warnings.length" class="multi-warnings">
            <small v-for="(w, i) in garminProjection.warnings" :key="'gm-' + i">
              • {{ w }}
            </small>
          </div>
          <small v-else class="multi-ok">All active layers supported on Garmin.</small>
        </div>
      </article>

      <article class="panel multi-card">
        <div class="row multi-card-head">
          <strong>Huawei</strong>
          <small>466 × 466 · CFF v1</small>
        </div>
        <div class="multi-watch">
          <div class="device round" :class="{ unmask: !mask }">
            <Face
              :design="huaweiProjection.design"
              :clock="clock"
              :day="day"
              :aod="false"
              :dim="dim"
              :mask="mask"
            />
          </div>
        </div>
        <div class="multi-card-foot">
          <small v-if="aod" class="multi-warnings">
            • Huawei CFF v1 preview ignores AOD mode (no AOD config).
          </small>
          <div v-if="huaweiProjection.warnings.length" class="multi-warnings">
            <small v-for="(w, i) in huaweiProjection.warnings" :key="'hw-' + i">
              • {{ w }}
            </small>
          </div>
          <small v-else-if="!aod" class="multi-ok">All active layers supported on Huawei.</small>
        </div>
      </article>

      <article class="panel multi-card">
        <div class="row multi-card-head">
          <strong>Apple Watch</strong>
          <small>396 × 484 · Photos CFF v1</small>
        </div>
        <div class="multi-watch">
          <div class="device" :class="{ unmask: !mask }">
            <Face
              :design="appleProjection.design"
              :clock="clock"
              :day="day"
              :aod="false"
              :dim="dim"
              :mask="mask"
            />
          </div>
        </div>
        <div class="multi-card-foot">
          <small v-if="aod" class="multi-warnings">
            • Apple Photos CFF v1 preview ignores AOD mode (no AOD config).
          </small>
          <div v-if="appleProjection.warnings.length" class="multi-warnings">
            <small v-for="(w, i) in appleProjection.warnings" :key="'ap-' + i">
              • {{ w }}
            </small>
          </div>
          <small v-else-if="!aod" class="multi-ok">All active layers supported on Apple Watch.</small>
        </div>
      </article>
    </div>
  </section>
</template>
