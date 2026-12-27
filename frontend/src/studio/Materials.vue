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
  queued: "Queued",
  running: "Generating",
  failed: "Generation failed",
  review: "Pending manual review",
  done: "Done",
};
async function perform(fn: () => Promise<void>) {
  if (progress.value) return;
  progress.value = "Processing…";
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
    progress.value = "Generating; you can continue editing";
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
  <h3>Project Assets</h3>
  <label class="upload"
    >+ Upload PNG / JPEG / WebP<input
      type="file"
      accept="image/png,image/jpeg,image/webp"
      hidden
      :disabled="!!progress"
      @change="pick"
  /></label>
  <details>
    <summary>Generate Background · {{ data.quota }} left</summary>
    <small>{{
      data.external ? data.model : "Local procedural samples · External model not configured"
    }}</small>
    <textarea
      v-model="prompt"
      placeholder="Deep blue ocean, moon below, open sky at top"
      maxlength="800"
    />
    <label v-if="data.external" class="check"
      ><input
        type="checkbox"
        v-model="consent"
      />Allow sending prompt and selected candidate to the generation service</label
    >
    <button
      :disabled="!!progress || !prompt.trim() || (data.external && !consent)"
      @click="send('ai/jobs', { project, prompt, consent })"
    >
      Generate 2 Candidates
    </button>
    <div v-for="j in data.jobs" :key="j.id" class="job">
      <small
        >{{ j.kind === "preview" ? "Preview" : "Upscale" }} · {{ states[j.state] }} ·
        {{ j.prompt }}</small
      >
      <div v-if="j.kind === 'preview' && j.state === 'done'" class="pair">
        <button
          v-for="id in j.result.assets"
          :key="id"
          :disabled="!!progress"
          @click="send('ai/jobs/' + j.id + '/upscale', { asset: id })"
        >
          <img :src="art(id)" alt="Candidate" />Upscale HD
        </button>
      </div>
      <button
        v-if="j.state === 'failed'"
        :disabled="!!progress"
        @click="send('ai/jobs/' + j.id + '/retry', {})"
      >
        Retry
      </button>
    </div>
  </details>
  <small v-if="progress">{{ progress }}</small>
  <p v-if="error" role="alert">{{ error }}</p>
  <div v-for="a in data.assets" :key="a.id" class="asset">
    <div class="row">
      <button
        :disabled="a.license?.remix === false && a.user !== user"
        :aria-label="'Insert asset by ' + a.author"
        @click="emit('add', a.id)"
      >
        <img :src="proxy(a.id)" loading="lazy" alt="" />+ Insert
      </button>
      <div>
        <b>{{ a.author }}</b><small v-if="a.license"
          >{{ a.license.commercial ? "Commercial" : "Non-commercial" }} ·
          {{ a.license.remix ? "Remixable" : "No remix" }}</small
        >
        <button
          v-else-if="a.user === user"
          @click="rights = rights === a.id ? '' : a.id"
        >
          Register License</button
        ><small v-else>Awaiting author license</small>
      </div>
    </div>
    <form v-if="rights === a.id && !a.license" @submit.prevent="register">
      <label
        >Source &amp; License Proof<input
          name="proof"
          required
          maxlength="300"
          placeholder="Original work or license proof ID"
      /></label>
      <label
        >Region (* for all)<input name="region" value="*" required maxlength="64"
      /></label>
      <label>Expiration (optional)<input name="expires" type="date" /></label>
      <label class="check"
        ><input name="commercial" type="checkbox" />Allow commercial use</label
      >
      <label class="check"
        ><input name="remix" type="checkbox" />Allow remixing</label
      >
      <button :disabled="!!progress">Confirm License</button>
    </form>
  </div>
  <button v-if="data.next_assets" @click="emit('more')">Load more assets</button>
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
