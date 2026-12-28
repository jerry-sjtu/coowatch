<script setup lang="ts">
import { ref } from "vue";

const props = defineProps<{
  content: {
    status?: "pending" | "committed" | "cancelled";
    interruptId?: string;
    suggestedNote?: string;
    platform?: string;
    nodeCount?: number;
    aodRatio?: number;
    aodPass?: boolean;
    licenseSummary?: string;
    seq?: number;
    digest?: string;
    note?: string;
  };
  disabled?: boolean;
}>();

const emit = defineEmits<{
  resolve: [interruptId: string, payload: Record<string, unknown>];
}>();

const note = ref(props.content.suggestedNote || props.content.note || "AI-Native CFF v3 design");
const busy = ref(false);

function submitDecision(approved: boolean) {
  if (!props.content.interruptId || busy.value || props.disabled) return;
  busy.value = true;
  emit("resolve", props.content.interruptId, { approved, note: note.value });
}
</script>

<template>
  <section class="agui-card commit-card">
    <header class="commit-head">
      <strong>主线版本提交与合规确认</strong>
      <span v-if="content.status === 'committed'" class="pill ok">已保存 Mainline v{{ content.seq }}</span>
      <span v-else-if="content.status === 'cancelled'" class="pill muted">已取消</span>
      <span v-else class="pill pending">等待确认</span>
    </header>

    <div v-if="content.status === 'committed'" class="done-note">
      版本摘要 <code>{{ content.digest }}</code> · {{ content.note }}
    </div>
    <template v-else-if="content.status !== 'cancelled'">
      <ul class="checks">
        <li>✓ 场景节点数：{{ content.nodeCount ?? 0 }}（CFF v3 校验通过）</li>
        <li>
          {{ content.aodPass !== false ? "✓" : "!" }} AOD 亮像素占比：{{
            ((content.aodRatio ?? 0) * 100).toFixed(1)
          }}%
        </li>
        <li>✓ {{ content.licenseSummary }}</li>
      </ul>
      <label class="note-field">
        <span>版本说明</span>
        <input v-model="note" maxlength="200" :disabled="busy || disabled" />
      </label>
      <footer class="actions">
        <button type="button" class="sec" :disabled="busy || disabled" @click="submitDecision(false)">
          暂不提交
        </button>
        <button type="button" class="pri" :disabled="busy || disabled" @click="submitDecision(true)">
          确认保存为主线版本
        </button>
      </footer>
    </template>
  </section>
</template>

<style scoped>
.commit-card {
  border: 1px solid #e5e7eb;
  border-radius: 14px;
  background: #ffffff;
  padding: 15px 16px;
  font-size: 13px;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
}
.commit-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.commit-head strong {
  font-size: 13.5px;
  font-weight: 600;
  color: #111827;
}
.pill {
  font-size: 11px;
  font-weight: 650;
  padding: 2px 9px;
  border-radius: 999px;
}
.pill.pending {
  background: #fef3c7;
  color: #92400e;
}
.pill.ok {
  background: #ecfdf5;
  color: #065f46;
}
.pill.muted {
  background: #f3f4f6;
  color: #52525b;
}
.checks {
  margin: 0 0 12px;
  padding-left: 16px;
  color: #3f3f46;
  line-height: 1.65;
  font-size: 12.5px;
}
.note-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 12px;
  font-weight: 550;
  color: #52525b;
}
.note-field input {
  padding: 8px 11px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #f9fafb;
  color: #111827;
  font-size: 13px;
  outline: none;
  transition: border-color 0.14s ease, background-color 0.14s ease;
}
.note-field input:focus {
  border-color: #111827;
  background: #ffffff;
}
.actions {
  margin-top: 12px;
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
.sec {
  padding: 7px 14px;
  border-radius: 999px;
  border: 1px solid #e5e7eb;
  background: #ffffff;
  color: #374151;
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}
.sec:hover:not(:disabled) {
  background: #f9fafb;
  border-color: #d1d5db;
}
.pri {
  padding: 7px 16px;
  border-radius: 999px;
  border: none;
  background: #111827;
  color: #ffffff;
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
  transition: background-color 0.14s ease, opacity 0.14s ease;
}
.pri:hover:not(:disabled) {
  background: #27272a;
}
.sec:disabled,
.pri:disabled {
  opacity: 0.55;
  cursor: default;
}
.done-note {
  font-size: 12.5px;
  color: #065f46;
  padding: 8px 10px;
  border-radius: 9px;
  background: #ecfdf5;
}
.done-note code {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11.5px;
}
</style>
