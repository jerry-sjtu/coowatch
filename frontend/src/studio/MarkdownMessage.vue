<script setup lang="ts">
import { computed, defineComponent, h, onBeforeUnmount, ref, type PropType, type VNodeChild } from "vue";
import { parseMarkdown, type MarkdownInline } from "./markdown";

const props = withDefaults(
  defineProps<{
    content: string;
    streaming?: boolean;
  }>(),
  {
    streaming: false,
  },
);

const blocks = computed(() => parseMarkdown(props.content || ""));
const showTrailingCursor = computed(() => {
  if (!props.streaming || blocks.value.length === 0) return false;
  const last = blocks.value[blocks.value.length - 1];
  return last.type === "hr" || (last.type === "code" && last.closed);
});
const copiedIdx = ref<number | null>(null);
let copyTimer: ReturnType<typeof setTimeout> | null = null;

function renderInlineNodes(tokens: MarkdownInline[]): VNodeChild[] {
  return tokens.map((tok, idx) => {
    switch (tok.type) {
      case "text":
        return tok.value;
      case "code":
        return h("code", { key: idx, class: "md-inline-code" }, tok.value);
      case "bold":
        return h("strong", { key: idx }, renderInlineNodes(tok.children));
      case "italic":
        return h("em", { key: idx }, renderInlineNodes(tok.children));
      case "link":
        return h(
          "a",
          {
            key: idx,
            href: tok.href,
            target: "_blank",
            rel: "noopener noreferrer",
            class: "md-link",
          },
          tok.label,
        );
      case "break":
        return h("br", { key: idx });
    }
  });
}

const InlineTokens = defineComponent({
  name: "InlineTokens",
  props: {
    tokens: {
      type: Array as PropType<MarkdownInline[]>,
      required: true,
    },
    cursor: {
      type: Boolean,
      default: false,
    },
  },
  setup(inlineProps) {
    return () => {
      const children = renderInlineNodes(inlineProps.tokens);
      if (inlineProps.cursor) {
        children.push(h("span", { key: "cursor", class: "md-cursor", "aria-hidden": "true" }));
      }
      return children;
    };
  },
});

async function copyCode(code: string, idx: number) {
  let ok = false;
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(code);
      ok = true;
    } catch {
      ok = false;
    }
  }
  if (!ok && typeof document !== "undefined") {
    const ta = document.createElement("textarea");
    ta.value = code;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    ta.style.pointerEvents = "none";
    document.body.appendChild(ta);
    ta.select();
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    } finally {
      document.body.removeChild(ta);
    }
  }
  if (ok) {
    copiedIdx.value = idx;
    if (copyTimer) clearTimeout(copyTimer);
    copyTimer = setTimeout(() => {
      copiedIdx.value = null;
      copyTimer = null;
    }, 1800);
  }
}

onBeforeUnmount(() => {
  if (copyTimer) {
    clearTimeout(copyTimer);
    copyTimer = null;
  }
});
</script>

<template>
  <div class="md-prose">
    <p v-if="blocks.length === 0 && streaming" class="md-p">
      <span class="md-cursor" aria-hidden="true" />
    </p>

    <template v-for="(block, idx) in blocks" :key="idx">
      <component
        :is="`h${block.level}`"
        v-if="block.type === 'heading'"
        :class="`md-h${block.level}`"
      >
        <InlineTokens
          :tokens="block.inlines"
          :cursor="streaming && idx === blocks.length - 1"
        />
      </component>

      <p v-else-if="block.type === 'paragraph'" class="md-p">
        <InlineTokens
          :tokens="block.inlines"
          :cursor="streaming && idx === blocks.length - 1"
        />
      </p>

      <blockquote v-else-if="block.type === 'blockquote'" class="md-quote">
        <InlineTokens
          :tokens="block.inlines"
          :cursor="streaming && idx === blocks.length - 1"
        />
      </blockquote>

      <hr v-else-if="block.type === 'hr'" class="md-hr" />

      <component
        :is="block.ordered ? 'ol' : 'ul'"
        v-else-if="block.type === 'list'"
        class="md-list"
        :class="block.ordered ? 'md-ol' : 'md-ul'"
      >
        <li v-for="(item, itemIdx) in block.items" :key="itemIdx" class="md-li">
          <InlineTokens
            :tokens="item"
            :cursor="
              streaming &&
              idx === blocks.length - 1 &&
              itemIdx === block.items.length - 1
            "
          />
        </li>
      </component>

      <div v-else-if="block.type === 'code'" class="md-code-block">
        <div class="md-code-header">
          <span class="md-code-lang">{{ block.language || "text" }}</span>
          <button
            type="button"
            class="md-copy-btn"
            :class="{ copied: copiedIdx === idx }"
            :aria-label="copiedIdx === idx ? '已复制代码' : '复制代码'"
            @click="copyCode(block.code, idx)"
          >
            {{ copiedIdx === idx ? "已复制" : "复制" }}
          </button>
        </div>
        <pre class="md-pre"><code class="md-code">{{ block.code }}<span
          v-if="streaming && idx === blocks.length - 1 && !block.closed"
          class="md-cursor md-cursor-light"
          aria-hidden="true"
        /></code></pre>
      </div>
    </template>

    <span
      v-if="showTrailingCursor"
      class="md-cursor"
      aria-hidden="true"
    />
  </div>
