<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api, type Release } from "../api";
import { art, waitJob, type Job, type Studio, type Version } from "./types";
import Face from "./Face.vue";
const props = defineProps<{
  data: Studio;
  head?: Version;
  owner: boolean;
  user: string;
  release?: Release;
  synced: boolean;
}>();
const emit = defineEmits<{ refresh: []; packages: [] }>();
const test = computed(() => props.release?.tests.at(-1));
const snap = computed(() => props.data.snapshot);
const latest = computed(() => props.release);
const apple = computed(() => latest.value?.platform === "apple");
const terms = ref({
  price_minor: 0,
  currency: "CNY",
  region: "CN",
  publisher: "",
});
watch(
  () => props.release,
  (r, old) => {
    if (!r) return;
    const changed = r.id !== old?.id;
    if (changed || !terms.value.region) terms.value.region = r.region || "CN";
    if (changed || !terms.value.publisher)
      terms.value.publisher = r.publisher || "";
    if (apple.value) terms.value.price_minor = 0;
  },
  { immediate: true },
);
const confirmed = ref(""),
  reason = ref(""),
  fee = ref(0),
  agreement = ref("");
const shares = ref<Record<string, number>>({});
watch(
  () => props.data.members,
  (members) => {
    shares.value = Object.fromEntries(
      members.map((m) => [m.id, shares.value[m.id] ?? 0]),
    );
  },
  { immediate: true, deep: true },
);
const total = computed(() =>
  Object.values(shares.value).reduce((a, b) => a + Number(b), 0),
);
const checked = ref<Job>(),
  busy = ref(false),
  error = ref(""),
  signature = ref("");
