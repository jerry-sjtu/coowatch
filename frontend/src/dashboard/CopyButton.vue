<script setup lang="ts">
import { ref, onBeforeUnmount } from "vue";
import SidebarIcon from "./SidebarIcon.vue";
import { copyToClipboard } from "./shared";

const props = withDefaults(
  defineProps<{
    value: string;
    label?: string;
    copiedLabel?: string;
    ariaLabel?: string;
    compact?: boolean;
  }>(),
  {
    label: "Copy",
    copiedLabel: "Copied",
    ariaLabel: "Copy to clipboard",
    compact: false,
  },
);

const copied = ref(false);
let timer: number | undefined;

async function handleCopy() {
  const ok = await copyToClipboard(props.value);
  if (!ok) return;
  copied.value = true;
  if (timer) window.clearTimeout(timer);
  timer = window.setTimeout(() => {
    copied.value = false;
  }, 1800);
}

onBeforeUnmount(() => {
  if (timer) window.clearTimeout(timer);
});
</script>

<template>
  <button
    type="button"
    class="dash-btn"
    :class="[compact ? 'dash-btn-sm' : '', copied ? 'dash-btn-copied' : '']"
    :aria-label="props.ariaLabel"
    @click="handleCopy"
  >
    <SidebarIcon :name="copied ? 'check' : 'copy'" :size="14" />
    <span>{{ copied ? props.copiedLabel : props.label }}</span>
  </button>
</template>