</template>

<style scoped>
.md-prose {
  color: #0f172a;
  font-size: 14.5px;
  line-height: 1.72;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.md-prose > :first-child {
  margin-top: 0;
}

.md-prose > :last-child {
  margin-bottom: 0;
}

.md-p {
  margin: 0 0 0.85em;
}

.md-h1,
.md-h2,
.md-h3 {
  color: #0f172a;
  font-weight: 650;
  letter-spacing: -0.015em;
  line-height: 1.35;
  margin: 1.2em 0 0.5em;
}

.md-h1 {
  font-size: 1.25em;
}

.md-h2 {
  font-size: 1.12em;
}

.md-h3 {
  font-size: 1.02em;
}

.md-list {
  margin: 0 0 0.85em;
  padding-left: 1.4em;
}

.md-ul {
  list-style-type: disc;
}

.md-ol {
  list-style-type: decimal;
}

.md-li {
  margin: 0.25em 0;
}

.md-li::marker {
  color: #64748b;
}

.md-quote {
  margin: 0.85em 0;
  padding: 0.2em 0 0.2em 0.95em;
  border-left: 3px solid #cbd5e1;
  color: #475569;
}

.md-hr {
  border: 0;
  border-top: 1px solid #e5e7eb;
  margin: 1.15em 0;
}

.md-prose :deep(strong) {
  font-weight: 650;
  color: #0f172a;
}

.md-prose :deep(em) {
  font-style: italic;
}

.md-prose :deep(.md-inline-code) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
  font-size: 0.86em;
  background: #f3f4f6;
  color: #1e293b;
  border: 1px solid #e5e7eb;
  border-radius: 5px;
  padding: 0.1em 0.38em;
  word-break: break-word;
}

.md-prose :deep(.md-link) {
  color: #2563eb;
  text-decoration: underline;
  text-underline-offset: 2px;
  text-decoration-color: rgba(37, 99, 235, 0.35);
}

.md-prose :deep(.md-link:hover) {
  text-decoration-color: #2563eb;
}

.md-code-block {
  margin: 0.9em 0;
  border-radius: 12px;
  overflow: hidden;
  background: #0f172a;
  border: 1px solid #1e293b;
}

.md-code-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 12px;
  background: #1e293b;
  border-bottom: 1px solid rgba(148, 163, 184, 0.16);
  font-size: 12px;
  color: #cbd5e1;
}

.md-code-lang {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  text-transform: lowercase;
  letter-spacing: 0.02em;
  user-select: none;
}

.md-copy-btn {
  appearance: none;
  border: 1px solid rgba(148, 163, 184, 0.28);
  background: rgba(15, 23, 42, 0.45);
  color: #e2e8f0;
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1;
  padding: 5px 9px;
  border-radius: 6px;
  cursor: pointer;
  transition:
    background-color 0.14s ease,
    border-color 0.14s ease,
    color 0.14s ease;
}

.md-copy-btn:hover {
  background: rgba(51, 65, 85, 0.85);
  border-color: rgba(203, 213, 225, 0.45);
}

.md-copy-btn.copied {
  color: #86efac;
  border-color: rgba(134, 239, 172, 0.45);
}

.md-pre {
  margin: 0;
  padding: 12px 14px;
  overflow-x: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
  font-size: 12.75px;
  line-height: 1.6;
  color: #e2e8f0;
  tab-size: 2;
}

.md-code {
  font-family: inherit;
  white-space: pre;
}

.md-prose :deep(.md-cursor),
.md-cursor {
  display: inline-block;
  width: 7px;
  height: 1.05em;
  margin-left: 2px;
  vertical-align: -0.14em;
  border-radius: 1.5px;
  background: #0f172a;
  animation: md-cursor-blink 1s steps(2, start) infinite;
}

.md-cursor-light {
  background: #e2e8f0;
}

@keyframes md-cursor-blink {
  0%,
  49% {
    opacity: 1;
  }
  50%,
  100% {
    opacity: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .md-prose :deep(.md-cursor),
  .md-cursor {
    animation: none;
    opacity: 0.75;
  }
}
</style>
