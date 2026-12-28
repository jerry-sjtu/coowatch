import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { describe, it } from "node:test";
import { ref } from "vue";
import { EventType } from "@ag-ui/core";
import {
  escapeHtml,
  parseInline,
  parseMarkdown,
  renderMarkdownHtml,
  sanitizeUrl,
} from "../src/studio/markdown.ts";

// Mock `../../api` and resolve extensionless relative `.ts` imports for Node strip-types execution
const mockApiState = {
  csrf: "test-csrf-token",
  calls: [] as { path: string; data?: unknown }[],
  handlers: new Map<string, (data?: unknown) => unknown>(),
};

(globalThis as Record<string, unknown>).__AGUI_TEST_API__ = mockApiState;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "../../api" && context.parentURL?.includes("useAgUiAgent.ts")) {
      return {
        shortCircuit: true,
        url: "virtual:agui-test-api",
      };
    }
    if (
      (specifier.startsWith("./") || specifier.startsWith("../")) &&
      !specifier.endsWith(".ts") &&
      !specifier.endsWith(".js") &&
      context.parentURL?.endsWith(".ts")
    ) {
      return nextResolve(`${specifier}.ts`, context);
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url === "virtual:agui-test-api") {
      return {
        shortCircuit: true,
        format: "module",
        source: `
          const state = globalThis.__AGUI_TEST_API__;
          export function getCsrf() { return state.csrf; }
          export async function api(path, data) {
            state.calls.push({ path, data });
            const fn = state.handlers.get(path);
            if (fn) return fn(data);
            throw new Error("Unhandled mock api path: " + path);
          }
        `,
      };
    }
    return nextLoad(url, context);
  },
});

const { useAgUiAgent } = await import("../src/studio/agui/useAgUiAgent.ts");

