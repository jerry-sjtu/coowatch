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
const tab = ref("设计"),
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
    error.value = "最多支持 12 个图层";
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
  tab.value = "设计";
}
function copyOther() {
  const other = data.value!.other!;
  if (other.cff.layers.some(restricted)) {
    error.value = "背景含禁改编素材，不能跨平台复用";
    return;
  }
  const lost = other.cff.layers
    .filter((l) => l.type !== "image")
    .map(layerName);
  if (
    !confirm(
      "将沿用另一端的图片与主题。以下字段将按当前平台重置：" + lost.join("、"),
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
        note: note.value.trim() || (asProposal ? "调整布局" : "保存设计"),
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
      ? "已提交修改稿，等待主理人采纳"
      : "已保存主线版本";
    if (asProposal) {
      selectVersion(
        data.value!.history.find(
          (r) =>
            r.id ===
            data.value!.proposals.find((p) => p.id === result.id)?.revision,
        )!,
      );
      tab.value = "版本与协作";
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
      throw new Error("主线已更新，请重新选择版本");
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
  if (!id || tab.value !== "版本与协作") return;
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
      notice.value = "操作已完成";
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
    notice.value = "操作已完成";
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
  if (before.theme !== after.theme) changed.push("主题");
  if (
    before.layers.map((l) => l.id).join() !==
    after.layers.map((l) => l.id).join()
  )
    changed.push("层序");
  return changed.join("、") || "无差异";
}
</script>
<template>
  <section class="work">
    <div class="row toolbar">
      <nav>
        <button
          v-for="t in ['设计', '版本与协作', '预检与签署']"
          :key="t"
          :aria-pressed="tab === t"
          @click="tab = t"
        >
          {{ t }}</button><button @click="emit('packages')">终包与实测</button>
      </nav>
      <div class="row">
        <small
          >{{ head ? "主线 v" + head.seq : "尚无主线" }} · {{ label }}</small
        ><button
          @click="
            choices = {};
            emit('sync');
            run(() => (data ? refresh() : refresh(true)));
          "
          :disabled="busy"
        >
          刷新
        </button>
      </div>
    </div>
    <p role="alert" v-if="error || problem || localIssue">
      {{ error || problem || localIssue }}
      <button v-if="problem && !conflict" @click="save">重新同步</button>
    </p>
    <p role="status" class="notice" v-if="notice">{{ notice }}</p>
    <template v-if="data && draft">
      <div class="panel" v-if="conflict && cloud">
        <h3>检测到另一窗口的修改</h3>
        <p>差异 · {{ diff(cloud.cff, draft.cff) }}。请选择继续编辑的草稿。</p>
        <div class="pair compare">
          <div>
            <Face :design="draft.cff" /><button @click="resolve(true)">
              将本机草稿存到云端
            </button>
          </div>
          <div>
            <Face :design="cloud.cff" /><button @click="resolve(false)">
              采用云端草稿
            </button>
          </div>
        </div>
      </div>
      <div v-if="data.head !== draft.base && head" class="notice">
        主线已更新，个人草稿仍保留。可提交修改稿进行比较。
        <button :disabled="!synced" @click="restore(head)">
          从最新主线继续
        </button>
      </div>
      <section v-show="tab === '设计'" class="board">
        <aside class="box">
          <h3>主题模板</h3>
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
            沿用{{ apple ? "华为" : "Apple" }}版背景
          </button>
          <h3>图层</h3>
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
              }}　{{ layerName(l) }}</span
            ><small>{{ l.locked ? "已锁定" : l.id.slice(0, 7) }}</small>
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
              ↶ 撤销</button
            ><button @click="mask = !mask" :aria-pressed="mask">遮罩</button
            ><button @click="dim = !dim" :aria-pressed="dim">暗色</button>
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
            <select aria-label="时间模拟" v-model="clock">
              <option>08:08</option>
              <option>11:11</option>
              <option>23:59</option>
            </select>
            <select aria-label="日期模拟" v-model="day">
              <option>28</option>
              <option>31</option>
            </select>
            <label class="check"
              ><input
                type="range"
                min="50"
                max="125"
                v-model.number="zoom"
                aria-label="画布缩放"
              />{{ zoom }}%</label
            >
          </nav>
          <small
            >{{
              apple ? "Apple 照片底版 · 系统时间只读" : "华为圆屏 · 466 × 466"
            }}
            · 模拟效果</small
          >
        </section>
        <aside class="box">
          <template v-if="layer">
            <div class="row">
              <h3>{{ layerName(layer) }}属性</h3>
              <button
                :disabled="restricted(layer) || (apple && layer.id === 'clock')"
                @click="update('locked', !layer.locked)"
              >
                {{ layer.locked ? "解锁" : "锁定" }}
              </button>
            </div>
            <div v-if="restricted(layer)">
              此素材禁止改编。<button
                @click="
                  edit(() => {
                    draft!.cff.layers = draft!.cff.layers.filter(
                      (l) => l.id !== active,
                    );
                    active = 'clock';
                  })
                "
              >
                移除素材
              </button>
            </div>
            <fieldset :disabled="muted" class="props">
              <label v-for="(_, i) in layer.anchor" :key="i"
                >{{ i ? "垂直" : "水平" }} ·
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
                水平居中
              </button>
              <label
                >尺寸<input
                  type="range"
                  min=".03"
                  :max="layer.type === 'image' ? 2 : 0.4"
                  step=".005"
                  :value="layer.size"
                  @input="update('size', Number(value($event)))"
              /></label>
              <template v-if="layer.type === 'image'">
                <label v-for="(n, i) in layer.crop" :key="i"
                  >{{ ["左侧裁切", "顶部裁切", "保留宽度", "保留高度"][i] }} ·
                  {{ Math.round(n * 100) }}%<input
                    type="range"
                    :min="i < 2 ? 0 : 0.05"
                    max="1"
                    step=".01"
                    :value="n"
                    @input="crop(i, Number(value($event)))"
                /></label>
                <button @click="update('crop', [0, 0, 1, 1])">恢复原图</button>
                <nav>
                  <button @click="shift(1)">上移</button
                  ><button @click="shift(-1)">下移</button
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
                    移除
                  </button>
                </nav>
              </template>
              <template v-else>
                <div class="pair">
                  <label
                    >颜色<input
                      type="color"
                      :value="layer.color"
                      @input="update('color', value($event))"
                  /></label>
                  <label
                    >数字样式<select
                      :value="layer.font || 'round'"
                      @change="update('font', value($event))"
                    >
                      <option value="round">圆角</option>
                      <option value="square">方角</option>
                    </select></label
                  >
                </div>
              </template>
            </fieldset>
          </template>
          <h3>提交版本</h3>
          <label
            >修改说明<input
              maxlength="300"
              placeholder="例如 调整时间位置"
              v-model="note"
          /></label>
          <label
            >本次适配耗时（分钟）<input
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
            保存主线版本
          </button>
          <button v-if="head" :disabled="!synced || busy" @click="submit(true)">
            提交修改稿
          </button>
        </aside>
      </section>
      <section v-if="tab === '版本与协作'" class="collab">
        <aside class="box">
          <h3>版本历史</h3>
          <button
            v-for="r in data.history"
            :key="r.id"
            class="version"
            :aria-pressed="target?.id === r.id"
            @click="selectVersion(r)"
          >
            <Face :design="r.cff" />
            <div>
              v{{ r.seq }} · {{ r.main ? "主线" : "修改稿"
              }}<small>{{ r.author }} · {{ r.minutes }} 分钟</small>
            </div>
          </button>
          <button
            v-if="data.next_history"
            :disabled="busy"
            @click="run(() => more('history'))"
          >
            更早的版本
          </button>
          <small>{{ data.count }} 版 · 累计 {{ data.minutes }} 分钟</small>
          <h3>项目成员</h3>
          <p v-for="m in data.members" :key="m.id">
            {{ m.name }} · {{ m.role === "owner" ? "主理人" : "搭档" }}
          </p>
          <template v-if="owner && head">
            <label
              >搭档的 Coowatch ID<input
                v-model="recipient"
                placeholder="请对方从账号页复制"
            /></label>
            <button :disabled="!recipient || busy" @click="issue()">
              生成邀请链接
            </button>
            <button v-if="target?.main" @click="issue(true)">
              只读预览链接 · v{{ target.seq }}
            </button>
            <label v-if="link"
              >7 天有效，复制链接分享<input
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
                撤回
              </button>
            </div>
          </template>
        </aside>
        <article class="box" v-if="target && head">
          <h3>v{{ target.seq }} · {{ target.note }}</h3>
          <div class="compare pair" :class="{ trio: base && !target.main }">
            <div>
              <Face :design="head.cff" /><small>当前主线 v{{ head.seq }}</small>
            </div>
            <div>
              <Face
                :design="target.cff"
                :pin="pin"
                @point="collectPoint"
              /><small>所选版本 v{{ target.seq }} · 点击定位</small>
            </div>
            <div v-if="base && !target.main">
              <Face :design="base.cff" /><small>起始版本 v{{ base.seq }}</small>
            </div>
          </div>
          <p>与主线差异 · {{ diff(head.cff, target.cff) }}</p>
          <div v-if="proposal">
            <p>
              {{
                proposal.state === "open"
                  ? "等待采纳"
                  : proposal.state === "merged"
                    ? "已采纳"
                    : "已退回"
              }}
            </p>
            <template v-if="owner && proposal.state === 'open'">
              <label v-for="key in proposal.conflicts" :key="key"
                >冲突 · {{ key
                }}<select v-model="choices[key]">
                  <option value="main">保留主线</option>
                  <option value="proposal">采用修改稿</option>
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
                  采纳修改稿</button
                ><button
                  :disabled="busy"
                  @click="decision('proposals/' + proposal.id + '/reject')"
                >
                  退回
                </button>
              </nav>
            </template>
          </div>
          <nav v-else>
            <button @click="restore(target)" :disabled="!synced">
              基于此版编辑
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
              回滚并新建版本
            </button>
            <a v-if="owner" :href="'/api/v1/revisions/' + target.id + '/export'"
              >导出制作素材 ↓</a
            >
          </nav>
          <h3>评论 · {{ attach }}</h3>
          <textarea
            v-model="feedback"
            placeholder="在右侧表盘上选位置后留言"
            maxlength="1000"
          ></textarea>
          <nav>
            <label class="check"
              ><input type="checkbox" v-model="blocking" />阻断项</label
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
              添加评论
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
              {{ c.resolved ? "已解决" : c.blocking ? "阻断" : "" }}
            </button>
            <p>{{ c.body }}</p>
            <button
              v-if="!c.resolved && (owner || user === c.user)"
              @click="decision('comments/' + c.id + '/resolve')"
            >
              标记解决
            </button>
          </div>
          <button v-if="thread.next_comments" @click="comments(true)">
            更早的评论
          </button>
        </article>
        <p v-else>请先保存主线版本，再邀请搭档。</p>
      </section>
      <Signing
        v-if="tab === '预检与签署'"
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
