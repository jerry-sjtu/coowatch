<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, toRef, watch } from "vue";
import type { Platform, Project } from "../api";
import { useAgUiAgent, type ReferenceAttachment } from "./agui/useAgUiAgent";
import { DEFAULT_SIMULATION, type SimulationState } from "./cffV3";
import FaceV3 from "./FaceV3.vue";
import MarkdownMessage from "./MarkdownMessage.vue";
import ThreadSidebar from "./ThreadSidebar.vue";
import AssetPickerCard from "./cards/AssetPickerCard.vue";
import CommitAndPublishCard from "./cards/CommitAndPublishCard.vue";
import PlatformBuildCard from "./cards/PlatformBuildCard.vue";
import SubagentProgressCard from "./cards/SubagentProgressCard.vue";
import WatchfacePreviewCard from "./cards/WatchfacePreviewCard.vue";

const props = defineProps<{
  project: Project;
  platform: Platform;
}>();

const emit = defineEmits<{
  "open-classic": [];
  synced: [headSeq: number | null];
}>();

const projectIdRef = computed(() => props.project.id);
const platformRef = toRef(props, "platform");

const {
  threads,
  activeThreadId,
  running,
  error,
  timeline,
  pendingInterrupt,
  sharedState,
  streamingMessageId,
  loadThreads,
  createThread,
  openThread,
  sendMessage,
  resumeInterrupt,
  stopRun,
  regenerateLast,
  renameThread,
  deleteThread,
} = useAgUiAgent(projectIdRef, platformRef);

const input = ref("");
const selectedRefs = ref<{ nodeId: string; nodeName: string }[]>([]);
const attachedImages = ref<ReferenceAttachment[]>([]);
const dragDepth = ref(0);
const draggingFile = computed(() => dragDepth.value > 0);
const fileInputRef = ref<HTMLInputElement>();
const textareaRef = ref<HTMLTextAreaElement>();
const chatScroll = ref<HTMLElement>();

const sidebarOpen = ref(typeof window !== "undefined" ? window.innerWidth >= 1024 : true);
const canvasOpen = ref(false);
const showJson = ref(false);
const isNearBottom = ref(true);
const copiedMessageId = ref<string | null>(null);
const copiedJson = ref(false);
let copyTimer: ReturnType<typeof setTimeout> | null = null;
let jsonCopyTimer: ReturnType<typeof setTimeout> | null = null;

const supportsFieldSizing =
  typeof CSS !== "undefined" && typeof CSS.supports === "function"
    ? CSS.supports("field-sizing", "content")
    : false;

const sim = ref<SimulationState>({ ...DEFAULT_SIMULATION });

const designNodeCount = computed(() => sharedState.value.cff?.nodes?.length ?? 0);
const hasDesignNodes = computed(() => designNodeCount.value > 0);

watch(
  () => sharedState.value.simulation,
  (nextSim) => {
    if (nextSim) {
      sim.value = { ...sim.value, ...nextSim };
    }
  },
  { deep: true },
);

watch(
  () => sharedState.value.headSeq,
  (seq) => {
    emit("synced", seq);
  },
);

// Auto-open the Canvas drawer smoothly when a watch face design gains nodes
watch(
  hasDesignNodes,
  (hasNodes, prevHasNodes) => {
    if (hasNodes && !prevHasNodes) {
      canvasOpen.value = true;
    }
  },
  { immediate: true },
);

// Smart scroll tracking: follow new messages and streaming chunks only when user is near the bottom
const streamTailSignature = computed(() => {
  const list = timeline.value;
  if (!list.length) return "0";
  const last = list[list.length - 1];
  if (last.kind === "text" || last.kind === "reasoning") {
    return `${list.length}:${last.id}:${last.content.length}`;
  }
  if (last.kind === "subagent") {
    return `${list.length}:${last.id}:${last.status}:${last.tools.length}`;
  }
  return `${list.length}:${last.id}`;
});

function checkNearBottom() {
  const el = chatScroll.value;
  if (!el) return;
  const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
  isNearBottom.value = dist <= 96;
}

function scrollToBottom(behavior: ScrollBehavior = "smooth") {
  const el = chatScroll.value;
  if (!el) return;
  el.scrollTo({ top: el.scrollHeight, behavior });
  isNearBottom.value = true;
}

watch(streamTailSignature, async () => {
  if (!isNearBottom.value) return;
  await nextTick();
  const el = chatScroll.value;
  if (el) {
    el.scrollTo({
      top: el.scrollHeight,
      behavior: streamingMessageId.value ? "auto" : "smooth",
    });
  }
});

// JS auto-grow fallback for browsers without CSS `field-sizing: content`
function syncTextareaHeight() {
  if (supportsFieldSizing) return;
  const el = textareaRef.value;
  if (!el) return;
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
}

watch(input, () => {
  nextTick(syncTextareaHeight);
});

const palettePresets = computed(() => {
  const presets = sharedState.value.cff?.palettes?.presets || {};
  return Object.entries(presets).map(([key, tokens]) => {
    const t = tokens || {};
    const accent =
      t.accent || t.primary || t.highlight || t.foreground || Object.values(t)[0] || "#111827";
    const bg = t.bg || t.background || t.surface || "#0f172a";
    return {
      key,
      label: key.replace(/_/g, " "),
      accent,
      bg,
    };
  });
});

const activeNodeId = computed(() => selectedRefs.value[selectedRefs.value.length - 1]?.nodeId || "");

const engineBadgeText = computed(() => {
  const eng = sharedState.value.engine;
  if (eng?.engineMode === "live_llm") {
    return `Live LLM · ${eng.modelName}`;
  }
  return "Deep Agents · AG-UI 1.0";
});

const latestAssistantTextId = computed(() => {
  for (let i = timeline.value.length - 1; i >= 0; i--) {
    const item = timeline.value[i];
    if (item.kind === "text" && item.role === "assistant") {
      return item.id;
    }
  }
  return "";
});

interface StarterCard {
  id: string;
  title: string;
  subtitle: string;
  icon: "chrono" | "sport" | "minimal" | "retro";
  prompt: string;
}

const STARTER_CARDS: StarterCard[] = [
  {
    id: "chrono",
    title: "Mechanical Chrono",
    subtitle: "暗金表圈 · 动力储备与步数子表盘",
    icon: "chrono",
    prompt:
      "设计一款瑞士机械计时指针表盘：暗金配色、12 刻度表圈、左右对称动力储备与步数子表盘，底部星期日期窗",
  },
  {
    id: "sport",
    title: "Tactical Sport",
    subtitle: "高对比橙白 · 双弧形进度环与心率",
    icon: "sport",
    prompt:
      "设计一款户外越野战术仪表盘：高对比橙白配色、双弧形步数与电量进度环、大号数字时间+独立秒数和心率",
  },
  {
    id: "minimal",
    title: "Minimal Editorial",
    subtitle: "超大双行时分 · 克制留白与优雅 AOD",
    icon: "minimal",
    prompt:
      "设计一款极简艺术大字堆叠表盘：上下双行超大时分排版、克制留白与优雅 AOD 暗屏显示",
  },
  {
    id: "retro",
    title: "Retro CRT HUD",
    subtitle: "扫描线导航 · 分段电池与像素小人",
    icon: "retro",
    prompt:
      "参考复古游戏机 CRT 风格，设计一款带扫描线、导航折线、分段电池和行走像素小人的 HUD 表盘",
  },
];

