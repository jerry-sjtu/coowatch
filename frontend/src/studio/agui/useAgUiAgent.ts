import { ref, type Ref } from "vue";
import { applyPatch, type Operation } from "fast-json-patch";
import { EventType } from "@ag-ui/core";
import { api, getCsrf, type Platform } from "../../api";
import { DEFAULT_SIMULATION, type CffV3Design, type SimulationState } from "../cffV3";

export interface AgUiTodo {
  id: string;
  label: string;
  status: "pending" | "in_progress" | "done";
}

export interface ReferenceAttachment {
  id: string;
  name: string;
  dataUrl: string;
  mimeType: string;
}

export interface AgUiSharedState {
  projectId: string;
  platform: Platform;
  draftId: string;
  draftEtag: number;
  headSeq: number | null;
  engine?: {
    engineMode: "live_llm" | "local_sandbox";
    modelName: string;
  };
  cff: CffV3Design | null;
  todos: AgUiTodo[];
  simulation: SimulationState;
  diagnostics: Record<string, unknown>;
}

export interface TimelineTextItem {
  kind: "text";
  id: string;
  role: "user" | "assistant";
  content: string;
  images?: string[];
  subagentRunId?: string;
}

export interface TimelineReasoningItem {
  kind: "reasoning";
  id: string;
  content: string;
}

export interface TimelineSubagentItem {
  kind: "subagent";
  id: string;
  name: string;
  description?: string;
  status: "running" | "done" | "error";
  tools: { id: string; name: string; status: "running" | "done" }[];
}

export interface TimelineActivityItem {
  kind: "activity";
  id: string;
  activityType: string;
  content: Record<string, unknown>;
}

export type TimelineItem =
  | TimelineTextItem
  | TimelineReasoningItem
  | TimelineSubagentItem
  | TimelineActivityItem;

export interface AgentThreadSummary {
  id: string;
  title: string;
  platform: string;
  hasPendingInterrupt: boolean;
  created: string;
  updated: string;
}

export interface PendingInterrupt {
  id: string;
  reason?: string;
  payload: Record<string, unknown>;
}

interface ThreadDetailResponse extends AgentThreadSummary {
  state: AgUiSharedState;
  messages: { id: string; role: "user" | "assistant"; content: string; images?: string[] }[];
  activities: { id: string; activityType: string; content: Record<string, unknown> }[];
  pendingInterrupt: PendingInterrupt | null;
}

