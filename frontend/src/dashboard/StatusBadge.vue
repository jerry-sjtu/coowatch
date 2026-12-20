<script setup lang="ts">
import { computed } from "vue";
import { humanizeLabel, statusTone } from "./shared";

const props = defineProps<{
  label: string;
  tone?: "success" | "warning" | "danger" | "info" | "neutral";
}>();

const resolvedTone = computed(() => props.tone ?? statusTone(props.label));
const displayLabel = computed(() => humanizeLabel(props.label));
</script>

<template>
  <span class="dash-badge" :class="`tone-${resolvedTone}`">
    <span class="dash-badge-dot" aria-hidden="true"></span>
    {{ displayLabel }}
  </span>
</template>