function readImageFiles(files: FileList | File[]) {
  const list = Array.from(files).filter((f) => f.type.startsWith("image/"));
  for (const file of list.slice(0, 3 - attachedImages.value.length)) {
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") {
        attachedImages.value.push({
          id: crypto.randomUUID().slice(0, 8),
          name: file.name || "reference.png",
          dataUrl: reader.result,
          mimeType: file.type || "image/png",
        });
      }
    };
    reader.readAsDataURL(file);
  }
}

function onFileChange(e: Event) {
  const el = e.target as HTMLInputElement;
  if (el.files?.length) {
    readImageFiles(el.files);
    el.value = "";
  }
}

function onPaste(e: ClipboardEvent) {
  const items = e.clipboardData?.items;
  if (!items) return;
  const imgs: File[] = [];
  for (const item of Array.from(items)) {
    if (item.type.startsWith("image/")) {
      const f = item.getAsFile();
      if (f) imgs.push(f);
    }
  }
  if (imgs.length) {
    e.preventDefault();
    readImageFiles(imgs);
  }
}

function onDragEnter(e: DragEvent) {
  if (e.dataTransfer?.types?.includes("Files")) {
    dragDepth.value += 1;
  }
}

function onDragLeave() {
  dragDepth.value = Math.max(0, dragDepth.value - 1);
}

function onDrop(e: DragEvent) {
  dragDepth.value = 0;
  if (e.dataTransfer?.files?.length) {
    readImageFiles(e.dataTransfer.files);
  }
}

function removeAttachment(id: string) {
  attachedImages.value = attachedImages.value.filter((a) => a.id !== id);
}

function onSelectStageNode(payload: { nodeId: string; nodeName: string; point: [number, number] }) {
  if (!selectedRefs.value.some((r) => r.nodeId === payload.nodeId)) {
    selectedRefs.value.push({ nodeId: payload.nodeId, nodeName: payload.nodeName });
  }
  textareaRef.value?.focus();
}

function removeRef(nodeId: string) {
  selectedRefs.value = selectedRefs.value.filter((r) => r.nodeId !== nodeId);
}

function onComposerKeydown(event: KeyboardEvent) {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    // IME-safe check (guards Chinese/Japanese/Korean composition + Safari keyCode 229)
    if (event.isComposing || event.keyCode === 229) {
      return;
    }
    void submitPrompt();
  }
}

async function submitPrompt(overrideText?: string) {
  const txt = (overrideText ?? input.value).trim();
  const imgs = overrideText === undefined ? [...attachedImages.value] : [];
  if ((!txt && !imgs.length) || running.value || pendingInterrupt.value) return;
  const refs = selectedRefs.value.map((r) => r.nodeId);
  if (overrideText === undefined) {
    input.value = "";
    attachedImages.value = [];
    nextTick(syncTextareaHeight);
  }
  selectedRefs.value = [];
  isNearBottom.value = true;
  await sendMessage(txt, refs, imgs);
}

async function onResolveInterrupt(interruptId: string, payload: Record<string, unknown>) {
  isNearBottom.value = true;
  await resumeInterrupt(interruptId, payload);
}

async function handleCreateThread() {
  await createThread();
  if (typeof window !== "undefined" && window.innerWidth <= 960) {
    sidebarOpen.value = false;
  }
  isNearBottom.value = true;
}

async function handleSelectThread(id: string) {
  await openThread(id);
  if (typeof window !== "undefined" && window.innerWidth <= 960) {
    sidebarOpen.value = false;
  }
  isNearBottom.value = true;
  await nextTick();
  scrollToBottom("auto");
}

async function handleRenameThread(id: string, title: string) {
  await renameThread(id, title);
}

async function handleDeleteThread(id: string) {
  await deleteThread(id);
}

async function copyMessage(id: string, text: string) {
  try {
    await navigator.clipboard.writeText(text);
    copiedMessageId.value = id;
    if (copyTimer) clearTimeout(copyTimer);
    copyTimer = setTimeout(() => {
      copiedMessageId.value = null;
    }, 2000);
  } catch {
    // Clipboard access unavailable
  }
}

async function copyCffJson() {
  if (!sharedState.value.cff) return;
  try {
    await navigator.clipboard.writeText(JSON.stringify(sharedState.value.cff, null, 2));
    copiedJson.value = true;
    if (jsonCopyTimer) clearTimeout(jsonCopyTimer);
    jsonCopyTimer = setTimeout(() => {
      copiedJson.value = false;
    }, 1800);
  } catch {
    // Clipboard access unavailable
  }
}

function cycleWeather() {
  const order: SimulationState["weather_condition"][] = ["clear_night", "clear_day", "cloudy"];
  const idx = order.indexOf(sim.value.weather_condition);
  sim.value.weather_condition = order[(idx + 1) % order.length];
}

const canSend = computed(
  () =>
    !running.value &&
    !pendingInterrupt.value &&
    (input.value.trim().length > 0 || attachedImages.value.length > 0),
);

onMounted(() => {
  void loadThreads();
  syncTextareaHeight();
});

onBeforeUnmount(() => {
  if (copyTimer) clearTimeout(copyTimer);
  if (jsonCopyTimer) clearTimeout(jsonCopyTimer);
});
</script>

