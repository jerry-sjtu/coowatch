<script setup lang="ts">
import { nextTick, ref } from "vue";
import type { AgentThreadSummary } from "./agui/useAgUiAgent";

const props = defineProps<{
  threads: AgentThreadSummary[];
  activeThreadId: string;
  open: boolean;
  running: boolean;
  engineMode?: "live_llm" | "local_sandbox";
  engineLabel: string;
}>();

const emit = defineEmits<{
  toggle: [];
  close: [];
  create: [];
  select: [id: string];
  rename: [id: string, title: string];
  delete: [id: string];
  "open-classic": [];
}>();

const editingId = ref<string | null>(null);
const editTitle = ref("");
const editInputRef = ref<HTMLInputElement[] | HTMLInputElement | null>(null);
const confirmingDeleteId = ref<string | null>(null);

async function startRename(thread: AgentThreadSummary) {
  confirmingDeleteId.value = null;
  editingId.value = thread.id;
  editTitle.value = thread.title;
  await nextTick();
  const el = Array.isArray(editInputRef.value) ? editInputRef.value[0] : editInputRef.value;
  el?.focus();
  el?.select();
}

function cancelRename() {
  editingId.value = null;
  editTitle.value = "";
}

function commitRename(thread: AgentThreadSummary) {
  if (editingId.value !== thread.id) return;
  const trimmed = editTitle.value.trim();
  editingId.value = null;
  if (trimmed && trimmed !== thread.title) {
    emit("rename", thread.id, trimmed);
  }
}

function onRenameKeydown(event: KeyboardEvent, thread: AgentThreadSummary) {
  if (event.key === "Escape") {
    event.preventDefault();
    cancelRename();
    return;
  }
  if (event.key === "Enter") {
    event.preventDefault();
    // IME-safe check (also guards Safari WebKit out-of-order keyCode 229)
    if (event.isComposing || event.keyCode === 229) {
      return;
    }
    commitRename(thread);
  }
}

function requestDelete(threadId: string) {
  editingId.value = null;
  confirmingDeleteId.value = threadId;
}

function cancelDelete() {
  confirmingDeleteId.value = null;
}

function confirmDelete(threadId: string) {
  confirmingDeleteId.value = null;
  emit("delete", threadId);
}

function selectThread(threadId: string) {
  if (editingId.value === threadId) return;
  confirmingDeleteId.value = null;
  emit("select", threadId);
}
</script>