export function useAgUiAgent(projectId: Ref<string>, platform: Ref<Platform>) {
  const threads = ref<AgentThreadSummary[]>([]);
  const activeThreadId = ref<string>("");
  const running = ref(false);
  const streamingMessageId = ref("");
  const error = ref("");
  const timeline = ref<TimelineItem[]>([]);
  const pendingInterrupt = ref<PendingInterrupt | null>(null);
  const sharedState = ref<AgUiSharedState>({
    projectId: projectId.value,
    platform: platform.value,
    draftId: "",
    draftEtag: 1,
    headSeq: null,
    engine: { engineMode: "local_sandbox", modelName: "Local Multi-Agent Sandbox" },
    cff: null,
    todos: [],
    simulation: { ...DEFAULT_SIMULATION },
    diagnostics: {},
  });

  let activeAbortController: AbortController | null = null;

  function hydrateThread(detail: ThreadDetailResponse) {
    activeThreadId.value = detail.id;
    streamingMessageId.value = "";
    sharedState.value = {
      ...sharedState.value,
      ...detail.state,
      simulation: { ...DEFAULT_SIMULATION, ...(detail.state?.simulation || {}) },
    };
    pendingInterrupt.value = detail.pendingInterrupt || null;
    const items: TimelineItem[] = [];
    for (const m of detail.messages || []) {
      items.push({ kind: "text", id: m.id, role: m.role, content: m.content, images: m.images });
    }
    for (const a of detail.activities || []) {
      items.push({
        kind: "activity",
        id: a.id,
        activityType: a.activityType,
        content: a.content,
      });
    }
    timeline.value = items;
  }

  async function loadThreads() {
    error.value = "";
    const res = await api<{ threads: AgentThreadSummary[] }>(
      `projects/${projectId.value}/agent/${platform.value}/threads`,
    );
    threads.value = res.threads || [];
    if (threads.value.length > 0) {
      await openThread(threads.value[0].id);
    } else {
      await createThread();
    }
  }

  async function createThread(title = "New Watch Face Design") {
    error.value = "";
    const created = await api<ThreadDetailResponse>(
      `projects/${projectId.value}/agent/${platform.value}/threads`,
      { title },
    );
    threads.value = [
      {
        id: created.id,
        title: created.title,
        platform: created.platform,
        hasPendingInterrupt: created.hasPendingInterrupt,
        created: created.created,
        updated: created.updated,
      },
      ...threads.value.filter((t) => t.id !== created.id),
    ];
    hydrateThread(created);
  }

  async function openThread(threadId: string) {
    error.value = "";
    const detail = await api<ThreadDetailResponse>(`agent/threads/${threadId}`);
    hydrateThread(detail);
  }

  async function renameThread(threadId: string, title: string) {
    const trimmed = title.trim();
    if (!trimmed) return;
    error.value = "";
    const resp = await fetch(`/api/v1/agent/threads/${threadId}`, {
      method: "PATCH",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCsrf(),
      },
      body: JSON.stringify({ title: trimmed }),
    });
    const payload = await resp.json().catch(() => null);
    if (!resp.ok) {
      const msg =
        (payload as { message?: string; detail?: string } | null)?.message ||
        (payload as { message?: string; detail?: string } | null)?.detail ||
        `Rename thread failed (HTTP ${resp.status})`;
      error.value = msg;
      throw new Error(msg);
    }
    const updated = payload as Partial<AgentThreadSummary> | null;
    threads.value = threads.value.map((t) =>
      t.id === threadId
        ? {
            ...t,
            ...(updated || {}),
            title: updated?.title || trimmed,
          }
        : t,
    );
  }

  async function deleteThread(threadId: string) {
    error.value = "";
    if (activeThreadId.value === threadId && running.value) {
      stopRun();
    }
    const resp = await fetch(`/api/v1/agent/threads/${threadId}`, {
      method: "DELETE",
      headers: {
        "X-CSRFToken": getCsrf(),
      },
    });
    if (!resp.ok && resp.status !== 204) {
      const payload = await resp.json().catch(() => null);
      const msg =
        (payload as { message?: string; detail?: string } | null)?.message ||
        (payload as { message?: string; detail?: string } | null)?.detail ||
        `Delete thread failed (HTTP ${resp.status})`;
      error.value = msg;
      throw new Error(msg);
    }
    threads.value = threads.value.filter((t) => t.id !== threadId);
    if (activeThreadId.value === threadId) {
      if (threads.value.length > 0) {
        await openThread(threads.value[0].id);
      } else {
        activeThreadId.value = "";
        timeline.value = [];
        pendingInterrupt.value = null;
        await createThread();
      }
    }
  }

  function processEvent(ev: Record<string, unknown>) {
    const type = String(ev.type || "");
    if (type === EventType.STATE_SNAPSHOT && ev.snapshot) {
      const snap = ev.snapshot as AgUiSharedState;
      sharedState.value = {
        ...sharedState.value,
        ...snap,
        simulation: { ...DEFAULT_SIMULATION, ...(snap.simulation || {}) },
      };
      return;
    }
    if (type === EventType.STATE_DELTA && Array.isArray(ev.delta)) {
      const cloned = JSON.parse(JSON.stringify(sharedState.value));
      const patched = applyPatch(cloned, ev.delta as Operation[], false, false).newDocument;
      sharedState.value = patched;
      return;
    }
    if (type === EventType.REASONING_MESSAGE_START) {
      const id = String(ev.messageId || crypto.randomUUID());
      timeline.value.push({ kind: "reasoning", id, content: "" });
      return;
    }
    if (type === EventType.REASONING_MESSAGE_CONTENT) {
      const id = String(ev.messageId || "");
      const item = timeline.value.find((x) => x.kind === "reasoning" && x.id === id) as
        | TimelineReasoningItem
        | undefined;
      if (item) item.content += String(ev.delta || "");
      return;
    }
    if (type === EventType.SUBAGENT_STARTED) {
      const id = String(ev.subagentRunId || crypto.randomUUID());
      timeline.value.push({
        kind: "subagent",
        id,
        name: String(ev.name || "subagent"),
        description: ev.description ? String(ev.description) : undefined,
        status: "running",
        tools: [],
      });
      return;
    }
    if (type === EventType.SUBAGENT_FINISHED) {
      const id = String(ev.subagentRunId || "");
      const sub = timeline.value.find((x) => x.kind === "subagent" && x.id === id) as
        | TimelineSubagentItem
        | undefined;
      if (sub) sub.status = "done";
      return;
    }
    if (type === EventType.SUBAGENT_ERROR) {
      const id = String(ev.subagentRunId || "");
      const sub = timeline.value.find((x) => x.kind === "subagent" && x.id === id) as
        | TimelineSubagentItem
        | undefined;
      if (sub) sub.status = "error";
      return;
    }
    if (type === EventType.TOOL_CALL_START) {
      const subId = ev.subagentRunId ? String(ev.subagentRunId) : "";
      const sub = subId
        ? (timeline.value.find((x) => x.kind === "subagent" && x.id === subId) as
            | TimelineSubagentItem
            | undefined)
        : undefined;
      if (sub) {
        sub.tools.push({
          id: String(ev.toolCallId || crypto.randomUUID()),
          name: String(ev.toolCallName || "tool"),
          status: "running",
        });
      }
      return;
    }
    if (type === EventType.TOOL_CALL_RESULT) {
      const tcId = String(ev.toolCallId || "");
      for (const entry of timeline.value) {
        if (entry.kind === "subagent") {
          const found = entry.tools.find((t) => t.id === tcId);
          if (found) found.status = "done";
        }
      }
      return;
    }
    if (type === EventType.ACTIVITY_SNAPSHOT) {
      const id = String(ev.messageId || crypto.randomUUID());
      const actType = String(ev.activityType || "CUSTOM");
      const content = (ev.content as Record<string, unknown>) || {};
      const existing = timeline.value.find((x) => x.kind === "activity" && x.id === id) as
        | TimelineActivityItem
        | undefined;
      if (existing) {
        existing.activityType = actType;
        existing.content = content;
      } else {
        timeline.value.push({ kind: "activity", id, activityType: actType, content });
      }
      return;
    }
    if (type === EventType.ACTIVITY_DELTA && Array.isArray(ev.patch)) {
      const id = String(ev.messageId || "");
      const existing = timeline.value.find((x) => x.kind === "activity" && x.id === id) as
        | TimelineActivityItem
        | undefined;
      if (existing) {
        const cloned = JSON.parse(JSON.stringify(existing.content));
        existing.content = applyPatch(cloned, ev.patch as Operation[], false, false).newDocument;
      }
      return;
    }
    if (type === EventType.TEXT_MESSAGE_START) {
      const id = String(ev.messageId || crypto.randomUUID());
      streamingMessageId.value = id;
      timeline.value.push({
        kind: "text",
        id,
        role: ev.role === "user" ? "user" : "assistant",
        content: "",
        subagentRunId: ev.subagentRunId ? String(ev.subagentRunId) : undefined,
      });
      return;
    }
    if (type === EventType.TEXT_MESSAGE_CONTENT) {
      const id = String(ev.messageId || "");
      const item = timeline.value.find((x) => x.kind === "text" && x.id === id) as
        | TimelineTextItem
        | undefined;
      if (item) item.content += String(ev.delta || "");
      return;
    }
    if (type === EventType.TEXT_MESSAGE_END) {
      streamingMessageId.value = "";
      return;
    }
    if (type === EventType.RUN_FINISHED) {
      streamingMessageId.value = "";
      const outcome = ev.outcome as
        | { type?: string; interrupts?: PendingInterrupt[] }
        | undefined;
      if (outcome?.type === "interrupt" && outcome.interrupts?.length) {
        pendingInterrupt.value = outcome.interrupts[0];
      } else {
        pendingInterrupt.value = null;
      }
      return;
    }
    if (type === EventType.RUN_ERROR) {
      streamingMessageId.value = "";
      error.value = String(ev.message || "Agent execution failed");
    }
  }

  function stopRun() {
    if (activeAbortController) {
      const ctrl = activeAbortController;
      activeAbortController = null;
      ctrl.abort();
    }
    running.value = false;
    streamingMessageId.value = "";
  }

  async function executeRun(body: Record<string, unknown>) {
    if (!activeThreadId.value) await createThread();
    const controller = new AbortController();
    activeAbortController = controller;
    running.value = true;
    error.value = "";
    try {
      const resp = await fetch(`/api/v1/agent/threads/${activeThreadId.value}/run`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
          "X-CSRFToken": getCsrf(),
        },
        signal: controller.signal,
        body: JSON.stringify({
          threadId: activeThreadId.value,
          runId: crypto.randomUUID(),
          ...body,
        }),
      });
      if (!resp.ok || !resp.body) {
        throw new Error(`Agent stream failed (HTTP ${resp.status})`);
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let sepIdx = buffer.indexOf("\n\n");
        while (sepIdx !== -1) {
          const frame = buffer.slice(0, sepIdx);
          buffer = buffer.slice(sepIdx + 2);
          for (const line of frame.split("\n")) {
            if (line.startsWith("data:")) {
              const raw = line.slice(5).trim();
              if (raw) {
                try {
                  processEvent(JSON.parse(raw));
                } catch {
                  // Ignore non-JSON keepalive comments
                }
              }
            }
          }
          sepIdx = buffer.indexOf("\n\n");
        }
      }
    } catch (e) {
      const err = e as Error & { name?: string };
      if (err?.name !== "AbortError" && !controller.signal.aborted) {
        error.value = err?.message || "Agent execution failed";
      }
    } finally {
      if (activeAbortController === controller) {
        activeAbortController = null;
        running.value = false;
        streamingMessageId.value = "";
      }
    }
  }

  async function sendMessage(
    text: string,
    nodeRefs: string[] = [],
    attachments: ReferenceAttachment[] = [],
  ) {
    const trimmed = text.trim();
    if ((!trimmed && !attachments.length) || running.value) return;
    const prefix = nodeRefs.length ? nodeRefs.map((id) => `@node:${id}`).join(" ") + " " : "";
    const fullText = trimmed ? `${prefix}${trimmed}` : "";
    const msgId = `u-${crypto.randomUUID().slice(0, 10)}`;
    const previewImages = attachments.map((a) => a.dataUrl);

    timeline.value.push({
      kind: "text",
      id: msgId,
      role: "user",
      content: fullText || "（已上传参考图，请据此设计表盘）",
      images: previewImages.length ? previewImages : undefined,
    });

    const content = attachments.length
      ? [
          ...(fullText ? [{ type: "text", text: fullText }] : []),
          ...attachments.map((att) => {
            const b64 = att.dataUrl.includes(",") ? att.dataUrl.split(",", 2)[1] : att.dataUrl;
            return {
              type: "image",
              dataUrl: att.dataUrl,
              source: {
                type: "data",
                value: b64,
                mimeType: att.mimeType || "image/png",
              },
            };
          }),
        ]
      : fullText;

    await executeRun({
      messages: [{ id: msgId, role: "user", content }],
      context: nodeRefs.map((nodeId) => ({ description: "selected_node", value: { nodeId } })),
    });
  }

  async function regenerateLast() {
    if (running.value || pendingInterrupt.value) return;
    let lastUserIdx = -1;
    for (let i = timeline.value.length - 1; i >= 0; i--) {
      const item = timeline.value[i];
      if (item.kind === "text" && item.role === "user") {
        lastUserIdx = i;
        break;
      }
    }
    if (lastUserIdx === -1) return;

    const lastUser = timeline.value[lastUserIdx] as TimelineTextItem;
    const beforeAndUser = timeline.value.slice(0, lastUserIdx + 1);
    const preservedAfter = timeline.value
      .slice(lastUserIdx + 1)
      .filter((item) => item.kind === "activity");
    timeline.value = [...beforeAndUser, ...preservedAfter];

    const msgId = `u-${crypto.randomUUID().slice(0, 10)}`;
    const userImages = lastUser.images || [];
    const textContent = lastUser.content;
    const content = userImages.length
      ? [
          ...(textContent && textContent !== "（已上传参考图，请据此设计表盘）"
            ? [{ type: "text", text: textContent }]
            : []),
          ...userImages.map((dataUrl) => {
            const match = /^data:([^;,]+);base64,(.*)$/s.exec(dataUrl);
            const mimeType = match ? match[1] : "image/png";
            const b64 = match
              ? match[2]
              : dataUrl.includes(",")
                ? dataUrl.split(",", 2)[1]
                : dataUrl;
            return {
              type: "image",
              dataUrl,
              source: {
                type: "data",
                value: b64,
                mimeType,
              },
            };
          }),
        ]
      : textContent;

    const nodeRefs = Array.from(textContent.matchAll(/@node:([^\s]+)/g), (m) => m[1]);
    await executeRun({
      messages: [{ id: msgId, role: "user", content }],
      context: nodeRefs.map((nodeId) => ({ description: "selected_node", value: { nodeId } })),
    });
  }

  async function resumeInterrupt(interruptId: string, payload: Record<string, unknown>) {
    if (running.value) return;
    pendingInterrupt.value = null;
    await executeRun({
      messages: [],
      resume: [{ interruptId, status: "resolved", payload }],
    });
  }

  return {
    threads,
    activeThreadId,
    running,
    streamingMessageId,
    error,
    timeline,
    pendingInterrupt,
    sharedState,
    loadThreads,
    createThread,
    openThread,
    renameThread,
    deleteThread,
    sendMessage,
    resumeInterrupt,
    stopRun,
    regenerateLast,
    processEvent,
  };
}
