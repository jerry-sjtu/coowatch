<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";
import type { DashboardSection } from "./dashboard/shared";

const props = defineProps<{
  userName: string;
}>();

const emit = defineEmits<{
  navigate: [view: "dashboard" | "desk", section?: DashboardSection];
  signout: [];
}>();

const open = ref(false);
const rootRef = ref<HTMLElement | null>(null);
const triggerRef = ref<HTMLButtonElement | null>(null);
const menuRef = ref<HTMLElement | null>(null);
const menuId = "account-menu-dropdown";

const displayName = computed(() => props.userName?.trim() || "Account");
const avatarInitial = computed(() =>
  displayName.value.charAt(0).toUpperCase() || "A",
);

function getMenuItems(): HTMLButtonElement[] {
  if (!menuRef.value) return [];
  return Array.from(
    menuRef.value.querySelectorAll<HTMLButtonElement>(
      'button[role="menuitem"]:not(:disabled)',
    ),
  );
}

function close(restoreFocus = false) {
  if (!open.value) return;
  open.value = false;
  if (restoreFocus) {
    nextTick(() => triggerRef.value?.focus());
  }
}

function toggle() {
  open.value = !open.value;
}

function handleTriggerKeydown(event: KeyboardEvent) {
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    if (!open.value) {
      open.value = true;
    }
    nextTick(() => {
      const items = getMenuItems();
      if (!items.length) return;
      if (event.key === "ArrowUp") {
        items[items.length - 1].focus();
      } else {
        items[0].focus();
      }
    });
  } else if (event.key === "Escape") {
    close(true);
  }
}

function handleMenuKeydown(event: KeyboardEvent) {
  const items = getMenuItems();
  if (!items.length) return;
  const activeIndex = items.findIndex((el) => el === document.activeElement);

  if (event.key === "Escape") {
    event.preventDefault();
    close(true);
    return;
  }
  if (event.key === "Tab") {
    close(false);
    return;
  }
  if (event.key === "ArrowDown") {
    event.preventDefault();
    items[(activeIndex + 1 + items.length) % items.length].focus();
    return;
  }
  if (event.key === "ArrowUp") {
    event.preventDefault();
    items[(activeIndex - 1 + items.length) % items.length].focus();
    return;
  }
  if (event.key === "Home") {
    event.preventDefault();
    items[0].focus();
    return;
  }
  if (event.key === "End") {
    event.preventDefault();
    items[items.length - 1].focus();
  }
}

function handleDocumentPointerDown(event: PointerEvent) {
  if (!open.value) return;
  const target = event.target as Node | null;
  if (rootRef.value && target && !rootRef.value.contains(target)) {
    close(false);
  }
}

function handleDocumentKeydown(event: KeyboardEvent) {
  if (open.value && event.key === "Escape") {
    close(true);
  }
}

function selectNav(view: "dashboard" | "desk", section?: DashboardSection) {
  close(false);
  emit("navigate", view, section);
}

function handleSignout() {
  close(false);
  emit("signout");
}

onMounted(() => {
  document.addEventListener("pointerdown", handleDocumentPointerDown);
  document.addEventListener("keydown", handleDocumentKeydown);
});

onUnmounted(() => {
  document.removeEventListener("pointerdown", handleDocumentPointerDown);
  document.removeEventListener("keydown", handleDocumentKeydown);
});
</script>