<template>
  <!-- Mobile backdrop overlay -->
  <div
    v-if="open"
    class="sidebar-backdrop"
    aria-hidden="true"
    @click="emit('close')"
  ></div>

  <aside
    class="thread-sidebar"
    :class="{ collapsed: !open }"
    aria-label="对话历史侧边栏"
    :aria-hidden="!open"
  >
    <div class="sidebar-inner">
      <div class="sidebar-top">
        <button
          type="button"
          class="new-chat-btn"
          :disabled="running"
          @click="emit('create')"
        >
          <svg class="icon" viewBox="0 0 20 20" fill="none" aria-hidden="true">
            <path
              d="M10 4.25v11.5M4.25 10h11.5"
              stroke="currentColor"
              stroke-width="1.75"
              stroke-linecap="round"
            />
          </svg>
          <span>新建对话</span>
        </button>
        <button
          type="button"
          class="icon-btn collapse-btn"
          title="收起侧边栏"
          aria-label="收起侧边栏"
          @click="emit('toggle')"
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
      </div>

      <div class="sidebar-scroll">
        <div v-if="threads.length" class="section-heading">对话历史</div>
        <ul v-if="threads.length" class="thread-list" role="list">
          <li
            v-for="t in threads"
            :key="t.id"
            class="thread-item"
            :class="{
              active: t.id === activeThreadId,
              editing: editingId === t.id,
              confirming: confirmingDeleteId === t.id,
            }"
            @mouseleave="confirmingDeleteId === t.id && cancelDelete()"
          >
            <!-- Inline rename mode -->
            <div v-if="editingId === t.id" class="rename-wrap">
              <label :for="`rename-thread-${t.id}`" class="sr-only">重命名对话</label>
              <input
                :id="`rename-thread-${t.id}`"
                ref="editInputRef"
                v-model="editTitle"
                type="text"
                class="rename-input"
                maxlength="120"
                @keydown="onRenameKeydown($event, t)"
                @blur="commitRename(t)"
              />
            </div>

            <!-- Normal thread row -->
            <template v-else>
              <button
                type="button"
                class="thread-select-btn"
                :aria-current="t.id === activeThreadId ? 'true' : undefined"
                :title="t.title"
                @click="selectThread(t.id)"
              >
                <span v-if="t.hasPendingInterrupt" class="pending-dot" title="有待确认项"></span>
                <span class="thread-title">{{ t.title || "未命名对话" }}</span>
              </button>

              <!-- Lightweight inline delete confirm -->
              <div v-if="confirmingDeleteId === t.id" class="row-actions always-visible">
                <button
                  type="button"
                  class="action-btn danger"
                  title="确认删除"
                  aria-label="确认删除该对话"
                  :disabled="running"
                  @click.stop="confirmDelete(t.id)"
                >
                  <svg class="icon-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                    <path
                      d="M3.5 8.5l3 3 6-6.5"
                      stroke="currentColor"
                      stroke-width="1.75"
                      stroke-linecap="round"
                      stroke-linejoin="round"
                    />
                  </svg>
                </button>
                <button
                  type="button"
                  class="action-btn"
                  title="取消删除"
                  aria-label="取消删除"
                  @click.stop="cancelDelete"
                >
                  <svg class="icon-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                    <path
                      d="M4.5 4.5l7 7M11.5 4.5l-7 7"
                      stroke="currentColor"
                      stroke-width="1.6"
                      stroke-linecap="round"
                    />
                  </svg>
                </button>
              </div>

              <!-- Hover rename / delete actions -->
              <div v-else class="row-actions">
                <button
                  type="button"
                  class="action-btn"
                  title="重命名"
                  aria-label="重命名对话"
                  :disabled="running"
                  @click.stop="startRename(t)"
                >
                  <svg class="icon-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                    <path
                      d="M11.3 2.7a1.5 1.5 0 0 1 2.12 2.12L6.1 12.14 3 13l.86-3.1 7.44-7.2Z"
                      stroke="currentColor"
                      stroke-width="1.35"
                      stroke-linejoin="round"
                    />
                  </svg>
                </button>
                <button
                  type="button"
                  class="action-btn danger-hover"
                  title="删除对话"
                  aria-label="删除对话"
                  :disabled="running"
                  @click.stop="requestDelete(t.id)"
                >
                  <svg class="icon-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                    <path
                      d="M3.5 4.5h9M6 4.5V3.25A.75.75 0 0 1 6.75 2.5h2.5a.75.75 0 0 1 .75.75V4.5m1.25 0-.55 8a1 1 0 0 1-1 .93H6.3a1 1 0 0 1-1-.93l-.55-8"
                      stroke="currentColor"
                      stroke-width="1.35"
                      stroke-linecap="round"
                      stroke-linejoin="round"
                    />
                  </svg>
                </button>
              </div>
            </template>
          </li>
        </ul>

        <p v-else class="empty-history">暂无对话记录</p>
      </div>

      <footer class="sidebar-footer">
        <div
          class="engine-pill"
          :class="{ live: engineMode === 'live_llm' }"
          :title="engineLabel"
        >
          <span class="engine-dot" aria-hidden="true"></span>
          <span class="engine-text">{{ engineLabel }}</span>
        </div>
        <button
          type="button"
          class="classic-btn"
          @click="emit('open-classic')"
        >
          <svg class="icon-sm" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <rect x="2" y="2.5" width="5" height="5" rx="1.2" stroke="currentColor" stroke-width="1.35" />
            <rect x="9" y="2.5" width="5" height="5" rx="1.2" stroke="currentColor" stroke-width="1.35" />
            <rect x="2" y="9" width="5" height="4.5" rx="1.2" stroke="currentColor" stroke-width="1.35" />
            <rect x="9" y="9" width="5" height="4.5" rx="1.2" stroke="currentColor" stroke-width="1.35" />
          </svg>
          <span>经典控件视图</span>
        </button>
      </footer>
    </div>
  </aside>
</template>

<style scoped>
.sidebar-backdrop {
  display: none;
}

.thread-sidebar {
  width: 248px;
  flex-shrink: 0;
  background: #f9f9f9;
  border-right: 1px solid #ececec;
  overflow: hidden;
  transition:
    width 0.22s cubic-bezier(0.2, 0.8, 0.2, 1),
    border-color 0.22s ease;
  display: flex;
  flex-direction: column;
}

.thread-sidebar.collapsed {
  width: 0;
  border-right-color: transparent;
}