<template>
  <div class="chat-studio">
    <!-- Zone 1: Collapsible ChatGPT Left Thread Sidebar -->
    <ThreadSidebar
      :threads="threads"
      :active-thread-id="activeThreadId"
      :open="sidebarOpen"
      :running="running"
      :engine-mode="sharedState.engine?.engineMode"
      :engine-label="engineBadgeText"
      @toggle="sidebarOpen = !sidebarOpen"
      @close="sidebarOpen = false"
      @create="handleCreateThread"
      @select="handleSelectThread"
      @rename="handleRenameThread"
      @delete="handleDeleteThread"
      @open-classic="emit('open-classic')"
    />

    <!-- Zone 2: Center Spacious ChatGPT Conversational Pane -->
    <section
      class="chat-pane"
      @dragenter.prevent="onDragEnter"
      @dragover.prevent
      @dragleave.prevent="onDragLeave"
      @drop.prevent="onDrop"
    >
      <!-- Drag-and-drop overlay -->
      <div v-if="draggingFile" class="drop-overlay" aria-live="polite">
        <div class="drop-card">
          <svg class="drop-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path
              d="M12 16V7m0 0-3.5 3.5M12 7l3.5 3.5M4 16.5v1.25A2.25 2.25 0 0 0 6.25 20h11.5A2.25 2.25 0 0 0 20 17.75V16.5"
              stroke="currentColor"
              stroke-width="1.75"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
          <strong>松开即可添加参考图</strong>
          <span>支持 PNG / JPG / WebP，最多同时附带 3 张</span>
        </div>
      </div>

      <!-- Minimal ChatGPT Top Bar -->
      <header class="chat-topbar">
        <div class="topbar-left">
          <button
            v-if="!sidebarOpen"
            type="button"
            class="topbar-icon-btn"
            title="展开对话侧边栏"
            aria-label="展开对话侧边栏"
            @click="sidebarOpen = true"
          >
            <svg class="icon" viewBox="0 0 20 20" fill="none" aria-hidden="true">
              <rect
                x="2.75"
                y="3.5"
                width="14.5"
                height="13"
                rx="2.5"
                stroke="currentColor"
                stroke-width="1.5"
              />
              <path d="M7.5 3.75v12.5" stroke="currentColor" stroke-width="1.5" />
            </svg>
          </button>

          <button
            v-if="!sidebarOpen"
            type="button"
            class="topbar-icon-btn"
            title="新建对话"
            aria-label="新建对话"
            :disabled="running"
            @click="handleCreateThread"
          >
            <svg class="icon" viewBox="0 0 20 20" fill="none" aria-hidden="true">
              <path
                d="M10 4.5v11M4.5 10h11"
                stroke="currentColor"
                stroke-width="1.7"
                stroke-linecap="round"
              />
            </svg>
          </button>

          <div
            class="model-pill"
            :class="{ live: sharedState.engine?.engineMode === 'live_llm' }"
          >
            <span class="model-dot" aria-hidden="true"></span>
            <span class="model-name">{{ engineBadgeText }}</span>
          </div>
        </div>

        <div class="topbar-right">
          <button
            type="button"
            class="canvas-toggle-btn"
            :class="{ active: canvasOpen, 'has-design': hasDesignNodes }"
            :aria-expanded="canvasOpen"
            @click="canvasOpen = !canvasOpen"
          >
            <svg class="icon-sm" viewBox="0 0 18 18" fill="none" aria-hidden="true">
              <circle cx="9" cy="9" r="6.25" stroke="currentColor" stroke-width="1.5" />
              <path
                d="M9 5.75V9l2.25 1.5"
                stroke="currentColor"
                stroke-width="1.5"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
            </svg>
            <span>表盘画布</span>
            <span v-if="hasDesignNodes" class="canvas-dot" aria-hidden="true"></span>
          </button>
        </div>
      </header>

      <!-- Scrollable Conversation Stream -->
      <div ref="chatScroll" class="chat-stream" @scroll="checkNearBottom">
        <!-- Empty State -->
        <div v-if="!timeline.length" class="empty-stage">
          <div class="empty-inner">
            <div class="brand-emblem" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none">
                <circle cx="12" cy="12" r="8.5" stroke="currentColor" stroke-width="1.6" />
                <path
                  d="M12 7.25V12l3.2 2"
                  stroke="currentColor"
                  stroke-width="1.7"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                />
              </svg>
            </div>
            <h2 class="empty-title">今天想设计一款怎样的表盘？</h2>
            <p class="empty-subtitle">
              自由输入纯文字创意，或直接粘贴 / 拖入参考图，AI 将自动编排 CFF v3 场景图并校验 Wear OS 与 Garmin 双端编译。
            </p>

            <div class="starter-grid">
              <button
                v-for="card in STARTER_CARDS"
                :key="card.id"
                type="button"
                class="starter-card"
                :disabled="running"
                @click="submitPrompt(card.prompt)"
              >
                <span class="starter-icon" aria-hidden="true">
                  <!-- Mechanical Chrono -->
                  <svg v-if="card.icon === 'chrono'" viewBox="0 0 20 20" fill="none">
                    <circle cx="10" cy="10.5" r="6.5" stroke="currentColor" stroke-width="1.5" />
                    <path d="M8 2.5h4M10 10.5l2.5-2.5M10 6.5v1" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
                  </svg>
                  <!-- Tactical Sport -->
                  <svg v-else-if="card.icon === 'sport'" viewBox="0 0 20 20" fill="none">
                    <path d="M4.5 14a7 7 0 1 1 11 0" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
                    <path d="M10 11.5 13.2 7.8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
                    <circle cx="10" cy="12" r="1.3" fill="currentColor" />
                  </svg>
                  <!-- Minimal Editorial -->
                  <svg v-else-if="card.icon === 'minimal'" viewBox="0 0 20 20" fill="none">
                    <rect x="4" y="3.5" width="12" height="13" rx="2.5" stroke="currentColor" stroke-width="1.5" />
                    <path d="M7.2 8h5.6M7.2 12h4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
                  </svg>
                  <!-- Retro CRT HUD -->
                  <svg v-else viewBox="0 0 20 20" fill="none">
                    <rect x="2.75" y="4" width="14.5" height="11" rx="2" stroke="currentColor" stroke-width="1.5" />
                    <path d="M5.5 10.5h2.5l1.5-2.5 2 4 1.3-1.5h1.7M7 17h6" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                </span>
                <span class="starter-copy">
                  <strong>{{ card.title }}</strong>
                  <small>{{ card.subtitle }}</small>
                </span>
              </button>
            </div>
          </div>
        </div>

        <!-- Active Conversation Stream -->
        <div v-else class="stream-inner">
          <template v-for="item in timeline" :key="item.id">
            <!-- User Message: soft neutral right-aligned pill -->
            <article v-if="item.kind === 'text' && item.role === 'user'" class="msg-row user">
              <div class="user-stack">
                <div v-if="item.images?.length" class="user-images">
                  <img
                    v-for="(src, idx) in item.images"
                    :key="idx"
                    :src="src"
                    alt="上传的参考图"
                    class="user-ref-img"
                  />
                </div>
                <div v-if="item.content" class="user-pill">{{ item.content }}</div>
              </div>
            </article>

            <!-- Assistant Message: clean editorial prose + subtle hover action bar -->
            <article v-else-if="item.kind === 'text' && item.role === 'assistant'" class="msg-row assistant">
              <div class="ai-emblem" aria-hidden="true">
                <svg viewBox="0 0 20 20" fill="none">
                  <circle cx="10" cy="10" r="6.75" stroke="currentColor" stroke-width="1.5" />
                  <path
                    d="M10 6.5V10l2.4 1.5"
                    stroke="currentColor"
                    stroke-width="1.5"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                  />
                </svg>
              </div>
              <div class="assistant-body">
                <MarkdownMessage
                  :content="item.content"
                  :streaming="streamingMessageId === item.id"
                />
                <div
                  v-if="streamingMessageId !== item.id && item.content"
                  class="msg-actions"
                  :class="{ visible: item.id === latestAssistantTextId }"
                >
                  <button
                    type="button"
                    class="msg-action-btn"
                    :title="copiedMessageId === item.id ? '已复制' : '复制回复'"
                    @click="copyMessage(item.id, item.content)"
                  >
                    <svg
                      v-if="copiedMessageId === item.id"
                      class="icon-xs"
                      viewBox="0 0 16 16"
                      fill="none"
                      aria-hidden="true"
                    >
                      <path
                        d="M3.5 8.5l3 3 6-6.5"
                        stroke="currentColor"
                        stroke-width="1.7"
                        stroke-linecap="round"
                        stroke-linejoin="round"
                      />
                    </svg>
                    <svg
                      v-else
                      class="icon-xs"
                      viewBox="0 0 16 16"
                      fill="none"
                      aria-hidden="true"
                    >
                      <rect x="5.5" y="5.5" width="7.5" height="8" rx="1.5" stroke="currentColor" stroke-width="1.35" />
                      <path
                        d="M10.5 5.5V4A1.5 1.5 0 0 0 9 2.5H4A1.5 1.5 0 0 0 2.5 4v6A1.5 1.5 0 0 0 4 11.5h1.5"
                        stroke="currentColor"
                        stroke-width="1.35"
                      />
                    </svg>
                    <span>{{ copiedMessageId === item.id ? "已复制" : "复制" }}</span>
                  </button>

                  <button
                    v-if="item.id === latestAssistantTextId && !running && !pendingInterrupt"
                    type="button"
                    class="msg-action-btn"
                    title="重新生成回复"
                    @click="regenerateLast()"
                  >
                    <svg class="icon-xs" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                      <path
                        d="M13 8a5 5 0 1 1-1.35-3.42M13 3.25v2.6h-2.6"
                        stroke="currentColor"
                        stroke-width="1.35"
                        stroke-linecap="round"
                        stroke-linejoin="round"
                      />
                    </svg>
                    <span>重新生成</span>
                  </button>
                </div>
              </div>
            </article>

            <!-- Collapsible Reasoning Disclosure (o1/o3 style) -->
            <details v-else-if="item.kind === 'reasoning'" class="reasoning-disclosure">
              <summary class="reasoning-summary">
                <span class="reasoning-label">思考与规划摘要</span>
              </summary>
              <div class="reasoning-body">
                <p>{{ item.content }}</p>
              </div>
            </details>

            <!-- Compact Subagent / Tool Execution Chip -->
            <div v-else-if="item.kind === 'subagent'" class="subagent-chip">
              <span class="sub-status-dot" :class="item.status" aria-hidden="true"></span>
              <span class="sub-name">{{ item.name }}</span>
              <span v-if="item.description" class="sub-desc">{{ item.description }}</span>
              <span v-for="tool in item.tools" :key="tool.id" class="tool-chip" :class="tool.status">
                {{ tool.name }}
              </span>
            </div>

            <!-- AG-UI Inline Interactive Cards -->
            <div v-else-if="item.kind === 'activity'" class="activity-slot">
              <SubagentProgressCard
                v-if="item.activityType === 'AGENT_PLAN'"
                :content="item.content"
              />
              <AssetPickerCard
                v-else-if="item.activityType === 'ASSET_PICKER'"
                :content="item.content"
                :disabled="running"
                @resolve="onResolveInterrupt"
              />
              <WatchfacePreviewCard
                v-else-if="item.activityType === 'WATCHFACE_PREVIEW'"
                :content="item.content"
              />
              <PlatformBuildCard
                v-else-if="item.activityType === 'BUILD_REPORT'"
                :content="item.content"
              />
              <CommitAndPublishCard
                v-else-if="item.activityType === 'COMMIT_CONFIRM'"
                :content="item.content"
                :disabled="running"
                @resolve="onResolveInterrupt"
              />
            </div>
          </template>

          <!-- Subtle thinking indicator when waiting for next chunk -->
          <div v-if="running && !streamingMessageId" class="thinking-row" aria-live="polite">
            <span class="pulse-orb" aria-hidden="true"></span>
            <span>Deep Agents 正在协同编排与验证…</span>
          </div>

          <p v-if="error" class="err-banner" role="alert">{{ error }}</p>
        </div>
      </div>

      <!-- Floating Scroll-to-Bottom Button -->
      <div v-if="!isNearBottom && timeline.length" class="scroll-bottom-anchor">
        <button
          type="button"
          class="scroll-bottom-btn"
          title="滚动到底部"
          aria-label="滚动到底部"
          @click="scrollToBottom('smooth')"
        >
          <svg class="icon-sm" viewBox="0 0 18 18" fill="none" aria-hidden="true">
            <path
              d="M9 4v9.5m0 0-3.75-3.75M9 13.5l3.75-3.75"
              stroke="currentColor"
              stroke-width="1.65"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
        </button>
      </div>

      <!-- Floating ChatGPT Pill Composer -->
      <footer class="composer-shell">
        <form class="composer-pill" @submit.prevent="submitPrompt()">
          <!-- Top inside pill: attached reference images -->
          <div v-if="attachedImages.length" class="pill-attachments">
            <div v-for="att in attachedImages" :key="att.id" class="attach-thumb">
              <img :src="att.dataUrl" :alt="att.name" />
              <button
                type="button"
                class="thumb-remove"
                aria-label="移除参考图"
                @click="removeAttachment(att.id)"
              >
                ×
              </button>
            </div>
            <span class="attach-meta">已附 {{ attachedImages.length }}/3 张参考图</span>
          </div>

          <!-- Top inside pill: @node:<id> click-to-reference chips -->
          <div v-if="selectedRefs.length" class="pill-refs">
            <span v-for="r in selectedRefs" :key="r.nodeId" class="node-ref-chip">
              <span>@node:{{ r.nodeId }}</span>
              <button
                type="button"
                aria-label="移除节点引用"
                @click="removeRef(r.nodeId)"
              >
                ×
              </button>
            </span>
          </div>

          <!-- Auto-growing textarea -->
          <label for="chat-studio-composer" class="sr-only">输入表盘设计需求</label>
          <textarea
            id="chat-studio-composer"
            ref="textareaRef"
            v-model="input"
            rows="1"
            class="composer-textarea"
            :disabled="Boolean(pendingInterrupt)"
            :placeholder="
              pendingInterrupt
                ? '请先在上方交互卡片完成选择或确认…'
                : '描述你想设计的表盘风格，或粘贴 / 拖入参考图…'
            "
            @input="syncTextareaHeight"
            @paste="onPaste"
            @keydown="onComposerKeydown"
          ></textarea>

          <!-- Bottom toolbar inside pill -->
          <div class="pill-toolbar">
            <div class="toolbar-left">
              <input
                ref="fileInputRef"
                type="file"
                accept="image/*"
                multiple
                class="hidden-file"
                @change="onFileChange"
              />
              <button
                type="button"
                class="pill-attach-btn"
                title="上传参考图（支持 Ctrl+V 粘贴或拖入）"
                :disabled="running || Boolean(pendingInterrupt) || attachedImages.length >= 3"
                @click="fileInputRef?.click()"
              >
                <svg class="icon-sm" viewBox="0 0 18 18" fill="none" aria-hidden="true">
                  <path
                    d="M9 4v10M4 9h10"
                    stroke="currentColor"
                    stroke-width="1.65"
                    stroke-linecap="round"
                  />
                </svg>
                <span>参考图</span>
              </button>
              <span class="composer-hint">支持粘贴/拖入参考图 · Enter 发送</span>
            </div>

            <div class="toolbar-right">
              <!-- Stop button while running -->
              <button
                v-if="running"
                type="button"
                class="circle-action-btn stop"
                title="停止生成"
                aria-label="停止生成"
                @click="stopRun()"
              >
                <svg class="stop-icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                  <rect x="4" y="4" width="8" height="8" rx="1.6" fill="currentColor" />
                </svg>
              </button>

              <!-- Send button when idle -->
              <button
                v-else
                type="submit"
                class="circle-action-btn send"
                title="发送 (Enter)"
                aria-label="发送消息"
                :disabled="!canSend"
              >
                <svg class="icon-sm" viewBox="0 0 18 18" fill="none" aria-hidden="true">
                  <path
                    d="M9 13.75V4.25m0 0L5.25 8M9 4.25 12.75 8"
                    stroke="currentColor"
                    stroke-width="1.85"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                  />
                </svg>
              </button>
            </div>
          </div>
        </form>
      </footer>
    </section>

    <!-- Zone 3: ChatGPT Canvas-style Live Watch Face Stage Drawer -->
    <aside
      class="canvas-pane"
      :class="{ collapsed: !canvasOpen }"
      aria-label="实时表盘画布"
      :aria-hidden="!canvasOpen"
    >
      <div class="canvas-inner">
        <header class="canvas-head">
          <div class="canvas-title-block">
            <strong class="canvas-title">{{ sharedState.cff?.name || "实时表盘画布" }}</strong>
            <small class="canvas-meta">
              CFF v3 · {{ platform.toUpperCase() }}
              <template v-if="designNodeCount"> · {{ designNodeCount }} 节点</template>
            </small>
          </div>
          <div class="canvas-head-actions">
            <button
              type="button"
              class="canvas-pill-btn"
              :class="{ active: showJson }"
              @click="showJson = !showJson"
            >
              {{ showJson ? "画布" : "JSON" }}
            </button>
            <button
              type="button"
              class="topbar-icon-btn sm"
              title="收起表盘画布"
              aria-label="收起表盘画布"
              @click="canvasOpen = false"
            >
              <svg class="icon-sm" viewBox="0 0 18 18" fill="none" aria-hidden="true">
                <path
                  d="M5 5l8 8M13 5l-8 8"
                  stroke="currentColor"
                  stroke-width="1.6"
                  stroke-linecap="round"
                />
              </svg>
            </button>
          </div>
        </header>

        <!-- Visual Watch Face Canvas -->
        <div v-if="!showJson" class="canvas-scroll">
          <div class="mode-segmented" role="group" aria-label="显示模式">
            <button
              type="button"
              :class="{ active: !sim.aod && !sim.mipColors }"
              @click="sim.aod = false; sim.mipColors = null"
            >
              Active
            </button>
            <button
              type="button"
              :class="{ active: sim.aod }"
              @click="sim.aod = true; sim.mipColors = null"
            >
              AOD
            </button>
            <button
              type="button"
              :class="{ active: sim.mipColors === 64 }"
              @click="sim.aod = false; sim.mipColors = sim.mipColors === 64 ? null : 64"
            >
              MIP 64
            </button>
          </div>

          <div class="watch-showcase">
            <FaceV3
              v-if="sharedState.cff"
              :design="sharedState.cff"
              :simulation="sim"
              :selected-node-id="activeNodeId"
              interactive
              @select-node="onSelectStageNode"
            />
            <div v-else class="watch-placeholder">
              <div class="placeholder-dial">
                <span>10:09</span>
                <small>等待表盘生成</small>
              </div>
            </div>
          </div>

          <p class="stage-tip">点击表盘任意元素，即可在对话框中 @node 指哪改哪</p>

          <!-- Theme Palette Swatches -->
          <div v-if="palettePresets.length" class="canvas-block">
            <div class="block-label">主题配色</div>
            <div class="palette-list">
              <button
                v-for="p in palettePresets"
                :key="p.key"
                type="button"
                class="palette-swatch-btn"
                :class="{ active: (sim.palette || sharedState.cff?.palettes?.default) === p.key }"
                @click="sim.palette = p.key"
              >
                <span
                  class="swatch-dot"
                  :style="{ backgroundColor: p.accent, boxShadow: `inset 0 0 0 2px ${p.bg}` }"
                  aria-hidden="true"
                ></span>
                <span>{{ p.label }}</span>
              </button>
            </div>
          </div>

          <!-- Collapsible State Simulator Accordion (uncluttered by default) -->
          <details class="sim-accordion">
            <summary class="sim-summary">
              <span>工况仿真器</span>
              <span class="sim-summary-meta">{{ sim.clock.slice(0, 5) }} · {{ sim.battery_pct }}%</span>
            </summary>
            <div class="sim-body">
              <div class="sim-grid">
                <label class="sim-field">
                  <span>时间</span>
                  <input v-model="sim.clock" type="text" placeholder="16:56:37" />
                </label>
                <label class="sim-field">
                  <span>电量 · {{ sim.battery_pct }}%</span>
                  <input v-model.number="sim.battery_pct" type="range" min="0" max="100" />
                </label>
              </div>
              <div class="sim-toggles">
                <button type="button" @click="cycleWeather">
                  天气：{{ sim.weather_condition }}
                </button>
                <button
                  type="button"
                  :class="{ active: sim.notification_count > 0 }"
                  @click="sim.notification_count = sim.notification_count > 0 ? 0 : 3"
                >
                  消息 {{ sim.notification_count > 0 ? "亮" : "暗" }}
                </button>
                <button
                  type="button"
                  :class="{ active: sim.alarm_count > 0 }"
                  @click="sim.alarm_count = sim.alarm_count > 0 ? 0 : 1"
                >
                  闹钟 {{ sim.alarm_count > 0 ? "亮" : "暗" }}
                </button>
                <button
                  type="button"
                  :class="{ active: sim.bluetooth_connected > 0 }"
                  @click="sim.bluetooth_connected = sim.bluetooth_connected > 0 ? 0 : 1"
                >
                  蓝牙 {{ sim.bluetooth_connected > 0 ? "连" : "断" }}
                </button>
              </div>
            </div>
          </details>
        </div>

        <!-- CFF v3 JSON Drawer -->
        <div v-else class="json-drawer">
          <div class="json-toolbar">
            <span>CFF v3 Scene Graph</span>
            <button
              type="button"
              class="json-copy-btn"
              :disabled="!sharedState.cff"
              @click="copyCffJson"
            >
              {{ copiedJson ? "已复制" : "复制 JSON" }}
            </button>
          </div>
          <pre class="json-viewer">{{ JSON.stringify(sharedState.cff, null, 2) }}</pre>
        </div>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.chat-studio {
  position: relative;
  display: flex;
  align-items: stretch;
  min-height: 620px;
  height: calc(100vh - 156px);
  height: calc(100dvh - 156px);
  border: 1px solid #e5e7eb;
  border-radius: 16px;
  background: #ffffff;
  overflow: hidden;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
}