describe("markdown.ts safe parser and serializer", () => {
  it("parses headings, paragraphs, bold, italic, inline code, lists, hr, and fenced code blocks", () => {
    const src = [
      "# Watchface Plan",
      "## Color Palette",
      "### Details",
      "",
      "Use **dark gold** and *crisp typography* with `heart_rate` and battery_pct.",
      "",
      "- Step counter",
      "- Battery arc",
      "",
      "1. Build Wear OS WFF",
      "2. Compile Garmin IQ",
      "",
      "---",
      "",
      "```json",
      '{"schemaVersion": 3, "target": "wearos-round-450"}',
      "```",
    ].join("\n");

    const blocks = parseMarkdown(src);
    assert.equal(blocks[0].type, "heading");
    assert.equal(blocks[0].level, 1);
    assert.equal(blocks[1].type, "heading");
    assert.equal(blocks[1].level, 2);
    assert.equal(blocks[2].type, "heading");
    assert.equal(blocks[2].level, 3);
    assert.equal(blocks[3].type, "paragraph");
    assert.equal(blocks[4].type, "list");
    assert.equal(blocks[4].ordered, false);
    assert.equal(blocks[4].items.length, 2);
    assert.equal(blocks[5].type, "list");
    assert.equal(blocks[5].ordered, true);
    assert.equal(blocks[5].items.length, 2);
    assert.equal(blocks[6].type, "hr");
    assert.equal(blocks[7].type, "code");
    assert.equal(blocks[7].language, "json");
    assert.equal(blocks[7].code, '{"schemaVersion": 3, "target": "wearos-round-450"}');
    assert.equal(blocks[7].closed, true);

    const html = renderMarkdownHtml(src);
    assert.match(html, /<h1>Watchface Plan<\/h1>/);
    assert.match(html, /<h2>Color Palette<\/h2>/);
    assert.match(html, /<h3>Details<\/h3>/);
    assert.match(html, /<strong>dark gold<\/strong>/);
    assert.match(html, /<em>crisp typography<\/em>/);
    assert.match(html, /<code>heart_rate<\/code>/);
    assert.match(html, /battery_pct/);
    assert.doesNotMatch(html, /<em>pct<\/em>/);
    assert.match(html, /<ul><li>Step counter<\/li><li>Battery arc<\/li><\/ul>/);
    assert.match(html, /<ol><li>Build Wear OS WFF<\/li><li>Compile Garmin IQ<\/li><\/ol>/);
    assert.match(html, /<hr>/);
    assert.match(html, /<pre><code class="language-json">/);
  });

  it("handles unclosed fenced code blocks gracefully while streaming", () => {
    const blocks = parseMarkdown("```ts\nconst x = 1;");
    assert.equal(blocks.length, 1);
    assert.equal(blocks[0].type, "code");
    if (blocks[0].type === "code") {
      assert.equal(blocks[0].language, "ts");
      assert.equal(blocks[0].code, "const x = 1;");
      assert.equal(blocks[0].closed, false);
    }
  });

  it("strictly escapes XSS payloads and blocks dangerous URL schemes", () => {
    const xssMarkdown = [
      `<script>alert("xss")</script>`,
      `<img src="x" onerror="alert(1)">`,
      `[Click me](javascript:alert(1))`,
      `[Mixed](  JaVaScRiPt:alert(2) )`,
      `[Data](data:text/html,<script>alert(3)</script>)`,
      `[VB](vbscript:msgbox(1))`,
      `[Safe](https://example.com/docs?a=1&b=2)`,
    ].join("\n\n");

    const html = renderMarkdownHtml(xssMarkdown);

    // Raw HTML tags must never appear unescaped
    assert.equal(html.includes("<script>"), false);
    assert.equal(html.includes("<img "), false);
    assert.equal(html.includes('onerror="'), false);
    assert.equal(html.includes("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;"), true);
    assert.equal(html.includes("&lt;img src=&quot;x&quot; onerror=&quot;alert(1)&quot;&gt;"), true);

    // Dangerous links must be blocked (no <a> and no javascript:/data:/vbscript:)
    assert.equal(html.includes("javascript:"), false);
    assert.equal(html.includes("vbscript:"), false);
    assert.equal(html.includes("data:text/html"), false);
    assert.equal(html.includes("<p>Click me</p>"), true);
    assert.equal(html.includes("<p>Mixed</p>"), true);

    // Safe https link is preserved with escaped query ampersand and noopener
    assert.equal(
      html.includes(
        '<a href="https://example.com/docs?a=1&amp;b=2" target="_blank" rel="noopener noreferrer">Safe</a>',
      ),
      true,
    );

    // Unit-check helpers directly
    assert.equal(escapeHtml(`<b>'&"</b>`), "&lt;b&gt;&#39;&amp;&quot;&lt;/b&gt;");
    assert.equal(sanitizeUrl("javascript:void(0)"), null);
    assert.equal(sanitizeUrl("//evil.example/phish"), null);
    assert.equal(sanitizeUrl("https://coowatch.dev"), "https://coowatch.dev");
    assert.equal(sanitizeUrl("/studio/help"), "/studio/help");

    const blockedTokens = parseInline("[Open](javascript:alert(1))");
    assert.deepEqual(blockedTokens, [{ type: "text", value: "Open" }]);
  });
});

