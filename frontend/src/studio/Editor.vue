<script setup lang="ts">
import { ref, computed, onMounted, watch } from "vue";
import {
  api,
  ApiError,
  type Project,
  type Platform,
  type Release,
} from "../api";
import {
  type Draft,
  type Studio,
  type Thread,
  type Design,
  type Version,
  type Layer,
  clone,
  themes,
  layerName,
} from "./types";
import { useDraft } from "./drafts";
import Face from "./Face.vue";
import Materials from "./Materials.vue";
import Signing from "./Signing.vue";
const props = defineProps<{
  user: string;
  project: Project;
  platform: Platform;
  release?: Release;
}>();
const emit = defineEmits<{ packages: []; sync: [] }>();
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
const tab = ref("Design"),
  error = ref(""),
  notice = ref(""),
  busy = ref(false);
const owner = props.project.role === "owner",
  apple = props.platform === "apple";
const active = ref("clock"),
  clock = ref("08:08"),
  day = ref("28"),
  dim = ref(false),
  mask = ref(true),
  zoom = ref(100);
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
const target = computed(
  () => data.value?.history.find((r) => r.id === selected.value) ?? head.value,
);
const proposal = computed(() =>
  data.value?.proposals.find((p) => p.revision === target.value?.id),
);
const base = computed(() => proposal.value?.base);
function restricted(l?: Layer) {
  return !!(
    l?.asset &&
    (data.value?.restricted.includes(l.asset) ||
      data.value?.assets.some(
        (a) => a.id === l.asset && a.license?.remix === false,
      ))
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
function undo() {
  const prev = stack.value.pop();
  if (prev && draft.value) {
    Object.assign(draft.value, prev);
    changed();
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
onMounted(() => run(() => refresh(true)));
function value(e: Event) {
  return (e.target as HTMLInputElement).value;
}
function move(id: string, p: number[]) {
  const item = draft.value?.cff.layers.find((l) => l.id === id);
  if (item && !item.locked && !restricted(item))
    edit(() => (item.anchor = p), true);
}
function update(key: keyof Layer, val: unknown) {
  const l = layer.value;
  if (l) edit(() => Object.assign(l, { [key]: val }), true);
}
function insert(asset: string) {
  if (draft.value!.cff.layers.length >= 12) {
    error.value = "Maximum 12 layers supported";
    return;
  }
  const id = "img" + crypto.randomUUID();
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
  if (!layers[j] || layers[j].locked || layers[j].type !== "image") return;
  edit(() => {
    layers.splice(j, 0, ...layers.splice(i, 1));
  });
}
function restore(r: Version) {
  edit(() => {
    draft.value!.cff = clone(r.cff);
    draft.value!.base = r.id;
    draft.value!.source = null;
  });
  tab.value = "Design";
}
function copyOther() {
  const other = data.value!.other!;
  if (other.cff.layers.some(restricted)) {
    error.value = "Background contains a non-remixable asset and cannot be reused across platforms";
    return;
  }
  const lost = other.cff.layers
    .filter((l) => l.type !== "image")
    .map(layerName);
  if (
    !confirm(
      "Reuse images and theme from the other platform. These fields will be reset for this platform: " + lost.join(", "),
    )
  )
    return;
  edit(() => {
    const d = clone(data.value!.template);
    d.theme = other.cff.theme;
    d.layers.unshift(
      ...clone(other.cff.layers.filter((l) => l.type === "image")),
    );
    draft.value!.cff = d;
    draft.value!.source = other.id;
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
      tab.value = "Versions & Collaboration";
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
  if (
    before.layers.map((l) => l.id).join() !==
    after.layers.map((l) => l.id).join()
  )
    changed.push("Layer order");
  return changed.join(", ") || "No differences";
}
</script>
<template>
  <section class="work">
    <div class="row toolbar">
      <nav>
        <button
          v-for="t in ['Design', 'Versions & Collaboration', 'Preflight & Sign-off']"
          :key="t"
          :aria-pressed="tab === t"
          @click="tab = t"
        >
          {{ t }}</button><button @click="emit('packages')">Packages &amp; Tests</button>
      </nav>
      <div class="row">
        <small
          >{{ head ? "Mainline v" + head.seq : "No mainline yet" }} · {{ label }}</small
        ><button
          @click="
            choices = {};
            emit('sync');
            run(() => (data ? refresh() : refresh(true)));
          "
          :disabled="busy"
        >
          Refresh
        </button>
      </div>
    </div>
    <p role="alert" v-if="error || problem || localIssue">
      {{ error || problem || localIssue }}
      <button v-if="problem && !conflict" @click="save">Resync</button>
    </p>
    <p role="status" class="notice" v-if="notice">{{ notice }}</p>
    <template v-if="data && draft">
      <div class="panel" v-if="conflict && cloud">
        <h3>Edits detected in another window</h3>
        <p>Differences · {{ diff(cloud.cff, draft.cff) }}. Choose which draft to keep editing.</p>
        <div class="pair compare">
          <div>
            <Face :design="draft.cff" /><button @click="resolve(true)">
              Save local draft to cloud
            </button>
          </div>
          <div>
            <Face :design="cloud.cff" /><button @click="resolve(false)">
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
      <section v-show="tab === 'Design'" class="board">
        <aside class="box">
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
          <button v-if="data.other" @click="copyOther">
            Reuse {{ apple ? "Huawei" : "Apple" }} Background
          </button>
          <h3>Layers</h3>
          <button
            v-for="l in [...draft.cff.layers].reverse()"
            :key="l.id"
            class="layer"
            :aria-pressed="l.id === active"
            @click="active = l.id"
          >
            <span
              >{{
                l.type === "image" ? "▧" : l.type === "time" ? "◷" : "▣"
              }} {{ layerName(l) }}</span
            ><small>{{ l.locked ? "Locked" : l.id.slice(0, 7) }}</small>
          </button>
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
            ><button @click="dim = !dim" :aria-pressed="dim">Dim</button>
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
            </select>
            <select aria-label="Date preview" v-model="day">
              <option>28</option>
              <option>31</option>
            </select>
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
              apple ? "Apple Photos Base · System time read-only" : "Huawei Round · 466 × 466"
            }}
            · Simulated preview</small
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
                @click="
                  edit(() => {
                    draft!.cff.layers = draft!.cff.layers.filter(
                      (l) => l.id !== active,
                    );
                    active = 'clock';
                  })
                "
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
                >Size<input
                  type="range"
                  min=".03"
                  :max="layer.type === 'image' ? 2 : 0.4"
                  step=".005"
                  :value="layer.size"
                  @input="update('size', Number(value($event)))"
              /></label>
              <template v-if="layer.type === 'image'">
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
                  ><button
                    @click="
                      edit(() => {
                        draft!.cff.layers = draft!.cff.layers.filter(
                          (l) => l.id !== active,
                        );
                        active = 'clock';
                      })
                    "
                  >
                    Remove
                  </button>
                </nav>
              </template>
              <template v-else>
                <div class="pair">
                  <label
                    >Color<input
                      type="color"
                      :value="layer.color"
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
        </aside>
      </section>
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
            <a v-if="owner" :href="'/api/v1/revisions/' + target.id + '/export'"
              >Export Production Assets ↓</a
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
