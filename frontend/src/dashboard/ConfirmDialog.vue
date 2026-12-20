<script setup lang="ts">
import { ref, useId } from "vue";

const props = withDefaults(
  defineProps<{
    title: string;
    message: string;
    confirmLabel?: string;
    cancelLabel?: string;
    danger?: boolean;
  }>(),
  {
    confirmLabel: "Confirm",
    cancelLabel: "Cancel",
    danger: false,
  },
);

const emit = defineEmits<{
  confirm: [];
  cancel: [];
}>();

const dialogRef = ref<HTMLDialogElement | null>(null);
const titleId = useId();
const descId = useId();

function open() {
  const el = dialogRef.value;
  if (!el || el.open) return;
  el.showModal();
}

function handleClose() {
  const el = dialogRef.value;
  if (!el) return;
  const result = el.returnValue;
  el.returnValue = "";
  if (result === "confirm") {
    emit("confirm");
  } else {
    emit("cancel");
  }
}

defineExpose({ open });
</script>

<template>
  <dialog
    ref="dialogRef"
    class="confirm-dialog"
    :aria-labelledby="titleId"
    :aria-describedby="descId"
    @close="handleClose"
  >
    <h1 :id="titleId" class="confirm-title">{{ props.title }}</h1>
    <p :id="descId" class="confirm-message">{{ props.message }}</p>
    <form method="dialog" class="confirm-actions">
      <button type="submit" value="cancel" class="btn-secondary" autofocus>
        {{ props.cancelLabel }}
      </button>
      <button
        type="submit"
        value="confirm"
        :class="props.danger ? 'btn-danger' : 'btn-primary'"
      >
        {{ props.confirmLabel }}
      </button>
    </form>
  </dialog>
</template>

<style scoped>
.confirm-dialog {
  width: min(440px, calc(100vw - 32px));
  padding: 24px;
  border-radius: 16px;
  border: 1px solid #dfe5ee;
  background: #ffffff;
  color: #14273c;
  box-shadow: 0 24px 64px rgba(15, 32, 56, 0.18);
}

.confirm-dialog:modal {
  overscroll-behavior: contain;
}

.confirm-dialog::backdrop {
  background: rgba(15, 29, 46, 0.45);
  overflow: hidden;
  overscroll-behavior: contain;
}

.confirm-title {
  margin: 0;
  font-size: 18px;
  font-weight: 650;
  letter-spacing: -0.02em;
  line-height: 1.35;
}

.confirm-message {
  margin: 10px 0 22px;
  font-size: 14px;
  line-height: 1.55;
  color: #5c6c81;
}

.confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}

.btn-secondary,
.btn-primary,
.btn-danger {
  border-radius: 10px;
  padding: 9px 16px;
  font-size: 14px;
  font-weight: 600;
  border: 1px solid transparent;
  cursor: pointer;
}

.btn-secondary {
  background: #ffffff;
  border-color: #cfd8e4;
  color: #14273c;
}

.btn-secondary:hover {
  background: #f4f6f9;
}

.btn-primary {
  background: #145ede;
  border-color: #145ede;
  color: #ffffff;
}

.btn-primary:hover {
  background: #0d4cc0;
}

.btn-danger {
  background: #c9372c;
  border-color: #c9372c;
  color: #ffffff;
}

.btn-danger:hover {
  background: #a5281f;
}
</style>
