<script setup lang="ts">
import { ref } from "vue";
import type { AgUiTodo } from "../agui/useAgUiAgent";

defineProps<{
  content: {
    title?: string;
    todos?: AgUiTodo[];
    activeSubagent?: string | null;
    critiqueNote?: string;
  };
}>();

const open = ref(true);
</script>

<template>
  <section class="agui-card plan-card">
    <header class="card-head" @click="open = !open">
      <div class="head-left">
        <span class="dot" :class="{ pulsing: Boolean(content.activeSubagent) }"></span>
        <strong>{{ content.title || "Deep Agents Execution Plan" }}</strong>
        <span v-if="content.activeSubagent" class="badge">{{ content.activeSubagent }}</span>
      </div>
      <span class="toggle">{{ open ? "▾" : "▸" }}</span>
    </header>
    <div v-if="open" class="card-body">
      <ul class="todo-list">
        <li v-for="t in content.todos || []" :key="t.id" :class="t.status">
          <span class="check-icon">{{
            t.status === "done" ? "✓" : t.status === "in_progress" ? "◐" : "○"
          }}</span>
          <span>{{ t.label }}</span>
        </li>
      </ul>
      <p v-if="content.critiqueNote" class="critique-note">{{ content.critiqueNote }}</p>
    </div>
  </section>
</template>

<style scoped>
.plan-card {
  border: 1px solid #e5e7eb;
  border-radius: 14px;
  background: #f9fafb;
  overflow: hidden;
  font-size: 13px;
}
.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 11px 15px;
  cursor: pointer;
  user-select: none;
  color: #111827;
}
.card-head:hover {
  background: #f3f4f6;
}
.head-left {
  display: flex;
  align-items: center;
  gap: 8px;
}
.head-left strong {
  font-size: 13px;
  font-weight: 600;
  color: #111827;
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #10b981;
  flex-shrink: 0;
}
.dot.pulsing {
  background: #111827;
  box-shadow: 0 0 0 4px rgba(17, 24, 39, 0.12);
}
.badge {
  font-size: 11px;
  font-weight: 550;
  padding: 2px 8px;
  border-radius: 999px;
  background: #ececef;
  color: #27272a;
}
.toggle {
  color: #71717a;
  font-size: 12px;
}
.card-body {
  padding: 2px 15px 13px;
}
.todo-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.todo-list li {
  display: flex;
  align-items: center;
  gap: 8px;
  color: #52525b;
  line-height: 1.45;
}
.todo-list li.done {
  color: #047857;
}
.todo-list li.in_progress {
  color: #111827;
  font-weight: 600;
}
.check-icon {
  width: 14px;
  text-align: center;
  font-weight: 700;
  flex-shrink: 0;
}
.critique-note {
  margin: 10px 0 0;
  padding: 9px 11px;
  border-radius: 10px;
  border: 1px solid #d1fae5;
  background: #ecfdf5;
  color: #065f46;
  font-size: 12px;
  line-height: 1.5;
}
</style>