/* ── Center Chat Pane ────────────────────────────────────────────────── */
.chat-pane {
  position: relative;
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: #ffffff;
  min-height: 0;
}

.drop-overlay {
  position: absolute;
  inset: 12px;
  z-index: 30;
  border-radius: 16px;
  border: 2px dashed #111827;
  background: rgba(255, 255, 255, 0.92);
  backdrop-filter: blur(4px);
  display: flex;
  align-items: center;
  justify-content: center;
  pointer-events: none;
}

.drop-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  color: #111827;
}

.drop-icon {
  width: 32px;
  height: 32px;
}

.drop-card strong {
  font-size: 15px;
}

.drop-card span {
  font-size: 12.5px;
  color: #6b7280;
}

/* Top Bar */
.chat-topbar {
  height: 52px;
  flex-shrink: 0;
  padding: 0 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  border-bottom: 1px solid #f0f0f2;
  background: rgba(255, 255, 255, 0.9);
  backdrop-filter: blur(8px);
}

.topbar-left,
.topbar-right {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.topbar-icon-btn {
  width: 34px;
  height: 34px;
  border: none;
  border-radius: 9px;
  background: transparent;
  color: #52525b;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.topbar-icon-btn.sm {
  width: 30px;
  height: 30px;
}

.topbar-icon-btn:hover:not(:disabled) {
  background: #f3f4f6;
  color: #0d0d0d;
}

.topbar-icon-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.model-pill {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 5px 11px;
  border-radius: 999px;
  background: #f6f7f9;
  color: #27272a;
  font-size: 13px;
  font-weight: 550;
  min-width: 0;
}

.model-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #71717a;
  flex-shrink: 0;
}

