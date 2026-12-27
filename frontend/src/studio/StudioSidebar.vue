<script setup lang="ts">
import type { Project } from "../api";
import { STUDIO_TABS, type StudioTab } from "./types";

const props = withDefaults(
  defineProps<{
    projects: Project[];
    activeProjectId?: string;
    activeTab: StudioTab;
    enabled?: boolean;
  }>(),
  {
    enabled: true,
  },
);

const emit = defineEmits<{
  "select-project": [project: Project];
  "select-tab": [tab: StudioTab];
  "create-project": [];
  "open-desk": [];
}>();

function isTabDisabled(tabId: StudioTab): boolean {
  return !props.enabled && tabId !== "Packages & Tests";
}
</script>

<template>
  <aside class="studio-sidebar" aria-label="Studio workspace navigation">
    <div class="workspace-head">
      <span class="workspace-badge" aria-hidden="true">
        <svg
          viewBox="0 0 20 20"
          width="18"
          height="18"
          fill="none"
          stroke="currentColor"
          stroke-width="1.65"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M10 3.25 3 6.75l7 3.5 7-3.5-7-3.5Z" />
          <path d="m3 10.25 7 3.5 7-3.5" />
          <path d="m3 13.75 7 3.5 7-3.5" />
        </svg>
      </span>
      <div class="workspace-meta">
        <div class="workspace-title">Studio workspace</div>
        <div class="workspace-sub">Design &amp; versions</div>
      </div>
    </div>

    <div class="sidebar-scroll">
      <div class="section-header">
        <span class="section-label">PROJECTS</span>
        <button
          type="button"
          class="add-project-btn"
          title="New Watch Face"
          aria-label="New Watch Face"
          @click="emit('create-project')"
        >
          <svg
            viewBox="0 0 16 16"
            width="14"
            height="14"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
            aria-hidden="true"
          >
            <path d="M8 3.25v9.5M3.25 8h9.5" />
          </svg>
        </button>
      </div>

      <p v-if="!projects.length" class="empty-projects">No watch faces yet</p>

      <ul v-else class="project-list" role="list">
        <li v-for="pr in projects" :key="pr.id" class="project-entry">
          <button
            type="button"
            class="project-item"
            :class="{ active: pr.id === activeProjectId }"
            :aria-current="pr.id === activeProjectId ? 'true' : undefined"
            :title="pr.name"
            @click="emit('select-project', pr)"
          >
            <svg
              class="project-icon"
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
              <circle cx="9" cy="9" r="4.75" />
              <path d="M6.75 4.4 7.2 2.25h3.6l.45 2.15M6.75 13.6l.45 2.15h3.6l.45-2.15" />
              <path d="M9 6.6V9l1.6 1" />
            </svg>
            <span class="project-name">{{ pr.name }}</span>
          </button>

          <div
            v-if="pr.id === activeProjectId"
            class="subnav-tree"
            role="list"
            aria-label="Project sections"
          >
            <button
              v-for="item in STUDIO_TABS"
              :key="item.id"
              type="button"
              class="subnav-item"
              :class="{ active: activeTab === item.id }"
              :disabled="isTabDisabled(item.id)"
              :aria-current="activeTab === item.id ? 'page' : undefined"
              :title="item.label"
              @click="emit('select-tab', item.id)"
            >
              <!-- Design -->
              <svg
                v-if="item.id === 'Design'"
                class="subnav-icon"
                viewBox="0 0 16 16"
                width="15"
                height="15"
                fill="none"
                stroke="currentColor"
                stroke-width="1.45"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M11.3 2.7a1.55 1.55 0 0 1 2.2 2.2L6.1 12.3l-3 .8.8-3 7.4-7.4Z" />
              </svg>

              <!-- Assets -->
              <svg
                v-else-if="item.id === 'Assets'"
                class="subnav-icon"
                viewBox="0 0 16 16"
                width="15"
                height="15"
                fill="none"
                stroke="currentColor"
                stroke-width="1.45"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <rect x="2" y="2.5" width="12" height="11" rx="1.8" />
                <circle cx="5.75" cy="6" r="1.15" />
                <path d="m2.5 11.5 3.1-3.1 2.4 2.4 2.1-2.1 3.4 3.3" />
              </svg>

              <!-- Multi-OS Preview -->
              <svg
                v-else-if="item.id === 'Multi-OS Preview'"
                class="subnav-icon"
                viewBox="0 0 16 16"
                width="15"
                height="15"
                fill="none"
                stroke="currentColor"
                stroke-width="1.45"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <rect x="2" y="2.5" width="5" height="5" rx="1.2" />
                <rect x="9" y="2.5" width="5" height="5" rx="1.2" />
                <rect x="2" y="9" width="5" height="5" rx="1.2" />
                <rect x="9" y="9" width="5" height="5" rx="1.2" />
              </svg>

              <!-- Master Sync -->
              <svg
                v-else-if="item.id === 'Master Sync'"
                class="subnav-icon"
                viewBox="0 0 16 16"
                width="15"
                height="15"
                fill="none"
                stroke="currentColor"
                stroke-width="1.45"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M13 6.2A5.2 5.2 0 0 0 3.7 4.9M3 2.6v2.5h2.5" />
                <path d="M3 9.8a5.2 5.2 0 0 0 9.3 1.3M13 13.4v-2.5h-2.5" />
              </svg>

              <!-- Versions & Collaboration -->
              <svg
                v-else-if="item.id === 'Versions & Collaboration'"
                class="subnav-icon"
                viewBox="0 0 16 16"
                width="15"
                height="15"
                fill="none"
                stroke="currentColor"
                stroke-width="1.45"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <circle cx="4.5" cy="3.5" r="1.5" />
                <circle cx="11.5" cy="5.5" r="1.5" />
                <circle cx="4.5" cy="12.5" r="1.5" />
                <path d="M4.5 5v6M11.5 7v1.2a2.3 2.3 0 0 1-2.3 2.3H6" />
              </svg>

              <!-- Preflight & Sign-off -->
              <svg
                v-else-if="item.id === 'Preflight & Sign-off'"
                class="subnav-icon"
                viewBox="0 0 16 16"
                width="15"
                height="15"
                fill="none"
                stroke="currentColor"
                stroke-width="1.45"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M8 2.2 13 4.2v3.7c0 3.05-2.1 5.25-5 6.1-2.9-.85-5-3.05-5-6.1V4.2L8 2.2Z" />
                <path d="m5.8 8.2 1.5 1.5 3-3.1" />
              </svg>

              <!-- Packages & Tests -->
              <svg
                v-else
                class="subnav-icon"
                viewBox="0 0 16 16"
                width="15"
                height="15"
                fill="none"
                stroke="currentColor"
                stroke-width="1.45"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="m8 2.2 5.2 2.9v5.8L8 13.8 2.8 10.9V5.1L8 2.2Z" />
                <path d="M2.8 5.1 8 8l5.2-2.9M8 8v5.8" />
              </svg>

              <span class="subnav-label">{{ item.label }}</span>
            </button>
          </div>
        </li>
      </ul>
    </div>

    <div class="sidebar-footer">
      <button
        type="button"
        class="footer-link"
        @click="emit('open-desk')"
      >
        <svg
          class="footer-icon"
          viewBox="0 0 16 16"
          width="15"
          height="15"
          fill="none"
          stroke="currentColor"
          stroke-width="1.45"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <rect x="2" y="4.75" width="12" height="8.75" rx="1.75" />
          <path d="M5.75 4.75V3.5A1.25 1.25 0 0 1 7 2.25h2a1.25 1.25 0 0 1 1.25 1.25v1.25M2 8.5h12" />
        </svg>
        <span>Publishing &amp; Payouts</span>
      </button>
    </div>
  </aside>
