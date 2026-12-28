<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, watch } from "vue";
import {
  api,
  ApiError,
  buildDownloadUrl,
  createBuild,
  deriveGarmin,
  exportRevisionUrl,
  getCompilerDevices,
  listBuilds,
  type BuildSigningMode,
  type BuildTargetFormat,
  type Project,
  type Platform,
  type Release,
} from "../api";
import {
  type Build,
  type Draft,
  type Studio,
  type Thread,
  type Design,
  type Version,
  type Layer,
  type AodStyle,
  type MetricBinding,
  type FallbackBinding,
  type ComplicationProvider,
  type ComplicationSlotType,
  type ComplicationSupportedType,
  type GarminDeviceInfo,
  type MasterSyncApplyResult,
  type EditorTab,
  type EditorStatus,
  clone,
  themes,
  layerName,
} from "./types";
import { validateExpression } from "./expr";
import { useDraft } from "./drafts";
import AssetsLibrary from "./AssetsLibrary.vue";
import ChatStudio from "./ChatStudio.vue";
import Face from "./Face.vue";
import MasterSync from "./MasterSync.vue";
import Materials from "./Materials.vue";
import MultiPreview from "./MultiPreview.vue";
import Signing from "./Signing.vue";
const props = defineProps<{
  user: string;
  project: Project;
  platform: Platform;
  release?: Release;
  tab?: EditorTab;
}>();
const emit = defineEmits<{
  packages: [];
  sync: [];
  "update:tab": [tab: EditorTab];
  status: [status: EditorStatus];
}>();
const {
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
} = useDraft(props.user, props.project.id, props.platform);
const studioMode = ref<"ai" | "classic">("ai");
const tab = ref<EditorTab>(props.tab ?? "Design"),
  error = ref(""),
  notice = ref(""),
  busy = ref(false);
watch(
  () => props.tab,
  (next) => {
    if (next && next !== tab.value) tab.value = next;
  },
);
function setTab(next: EditorTab) {
  tab.value = next;
  emit("update:tab", next);
}
const owner = props.project.role === "owner",
  apple = props.platform === "apple",
  huawei = props.platform === "huawei",
  wearos = props.platform === "wearos",
  garmin = props.platform === "garmin",
  closedOs = apple || huawei,
  cloudBuildEnabled = wearos || garmin;
const garminDevices = ref<Record<string, GarminDeviceInfo>>({});
const selectedGarminPrgDevice = ref("fenix847mm");
const active = ref("clock"),
  clock = ref("08:08"),
  day = ref("2026-08-28"),
  dim = ref(false),
  mask = ref(true),
  aod = ref(false),
  zoom = ref(100);
const isV2 = computed(() => draft.value?.cff.schemaVersion === 2);
const canAddRichLayers = computed(() => isV2.value && !apple);
const canEditAod = computed(
  () => isV2.value && !apple && Boolean(draft.value?.cff.aod),
);
const maxLayers = computed(() => (isV2.value ? 16 : 12));
const builds = ref<Build[]>([]);
const building = ref(false);
const buildVersion = ref("");
let lastAutoBuildVersion = "";
const buildError = ref("");
const deriveWarnings = ref<string[]>([]);
let buildPollTimer = 0;
let unmounted = false;
const note = ref(""),
  minutes = ref(0),
  recipient = ref(""),
  link = ref(""),
  feedback = ref(""),
  blocking = ref(false),
  pin = ref<number[]>([0.5, 0.5]),
  attach = ref("$canvas");
const selected = ref(""),
  choices = ref<Record<string, string>>({});