.sidebar-inner {
  width: 248px;
  height: 100%;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.sidebar-top {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 12px 10px;
}

.new-chat-btn {
  flex: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  height: 36px;
  padding: 0 12px;
  border-radius: 10px;
  border: 1px solid #e2e2e2;
  background: #ffffff;
  color: #0d0d0d;
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
  transition:
    background-color 0.14s ease,
    border-color 0.14s ease,
    box-shadow 0.14s ease;
}

.new-chat-btn:hover:not(:disabled) {
  background: #f3f4f6;
  border-color: #d1d5db;
}

.new-chat-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.icon-btn {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  border: 1px solid transparent;
  background: transparent;
  color: #52525b;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.icon-btn:hover {
  background: #ececec;
  color: #0d0d0d;
}

.icon {
  width: 17px;
  height: 17px;
}

.icon-sm {
  width: 14px;
  height: 14px;
}

.sidebar-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 4px 8px 12px;
  min-height: 0;
  --scrollbar-thumb: #9ca3af;
  --scrollbar-track: transparent;
  scrollbar-width: thin;
  scrollbar-color: var(--scrollbar-thumb) var(--scrollbar-track);
}

@supports not (scrollbar-color: auto) {
  .sidebar-scroll {
    scrollbar-width: auto;
  }
  .sidebar-scroll::-webkit-scrollbar {
    width: 6px;
  }
  .sidebar-scroll::-webkit-scrollbar-thumb {
    background: var(--scrollbar-thumb);
    border-radius: 999px;
  }
  .sidebar-scroll::-webkit-scrollbar-track {
    background: var(--scrollbar-track);
  }
}

.section-heading {
  padding: 6px 10px 6px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.03em;
  color: #71717a;
}

.thread-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.thread-item {
  position: relative;
  display: flex;
  align-items: center;
  border-radius: 10px;
  transition: background-color 0.12s ease;
}

.thread-item:hover {
  background: #efefef;
}

.thread-item.active {
  background: #e9e9ec;
}

.thread-select-btn {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 8px 10px;
  border: none;
  background: transparent;
  text-align: left;
  color: #27272a;
  font-size: 13px;
  line-height: 1.35;
  cursor: pointer;
}

.thread-item.active .thread-select-btn {
  color: #09090b;
  font-weight: 550;
}

.thread-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pending-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #d97706;
  flex-shrink: 0;
}

.row-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  padding-right: 6px;
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.12s ease;
}

.thread-item:hover .row-actions,
.thread-item:focus-within .row-actions,
.row-actions.always-visible {
  opacity: 1;
  pointer-events: auto;
}

.action-btn {
  width: 26px;
  height: 26px;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: #6b7280;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background-color 0.12s ease, color 0.12s ease;
}

.action-btn:hover:not(:disabled) {
  background: rgba(15, 23, 42, 0.08);
  color: #111827;
}

.action-btn.danger-hover:hover:not(:disabled),
.action-btn.danger {
  color: #dc2626;
}

.action-btn.danger:hover:not(:disabled) {
  background: #fee2e2;
  color: #b91c1c;
}

.action-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.rename-wrap {
  width: 100%;
  padding: 4px 6px;
}

.rename-input {
  width: 100%;
  box-sizing: border-box;
  padding: 5px 8px;
  border-radius: 7px;
  border: 1.5px solid #111827;
  background: #ffffff;
  color: #0f172a;
  font-size: 13px;
  font-family: inherit;
  outline: none;
}

.empty-history {
  margin: 18px 12px;
  font-size: 12.5px;
  color: #9ca3af;
  text-align: center;
}

.sidebar-footer {
  padding: 10px 10px 12px;
  border-top: 1px solid #eaeaea;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.engine-pill {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 6px 10px;
  border-radius: 9px;
  background: #f1f5f9;
  color: #334155;
  font-size: 11.5px;
  font-weight: 550;
}

.engine-pill.live {
  background: #ecfdf5;
  color: #065f46;
}

.engine-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #64748b;
  flex-shrink: 0;
}

.engine-pill.live .engine-dot {
  background: #10b981;
  box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.18);
}

.engine-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.classic-btn {
  width: 100%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  padding: 7px 10px;
  border-radius: 9px;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  color: #374151;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.classic-btn:hover {
  background: #f3f4f6;
  border-color: #d1d5db;
  color: #111827;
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

@media (max-width: 960px) {
  .sidebar-backdrop {
    display: block;
    position: absolute;
    inset: 0;
    background: rgba(15, 23, 42, 0.28);
    backdrop-filter: blur(1px);
    z-index: 24;
  }

  .thread-sidebar {
    position: absolute;
    top: 0;
    bottom: 0;
    left: 0;
    z-index: 25;
    box-shadow: 8px 0 28px rgba(15, 23, 42, 0.12);
  }

  .thread-sidebar.collapsed {
    width: 0;
    box-shadow: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .thread-sidebar {
    transition: none;
  }
}
</style>