describe("useAgUiAgent state transitions and thread controls", () => {
  it("tracks streamingMessageId across TEXT_MESSAGE_START/CONTENT/END and handles STATE_DELTA and RUN_FINISHED interrupts", () => {
    const agent = useAgUiAgent(ref("proj-1"), ref("wearos"));

    assert.equal(agent.streamingMessageId.value, "");

    agent.processEvent({
      type: EventType.TEXT_MESSAGE_START,
      messageId: "msg-42",
      role: "assistant",
    });
    assert.equal(agent.streamingMessageId.value, "msg-42");
    assert.equal(agent.timeline.value.length, 1);

    agent.processEvent({
      type: EventType.TEXT_MESSAGE_CONTENT,
      messageId: "msg-42",
      delta: "Hello ",
    });
    agent.processEvent({
      type: EventType.TEXT_MESSAGE_CONTENT,
      messageId: "msg-42",
      delta: "**watchface**!",
    });
    assert.equal(
      agent.timeline.value[0].kind === "text" ? agent.timeline.value[0].content : "",
      "Hello **watchface**!",
    );

    agent.processEvent({
      type: EventType.TEXT_MESSAGE_END,
      messageId: "msg-42",
    });
    assert.equal(agent.streamingMessageId.value, "");

    // STATE_DELTA applies RFC 6902 patch
    agent.processEvent({
      type: EventType.STATE_DELTA,
      delta: [
        {
          op: "replace",
          path: "/todos",
          value: [{ id: "t1", label: "Generate bezel", status: "done" }],
        },
        { op: "replace", path: "/draftEtag", value: 4 },
      ],
    });
    assert.equal(agent.sharedState.value.draftEtag, 4);
    assert.equal(agent.sharedState.value.todos.length, 1);
    assert.equal(agent.sharedState.value.todos[0].label, "Generate bezel");

    // RUN_FINISHED with interrupt sets pendingInterrupt and clears streamingMessageId
    agent.processEvent({
      type: EventType.TEXT_MESSAGE_START,
      messageId: "msg-43",
      role: "assistant",
    });
    assert.equal(agent.streamingMessageId.value, "msg-43");

    agent.processEvent({
      type: EventType.RUN_FINISHED,
      outcome: {
        type: "interrupt",
        interrupts: [
          {
            id: "int-9",
            reason: "confirm_publish",
            payload: { target: "wearos" },
          },
        ],
      },
    });
    assert.equal(agent.streamingMessageId.value, "");
    assert.equal(agent.pendingInterrupt.value?.id, "int-9");
    assert.equal(agent.pendingInterrupt.value?.reason, "confirm_publish");

    // RUN_FINISHED without interrupt clears pendingInterrupt
    agent.processEvent({
      type: EventType.RUN_FINISHED,
      outcome: { type: "success" },
    });
    assert.equal(agent.pendingInterrupt.value, null);

    // RUN_ERROR sets error and clears streamingMessageId
    agent.processEvent({
      type: EventType.TEXT_MESSAGE_START,
      messageId: "msg-44",
      role: "assistant",
    });
    agent.processEvent({
      type: EventType.RUN_ERROR,
      message: "Backend timeout",
    });
    assert.equal(agent.streamingMessageId.value, "");
    assert.equal(agent.error.value, "Backend timeout");
  });

  it("aborts active run cleanly via stopRun without setting error on AbortError", async () => {
    const origFetch = globalThis.fetch;
    let capturedSignal: AbortSignal | undefined;

    globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
      capturedSignal = init?.signal ?? undefined;
      return await new Promise<Response>((_resolve, reject) => {
        capturedSignal?.addEventListener("abort", () => {
          const abortErr = new Error("The operation was aborted");
          abortErr.name = "AbortError";
          reject(abortErr);
        });
      });
    }) as typeof fetch;

    try {
      const agent = useAgUiAgent(ref("proj-1"), ref("wearos"));
      agent.activeThreadId.value = "thr-1";
      agent.streamingMessageId.value = "msg-stream";

      const runPromise = agent.sendMessage("Design a minimal watch face");
      assert.equal(agent.running.value, true);

      agent.stopRun();
      await runPromise;

      assert.equal(capturedSignal?.aborted, true);
      assert.equal(agent.running.value, false);
      assert.equal(agent.streamingMessageId.value, "");
      assert.equal(agent.error.value, "");
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("regenerates the last user turn while preserving images and pruning trailing assistant/reasoning/subagent items", async () => {
    const origFetch = globalThis.fetch;
    const fetchBodies: Record<string, unknown>[] = [];

    globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
      fetchBodies.push(JSON.parse(String(init?.body || "{}")));
      const sse = [
        `data: ${JSON.stringify({ type: EventType.TEXT_MESSAGE_START, messageId: "a-new", role: "assistant" })}\n\n`,
        `data: ${JSON.stringify({ type: EventType.TEXT_MESSAGE_CONTENT, messageId: "a-new", delta: "Fresh reply" })}\n\n`,
        `data: ${JSON.stringify({ type: EventType.TEXT_MESSAGE_END, messageId: "a-new" })}\n\n`,
        `data: ${JSON.stringify({ type: EventType.RUN_FINISHED, outcome: { type: "success" } })}\n\n`,
      ].join("");
      const encoder = new TextEncoder();
      const stream = new ReadableStream({
        start(controller) {
          controller.enqueue(encoder.encode(sse));
          controller.close();
        },
      });
      return new Response(stream, { status: 200 });
    }) as typeof fetch;

    try {
      const agent = useAgUiAgent(ref("proj-1"), ref("wearos"));
      agent.activeThreadId.value = "thr-1";
      agent.timeline.value = [
        {
          kind: "text",
          id: "u-1",
          role: "user",
          content: "Make a tactical HUD",
          images: ["data:image/png;base64,AAAA"],
        },
        { kind: "reasoning", id: "r-1", content: "Old thoughts" },
        {
          kind: "subagent",
          id: "s-1",
          name: "designer",
          status: "done",
          tools: [],
        },
        { kind: "text", id: "a-old", role: "assistant", content: "Old reply" },
      ];

      await agent.regenerateLast();

      assert.equal(fetchBodies.length, 1);
      const sentMsgs = fetchBodies[0].messages as { role: string; content: unknown }[];
      assert.equal(sentMsgs.length, 1);
      assert.equal(sentMsgs[0].role, "user");
      assert.equal(Array.isArray(sentMsgs[0].content), true);

      // Old reasoning, subagent, and assistant reply are pruned; new assistant reply is appended
      assert.equal(agent.timeline.value.length, 2);
      assert.equal(agent.timeline.value[0].id, "u-1");
      assert.equal(agent.timeline.value[1].id, "a-new");
      assert.equal(
        agent.timeline.value[1].kind === "text" ? agent.timeline.value[1].content : "",
        "Fresh reply",
      );
      assert.equal(agent.streamingMessageId.value, "");
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("renames and deletes threads via PATCH/DELETE with CSRF headers and switches active thread", async () => {
    const origFetch = globalThis.fetch;
    const requests: { url: string; method: string; headers: Record<string, string>; body?: string }[] = [];

    mockApiState.calls = [];
    mockApiState.handlers.clear();
    mockApiState.handlers.set("agent/threads/t-2", () => ({
      id: "t-2",
      title: "Second Thread",
      platform: "wearos",
      hasPendingInterrupt: false,
      created: "2026-12-27T00:00:00Z",
      updated: "2026-12-27T00:00:00Z",
      state: {
        projectId: "proj-1",
        platform: "wearos",
        draftId: "d-2",
        draftEtag: 1,
        headSeq: null,
        cff: null,
        todos: [],
        simulation: {},
        diagnostics: {},
      },
      messages: [],
      activities: [],
      pendingInterrupt: null,
    }));

    globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
      requests.push({
        url: String(url),
        method: init?.method || "GET",
        headers: (init?.headers as Record<string, string>) || {},
        body: init?.body ? String(init.body) : undefined,
      });
      if (init?.method === "PATCH") {
        return new Response(
          JSON.stringify({
            id: "t-1",
            title: "Renamed Chrono",
            platform: "wearos",
            hasPendingInterrupt: false,
            created: "2026-12-27T00:00:00Z",
            updated: "2026-12-28T01:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (init?.method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      return new Response(null, { status: 404 });
    }) as typeof fetch;

    try {
      const agent = useAgUiAgent(ref("proj-1"), ref("wearos"));
      agent.threads.value = [
        {
          id: "t-1",
          title: "Initial",
          platform: "wearos",
          hasPendingInterrupt: false,
          created: "2026-12-27T00:00:00Z",
          updated: "2026-12-27T00:00:00Z",
        },
        {
          id: "t-2",
          title: "Second Thread",
          platform: "wearos",
          hasPendingInterrupt: false,
          created: "2026-12-27T00:00:00Z",
          updated: "2026-12-27T00:00:00Z",
        },
      ];
      agent.activeThreadId.value = "t-1";

      await agent.renameThread("t-1", "  Renamed Chrono  ");
      assert.equal(requests[0].url, "/api/v1/agent/threads/t-1");
      assert.equal(requests[0].method, "PATCH");
      assert.equal(requests[0].headers["X-CSRFToken"], "test-csrf-token");
      assert.equal(requests[0].headers["Content-Type"], "application/json");
      assert.equal(requests[0].body, JSON.stringify({ title: "Renamed Chrono" }));
      assert.equal(agent.threads.value[0].title, "Renamed Chrono");

      await agent.deleteThread("t-1");
      assert.equal(requests[1].url, "/api/v1/agent/threads/t-1");
      assert.equal(requests[1].method, "DELETE");
      assert.equal(requests[1].headers["X-CSRFToken"], "test-csrf-token");
      assert.equal(agent.threads.value.length, 1);
      assert.equal(agent.threads.value[0].id, "t-2");
      assert.equal(agent.activeThreadId.value, "t-2");
    } finally {
      globalThis.fetch = origFetch;
    }
  });
});