<template>
  <div ref="rootRef" class="account-menu">
    <button
      ref="triggerRef"
      type="button"
      class="account-trigger"
      :class="{ open }"
      aria-haspopup="menu"
      :aria-expanded="open"
      :aria-controls="menuId"
      :title="displayName"
      @click="toggle"
      @keydown="handleTriggerKeydown"
    >
      <span class="account-avatar" aria-hidden="true">{{ avatarInitial }}</span>
      <span class="account-name">{{ displayName }}</span>
      <svg
        class="account-chevron"
        viewBox="0 0 16 16"
        width="14"
        height="14"
        fill="none"
        stroke="currentColor"
        stroke-width="1.7"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="M4.25 6.25 8 10l3.75-3.75" />
      </svg>
    </button>

    <div
      v-if="open"
      :id="menuId"
      ref="menuRef"
      class="account-dropdown"
      role="menu"
      aria-label="Account menu"
      @keydown="handleMenuKeydown"
    >
      <button
        type="button"
        class="menu-item"
        role="menuitem"
        @click="selectNav('dashboard', 'overview')"
      >
        <svg
          class="menu-icon"
          viewBox="0 0 18 18"
          width="16"
          height="16"
          fill="none"
          stroke="currentColor"
          stroke-width="1.5"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <rect x="2.5" y="2.5" width="5" height="5" rx="1.2" />
          <rect x="10.5" y="2.5" width="5" height="5" rx="1.2" />
          <rect x="2.5" y="10.5" width="5" height="5" rx="1.2" />
          <rect x="10.5" y="10.5" width="5" height="5" rx="1.2" />
        </svg>
        <span>Dashboard</span>
      </button>

      <button
        type="button"
        class="menu-item"
        role="menuitem"
        @click="selectNav('dashboard', 'api-keys')"
      >
        <svg
          class="menu-icon"
          viewBox="0 0 18 18"
          width="16"
          height="16"
          fill="none"
          stroke="currentColor"
          stroke-width="1.5"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <circle cx="6.25" cy="11.25" r="3.25" />
          <path d="m8.6 8.9 6.4-6.4M12.2 5.3l2 2M14.1 3.4l1.6 1.6" />
        </svg>
        <span>API Keys</span>
      </button>

      <button
        type="button"
        class="menu-item"
        role="menuitem"
        @click="selectNav('dashboard', 'settings')"
      >
        <svg
          class="menu-icon"
          viewBox="0 0 18 18"
          width="16"
          height="16"
          fill="none"
          stroke="currentColor"
          stroke-width="1.5"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <circle cx="9" cy="9" r="2.5" />
          <path
            d="M14.6 9a5.6 5.6 0 0 0-.08-.95l1.53-1.18-1.45-2.5-1.82.73a5.7 5.7 0 0 0-1.64-.95L10.85 2.2H7.15l-.29 1.95a5.7 5.7 0 0 0-1.64.95l-1.82-.73-1.45 2.5 1.53 1.18a5.6 5.6 0 0 0 0 1.9L1.95 11.13l1.45 2.5 1.82-.73c.5.41 1.05.73 1.64.95l.29 1.95h3.7l.29-1.95c.59-.22 1.14-.54 1.64-.95l1.82.73 1.45-2.5-1.53-1.18c.05-.31.08-.63.08-.95Z"
          />
        </svg>
        <span>Account Settings</span>
      </button>

      <button
        type="button"
        class="menu-item"
        role="menuitem"
        @click="selectNav('desk')"
      >
        <svg
          class="menu-icon"
          viewBox="0 0 18 18"
          width="16"
          height="16"
          fill="none"
          stroke="currentColor"
          stroke-width="1.5"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <rect x="2.25" y="5.25" width="13.5" height="9.75" rx="2" />
          <path d="M6.5 5.25V4a1.5 1.5 0 0 1 1.5-1.5h2A1.5 1.5 0 0 1 11.5 4v1.25M2.25 9.5h13.5" />
        </svg>
        <span>Publishing &amp; Payouts</span>
      </button>

      <div class="menu-divider" role="separator"></div>

      <button
        type="button"
        class="menu-item menu-item-danger"
        role="menuitem"
        @click="handleSignout"
      >
        <svg
          class="menu-icon"
          viewBox="0 0 18 18"
          width="16"
          height="16"
          fill="none"
          stroke="currentColor"
          stroke-width="1.5"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M7 15.25H4.25a1.75 1.75 0 0 1-1.75-1.75v-9a1.75 1.75 0 0 1 1.75-1.75H7" />
          <path d="M11.75 12.25 15.25 9l-3.5-3.25M15 9H6.75" />
        </svg>
        <span>Sign out</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.account-menu {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.account-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 36px;
  padding: 4px 10px 4px 5px;
  border-radius: 999px;
  border: 1px solid transparent;
  background: #f1f5fa;
  color: #14273c;
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1;
  transition:
    background-color 0.15s ease,
    border-color 0.15s ease,
    box-shadow 0.15s ease;
}

.account-trigger:hover:not(:disabled) {
  background: #e6eef8;
  border-color: #d6e2f0;
  color: #14273c;
}

.account-trigger.open {
  background: #e6eef8;
  border-color: #c8daf0;
}

.account-trigger:focus-visible {
  outline: 2px solid #145ede;
  outline-offset: 2px;
}

.account-avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: #dce9ff;
  color: #145ede;
  font-size: 12px;
  font-weight: 700;
  flex-shrink: 0;
}

.account-name {
  max-width: 132px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.account-chevron {
  color: #64748b;
  flex-shrink: 0;
  transition: transform 0.16s ease;
}

.account-trigger.open .account-chevron {
  transform: rotate(180deg);
}

.account-dropdown {
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  min-width: 224px;
  padding: 6px;
  background: #fff;
  border: 1px solid #e5eaf1;
  border-radius: 14px;
  box-shadow:
    0 12px 32px rgba(15, 23, 42, 0.11),
    0 2px 6px rgba(15, 23, 42, 0.05);
  display: flex;
  flex-direction: column;
  gap: 2px;
  z-index: 60;
}

.menu-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 11px;
  border: none;
  border-radius: 9px;
  background: transparent;
  color: #20344c;
  font-size: 13.5px;
  font-weight: 500;
  text-align: left;
  line-height: 1.25;
  transition:
    background-color 0.12s ease,
    color 0.12s ease;
}

.menu-item:hover:not(:disabled),
.menu-item:focus-visible {
  background: #f1f5fa;
  border-color: transparent;
  color: #14273c;
  outline: none;
}

.menu-item:focus-visible {
  box-shadow: inset 0 0 0 1.5px #145ede;
}

.menu-icon {
  color: #5c6c81;
  flex-shrink: 0;
}

.menu-item:hover:not(:disabled) .menu-icon {
  color: #145ede;
}

.menu-divider {
  height: 1px;
  background: #edf1f6;
  margin: 4px 6px;
}

.menu-item-danger:hover:not(:disabled),
.menu-item-danger:focus-visible {
  background: #fff1f2;
  color: #b42318;
}

.menu-item-danger:hover:not(:disabled) .menu-icon,
.menu-item-danger:focus-visible .menu-icon {
  color: #b42318;
}

@media (max-width: 680px) {
  .account-name {
    max-width: 84px;
  }
}

@media (max-width: 480px) {
  .account-trigger {
    padding: 4px 7px 4px 4px;
    gap: 4px;
  }
  .account-name {
    display: none;
  }
}
</style>