</template>

<style scoped>
.studio-sidebar {
  width: 100%;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: #fff;
  overflow: hidden;
  user-select: none;
}

.workspace-head {
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 16px 16px 12px;
  flex-shrink: 0;
}

.workspace-badge {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  background: #eaf2ff;
  color: #145ede;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.workspace-meta {
  min-width: 0;
}

.workspace-title {
  font-size: 13.5px;
  font-weight: 700;
  color: #14273c;
  line-height: 1.25;
  letter-spacing: -0.01em;
}

.workspace-sub {
  font-size: 12px;
  color: #6b7c93;
  line-height: 1.3;
  margin-top: 1px;
}

.sidebar-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 6px 10px 14px;
}

.section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 8px 6px 8px;
}

.section-label {
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: #6b7c93;
}

.add-project-btn {
  width: 24px;
  height: 24px;
  padding: 0;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: #64748b;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition:
    background-color 0.14s ease,
    color 0.14s ease;
}

.add-project-btn:hover:not(:disabled) {
  background: #eaf2ff;
  border-color: transparent;
  color: #145ede;
}

.add-project-btn:focus-visible {
  outline: 2px solid #145ede;
  outline-offset: 1px;
}

.empty-projects {
  margin: 8px 8px 0;
  font-size: 13px;
  color: #7c8ca1;
}