const layer = computed(() =>
  draft.value?.cff.layers.find((l) => l.id === active.value),
);
const head = computed(() => data.value?.current ?? undefined);
watch(
  [() => head.value?.seq ?? null, label, busy],
  ([headSeq, lbl, isBusy]) =>
    emit("status", { headSeq, label: lbl, busy: isBusy }),
  { immediate: true },
);
watch(
  () => head.value?.seq,
  (seq) => {
    if (!seq) return;
    const suggested = `1.0.${seq}`;
    if (!buildVersion.value || buildVersion.value === lastAutoBuildVersion) {
      buildVersion.value = suggested;
      lastAutoBuildVersion = suggested;
    }
  },
  { immediate: true },
);
const target = computed(
  () => data.value?.history.find((r) => r.id === selected.value) ?? head.value,
);
const proposal = computed(() =>
  data.value?.proposals.find((p) => p.revision === target.value?.id),
);
const base = computed(() => proposal.value?.base);
function restricted(l?: Layer) {
  if (!l) return false;
  const ids = [
    ...(l.asset ? [l.asset] : []),
    ...(l.frames || []),
  ];
  return ids.some(
    (id) =>
      data.value?.restricted.includes(id) ||
      data.value?.assets.some((a) => a.id === id && a.license?.remix === false),
  );
}
const muted = computed(
  () =>
    restricted(layer.value) ||
    layer.value?.locked ||
    (apple && active.value === "clock"),
);
const stack = ref<Pick<Draft, "cff" | "base" | "source">[]>([]);
let lastChange = 0;
function edit(apply: () => void, group = false) {
  if (!draft.value || busy.value || conflict.value) return;
  const d = draft.value,
    t = Date.now();
  if (!group || t - lastChange > 380) {
    stack.value.push(clone({ cff: d.cff, base: d.base, source: d.source }));
    if (stack.value.length > 50) stack.value.shift();
  }
  lastChange = group ? t : 0;
  apply();
  changed();
  notice.value = "";
}
function syncActive() {
  const layers = draft.value?.cff.layers ?? [];
  if (!layers.some((l) => l.id === active.value)) {
    active.value = layers.find((l) => l.id === "clock")?.id ?? layers[0]?.id ?? "";
  }
}
function undo() {
  const prev = stack.value.pop();
  if (prev && draft.value) {
    Object.assign(draft.value, prev);
    syncActive();
    changed();
  }
}
async function loadBuilds() {
  if (!cloudBuildEnabled || unmounted) return;
  try {
    const result = await listBuilds(props.project.id, props.platform);
    if (unmounted) return;
    builds.value = result;
    scheduleBuildPoll();
  } catch {
    // Compiler endpoint may be unavailable in non-compiler environments.
  }
}
function scheduleBuildPoll() {
  clearTimeout(buildPollTimer);
  if (!cloudBuildEnabled || unmounted) return;
  if (builds.value.some((b) => b.state === "queued" || b.state === "running")) {
    buildPollTimer = window.setTimeout(async () => {
      if (unmounted) return;
      const prevIds = new Set(
        builds.value
          .filter((b) => b.state === "queued" || b.state === "running")
          .map((b) => b.id),
      );
      await loadBuilds();
      if (unmounted) return;
      const finishedRelease = builds.value.some(
        (b) => prevIds.has(b.id) && b.state === "done" && b.release,
      );
      if (finishedRelease) {
        emit("sync");
        await refresh().catch(() => {});
      }
    }, 3000);
  }
}
async function loadGarminDevices() {
  if (!garmin || unmounted) return;
  try {
    const res = await getCompilerDevices();
    if (!unmounted && res.garmin_devices) {
      garminDevices.value = res.garmin_devices;
      if (!res.garmin_devices[selectedGarminPrgDevice.value]) {
        const first = Object.keys(res.garmin_devices)[0];
        if (first) selectedGarminPrgDevice.value = first;
      }
    }
  } catch {
    // Compiler devices endpoint optional in minimal setups.
  }
}
async function triggerBuild(
  target_format: BuildTargetFormat,
  signing_mode: BuildSigningMode,
  register_release: boolean,
) {
  if (!head.value || building.value || unmounted) return;
  building.value = true;
  buildError.value = "";
  try {
    const version_name =
      buildVersion.value.trim() || `1.0.${head.value.seq}`;
    const created = await createBuild(props.project.id, {
      revision: head.value.id,
      target_format,
      signing_mode,
      ...(wearos
        ? { target_devices: ["wearos-round-450"] }
        : target_format === "garmin_prg"
          ? { target_devices: [selectedGarminPrgDevice.value] }
          : {}),
      version_name,
      version_code: head.value.seq,
      register_release,
    });
    if (unmounted) return;
    builds.value = [created, ...builds.value.filter((b) => b.id !== created.id)];
    scheduleBuildPoll();
  } catch (e) {
    if (!unmounted) buildError.value = (e as Error).message;
  } finally {
    building.value = false;
  }
}
async function run(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    await action();
  } catch (e) {
    error.value = (e as Error).message;
    if (e instanceof ApiError && e.status === 409) {
      choices.value = {};
      await refresh().catch(() => {});
    }
  } finally {
    busy.value = false;
  }
}
onMounted(async () => {
  await run(() => refresh(true));
  if (unmounted) return;
  syncActive();
  await Promise.all([loadBuilds(), loadGarminDevices()]);
});
onUnmounted(() => {
  unmounted = true;
  clearTimeout(buildPollTimer);
});
function value(e: Event) {
  return (e.target as HTMLInputElement).value;
}
function checked(e: Event) {
  return (e.target as HTMLInputElement).checked;
}
function move(id: string, p: number[]) {
  const item = draft.value?.cff.layers.find((l) => l.id === id);
  if (item && !item.locked && !restricted(item))
    edit(() => (item.anchor = p), true);
}
function update(key: keyof Layer, val: unknown) {
  const l = layer.value;
  if (!l) return;
  edit(() => {
    if (val === undefined) delete (l as unknown as Record<string, unknown>)[key];
    else Object.assign(l, { [key]: val });
  }, true);
}
function updateAod(
  key: "enabled" | "maxOnPixelRatio" | "dimColor" | "pixelShift",
  val: unknown,
) {
  if (!draft.value || apple) return;
  edit(() => {
    draft.value!.cff.aod ??= {
      enabled: true,
      maxOnPixelRatio: 0.1,
      dimColor: "#8A8A8A",
      pixelShift: true,
    };
    Object.assign(draft.value!.cff.aod, { [key]: val });
  }, true);
}
function removeLayer(id: string) {
  if (!draft.value) return;
  edit(() => {
    const remaining = draft.value!.cff.layers.filter((l) => l.id !== id);
    draft.value!.cff.layers = remaining;
    active.value =
      remaining.find((l) => l.id === "clock")?.id ?? remaining[0]?.id ?? "";
  });
}
function insert(asset: string) {
  if (draft.value!.cff.layers.length >= maxLayers.value) {
    error.value = `Maximum ${maxLayers.value} layers supported`;
    return;
  }
  const id = "img" + crypto.randomUUID().slice(0, 12);
  edit(() => {
    const layers = draft.value!.cff.layers;
    layers.splice(layers.filter((l) => l.type === "image").length, 0, {
      id,
      type: "image",
      asset,
      anchor: [0.5, 0.5],
      fit: "cover",
      crop: [0, 0, 1, 1],
      size: 1,
    });
    active.value = id;
  });
}
const usedAssetIds = computed(() => {
  const ids = new Set<string>();
  for (const l of draft.value?.cff.layers ?? []) {
    if (l.asset) ids.add(l.asset);
    for (const fid of l.frames ?? []) ids.add(fid);
  }
  return Array.from(ids);
});
function insertFromLibrary(asset: string) {
  if (!draft.value) return;
  if (draft.value.cff.layers.length >= maxLayers.value) {
    error.value = `Maximum ${maxLayers.value} layers supported`;
    return;
  }
  insert(asset);
  setTab("Design");
}
const remixableAssets = computed(() =>
  (data.value?.assets ?? []).filter(
    (a) => !(a.license?.remix === false && a.user !== props.user),
  ),
);
function addLayer(
  kind:
    | "time"
    | "date"
    | "hand"
    | "metric"
    | "arc"
    | "complication"
    | "animation",
) {
  if (!draft.value || !canAddRichLayers.value) return;
  if (draft.value.cff.layers.length >= maxLayers.value) {
    error.value = `Maximum ${maxLayers.value} layers supported`;
    return;
  }
  const availableAssets = remixableAssets.value;
  if (kind === "animation" && !availableAssets.length) {
    error.value =
      "Upload or generate at least 1 remixable artwork asset before adding an animation layer.";
    return;
  }
  const id = kind + "_" + crypto.randomUUID().slice(0, 8);
  const usedSlots = new Set(
    draft.value.cff.layers
      .filter((l) => l.type === "complication" && typeof l.slotId === "number")
      .map((l) => l.slotId!),
  );
  let nextSlotId = 0;
  while (usedSlots.has(nextSlotId) && nextSlotId < 8) nextSlotId++;
  const presets: Record<typeof kind, Layer> = {
    time: {
      id,
      type: "time",
      anchor: [0.5, 0.34],
      size: 0.17,
      color: "#FFFFFF",
      font: "round",
      format: "HH:mm",
      aodVisible: true,
      aodStyle: "outline",
    },
    date: {
      id,
      type: "date",
      anchor: [0.5, 0.53],
      size: 0.07,
      color: "#FFFFFF",
      font: "round",
      format: "dd",
      aodVisible: true,
    },
    hand: {
      id,
      type: "hand",
      anchor: [0.5, 0.5],
      unit: "hour",
      length: 0.28,
      width: 0.02,
      pivotRadius: 0.025,
      color: "#FFFFFF",
      aodVisible: true,
      aodStyle: "outline",
    },
    metric: {
      id,
      type: "metric",
      anchor: [0.5, 0.72],
      binding: "heart_rate",
      size: 0.06,
      color: "#FF6B6B",
      font: "round",
      template: "{value} BPM",
      fallback: "steps",
      aodVisible: false,
    },
    arc: {
      id,
      type: "arc",
      anchor: [0.5, 0.5],
      binding: "battery_pct",
      radius: 0.45,
      stroke: 0.025,
      startAngle: -135,
      sweepAngle: 270,
      color: "#4ADE80",
      trackColor: "#1F2937",
      aodVisible: false,
    },
    complication: {
      id,
      type: "complication",
      anchor: [0.5, 0.74],
      slotId: nextSlotId,
      slotType: "SHORT_TEXT",
      supportedTypes: ["SHORT_TEXT", "RANGED_VALUE"],
      defaultProvider: "STEP_COUNT",
      size: 0.18,
      color: "#FFFFFF",
      backgroundColor: "#1F2937",
      label: "STEP",
      aodVisible: true,
      aodStyle: "dim",
    },
    animation: {
      id,
      type: "animation",
      anchor: [0.5, 0.5],
      frames:
        availableAssets.length >= 2
          ? [availableAssets[0].id, availableAssets[1].id]
          : availableAssets.length === 1
            ? [availableAssets[0].id, availableAssets[0].id]
            : [],
      fps: 4,
      loop: true,
      size: 0.3,
      fit: "contain",
      aodVisible: false,
      aodStyle: "hide",
    },
  };
  edit(() => {
    draft.value!.cff.layers.push(presets[kind]);
    active.value = id;
  });
}
function upgradeToV2() {
  if (!draft.value || isV2.value) return;
  edit(() => {
    const cff = draft.value!.cff;
    cff.schemaVersion = 2;
    if (apple) {
      cff.aod = { enabled: false };
      for (const l of cff.layers) {
        delete l.aodVisible;
        delete l.aodStyle;
        delete l.aodColor;
      }
      return;
    }
    cff.aod = {
      enabled: true,
      maxOnPixelRatio: 0.1,
      dimColor: "#8A8A8A",
      pixelShift: true,
    };
    for (const l of cff.layers) {
      if (l.type === "image") {
        l.aodVisible ??= false;
        l.aodStyle ??= "hide";
      } else if (l.type === "time") {
        l.aodVisible ??= true;
        l.aodStyle ??= "outline";
      } else if (l.type === "date") {
        l.aodVisible ??= true;
        l.aodStyle ??= "keep";
      }
    }
  });
  notice.value = "Upgraded draft to CFF v2";
}
const expressionValidation = computed(() => {
  const expr = layer.value?.expression;
  if (!expr) return { valid: true };
  return validateExpression(expr);
});
function toggleSupportedType(st: ComplicationSupportedType, isChecked: boolean) {
  const l = layer.value;
  if (!l || l.type !== "complication") return;
  const current = [...(l.supportedTypes || [l.slotType || "SHORT_TEXT"])];
  if (isChecked) {
    if (!current.includes(st) && current.length < 5) {
      update("supportedTypes", [...current, st]);
    }
  } else if (current.length > 1) {
    update(
      "supportedTypes",
      current.filter((item) => item !== st),
    );
  }
}
function updateAnimationFrame(index: number, assetId: string) {
  const l = layer.value;
  if (!l || l.type !== "animation") return;
  const next = [...(l.frames || [])];
  next[index] = assetId;
  update("frames", next);
}
function addAnimationFrame() {
  const l = layer.value;
  const available = remixableAssets.value;
  if (!l || l.type !== "animation" || !available.length) return;
  const current = l.frames || [];
  if (current.length >= 8) return;
  const nextId = available[current.length % available.length].id;
  update("frames", [...current, nextId]);
}
function removeAnimationFrame(index: number) {
  const l = layer.value;
  if (!l || l.type !== "animation") return;
  const current = l.frames || [];
  if (current.length <= 2) return;
  update(
    "frames",
    current.filter((_, idx) => idx !== index),
  );
}
async function onMasterSynced(result: MasterSyncApplyResult) {
  if (result.draft) {
    draft.value = result.draft;
    cloud.value = clone(result.draft);
  }
  stack.value = [];
  deriveWarnings.value = result.warnings || [];
  await refresh();
  syncActive();
  emit("sync");
  notice.value = `Synced mainline v${result.revision.seq} (${result.changed_layers.length} changed, ${result.preserved_overrides.length} preserved)`;
}
function crop(index: number, num: number) {
  const c = [...layer.value!.crop!];
  c[index] = num;
  c[0] = Math.min(c[0], 1 - c[2]);
  c[1] = Math.min(c[1], 1 - c[3]);
  update("crop", c);
}
function shift(dir: number) {
  const layers = draft.value!.cff.layers,
    i = layers.findIndex((l) => l.id === active.value),
    j = i + dir;
  if (
    !layers[j] ||
    layers[j].locked ||
    (!isV2.value && layers[j].type !== "image") ||
    (apple && layers[j].id === "clock")
  )
    return;
  edit(() => {
    layers.splice(j, 0, ...layers.splice(i, 1));
  });
}
function restore(r: Version) {
  edit(() => {
    draft.value!.cff = clone(r.cff);
    draft.value!.base = r.id;
    draft.value!.source = null;
    syncActive();
  });
  setTab("Design");
}
function platformLabel(target?: string) {
  if (!target) return "Other";
  if (target.startsWith("apple")) return "Apple";
  if (target.startsWith("wearos")) return "Wear OS";
  if (target.startsWith("garmin")) return "Garmin";
  return "Huawei";
}
function sourcePlatformOf(target?: string): Platform | undefined {
  if (!target) return undefined;
  if (target.startsWith("apple")) return "apple";
  if (target.startsWith("wearos")) return "wearos";
  if (target.startsWith("garmin")) return "garmin";
  return "huawei";
}
async function deriveFromOther() {
  if (!garmin || !owner || !data.value?.other || data.value.head || !synced.value)
    return;
  const sourcePlatform = sourcePlatformOf(data.value.other.cff.target);
  const sourceLabel = platformLabel(data.value.other.cff.target);
  await run(async () => {
    const result = await deriveGarmin(props.project.id, sourcePlatform);
    draft.value = result.draft;
    cloud.value = clone(result.draft);
    stack.value = [];
    deriveWarnings.value = result.warnings || [];
    await refresh();
    syncActive();
    emit("sync");
    notice.value = deriveWarnings.value.length
      ? `Derived Garmin variant from ${sourceLabel} with ${deriveWarnings.value.length} warning(s)`
      : `Derived Garmin variant from ${sourceLabel}`;
  });
}
function layerIcon(type: Layer["type"]) {
  return {
    image: "▧",
    time: "◷",
    date: "▣",
    hand: "⌖",
    metric: "♡",
    arc: "◔",
    complication: "◈",
    animation: "▶",
  }[type];
}
function copyOther() {
  const other = data.value!.other!;
  if (other.cff.layers.some(restricted)) {
    error.value =
      "Background contains a non-remixable asset and cannot be reused across platforms";
    return;
  }
  const lost = other.cff.layers
    .filter((l) => l.type !== "image")
    .map(layerName);
  if (
    !confirm(
      `Reuse images and theme from ${platformLabel(other.cff.target)}. These fields will be reset for this platform: ${lost.join(", ")}`,
    )
  )
    return;
  edit(() => {
    const d = clone(data.value!.template);
    d.theme = other.cff.theme;
    const copiedImages = clone(
      other.cff.layers.filter((l) => l.type === "image"),
    ).map((img) => {
      if (d.schemaVersion === 1 || apple) {
        delete img.aodVisible;
        delete img.aodStyle;
        delete img.aodColor;
      }
      if (d.schemaVersion === 1) {
        img.fit = "cover";
      }
      return img;
    });
    const limit = d.schemaVersion === 2 ? 16 : 12;
    const room = Math.max(0, limit - d.layers.length);
    d.layers.unshift(...copiedImages.slice(0, room));
    draft.value!.cff = d;
    draft.value!.source = other.id;
    syncActive();
  });
}
function submit(asProposal: boolean) {
  const d = draft.value!;
  void run(async () => {
    const result = await api<{ draft: Draft; id: string }>(
      "drafts/" + d.id + (asProposal ? "/proposals" : "/revisions"),
      {
        note: note.value.trim() || (asProposal ? "Adjust layout" : "Save design"),
        minutes: minutes.value,
      },
      undefined,
      d.etag,
    );
    draft.value = result.draft;
    cloud.value = clone(result.draft);
    note.value = "";
    minutes.value = 0;
    stack.value = [];
    await refresh();
    syncActive();
    notice.value = asProposal
      ? "Proposal submitted; awaiting owner merge"
      : "Saved mainline version";
    if (asProposal) {
      selectVersion(
        data.value!.history.find(
          (r) =>
            r.id ===
            data.value!.proposals.find((p) => p.id === result.id)?.revision,
        )!,
      );
      setTab("Versions & Collaboration");
    }
  });
}
async function more(kind: "history" | "assets") {
  const d = data.value!;
  const path =
    "projects/" +
    props.project.id +
    "/studio/" +
    props.platform +
    "/" +
    kind +
    "?before=";
  if (kind === "history") {
    const page = await api<
      Pick<Studio, "history" | "proposals" | "next_history" | "head">
    >(path + d.next_history);
    if (page.head !== d.head) {
      await refresh();
      throw new Error("Mainline updated; please re-select a version");
    }
    d.history.push(...page.history);
    d.proposals.push(...page.proposals);
    d.next_history = page.next_history;
  } else {
    const page = await api<Pick<Studio, "assets" | "next_assets">>(
      path + d.next_assets,
    );
    d.assets.push(...page.assets);
    d.next_assets = page.next_assets;
  }
}
const thread = ref<Thread>({ comments: [], next_comments: null });
let request = 0;
async function comments(append = false) {
  const id = target.value?.id;
  const serial = ++request;
  if (!append) thread.value = { comments: [], next_comments: null };
  if (!id || tab.value !== "Versions & Collaboration") return;
  try {
    const page = await api<Thread>(
      "revisions/" +
        id +
        "/comments/page" +
        (append ? "?before=" + thread.value.next_comments : ""),
    );
    if (serial !== request) return;
    thread.value.comments.push(...page.comments);
    thread.value.next_comments = page.next_comments;
  } catch (e) {
    if (serial === request) error.value = (e as Error).message;
  }
}
watch([tab, target], () => comments());
function selectVersion(r: Version) {
  selected.value = r.id;
  choices.value = {};
  pin.value = [0.5, 0.5];
  attach.value = "$canvas";
}
async function decision(path: string, body = {}) {
  await run(async () => {
    const before = head.value;
    await api(path, body);
    if (path.includes("comments/") || path.endsWith("/comments")) {
      await comments();
      feedback.value = "";
      notice.value = "Done";
      return;
    }
    await refresh();
    if (before?.id !== head.value?.id && head.value) {
      if (
        synced.value &&
        draft.value?.base === before?.id &&
        JSON.stringify(draft.value?.cff) === JSON.stringify(before?.cff)
      ) {
        const d = draft.value!;
        d.cff = clone(head.value.cff);
        d.base = head.value.id;
        d.source = null;
        changed();
      }
      selectVersion(head.value);
    }
    feedback.value = "";
    notice.value = "Done";
  });
}
function issue(guest = false) {
  void run(async () => {
    const result = await api<{ token: string }>(
      "projects/" + props.project.id + "/invites",
      guest
        ? { revision: target.value!.id }
        : { recipient: recipient.value.trim() },
    );
    link.value =
      location.origin +
      "/#" +
      (guest ? "preview" : "invite") +
      "=" +
      result.token;
    await refresh();
  });
}
function collectPoint(p: number[], id: string) {
  pin.value = p;
  attach.value = id;
}
function diff(before?: Design, after?: Design) {
  if (!before || !after) return "";
  const names = new Set([...before.layers, ...after.layers].map((l) => l.id));
  const changed = [...names].filter(
    (k) =>
      JSON.stringify(before.layers.find((l) => l.id === k)) !==
      JSON.stringify(after.layers.find((l) => l.id === k)),
  );
  if (before.theme !== after.theme) changed.push("Theme");
  if (JSON.stringify(before.aod) !== JSON.stringify(after.aod))
    changed.push("AOD");
  if (
    before.layers.map((l) => l.id).join() !==
    after.layers.map((l) => l.id).join()
  )
    changed.push("Layer order");
  return changed.join(", ") || "No differences";
}
function triggerRefresh() {
  choices.value = {};
  emit("sync");
  return run(() => (data.value ? refresh() : refresh(true)));
}
defineExpose({ triggerRefresh });
</script>
<template>
  <section class="work">
    <p role="alert" v-if="error || problem || localIssue">
      {{ error || problem || localIssue }}
      <button v-if="problem && !conflict" @click="save">Resync</button>
    </p>
    <p role="status" class="notice" v-if="notice">{{ notice }}</p>
    <div v-if="deriveWarnings.length" class="notice" role="status">
      <div class="row">
        <strong>Derivation Warnings</strong>
        <button class="plain" @click="deriveWarnings = []">Dismiss</button>
      </div>
      <p v-for="(w, wi) in deriveWarnings" :key="'dw-' + wi">{{ w }}</p>
    </div>
    <template v-if="data && draft">
      <div class="panel" v-if="conflict && cloud">
        <h3>Edits detected in another window</h3>
        <p>Differences · {{ diff(cloud.cff, draft.cff) }}. Choose which draft to keep editing.</p>
        <div class="pair compare">
          <div>
            <Face :design="draft.cff" /><button @click="resolve(true); syncActive()">
              Save local draft to cloud
            </button>
          </div>
          <div>
            <Face :design="cloud.cff" /><button @click="resolve(false); syncActive()">
              Use cloud draft
            </button>
          </div>
        </div>
      </div>
      <div v-if="data.head !== draft.base && head" class="notice">
        Mainline updated; your local draft is preserved. Submit a proposal to compare.
        <button :disabled="!synced" @click="restore(head)">
          Continue from latest mainline
        </button>
      </div>
      <ChatStudio
        v-if="tab === 'Design' && studioMode === 'ai'"
        :project="project"
        :platform="platform"
        @open-classic="studioMode = 'classic'"
        @synced="
          refresh();
          emit('sync');
        "
      />
      <section v-show="tab === 'Design' && studioMode === 'classic'" class="board">
        <aside class="box">
          <button
            type="button"
            class="primary"
            style="width: 100%; margin-bottom: 10px"
            @click="studioMode = 'ai'"
          >
            ← 返回 AI-Native 对话工作室
          </button>
          <h3>Themes</h3>
          <div class="swatches">
            <button
              v-for="(name, k) in themes"
              :key="k"
              :title="name"
              :aria-label="name"
              :aria-pressed="draft.cff.theme === k"
              @click="edit(() => (draft!.cff.theme = k))"
            >
              <img :src="'/api/v1/themes/' + platform + '/' + k" alt="" />
            </button>
          </div>
          <button
            v-if="garmin && owner && !data.head && data.other"
            class="primary"
            :disabled="!synced || busy"
            @click="deriveFromOther"
          >
            Derive from {{ platformLabel(data.other.cff.target) }}
          </button>
          <button v-if="data.other" @click="copyOther">
            Reuse {{ platformLabel(data.other.cff.target) }} Background
          </button>
          <h3>Layers ({{ draft.cff.layers.length }} / {{ maxLayers }})</h3>
          <button
            v-if="!isV2"
            class="primary"
            :disabled="busy || conflict"
            @click="upgradeToV2"
          >
            Upgrade Draft to CFF v2
          </button>
          <div v-if="canAddRichLayers" class="chips">
            <button
              v-for="[kind, lbl] in [
                ['time', '+ Time'],
                ['date', '+ Date'],
                ['hand', '+ Hand'],
                ['metric', '+ Metric'],
                ['arc', '+ Arc'],
                ['complication', '+ Complication'],
                ['animation', '+ Animation'],
              ] as const"
              :key="kind"
              :disabled="draft.cff.layers.length >= maxLayers"
              @click="addLayer(kind)"
            >
              {{ lbl }}
            </button>
          </div>
          <button
            v-for="l in [...draft.cff.layers].reverse()"
            :key="l.id"
            class="layer"
            :aria-pressed="l.id === active"
            @click="active = l.id"
          >
            <span>{{ layerIcon(l.type) }} {{ layerName(l) }}</span>
            <small>{{ l.locked ? "Locked" : l.id.slice(0, 10) }}</small>
          </button>
          <template v-if="canEditAod && draft.cff.aod">
            <h3>AOD Policy</h3>
            <label class="check"
              ><input
                type="checkbox"
                :checked="draft.cff.aod.enabled"
                @change="updateAod('enabled', checked($event))"
              />AOD Enabled</label
            >
            <label
              >Max On-Pixel Ratio ·
              {{ Math.round((draft.cff.aod.maxOnPixelRatio ?? 0.1) * 100) }}%
              <input
                type="range"
                min="0.01"
                max="0.25"
                step="0.01"
                :value="draft.cff.aod.maxOnPixelRatio ?? 0.1"
                @input="updateAod('maxOnPixelRatio', Number(value($event)))"
            /></label>
            <div class="pair">
              <label
                >Dim Color<input
                  type="color"
                  :value="draft.cff.aod.dimColor || '#8A8A8A'"
                  @input="updateAod('dimColor', value($event))"
              /></label>
              <label class="check"
                ><input
                  type="checkbox"
                  :checked="draft.cff.aod.pixelShift ?? true"
                  @change="updateAod('pixelShift', checked($event))"
                />Pixel Shift</label
              >
            </div>
          </template>
          <Materials
            :project="project.id"
            :user="user"
            :data="data"
            @refresh="run(() => refresh())"
            @more="run(() => more('assets'))"
            @add="insert"
          />
        </aside>
        <section class="stage">
          <nav>
            <button @click="undo" :disabled="!stack.length || busy || conflict">
              ↶ Undo</button
            ><button @click="mask = !mask" :aria-pressed="mask">Mask</button
            ><button @click="dim = !dim" :aria-pressed="dim">Dim</button
            ><button v-if="!apple" @click="aod = !aod" :aria-pressed="aod">AOD</button>
          </nav>
          <div class="surface">
            <div
              class="device"
              :class="{ round: !apple, unmask: !mask }"
              :style="{ width: zoom * 0.75 + '%' }"
            >
              <Face
                :design="draft.cff"
                :clock="clock"
                :day="day"
                :selected="active"
                :dim="dim"
                :mask="mask"
                :aod="apple ? false : aod"
                editable
                @select="active = $event"
                @move="move"
              />
            </div>
          </div>
          <nav class="row">
            <select aria-label="Time preview" v-model="clock">
              <option>08:08</option>
              <option>11:11</option>
              <option>23:59</option>
              <option v-if="canAddRichLayers">08:08:35</option>
            </select>
            <input
              type="date"
              aria-label="Date preview"
              :value="day"
              @input="
                ($event.target as HTMLInputElement).value &&
                  (day = ($event.target as HTMLInputElement).value)
              "
            />
            <label class="check"
              ><input
                type="range"
                min="50"
                max="125"
                v-model.number="zoom"
                aria-label="Canvas zoom"
              />{{ zoom }}%</label
            >
          </nav>
          <small
            >{{
              apple
                ? "Apple Photos Base · System time read-only"
                : wearos
                  ? "Wear OS Round · 450 × 450"
                  : garmin
                    ? "Garmin Round · 454 × 454"
                    : "Huawei Round · 466 × 466"
            }}
            · {{ aod ? "AOD preview" : "Simulated preview" }}</small
          >
        </section>
        <aside class="box">
          <template v-if="layer">
            <div class="row">
              <h3>{{ layerName(layer) }} Properties</h3>
              <button
                :disabled="restricted(layer) || (apple && layer.id === 'clock')"
                @click="update('locked', !layer.locked)"
              >
                {{ layer.locked ? "Unlock" : "Lock" }}
              </button>
            </div>
            <div v-if="restricted(layer)">
              This asset does not allow remixing.<button
                @click="removeLayer(active)"
              >
                Remove Asset
              </button>
            </div>
            <fieldset :disabled="muted" class="props">
              <label v-for="(_, i) in layer.anchor" :key="i"
                >{{ i ? "Vertical" : "Horizontal" }} ·
                {{ Math.round(layer.anchor[i] * 100) }}%
                <input
                  type="range"
                  min="0"
                  max="1"
                  step=".005"
                  :value="layer.anchor[i]"
                  @input="
                    move(
                      layer!.id,
                      layer!.anchor.map((n, j) =>
                        i === j ? Number(value($event)) : n,
                      ),
                    )
                  "
              /></label>
              <button @click="move(layer!.id, [0.5, layer!.anchor[1]])">
                Center Horizontally
              </button>
              <label
                v-if="
                  layer.type === 'image' ||
                  layer.type === 'time' ||
                  layer.type === 'date' ||
                  layer.type === 'metric' ||
                  layer.type === 'complication' ||
                  layer.type === 'animation'
                "
                >Size<input
                  type="range"
                  :min="layer.type === 'complication' ? 0.05 : 0.03"
                  :max="
                    layer.type === 'image'
                      ? 2
                      : layer.type === 'animation'
                        ? 1.5
                        : layer.type === 'complication'
                          ? 0.45
                          : 0.4
                  "
                  step=".005"
                  :value="
                    layer.size ??
                    (layer.type === 'image'
                      ? 1
                      : layer.type === 'animation'
                        ? 0.3
                        : layer.type === 'complication'
                          ? 0.18
                          : layer.type === 'time'
                            ? 0.17
                            : 0.07)
                  "
                  @input="update('size', Number(value($event)))"
              /></label>
              <template v-if="layer.type === 'image'">
                <label v-if="isV2"
                  >Fit<select
                    :value="layer.fit || 'cover'"
                    @change="update('fit', value($event))"
                  >
                    <option value="cover">Cover</option>
                    <option value="contain">Contain</option>
                  </select></label
                >
                <label v-for="(n, i) in layer.crop" :key="i"
                  >{{ ["Left crop", "Top crop", "Crop width", "Crop height"][i] }} ·
                  {{ Math.round(n * 100) }}%<input
                    type="range"
                    :min="i < 2 ? 0 : 0.05"
                    max="1"
                    step=".01"
                    :value="n"
                    @input="crop(i, Number(value($event)))"
                /></label>
                <button @click="update('crop', [0, 0, 1, 1])">Reset Crop</button>
                <nav>
                  <button @click="shift(1)">Move Up</button
                  ><button @click="shift(-1)">Move Down</button
                  ><button @click="removeLayer(active)">Remove</button>
                </nav>
              </template>
              <template
                v-else-if="layer.type === 'time' || layer.type === 'date'"
              >
                <label v-if="isV2 && !apple"
                  >Format<select
                    :value="layer.format || (layer.type === 'time' ? 'HH:mm' : 'dd')"
                    @change="update('format', value($event))"
                  >
                    <template v-if="layer.type === 'time'">
                      <option value="HH:mm">24h (HH:mm)</option>
                      <option value="HH:mm:ss">24h + Sec (HH:mm:ss)</option>
                      <option value="hh:mm">12h (hh:mm)</option>
                    </template>
                    <template v-else>
                      <option value="dd">Day (dd)</option>
                      <option value="MM-dd">Month-Day (MM-dd)</option>
                      <option value="EEE dd">Weekday + Day (EEE dd)</option>
                      <option value="yyyy-MM-dd">Full Date (yyyy-MM-dd)</option>
                    </template>
                  </select></label
                >
                <div class="pair">
                  <label
                    >Color<input
                      type="color"
                      :value="layer.color || '#FFFFFF'"
                      @input="update('color', value($event))"
                  /></label>
                  <label
                    >Digit Style<select
                      :value="layer.font || 'round'"
                      @change="update('font', value($event))"
                    >
                      <option value="round">Rounded</option>
                      <option value="square">Square</option>
                    </select></label
                  >
                </div>
              </template>
              <template v-else-if="layer.type === 'hand'">
                <div class="pair">
                  <label
                    >Unit<select
                      :value="layer.unit || 'hour'"
                      @change="update('unit', value($event))"
                    >
                      <option value="hour">Hour</option>
                      <option value="minute">Minute</option>
                      <option value="second">Second</option>
                    </select></label
                  >
                  <label
                    >Color<input
                      type="color"
                      :value="layer.color || '#FFFFFF'"
                      @input="update('color', value($event))"
                  /></label>
                </div>
                <label
                  >Length · {{ Math.round((layer.length ?? 0.3) * 100) }}%
                  <input
                    type="range"
                    min="0.05"
                    max="0.5"
                    step="0.005"
                    :value="layer.length ?? 0.3"
                    @input="update('length', Number(value($event)))"
                /></label>
                <label
                  >Width · {{ ((layer.width ?? 0.02) * 100).toFixed(1) }}%
                  <input
                    type="range"
                    min="0.005"
                    max="0.1"
                    step="0.002"
                    :value="layer.width ?? 0.02"
                    @input="update('width', Number(value($event)))"
                /></label>
                <label
                  >Pivot Radius ·
                  {{ ((layer.pivotRadius ?? 0) * 100).toFixed(1) }}%
                  <input
                    type="range"
                    min="0"
                    max="0.08"
                    step="0.002"
                    :value="layer.pivotRadius ?? 0"
                    @input="update('pivotRadius', Number(value($event)))"
                /></label>
              </template>
              <template v-else-if="layer.type === 'metric'">
                <label
                  >Binding<select
                    :value="layer.binding || 'battery_pct'"
                    @change="
                      update('binding', value($event) as MetricBinding)
                    "
                  >
                    <option value="battery_pct">Battery %</option>
                    <option value="steps">Steps</option>
                    <option value="heart_rate">Heart Rate</option>
                    <option value="calories">Calories</option>
                    <option value="weather_temp">Weather Temp</option>
                    <option value="body_battery">Body Battery</option>
                  </select></label
                >
                <label
                  >Template<input
                    maxlength="32"
                    placeholder="{value}"
                    :value="layer.template ?? ''"
                    @input="
                      update('template', value($event) || undefined)
                    "
                /></label>
                <label
                  >Fallback<select
                    :value="layer.fallback || 'none'"
                    @change="
                      update('fallback', value($event) as FallbackBinding)
                    "
                  >
                    <option value="none">None</option>
                    <option value="battery_pct">Battery %</option>
                    <option value="steps">Steps</option>
                    <option value="heart_rate">Heart Rate</option>
                    <option value="calories">Calories</option>
                  </select></label
                >
                <label
                  >Expression (optional)<input
                    maxlength="64"
                    placeholder="e.g. clamp(steps / 100, 0, 100)"
                    :value="layer.expression ?? ''"
                    @input="
                      update('expression', value($event) || undefined)
                    "
                /></label>
                <small
                  v-if="layer.expression && !expressionValidation.valid"
                  role="alert"
                  >{{ expressionValidation.error }}</small
                >
                <div class="pair">
                  <label
                    >Color<input
                      type="color"
                      :value="layer.color || '#FFFFFF'"
                      @input="update('color', value($event))"
                  /></label>
                  <label
                    >Digit Style<select
                      :value="layer.font || 'round'"
                      @change="update('font', value($event))"
                    >
                      <option value="round">Rounded</option>
                      <option value="square">Square</option>
                    </select></label
                  >
                </div>
              </template>
              <template v-else-if="layer.type === 'complication'">
                <div class="pair">
                  <label
                    >Slot ID (0–8)<input
                      type="number"
                      min="0"
                      max="8"
                      step="1"
                      :value="layer.slotId ?? 0"
                      @input="
                        update(
                          'slotId',
                          Math.max(0, Math.min(8, Math.round(Number(value($event)) || 0))),
                        )
                      "
                  /></label>
                  <label
                    >Slot Type<select
                      :value="layer.slotType || 'SHORT_TEXT'"
                      @change="
                        update('slotType', value($event) as ComplicationSlotType)
                      "
                    >
                      <option value="SHORT_TEXT">Short Text</option>
                      <option value="LONG_TEXT">Long Text</option>
                      <option value="RANGED_VALUE">Ranged Value</option>
                      <option value="SMALL_IMAGE">Small Image</option>
                      <option value="MONOCHROMATIC_IMAGE">Mono Image</option>
                    </select></label
                  >
                </div>
                <label
                  >Default Provider<select
                    :value="layer.defaultProvider || 'STEP_COUNT'"
                    @change="
                      update(
                        'defaultProvider',
                        value($event) as ComplicationProvider,
                      )
                    "
                  >
                    <option value="STEP_COUNT">Step Count</option>
                    <option value="BATTERY">Watch Battery</option>
                    <option value="HEART_RATE">Heart Rate</option>
                    <option value="DATE">Date</option>
                    <option value="NEXT_EVENT">Next Event</option>
                    <option value="WEATHER">Weather</option>
                    <option value="EMPTY">Empty</option>
                  </select></label
                >
                <div class="supported-types">
                  <small>Supported Types (1–5)</small>
                  <div class="chips">
                    <label
                      v-for="st in [
                        'SHORT_TEXT',
                        'LONG_TEXT',
                        'RANGED_VALUE',
                        'SMALL_IMAGE',
                        'MONOCHROMATIC_IMAGE',
                        'EMPTY',
                      ] as const"
                      :key="st"
                      class="check"
                    >
                      <input
                        type="checkbox"
                        :checked="(layer.supportedTypes || []).includes(st)"
                        :disabled="
                          ((layer.supportedTypes || []).includes(st) &&
                            (layer.supportedTypes || []).length <= 1) ||
                          (!(layer.supportedTypes || []).includes(st) &&
                            (layer.supportedTypes || []).length >= 5)
                        "
                        @change="toggleSupportedType(st, checked($event))"
                      />
                      {{ st }}
                    </label>
                  </div>
                </div>
                <label
                  >Preview Label<input
                    maxlength="24"
                    placeholder="Optional label"
                    :value="layer.label ?? ''"
                    @input="update('label', value($event) || undefined)"
                /></label>
                <div class="pair">
                  <label
                    >Color<input
                      type="color"
                      :value="layer.color || '#FFFFFF'"
                      @input="update('color', value($event))"
                  /></label>
                  <label
                    >Background<input
                      type="color"
                      :value="layer.backgroundColor || '#1F2937'"
                      @input="update('backgroundColor', value($event))"
                  /></label>
                </div>
              </template>
              <template v-else-if="layer.type === 'animation'">
                <div class="pair">
                  <label
                    >FPS · {{ layer.fps ?? 4 }}
                    <input
                      type="range"
                      min="1"
                      max="12"
                      step="1"
                      :value="layer.fps ?? 4"
                      @input="update('fps', Number(value($event)))"
                  /></label>
                  <label
                    >Fit<select
                      :value="layer.fit || 'contain'"
                      @change="update('fit', value($event))"
                    >
                      <option value="contain">Contain</option>
                      <option value="cover">Cover</option>
                    </select></label
                  >
                </div>
                <label class="check"
                  ><input
                    type="checkbox"
                    :checked="layer.loop ?? true"
                    @change="update('loop', checked($event))"
                  />Loop Animation</label
                >
                <div class="frames-list">
                  <div class="row">
                    <small>Frames ({{ (layer.frames || []).length }} / 8)</small>
                    <button
                      type="button"
                      :disabled="
                        (layer.frames || []).length >= 8 || !remixableAssets.length
                      "
                      @click="addAnimationFrame"
                    >
                      + Frame
                    </button>
                  </div>
                  <div
                    v-for="(fid, fIdx) in layer.frames || []"
                    :key="'frame-' + fIdx"
                    class="row"
                  >
                    <select
                      :value="fid"
                      @change="updateAnimationFrame(fIdx, value($event))"
                    >
                      <option
                        v-for="a in data.assets"
                        :key="a.id"
                        :value="a.id"
                        :disabled="a.license?.remix === false && a.user !== user"
                      >
                        {{ a.author }} · {{ a.id.slice(0, 8)
                        }}{{
                          a.license?.remix === false && a.user !== user
                            ? " (No remix)"
                            : ""
                        }}
                      </option>
                    </select>
                    <button
                      type="button"
                      :disabled="(layer.frames || []).length <= 2"
                      @click="removeAnimationFrame(fIdx)"
                    >
                      ✕
                    </button>
                  </div>
                </div>
              </template>
              <template v-else-if="layer.type === 'arc'">
                <label
                  >Binding<select
                    :value="layer.binding || 'battery_pct'"
                    @change="
                      update('binding', value($event) as MetricBinding)
                    "
                  >
                    <option value="battery_pct">Battery %</option>
                    <option value="steps">Steps</option>
                    <option value="heart_rate">Heart Rate</option>
                    <option value="calories">Calories</option>
                  </select></label
                >
                <label
                  >Radius · {{ Math.round((layer.radius ?? 0.45) * 100) }}%
                  <input
                    type="range"
                    min="0.05"
                    max="0.5"
                    step="0.005"
                    :value="layer.radius ?? 0.45"
                    @input="update('radius', Number(value($event)))"
                /></label>
                <label
                  >Stroke · {{ ((layer.stroke ?? 0.025) * 100).toFixed(1) }}%
                  <input
                    type="range"
                    min="0.005"
                    max="0.1"
                    step="0.002"
                    :value="layer.stroke ?? 0.025"
                    @input="update('stroke', Number(value($event)))"
                /></label>
                <div class="pair">
                  <label
                    >Start Angle<input
                      type="number"
                      min="-360"
                      max="360"
                      :value="layer.startAngle ?? -135"
                      @input="
                        update(
                          'startAngle',
                          Math.max(-360, Math.min(360, Number(value($event)) || 0)),
                        )
                      "
                  /></label>
                  <label
                    >Sweep Angle<input
                      type="number"
                      min="-360"
                      max="360"
                      :value="layer.sweepAngle ?? 270"
                      @input="
                        update(
                          'sweepAngle',
                          Math.max(-360, Math.min(360, Number(value($event)) || 0)),
                        )
                      "
                  /></label>
                </div>
                <div class="pair">
                  <label
                    >Goal<input
                      type="number"
                      min="1"
                      placeholder="Auto"
                      :value="layer.goal ?? ''"
                      @input="
                        update(
                          'goal',
                          Number(value($event)) >= 1
                            ? Number(value($event))
                            : undefined,
                        )
                      "
                  /></label>
                  <label
                    >Fallback<select
                      :value="layer.fallback || 'none'"
                      @change="
                        update('fallback', value($event) as FallbackBinding)
                      "
                    >
                      <option value="none">None</option>
                      <option value="battery_pct">Battery %</option>
                      <option value="steps">Steps</option>
                      <option value="heart_rate">Heart Rate</option>
                      <option value="calories">Calories</option>
                    </select></label
                  >
                </div>
                <div class="pair">
                  <label
                    >Color<input
                      type="color"
                      :value="layer.color || '#4ADE80'"
                      @input="update('color', value($event))"
                  /></label>
                  <label
                    >Track Color<input
                      type="color"
                      :value="layer.trackColor || '#1F2937'"
                      @input="update('trackColor', value($event))"
                  /></label>
                </div>
                <label
                  >Expression (optional)<input
                    maxlength="64"
                    placeholder="e.g. min(steps, 10000)"
                    :value="layer.expression ?? ''"
                    @input="
                      update('expression', value($event) || undefined)
                    "
                /></label>
                <small
                  v-if="layer.expression && !expressionValidation.valid"
                  role="alert"
                  >{{ expressionValidation.error }}</small
                >
              </template>
              <template v-if="canEditAod">
                <div class="pair">
                  <label class="check"
                    ><input
                      type="checkbox"
                      :checked="!!layer.aodVisible"
                      @change="update('aodVisible', checked($event))"
                    />Visible in AOD</label
                  >
                  <label
                    >AOD Style<select
                      :value="layer.aodStyle || 'keep'"
                      @change="update('aodStyle', value($event) as AodStyle)"
                    >
                      <option value="keep">Keep</option>
                      <option value="dim">Dim</option>
                      <option value="outline">Outline</option>
                      <option value="hide">Hide</option>
                    </select></label
                  >
                </div>
                <div class="pair">
                  <label class="check"
                    ><input
                      type="checkbox"
                      :checked="!!layer.aodColor"
                      @change="
                        update(
                          'aodColor',
                          checked($event)
                            ? draft!.cff.aod?.dimColor || '#8A8A8A'
                            : undefined,
                        )
                      "
                    />Custom AOD Color</label
                  >
                  <label v-if="layer.aodColor"
                    >AOD Color<input
                      type="color"
                      :value="layer.aodColor"
                      @input="update('aodColor', value($event))"
                  /></label>
                </div>
              </template>
              <nav
                v-if="
                  canAddRichLayers &&
                  layer.type !== 'image' &&
                  !(apple && layer.id === 'clock')
                "
              >
                <button @click="shift(1)">Move Up</button
                ><button @click="shift(-1)">Move Down</button
                ><button @click="removeLayer(active)">Remove</button>
              </nav>
            </fieldset>
          </template>
          <h3>Commit Version</h3>
          <label
            >Change Note<input
              maxlength="300"
              placeholder="e.g. Adjusted clock position"
              v-model="note"
          /></label>
          <label
            >Adaptation Time (minutes)<input
              type="number"
              min="0"
              v-model.number="minutes"
          /></label>
          <button
            v-if="owner"
            class="primary"
            :disabled="!synced || busy || data.head !== draft.base"
            @click="submit(false)"
          >
            Save Mainline Version
          </button>
          <button v-if="head" :disabled="!synced || busy" @click="submit(true)">
            Submit Proposal
          </button>
          <a
            v-if="closedOs && owner && head"
            class="export-link"
            :href="exportRevisionUrl(head.id)"
            >Export Production Project (.zip) ↓</a
          >
          <template v-if="wearos || garmin">
            <h3>
              {{ garmin ? "Garmin Connect IQ Cloud Build" : "Wear OS Cloud Build" }}
            </h3>
            <p v-if="buildError" role="alert">{{ buildError }}</p>
            <small v-if="!head"
              >Save a mainline version first to trigger a
              {{ garmin ? "Garmin" : "Wear OS" }} build.</small
            >
            <template v-else>
              <label
                >Build Version<input
                  v-model="buildVersion"
                  maxlength="40"
                  :placeholder="'1.0.' + head.seq"
              /></label>
              <template v-if="wearos">
                <button
                  :disabled="!synced || busy || building"
                  @click="triggerBuild('wearos_wff_apk', 'debug', false)"
                >
                  {{ building ? "Queueing…" : "Build Debug .apk" }}
                </button>
                <template v-if="owner">
                  <button
                    class="primary"
                    :disabled="!synced || busy || building"
                    @click="triggerBuild('wearos_wff_aab', 'platform_store', true)"
                  >
                    Build Signed .aab (Store)
                  </button>
                  <button
                    :disabled="!synced || busy || building"
                    @click="triggerBuild('wearos_wff_apk', 'platform_push', true)"
                  >
                    Build Signed .apk (Push)
                  </button>
                </template>
              </template>
              <template v-else>
                <label v-if="Object.keys(garminDevices).length"
                  >Debug .prg Target Device<select v-model="selectedGarminPrgDevice">
                    <option
                      v-for="(dev, devId) in garminDevices"
                      :key="devId"
                      :value="devId"
                    >
                      {{ dev.name }} ({{ dev.bucket
                      }}{{ dev.screen_type === "mip" ? ", MIP" : "" }})
                    </option>
                  </select></label
                >
                <button
                  :disabled="!synced || busy || building"
                  @click="triggerBuild('garmin_prg', 'debug', false)"
                >
                  {{ building ? "Queueing…" : "Build Debug .prg" }}
                </button>
                <button
                  :disabled="!synced || busy || building"
                  @click="triggerBuild('garmin_iq', 'debug', false)"
                >
                  Build Debug .iq
                </button>
                <button
                  v-if="owner"
                  class="primary"
                  :disabled="!synced || busy || building"
                  @click="triggerBuild('garmin_iq', 'platform_store', true)"
                >
                  Build Signed .iq (Store)
                </button>
              </template>
            </template>
            <div v-for="b in builds" :key="b.id" class="build-card">
              <div class="row">
                <strong>{{ b.version_name || "Build" }} · {{ b.state }}</strong>
                <small>{{ b.signing_mode }} · {{ b.target_format }}</small>
              </div>
              <small v-if="b.compiler_version"
                >Compiler {{ b.compiler_version }}</small
              >
              <small
                v-if="typeof b.diagnostics?.aod_on_pixel_ratio === 'number'"
                >AOD On-Pixel Ratio ·
                {{ (b.diagnostics.aod_on_pixel_ratio * 100).toFixed(1) }}%</small
              >
              <details
                v-if="
                  b.diagnostics?.devices &&
                  Object.keys(b.diagnostics.devices).length
                "
                open
              >
                <summary>Per-Device Memory Estimates</summary>
                <small
                  v-for="(dev, devId) in b.diagnostics.devices"
                  :key="devId"
                >
                  {{ devId }} · {{ dev.bucket
                  }}{{ dev.screen_type ? " · " + dev.screen_type.toUpperCase() : ""
                  }}{{
                    dev.palette_colors ? ` (${dev.palette_colors}c)` : ""
                  }}{{ dev.low_memory_mode ? " [Low-Mem]" : "" }} ·
                  {{ Math.round(dev.estimated_bytes / 1024) }} /
                  {{ Math.round(dev.limit_bytes / 1024) }} KB ({{
                    (dev.ratio * 100).toFixed(1)
                  }}%, {{ dev.status }})
                </small>
              </details>
              <p
                v-if="b.diagnostics?.error"
                role="alert"
              >
                {{ b.diagnostics.error }}
              </p>
              <p
                v-for="(w, wi) in b.diagnostics?.warnings || []"
                :key="'w-' + wi"
              >
                Warning: {{ w }}
              </p>
              <p
                v-for="(err, ei) in [
                  ...(b.diagnostics?.errors || []),
                  ...(b.diagnostics?.validator_errors || []),
                  ...(b.diagnostics?.license_errors || []),
                  ...(b.diagnostics?.release_error
                    ? [b.diagnostics.release_error]
                    : []),
                ]"
                :key="'e-' + ei"
                role="alert"
              >
                {{ err }}
              </p>
              <a
                v-if="b.artifact && (b.signing_mode === 'debug' || owner)"
                :href="buildDownloadUrl(b.id)"
                >Download
                {{
                  b.target_format === "wearos_wff_aab"
                    ? ".aab"
                    : b.target_format === "garmin_iq"
                      ? ".iq"
                      : b.target_format === "garmin_prg"
                        ? ".prg"
                        : ".apk"
                }}</a
              >
              <details v-if="b.validation_token">
                <summary>Validation Token</summary>
                <code>{{ b.validation_token }}</code>
              </details>
            </div>
          </template>
        </aside>
      </section>
      <AssetsLibrary
        v-if="tab === 'Assets'"
        :data="data"
        :project="project.id"
        :project-name="project.name"
        :user="user"
        :owner="owner"
        :used-asset-ids="usedAssetIds"
        :can-insert="draft.cff.layers.length < maxLayers && !busy && !conflict"
        @insert="insertFromLibrary"
        @refresh="run(() => refresh())"
        @more="run(() => more('assets'))"
      />
      <MultiPreview
        v-if="tab === 'Multi-OS Preview'"
        :design="draft.cff"
        v-model:clock="clock"
        v-model:day="day"
        v-model:aod="aod"
        v-model:dim="dim"
        :mask="mask"
      />
      <MasterSync
        v-if="tab === 'Master Sync'"
        :project-id="project.id"
        :platform="platform"
        :sources="data.sources"
        :owner="owner"
        :synced="synced"
        :current-head-id="data.head"
        @synced="onMasterSynced"
      />
      <section v-if="tab === 'Versions & Collaboration'" class="collab">
        <aside class="box">
          <h3>Version History</h3>
          <button
            v-for="r in data.history"
            :key="r.id"
            class="version"
            :aria-pressed="target?.id === r.id"
            @click="selectVersion(r)"
          >
            <Face :design="r.cff" />
            <div>
              v{{ r.seq }} · {{ r.main ? "Mainline" : "Proposal"
              }}<small>{{ r.author }} · {{ r.minutes }} min</small>
            </div>
          </button>
          <button
            v-if="data.next_history"
            :disabled="busy"
            @click="run(() => more('history'))"
          >
            Older versions
          </button>
          <small>{{ data.count }} versions · {{ data.minutes }} min total</small>
          <h3>Project Members</h3>
          <p v-for="m in data.members" :key="m.id">
            {{ m.name }} · {{ m.role === "owner" ? "Owner" : "Collaborator" }}
          </p>
          <template v-if="owner && head">
            <label
              >Collaborator Coowatch ID<input
                v-model="recipient"
                placeholder="Ask them to copy from Account page"
            /></label>
            <button :disabled="!recipient || busy" @click="issue()">
              Generate Invite Link
            </button>
            <button v-if="target?.main" @click="issue(true)">
              Read-only Preview Link · v{{ target.seq }}
            </button>
            <label v-if="link"
              >Valid for 7 days; copy to share<input
                readonly
                :value="link"
                @focus="($event.target as HTMLInputElement).select()"
            /></label>
            <div
              v-for="l in data.links.filter((x) => x.active)"
              :key="l.id"
              class="row"
            >
              <small>{{ l.name }} · {{ l.expires.slice(0, 10) }}</small
              ><button
                @click="
                  link = '';
                  decision('invites/' + l.id + '/revoke');
                "
              >
                Revoke
              </button>
            </div>
          </template>
        </aside>
        <article class="box" v-if="target && head">
          <h3>v{{ target.seq }} · {{ target.note }}</h3>
          <div class="compare pair" :class="{ trio: base && !target.main }">
            <div>
              <Face :design="head.cff" /><small>Current Mainline v{{ head.seq }}</small>
            </div>
            <div>
              <Face
                :design="target.cff"
                :pin="pin"
                @point="collectPoint"
              /><small>Selected v{{ target.seq }} · Click to pin</small>
            </div>
            <div v-if="base && !target.main">
              <Face :design="base.cff" /><small>Base v{{ base.seq }}</small>
            </div>
          </div>
          <p>Diff vs. mainline · {{ diff(head.cff, target.cff) }}</p>
          <div v-if="proposal">
            <p>
              {{
                proposal.state === "open"
                  ? "Awaiting merge"
                  : proposal.state === "merged"
                    ? "Merged"
                    : "Rejected"
              }}
            </p>
            <template v-if="owner && proposal.state === 'open'">
              <label v-for="key in proposal.conflicts" :key="key"
                >Conflict · {{ key
                }}<select v-model="choices[key]">
                  <option value="main">Keep mainline</option>
                  <option value="proposal">Use proposal</option>
                </select></label
              >
              <nav>
                <button
                  class="primary"
                  :disabled="
                    busy ||
                    !synced ||
                    proposal.conflicts.some((k) => !choices[k])
                  "
                  @click="
                    decision('proposals/' + proposal.id + '/merge', {
                      expected_head: data.head,
                      choices,
                    })
                  "
                >
                  Merge Proposal</button
                ><button
                  :disabled="busy"
                  @click="decision('proposals/' + proposal.id + '/reject')"
                >
                  Reject
                </button>
              </nav>
            </template>
          </div>
          <nav v-else>
            <button @click="restore(target)" :disabled="!synced">
              Edit from This Version
            </button>
            <button
              v-if="owner && head.id !== target.id"
              :disabled="busy || !synced"
              @click="
                decision('revisions/' + target.id + '/rollback', {
                  expected_head: head.id,
                })
              "
            >
              Roll Back &amp; Create Version
            </button>
            <a v-if="owner" :href="exportRevisionUrl(target.id)"
              >{{
                closedOs
                  ? "Export Production Project (.zip) ↓"
                  : "Export Production Assets ↓"
              }}</a
            >
          </nav>
          <h3>Comments · {{ attach }}</h3>
          <textarea
            v-model="feedback"
            placeholder="Click a spot on the right dial to leave a comment"
            maxlength="1000"
          ></textarea>
          <nav>
            <label class="check"
              ><input type="checkbox" v-model="blocking" />Blocking</label
            ><button
              :disabled="!feedback.trim() || busy"
              @click="
                decision('revisions/' + target.id + '/comments', {
                  layer: attach,
                  position: pin,
                  body: feedback,
                  blocking,
                })
              "
            >
              Add Comment
            </button>
          </nav>
          <div v-for="c in thread.comments" :key="c.id" class="remark">
            <button
              @click="
                pin = c.position;
                attach = c.layer;
              "
            >
              {{ c.author }} · {{ c.layer }}
              {{ c.resolved ? "Resolved" : c.blocking ? "Blocking" : "" }}
            </button>
            <p>{{ c.body }}</p>
            <button
              v-if="!c.resolved && (owner || user === c.user)"
              @click="decision('comments/' + c.id + '/resolve')"
            >
              Mark Resolved
            </button>
          </div>
          <button v-if="thread.next_comments" @click="comments(true)">
            Older comments
          </button>
        </article>
        <p v-else>Save a mainline version first before inviting collaborators.</p>
      </section>
      <Signing
        v-if="tab === 'Preflight & Sign-off'"
        :key="[data.head, release?.id, release?.tests.at(-1)?.id].join()"
        :data="data"
        :user="user"
        :owner="owner"
        :release="release"
        :head="head"
        :synced="synced"
        @packages="emit('packages')"
        @refresh="run(() => refresh())"
      />
    </template>
  </section>
</template>
