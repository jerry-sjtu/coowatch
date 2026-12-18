import { ref, computed, onUnmounted, onMounted } from "vue";
import { get, set, update } from "idb-keyval";
import Ajv from "ajv";
import schema from "../../../backend/apps/studio/cff.schema.json";
import { api, ApiError, type Platform } from "../api";
import { type Draft, type Studio, clone } from "./types";
const valid = new Ajv({ strict: false }).compile(schema);
export function useDraft(user: string, project: string, platform: Platform) {
  const key = ["coowatch", user, project, platform].join(":");
  const data = ref<Studio>(),
    draft = ref<Draft>(),
    cloud = ref<Draft>();
  const offline = ref(!navigator.onLine),
    problem = ref(""),
    pending = ref(false),
    saving = ref(false),
    conflict = ref(false);
  const synced = computed(() =>
    Boolean(
      draft.value &&
      !offline.value &&
      !problem.value &&
      !pending.value &&
      !saving.value &&
      !conflict.value,
    ),
  );
  let timer = 0,
    version = 0,
    closed = false;
  const localIssue = ref("");
  // A different tab may have written a newer backup while this PUT was in flight.
  async function clearIf(saved: Draft) {
    const value = JSON.stringify(saved);
    await update<Draft | undefined>(key, (current) =>
      JSON.stringify(current) === value ? undefined : current,
    ).catch(() => {
      localIssue.value = "Failed to clear local backup";
    });
  }
  function keep() {
    if (!draft.value) return;
    set(key, clone(draft.value)).catch(
      () => (localIssue.value = "Unable to save locally; please stay online"),
    );
  }
  async function refresh(initial = false) {
    const result = await api<Studio>(
      "projects/" + project + "/studio/" + platform,
      {},
    );
    if (closed) return;
    data.value = result;
    cloud.value = clone(result.draft);
    if (!initial) return;
    const local = await get<Draft>(key).catch(() => undefined);
    if (closed) return;
    draft.value = clone(result.draft);
    if (
      local &&
      local.id === result.draft.id &&
      (local.base !== result.draft.base ||
        local.source !== result.draft.source ||
        JSON.stringify(local.cff) !== JSON.stringify(result.draft.cff))
    ) {
      draft.value = local;
      pending.value = true;
      if (local.etag !== result.draft.etag) conflict.value = true;
      else await save();
    } else if (local) await clearIf(local);
  }
  function changed() {
    version++;
    pending.value = true;
    problem.value = "";
    keep();
    clearTimeout(timer);
    timer = window.setTimeout(save, 950);
  }
  async function save() {
    if (
      !draft.value ||
      closed ||
      !pending.value ||
      saving.value ||
      conflict.value ||
      offline.value
    )
      return;
    if (!valid(draft.value.cff)) {
      problem.value = "Please check layer parameters";
      return;
    }
    const mark = version,
      submitted = clone(draft.value);
    saving.value = true;
    try {
      const d = await api<Draft>(
        "drafts/" + draft.value.id,
        draft.value,
        undefined,
        draft.value.etag,
        "PUT",
      );
      if (closed) return;
      cloud.value = clone(d);
      draft.value.etag = d.etag;
      if (mark === version) {
        pending.value = false;
        problem.value = "";
        await clearIf(submitted);
      } else keep();
    } catch (e) {
      problem.value = (e as Error).message;
      if (e instanceof ApiError && e.status === 412) {
        conflict.value = true;
        await refresh().catch(() => {});
      }
    } finally {
      saving.value = false;
      if (mark !== version && !closed) {
        clearTimeout(timer);
        timer = window.setTimeout(save, 300);
      }
    }
  }
  function resolve(useLocal: boolean) {
    if (!cloud.value || !draft.value) return;
    conflict.value = false;
    problem.value = "";
    if (useLocal) {
      draft.value.etag = cloud.value.etag;
      changed();
    } else {
      void clearIf(draft.value);
      draft.value = clone(cloud.value);
      pending.value = false;
    }
  }
  function network() {
    offline.value = !navigator.onLine;
    if (!offline.value) void save();
  }
  function protect(e: BeforeUnloadEvent) {
    if (pending.value) {
      e.preventDefault();
      e.returnValue = true;
    }
  }
  onMounted(() => {
    window.addEventListener("offline", network);
    window.addEventListener("online", network);
    window.addEventListener("beforeunload", protect);
  });
  onUnmounted(() => {
    closed = true;
    clearTimeout(timer);
    window.removeEventListener("offline", network);
    window.removeEventListener("online", network);
    window.removeEventListener("beforeunload", protect);
  });
  const label = computed(() =>
    offline.value
      ? "Offline · Pending sync"
      : conflict.value
        ? "Version conflict"
        : problem.value
          ? "Sync failed"
          : saving.value
            ? "Saving..."
            : pending.value
              ? "Pending sync"
              : "Saved",
  );
  return {
    data,
    draft,
    cloud,
    label,
    synced,
    save,
    refresh,
    changed,
    resolve,
    conflict,
    problem,
    localIssue,
  };
}