.model-pill.live .model-dot {
  background: #10b981;
}

.model-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.canvas-toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border-radius: 999px;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  color: #374151;
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.canvas-toggle-btn:hover {
  background: #f9fafb;
  border-color: #d1d5db;
  color: #111827;
}

.canvas-toggle-btn.active {
  background: #111827;
  border-color: #111827;
  color: #ffffff;
}

.canvas-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #10b981;
}

.icon {
  width: 18px;
  height: 18px;
}

.icon-sm {
  width: 15px;
  height: 15px;
}

.icon-xs {
  width: 13px;
  height: 13px;
}

/* ── Chat Stream ─────────────────────────────────────────────────────── */
.chat-stream {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  display: flex;
  flex-direction: column;
  --scrollbar-thumb: #9ca3af;
  --scrollbar-track: transparent;
  scrollbar-width: thin;
  scrollbar-color: var(--scrollbar-thumb) var(--scrollbar-track);
}

@supports not (scrollbar-color: auto) {
  .chat-stream {
    scrollbar-width: auto;
  }
  .chat-stream::-webkit-scrollbar {
    width: 7px;
  }
  .chat-stream::-webkit-scrollbar-thumb {
    background: var(--scrollbar-thumb);
    border-radius: 999px;
  }
  .chat-stream::-webkit-scrollbar-track {
    background: var(--scrollbar-track);
  }
}