const previous = ref("");
const current = computed(() =>
  JSON.stringify([
    terms.value,
    props.release?.id,
    test.value?.id,
    props.head?.id,
  ]),
);
async function act(action: () => Promise<void>) {
  if (busy.value) return;
  error.value = "";
  busy.value = true;
  try {
    await action();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
function inspect() {
  if (!latest.value || !props.head) return;
  const releaseId = latest.value.id,
    revision = props.head.id;
  void act(async () => {
    checked.value = undefined;
    previous.value = current.value;
    const task = await api<Job>("releases/" + releaseId + "/preflight", {
      revision,
      ...terms.value,
    });
    const job = await waitJob(task);
    if (job.state !== "done")
      throw new Error("预检未完成，请检查 Worker 后重试");
    checked.value = job;
  });
}
function freeze() {
  if (!latest.value || !checked.value) return;
  const releaseId = latest.value.id,
    jobId = checked.value.id;
  void act(async () => {
    await api("releases/" + releaseId + "/snapshots", {
      job: jobId,
      shares: shares.value,
      fee_bps: fee.value,
      agreement: agreement.value,
      differences: confirmed.value,
      warning_reason: reason.value,
    });
    checked.value = undefined;
    signature.value = "";
    emit("refresh");
  });
}
function approve() {
  void act(async () => {
    const item = snap.value!;
    await api("snapshots/" + item.id + "/approve", { digest: item.digest });
    signature.value = "";
    emit("refresh");
  });
}
</script>
<template>
  <div class="sign">
    <div class="box">
      <div class="row">
        <h3>发行候选</h3>
        <button @click="emit('packages')">终包与实测</button>
      </div>
      <p v-if="!head">请先保存主线版本。</p>
      <p v-else-if="!release || release.revision !== head.id">
        请先登记与当前主线匹配的终包。
      </p>
      <template v-else>
        <p>
          {{ release.name }} · {{ release.version }} ·
          {{ test?.device || "待实测" }} {{ test?.watch_os }}
        </p>
        <div class="pair compare">
          <div>
            <Face :design="head.cff" /><small>模拟 · v{{ head.seq }}</small>
          </div>
          <div>
            <img v-if="test" :src="art(test.photo)" alt="实拍" /><small
              >真机 · {{ test?.result === "pass" ? "已通过" : "待验证" }}</small
            >
          </div>
        </div>
        <p>{{ test?.notes }}</p>
        <code>SHA-256 {{ release.digest }}</code>
        <template v-if="owner">
          <form @submit.prevent="inspect">
            <div class="pair">
              <label
                >发行主体<input
                  v-model="terms.publisher"
                  required
                  :readonly="!apple"
                  maxlength="100"
              /></label>
              <label
                >地区<input
                  v-model="terms.region"
                  :readonly="!apple"
                  maxlength="64"
                  required
              /></label>
              <label
                >价格（最小货币单位）<input
                  type="number"
                  min="0"
                  v-model.number="terms.price_minor"
                  :readonly="apple"
                  required
              /></label>
              <label
                >币种<input
                  v-model="terms.currency"
                  pattern="[A-Z]{3}"
                  maxlength="3"
                  required
              /></label>
            </div>
            <button class="primary" :disabled="busy || !synced">
              {{ busy ? "处理中…" : "运行预检" }}
            </button>
          </form>
          <form @submit.prevent="freeze" v-if="checked && previous === current">
            <p v-for="b in checked.result.blocks" :key="b" role="alert">
              {{ b }}
            </p>
            <template v-if="!checked.result.blocks?.length">
              <h3>预检通过 · 署名与分配</h3>
              <label v-if="checked.result.warnings?.length"
                >{{ checked.result.warnings.join("、")
                }}<input v-model="reason" placeholder="填写放行理由" required
              /></label>
              <label
                >终包与主线、实测差异确认<textarea
                  v-model="confirmed"
                  required
                  placeholder="核对文件和实拍后说明差异，或填写一致"
                ></textarea>
              </label>
              <p>所有成员均须确认，含零分成作者。100 基点 = 1%。</p>
              <label v-for="m in data.members" :key="m.id"
                >{{ m.name }} · {{ m.id.slice(0, 8)
                }}<input
                  type="number"
                  min="0"
                  max="10000"
                  v-model.number="shares[m.id]"
                  required
              /></label>
              <small
                >合计 {{ total }} /
                {{ terms.price_minor ? 10000 : 0 }} 基点</small
              >
              <label
                >平台费率（基点）<input
                  type="number"
                  v-model.number="fee"
                  min="0"
                  max="10000"
              /></label>
              <label v-if="fee"
                >协议与收款依据<input v-model="agreement" required
              /></label>
              <button
                :disabled="
                  busy || !synced || total !== (terms.price_minor ? 10000 : 0)
                "
                class="primary"
              >
                {{ snap ? "更新条款并重新签署" : "发起共同签署" }}
              </button>
            </template>
          </form>
        </template>
      </template>
    </div>
    <article class="box">
      <h3>
        {{
          !snap
            ? "等待发起签署"
            : snap.state === "ready"
              ? "全员已确认 · 待发行"
              : "共同签署"
        }}
      </h3>
      <p role="alert" v-if="error">{{ error }}</p>
      <template v-if="snap">
        <h3>{{ snap.document.name }} · {{ snap.document.version }}</h3>
        <p>
          {{ snap.document.publisher }} · {{ snap.document.region }} ·
          {{ snap.document.price_minor }}
          {{ snap.document.currency }}（最小货币单位）
        </p>
        <p>
          服务费 {{ snap.document.fee_bps / 100 }}%
          {{ snap.document.agreement }}
        </p>
        <p>
          实测 {{ snap.document.device }} {{ snap.document.watch_os }}
          {{ snap.document.phone_os }} {{ snap.document.base }}
          {{ snap.document.dependencies }}
        </p>
        <p>
          {{ snap.document.differences }} {{ snap.document.warning_reason }}
        </p>
        <p v-for="a in snap.document.assets" :key="a.layer">
          {{ a.layer }} · {{ a.proof }} · {{ a.region }} ·
          {{ a.commercial ? "可商用" : "禁商用" }}
        </p>
        <div class="row remark" v-for="a in snap.document.authors" :key="a.id">
          <b>{{ a.name }} {{ a.id === user ? "（我）" : "" }}</b
          ><span
            >{{ a.bps / 100 }}% ·
            {{ snap.signed.includes(a.id) ? "已确认" : "待确认" }}</span
          >
        </div>
        <details>
          <summary>查看完整冻结条款</summary>
          <pre>{{ JSON.stringify(snap.document, null, 2) }}</pre>
        </details>
        <code>签署摘要 {{ snap.digest }}</code>
        <template
          v-if="
            !snap.signed.includes(user) &&
            snap.document.authors.some((a) => a.id === user)
          "
        >
          <label class="check"
            ><input
              type="checkbox"
              :checked="signature === snap.digest"
              @change="signature = signature === snap.digest ? '' : snap.digest"
            />我已核对该版本的授权、署名与分配</label
          >
          <button
            class="primary"
            :disabled="signature !== snap.digest || busy || !synced"
            @click="approve"
          >
            确认本人签署
          </button>
        </template>
      </template>
      <p v-else>
        主理人核对终包与实拍后发起签署。更换终包或修改主线将使原签署失效。
      </p>
    </article>
  </div>
</template>