.project-list {
  list-style: none;
  margin: 2px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.project-entry {
  display: flex;
  flex-direction: column;
}

.project-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 8px 10px;
  border: none;
  border-radius: 10px;
  background: transparent;
  color: #364960;
  font-size: 13.5px;
  font-weight: 500;
  text-align: left;
  line-height: 1.3;
  transition:
    background-color 0.13s ease,
    color 0.13s ease;
}

.project-item:hover:not(:disabled) {
  background: #f4f7fb;
  border-color: transparent;
  color: #14273c;
}

.project-item.active {
  background: #eaf2ff;
  color: #145ede;
  font-weight: 600;
}

.project-item.active:hover:not(:disabled) {
  background: #e2eeff;
  color: #145ede;
}

.project-item:focus-visible {
  outline: 2px solid #145ede;
  outline-offset: -2px;
}

.project-icon {
  flex-shrink: 0;
  color: #72839a;
}

.project-item.active .project-icon {
  color: #145ede;
}

.project-name {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.subnav-tree {
  margin: 4px 0 6px 14px;
  padding-left: 8px;
  border-left: 1.5px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.subnav-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 6.5px 7px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: #52647b;
  font-size: 12.5px;
  font-weight: 500;
  text-align: left;
  line-height: 1.3;
  transition:
    background-color 0.12s ease,
    color 0.12s ease;
}

.subnav-item:hover:not(:disabled) {
  background: #f4f7fb;
  border-color: transparent;
  color: #14273c;
}

.subnav-item.active {
  background: #f0f6ff;
  color: #145ede;
  font-weight: 600;
}

.subnav-item.active:hover:not(:disabled) {
  background: #e7f1ff;
  color: #145ede;
}

.subnav-item:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.subnav-item:focus-visible {
  outline: 2px solid #145ede;
  outline-offset: -2px;
}

.subnav-icon {
  flex-shrink: 0;
  color: #7a8ba1;
}

.subnav-item.active .subnav-icon {
  color: #145ede;
}

.subnav-label {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sidebar-footer {
  padding: 10px 10px 12px;
  border-top: 1px solid #edf1f6;
  flex-shrink: 0;
}

.footer-link {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 8px 10px;
  border: none;
  border-radius: 9px;
  background: transparent;
  color: #5c6c81;
  font-size: 13px;
  font-weight: 500;
  text-align: left;
  line-height: 1.3;
  transition:
    background-color 0.13s ease,
    color 0.13s ease;
}

.footer-link:hover:not(:disabled) {
  background: #f4f7fb;
  border-color: transparent;
  color: #14273c;
}

.footer-link:focus-visible {
  outline: 2px solid #145ede;
  outline-offset: -2px;
}

.footer-icon {
  flex-shrink: 0;
  color: #7a8ba1;
}

.footer-link:hover:not(:disabled) .footer-icon {
  color: #145ede;
}
</style>