/* Empty State */
.empty-stage {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 28px 20px 18px;
}

.empty-inner {
  max-width: 720px;
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
}

.brand-emblem {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  background: #111827;
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 16px;
  box-shadow: 0 6px 18px rgba(15, 23, 42, 0.12);
}

.brand-emblem svg {
  width: 22px;
  height: 22px;
}

.empty-title {
  margin: 0 0 8px;
  font-size: 25px;
  font-weight: 620;
  letter-spacing: -0.025em;
  color: #0d0d0d;
  line-height: 1.25;
}

.empty-subtitle {
  margin: 0 0 26px;
  max-width: 540px;
  font-size: 13.5px;
  line-height: 1.6;
  color: #6b7280;
}

.starter-grid {
  width: 100%;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.starter-card {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  text-align: left;
  padding: 13px 14px;
  border-radius: 14px;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  cursor: pointer;
  transition:
    background-color 0.15s ease,
    border-color 0.15s ease,
    box-shadow 0.15s ease,
    transform 0.15s ease;
}

.starter-card:hover:not(:disabled) {
  background: #fafafa;
  border-color: #d1d5db;
  box-shadow: 0 4px 12px rgba(15, 23, 42, 0.05);
  transform: translateY(-1px);
}

.starter-card:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.starter-icon {
  width: 32px;
  height: 32px;
  border-radius: 9px;
  background: #f4f4f5;
  color: #18181b;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.starter-icon svg {
  width: 17px;
  height: 17px;
}

.starter-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.starter-copy strong {
  font-size: 13.5px;
  font-weight: 600;
  color: #111827;
}

.starter-copy small {
  font-size: 12px;
  line-height: 1.4;
  color: #6b7280;
}

/* Message Stream */
.stream-inner {
  max-width: 760px;
  width: 100%;
  margin: 0 auto;
  padding: 22px 20px 28px;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* User Message */
.msg-row.user {
  display: flex;
  justify-content: flex-end;
}

.user-stack {
  max-width: 78%;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 8px;
}

.user-images {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 6px;
}

.user-ref-img {
  width: 92px;
  height: 92px;
  object-fit: cover;
  border-radius: 12px;
  border: 1px solid #e5e7eb;
  background: #f9fafb;
}

.user-pill {
  padding: 10px 16px;
  border-radius: 20px;
  background: #f4f4f4;
  color: #0f172a;
  font-size: 14.5px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

/* Assistant Message */
.msg-row.assistant {
  display: flex;
  align-items: flex-start;
  gap: 13px;
}

.ai-emblem {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  color: #111827;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  margin-top: 2px;
}

.ai-emblem svg {
  width: 15px;
  height: 15px;
}

.assistant-body {
  flex: 1;
  min-width: 0;
  color: #0d0d0d;
  font-size: 14.5px;
  line-height: 1.68;
}

.msg-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 6px;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.msg-row.assistant:hover .msg-actions,
.msg-row.assistant:focus-within .msg-actions,
.msg-actions.visible {
  opacity: 1;
}

.msg-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: #6b7280;
  font-size: 12px;
  cursor: pointer;
  transition: background-color 0.12s ease, color 0.12s ease;
}

.msg-action-btn:hover {
  background: #f3f4f6;
  color: #111827;
}

/* Reasoning Disclosure (o1/o3 style with modern details animation) */
.reasoning-disclosure {
  margin-left: 41px;
  border-radius: 12px;
  background: #fafafa;
  border: 1px solid #ececef;
  font-size: 12.5px;
  color: #52525b;
}

.reasoning-summary {
  list-style: none;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 8px 12px;
  cursor: pointer;
  user-select: none;
  font-weight: 550;
  color: #3f3f46;
}

.reasoning-summary::-webkit-details-marker {
  display: none;
}

.reasoning-summary::before {
  content: "";
  width: 6px;
  height: 6px;
  border-right: 1.6px solid currentColor;
  border-bottom: 1.6px solid currentColor;
  transform: rotate(-45deg);
  transition: transform 0.2s ease;
  margin-right: 2px;
  flex-shrink: 0;
}

.reasoning-disclosure[open] > .reasoning-summary::before {
  transform: rotate(45deg);
}

.reasoning-disclosure::details-content {
  interpolate-size: allow-keywords;
  overflow: clip;
  contain: layout;
}

.reasoning-disclosure:not([open])::details-content {
  block-size: 0;
}

@media (prefers-reduced-motion: no-preference) {
  .reasoning-disclosure::details-content {
    transition: block-size 0.22s ease, content-visibility 0.22s ease;
    transition-behavior: allow-discrete;
  }
}

.reasoning-body {
  padding: 0 12px 10px 14px;
}

.reasoning-body p {
  margin: 0;
  padding-left: 10px;
  border-left: 2px solid #e4e4e7;
  line-height: 1.6;
  white-space: pre-wrap;
  color: #52525b;
}

/* Compact Subagent / Tool Chip */
.subagent-chip {
  margin-left: 41px;
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  padding: 6px 11px;
  border-radius: 10px;
  border: 1px solid #ececef;
  background: #fafafa;
  font-size: 12px;
  color: #3f3f46;
  align-self: flex-start;
}

.sub-status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #2563eb;
  flex-shrink: 0;
}

.sub-status-dot.running {
  animation: pulseDot 1.3s ease-in-out infinite;
}

.sub-status-dot.done {
  background: #10b981;
}

.sub-status-dot.error {
  background: #ef4444;
}

.sub-name {
  font-weight: 600;
  color: #18181b;
}

.sub-desc {
  color: #71717a;
}

.tool-chip {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 6px;
  background: #f0f0f2;
  color: #3f3f46;
}

.tool-chip.running {
  background: #eff6ff;
  color: #1d4ed8;
}

.activity-slot {
  width: 100%;
}

/* Thinking Row */
.thinking-row {
  margin-left: 41px;
  display: inline-flex;
  align-items: center;
  gap: 9px;
  font-size: 13px;
  color: #6b7280;
}

.pulse-orb {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: #111827;
  animation: pulseDot 1.2s ease-in-out infinite;
}

@keyframes pulseDot {
  0%,
  100% {
    opacity: 0.35;
    transform: scale(0.85);
  }
  50% {
    opacity: 1;
    transform: scale(1.1);
  }
}

.err-banner {
  margin: 0;
  padding: 10px 14px;
  border-radius: 12px;
  border: 1px solid #fecaca;
  background: #fef2f2;
  color: #991b1b;
  font-size: 13px;
}

/* ── Floating Scroll-to-Bottom Button ────────────────────────────────── */
.scroll-bottom-anchor {
  position: relative;
  height: 0;
  display: flex;
  justify-content: center;
  z-index: 10;
}

.scroll-bottom-btn {
  position: absolute;
  bottom: 10px;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  color: #374151;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  box-shadow: 0 3px 12px rgba(15, 23, 42, 0.1);
  transition: transform 0.14s ease, box-shadow 0.14s ease, color 0.14s ease;
}

.scroll-bottom-btn:hover {
  transform: translateY(-1px);
  box-shadow: 0 5px 16px rgba(15, 23, 42, 0.14);
  color: #111827;
}

/* ── Floating ChatGPT Pill Composer ──────────────────────────────────── */
.composer-shell {
  flex-shrink: 0;
  padding: 6px 20px 16px;
  background: linear-gradient(to top, #ffffff 82%, rgba(255, 255, 255, 0));
}

.composer-pill {
  max-width: 760px;
  width: 100%;
  margin: 0 auto;
  padding: 12px 14px 10px 16px;
  border-radius: 24px;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  box-shadow: 0 4px 20px rgba(15, 23, 42, 0.06);
  display: flex;
  flex-direction: column;
  gap: 8px;
  box-sizing: border-box;
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.composer-pill:focus-within {
  border-color: #cbd5e1;
  box-shadow: 0 6px 24px rgba(15, 23, 42, 0.09);
}

.pill-attachments {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.attach-thumb {
  position: relative;
  width: 52px;
  height: 52px;
  border-radius: 10px;
  overflow: hidden;
  border: 1px solid #e5e7eb;
  background: #f9fafb;
}

.attach-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.thumb-remove {
  position: absolute;
  top: 3px;
  right: 3px;
  width: 18px;
  height: 18px;
  border: none;
  border-radius: 50%;
  background: rgba(17, 24, 39, 0.8);
  color: #ffffff;
  font-size: 12px;
  line-height: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.attach-meta {
  font-size: 11.5px;
  color: #6b7280;
}

.pill-refs {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.node-ref-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border-radius: 999px;
  background: #f3f4f6;
  border: 1px solid #e5e7eb;
  color: #111827;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11.5px;
}

.node-ref-chip button {
  border: none;
  background: transparent;
  color: #6b7280;
  cursor: pointer;
  padding: 0 1px;
  font-size: 13px;
  line-height: 1;
}

.node-ref-chip button:hover {
  color: #111827;
}

.composer-textarea {
  field-sizing: content;
  height: auto;
  width: 100%;
  min-block-size: 26px;
  max-block-size: 180px;
  resize: none;
  border: none;
  outline: none;
  background: transparent;
  padding: 2px 0;
  margin: 0;
  font-family: inherit;
  font-size: 14.5px;
  line-height: 1.55;
  color: #0d0d0d;
  overflow-y: auto;
  --scrollbar-thumb: #9ca3af;
  --scrollbar-track: transparent;
  scrollbar-width: thin;
  scrollbar-color: var(--scrollbar-thumb) var(--scrollbar-track);
}

.composer-textarea::placeholder {
  color: #9ca3af;
}

.composer-textarea:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.pill-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.hidden-file {
  display: none;
}

.pill-attach-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 11px;
  border-radius: 999px;
  border: 1px solid #e5e7eb;
  background: #f9fafb;
  color: #374151;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.pill-attach-btn:hover:not(:disabled) {
  background: #f3f4f6;
  border-color: #d1d5db;
  color: #111827;
}

.pill-attach-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.composer-hint {
  font-size: 11.5px;
  color: #9ca3af;
}

.circle-action-btn {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  border: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background-color 0.14s ease, transform 0.12s ease, opacity 0.14s ease;
}

.circle-action-btn.send {
  background: #0d0d0d;
  color: #ffffff;
}

.circle-action-btn.send:hover:not(:disabled) {
  background: #27272a;
}

.circle-action-btn.send:disabled {
  background: #e5e7eb;
  color: #9ca3af;
  cursor: not-allowed;
}

.circle-action-btn.stop {
  background: #0d0d0d;
  color: #ffffff;
}

.circle-action-btn.stop:hover {
  background: #27272a;
}

.stop-icon {
  width: 15px;
  height: 15px;
}

/* ── Zone 3: ChatGPT Canvas-style Watch Face Drawer ──────────────────── */
.canvas-pane {
  width: 388px;
  flex-shrink: 0;
  border-left: 1px solid #ececec;
  background: #fafafa;
  overflow: hidden;
  transition:
    width 0.24s cubic-bezier(0.2, 0.8, 0.2, 1),
    border-color 0.24s ease;
  display: flex;
  flex-direction: column;
}

.canvas-pane.collapsed {
  width: 0;
  border-left-color: transparent;
}

.canvas-inner {
  width: 388px;
  height: 100%;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.canvas-head {
  height: 52px;
  flex-shrink: 0;
  padding: 0 14px;
  border-bottom: 1px solid #ececec;
  background: #ffffff;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.canvas-title-block {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.canvas-title {
  font-size: 13.5px;
  font-weight: 600;
  color: #0d0d0d;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.canvas-meta {
  font-size: 11px;
  color: #71717a;
}

.canvas-head-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.canvas-pill-btn {
  padding: 4px 10px;
  border-radius: 8px;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  color: #374151;
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease, border-color 0.14s ease;
}

.canvas-pill-btn:hover {
  background: #f3f4f6;
  color: #111827;
}

.canvas-pill-btn.active {
  background: #111827;
  border-color: #111827;
  color: #ffffff;
}

.canvas-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 14px 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 0;
  --scrollbar-thumb: #9ca3af;
  --scrollbar-track: transparent;
  scrollbar-width: thin;
  scrollbar-color: var(--scrollbar-thumb) var(--scrollbar-track);
}

@supports not (scrollbar-color: auto) {
  .canvas-scroll {
    scrollbar-width: auto;
  }
  .canvas-scroll::-webkit-scrollbar {
    width: 6px;
  }
  .canvas-scroll::-webkit-scrollbar-thumb {
    background: var(--scrollbar-thumb);
    border-radius: 999px;
  }
  .canvas-scroll::-webkit-scrollbar-track {
    background: var(--scrollbar-track);
  }
}

.mode-segmented {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 3px;
  padding: 3px;
  border-radius: 11px;
  background: #ececef;
}

.mode-segmented button {
  padding: 6px 8px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: #52525b;
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease, box-shadow 0.14s ease;
}

.mode-segmented button.active {
  background: #ffffff;
  color: #0d0d0d;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}

.watch-showcase {
  padding: 18px 14px;
  border-radius: 18px;
  background: radial-gradient(circle at 50% 35%, #ffffff 0%, #f1f2f6 100%);
  border: 1px solid #e7e8ec;
  display: flex;
  align-items: center;
  justify-content: center;
}

.watch-showcase > :deep(*) {
  width: min(272px, 100%);
}

.watch-placeholder {
  width: 240px;
  height: 240px;
  border-radius: 50%;
  background: #111827;
  border: 6px solid #27272a;
  display: flex;
  align-items: center;
  justify-content: center;
  box-shadow: 0 12px 30px rgba(15, 23, 42, 0.14);
}

.placeholder-dial {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  color: #e4e4e7;
}

.placeholder-dial span {
  font-size: 32px;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.placeholder-dial small {
  font-size: 11.5px;
  color: #9ca3af;
}

.stage-tip {
  margin: -4px 0 0;
  text-align: center;
  font-size: 11.5px;
  color: #71717a;
}

.canvas-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.block-label {
  font-size: 11.5px;
  font-weight: 600;
  color: #52525b;
}

.palette-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.palette-swatch-btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  color: #374151;
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease, color 0.14s ease;
}

.palette-swatch-btn:hover {
  border-color: #d1d5db;
  background: #f9fafb;
}

.palette-swatch-btn.active {
  border-color: #111827;
  background: #111827;
  color: #ffffff;
  font-weight: 550;
}

.swatch-dot {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  flex-shrink: 0;
}

/* Collapsible State Simulator Accordion */
.sim-accordion {
  border-radius: 12px;
  border: 1px solid #e5e7eb;
  background: #ffffff;
}

.sim-summary {
  list-style: none;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  font-size: 12.5px;
  font-weight: 600;
  color: #27272a;
  cursor: pointer;
  user-select: none;
}

.sim-summary::-webkit-details-marker {
  display: none;
}

.sim-summary::before {
  content: "";
  width: 6px;
  height: 6px;
  border-right: 1.6px solid currentColor;
  border-bottom: 1.6px solid currentColor;
  transform: rotate(-45deg);
  transition: transform 0.2s ease;
  flex-shrink: 0;
}

.sim-accordion[open] > .sim-summary::before {
  transform: rotate(45deg);
}

.sim-summary-meta {
  margin-left: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px;
  font-weight: 500;
  color: #71717a;
}

.sim-accordion::details-content {
  interpolate-size: allow-keywords;
  overflow: clip;
  contain: layout;
}

.sim-accordion:not([open])::details-content {
  block-size: 0;
}

@media (prefers-reduced-motion: no-preference) {
  .sim-accordion::details-content {
    transition: block-size 0.22s ease, content-visibility 0.22s ease;
    transition-behavior: allow-discrete;
  }
}

.sim-body {
  padding: 2px 12px 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  border-top: 1px solid #f3f4f6;
}

.sim-grid {
  padding-top: 8px;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.sim-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 11.5px;
  color: #52525b;
}

.sim-field input[type="text"] {
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid #e5e7eb;
  background: #fafafa;
  color: #111827;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}

.sim-field input[type="range"] {
  accent-color: #111827;
}

.sim-toggles {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.sim-toggles button {
  padding: 5px 9px;
  border-radius: 8px;
  border: 1px solid #e5e7eb;
  background: #f9fafb;
  color: #374151;
  font-size: 11.5px;
  cursor: pointer;
}

.sim-toggles button.active {
  border-color: #111827;
  background: #111827;
  color: #ffffff;
}

/* JSON Drawer */
.json-drawer {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: #0f172a;
}

.json-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  border-bottom: 1px solid #1e293b;
  font-size: 11.5px;
  color: #94a3b8;
}

.json-copy-btn {
  padding: 3px 9px;
  border-radius: 6px;
  border: 1px solid #334155;
  background: #1e293b;
  color: #e2e8f0;
  font-size: 11px;
  cursor: pointer;
}

.json-copy-btn:hover:not(:disabled) {
  background: #334155;
}

.json-viewer {
  flex: 1;
  margin: 0;
  padding: 12px;
  overflow: auto;
  color: #a7f3d0;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11.5px;
  line-height: 1.5;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

/* ── Responsive Adaptation ───────────────────────────────────────────── */
@media (max-width: 1180px) {
  .canvas-pane {
    width: 340px;
  }
  .canvas-inner {
    width: 340px;
  }
}

@media (max-width: 960px) {
  .canvas-pane {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: 22;
    width: min(380px, 92%);
    box-shadow: -8px 0 28px rgba(15, 23, 42, 0.14);
  }
  .canvas-inner {
    width: 100%;
  }
  .canvas-pane.collapsed {
    width: 0;
    box-shadow: none;
  }
}

@media (max-width: 640px) {
  .starter-grid {
    grid-template-columns: 1fr;
  }
  .composer-hint {
    display: none;
  }
  .composer-shell {
    padding: 6px 12px 12px;
  }
  .stream-inner {
    padding: 16px 14px 22px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .canvas-pane,
  .starter-card,
  .scroll-bottom-btn {
    transition: none;
  }
  .pulse-orb,
  .sub-status-dot.running {
    animation: none;
  }
}
</style>
