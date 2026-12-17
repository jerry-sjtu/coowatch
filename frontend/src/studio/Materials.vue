<script setup lang="ts">
import { ref, onMounted, onUnmounted } from "vue";
import { api, upload } from "../api";
import { proxy, art, waitJob, type Job, type Studio } from "./types";
const props = defineProps<{ data: Studio; project: string; user: string }>();
const emit = defineEmits<{ add: [string]; refresh: []; more: [] }>();
const progress = ref(""),
  error = ref(""),
  prompt = ref(""),
  consent = ref(false),
  rights = ref("");
let alive = true;
onUnmounted(() => (alive = false));
const states: Record<string, string> = {
  queued: "排队中",
  running: "生成中",
  failed: "生成失败",
  review: "结果待人工核对",
  done: "完成",
};
async function perform(fn: () => Promise<void>) {
  if (progress.value) return;
  progress.value = "处理中…";
  error.value = "";
  try {
    await fn();
    if (alive) emit("refresh");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    progress.value = "";
  }
}
async function send(path: string, body: object) {
  await perform(async () => {
    // Keep the same intent across lost responses, reloads and polling failures.
    // Only its fingerprint and random key are stored in this tab.
    const bytes = new TextEncoder().encode(
      JSON.stringify([props.user, props.project, path, body]),
    );
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const slot =
      "coowatch:pending:" +
      Array.from(hash, (b) => b.toString(16).padStart(2, "0")).join("");
    const key = sessionStorage.getItem(slot) ?? crypto.randomUUID();
    sessionStorage.setItem(slot, key);
    const j = await api<Job>(path, body, key);
    progress.value = "正在生成，可继续编辑";
    emit("refresh");
    const done = await waitJob(j);
    if (["done", "failed", "review"].includes(done.state))
      sessionStorage.removeItem(slot);
    if (done.state !== "done") error.value = states[done.state];
  });
}
onMounted(() => {
  const job = props.data.jobs.find((j) =>
    ["running", "queued"].includes(j.state),
  );
  if (job)
    void perform(async () => {
      await waitJob(job);
    });
});
function pick(e: Event) {
  const input = e.target as HTMLInputElement,
    file = input.files?.[0];
  if (!file) return;
  input.value = "";
  void perform(async () => {
    const id = await upload(
      file,
      props.project,
      "artwork",
      (s) => (progress.value = s),
    );
    if (alive) rights.value = id;
  });
}
async function register(e: Event) {
  const form = new FormData(e.currentTarget as HTMLFormElement);
  await perform(async () => {
    const expires = String(form.get("expires") || "");
    await api(
      "projects/" + props.project + "/assets/" + rights.value + "/license",
      {
        region: form.get("region"),
        proof: form.get("proof"),
        commercial: form.has("commercial"),
        remix: form.has("remix"),
        expires: expires ? new Date(expires).toISOString() : null,
      },
    );
    rights.value = "";
  });
}
</script>
<template>
  <h3>项目素材</h3>
  <label class="upload"
    >＋ 上传 PNG / JPEG<input
      type="file"
      accept="image/png,image/jpeg"
      hidden
      :disabled="!!progress"
      @change="pick"
  /></label>
  <details>
    <summary>生成背景 · 剩余 {{ data.quota }}</summary>
    <small>{{
      data.external ? data.model : "本地程序样图 · 未接入外部模型"
    }}</small>
    <textarea
      v-model="prompt"
      placeholder="深蓝海面，月亮在下方，顶部留白"
      maxlength="800"
    />
    <label v-if="data.external" class="check"
      ><input
        type="checkbox"
        v-model="consent"
      />允许将提示词和选中的候选图发送给生成服务</label
    >
    <button
      :disabled="!!progress || !prompt.trim() || (data.external && !consent)"
      @click="send('ai/jobs', { project, prompt, consent })"
    >
      生成两张候选图
    </button>
    <div v-for="j in data.jobs" :key="j.id" class="job">
      <small
        >{{ j.kind === "preview" ? "候选" : "高清" }} · {{ states[j.state] }} ·
        {{ j.prompt }}</small
      >
      <div v-if="j.kind === 'preview' && j.state === 'done'" class="pair">
        <button
          v-for="id in j.result.assets"
          :key="id"
          :disabled="!!progress"
          @click="send('ai/jobs/' + j.id + '/upscale', { asset: id })"
        >
          <img :src="art(id)" alt="候选图" />生成高清
        </button>
      </div>
      <button
        v-if="j.state === 'failed'"
        :disabled="!!progress"
        @click="send('ai/jobs/' + j.id + '/retry', {})"
      >
        重试
      </button>
    </div>
  </details>
  <small v-if="progress">{{ progress }}</small>
  <p v-if="error" role="alert">{{ error }}</p>
  <div v-for="a in data.assets" :key="a.id" class="asset">
    <div class="row">
      <button
        :disabled="a.license?.remix === false && a.user !== user"
        :aria-label="'插入 ' + a.author + ' 的素材'"
        @click="emit('add', a.id)"
      >
        <img :src="proxy(a.id)" loading="lazy" alt="" />＋ 插入
      </button>
      <div>
        <b>{{ a.author }}</b><small v-if="a.license"
          >{{ a.license.commercial ? "可商用" : "仅非商用" }} ·
          {{ a.license.remix ? "可改编" : "禁改编" }}</small
        >
        <button
          v-else-if="a.user === user"
          @click="rights = rights === a.id ? '' : a.id"
        >
          登记许可</button
        ><small v-else>待作者授权</small>
      </div>
    </div>
    <form v-if="rights === a.id && !a.license" @submit.prevent="register">
      <label
        >来源及授权依据<input
          name="proof"
          required
          maxlength="300"
          placeholder="原创或授权凭证编号"
      /></label>
      <label
        >地区（* 为全部）<input name="region" value="*" required maxlength="64"
      /></label>
      <label>截止日期（可选）<input name="expires" type="date" /></label>
      <label class="check"
        ><input name="commercial" type="checkbox" />允许商用</label
      >
      <label class="check"
        ><input name="remix" type="checkbox" />允许改编</label
      >
      <button :disabled="!!progress">确认授权</button>
    </form>
  </div>
  <button v-if="data.next_assets" @click="emit('more')">加载更多素材</button>
</template>
<style scoped>
img {
  display: block;
  width: 62px;
  max-width: 100%;
  height: 56px;
  object-fit: cover;
  border-radius: 6px;
  margin-bottom: 3px;
}
.upload {
  padding: 9px;
  text-align: center;
  cursor: pointer;
  border: 1px dashed #97adc8;
  border-radius: 8px;
  color: #1c55ba;
}
.job,
.asset {
  margin-top: 12px;
  overflow-wrap: anywhere;
}
.asset .row {
  justify-content: start;
}
.asset b,
.asset small {
  display: block;
  font-size: 12px;
}
.asset form {
  margin: 10px 0;
}
small {
  display: block;
  margin: 6px 0;
}
</style>
